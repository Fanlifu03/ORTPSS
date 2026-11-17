"""Exercise implemented service operations that have no workbench action."""

from queue import Empty, Queue
from threading import Event
from time import monotonic
from types import SimpleNamespace

import pytest

from core.contracts.model_messages import SurfaceProjectionUpdated
from core.contracts.ui_messages import DEFECT_PROJECT_ACTION, TaskEvent
from interaction.gui.command_gateway import CommandGateway
from main import build_app_context
from service.service_manager import ServiceManager


def test_service_manager_accepts_isolated_handler_overrides():
    calls = []
    overrides = {"simulation_stop": lambda task_id, **params: calls.append((task_id, params))}
    service = ServiceManager(handler_overrides=overrides)

    assert service.receive_signal("injected", "simulation_stop", value=7)
    assert calls == [("injected", {"value": 7})]
    assert service.task_status("injected")["status"] == "succeeded"

    # Overrides are copied at construction, and defaults remain available.
    overrides["write"] = lambda *args, **kwargs: None
    assert service._handlers()["write"].__name__ == "_handle_write"
    another = ServiceManager()
    assert another._handlers()["simulation_stop"].__name__ == "_handle_simulation_stop"


@pytest.fixture
def context():
    app = build_app_context(max_workers=2)
    try:
        yield app
    finally:
        app.display.set_sink(None)
        app.throttle.stop()
        app.svc.stop()
        app.log_svc.close()


def test_compute_and_configuration_through_scheduler(context):
    results = Queue()
    values = Queue()
    context.display.set_sink(results.put)
    send = context.biz.service_scheduler.send_signal
    assert send("configuration", "config_apply", config={"sim_interval": 0.025})
    assert context.svc.applied_config == {"sim_interval": 0.025}
    assert context.svc.task_status("configuration")["status"] == "succeeded"

    def calculate(base, exponent):
        value = pow(base, exponent)
        values.put(value)
        return value

    assert send("calculation", "compute", fn=calculate, args=(3, 2))
    deadline = monotonic() + 5
    while monotonic() < deadline:
        try:
            event = results.get(timeout=max(0, deadline - monotonic()))
        except Empty:
            break
        if isinstance(event, TaskEvent) and event.task_id == "calculation" and event.status in {
            "succeeded", "failed", "cancelled",
        }:
            assert event.status == "succeeded"
            assert values.get_nowait() == 9
            return
    pytest.fail("One-shot calculation did not publish a terminal task event")


def test_config_snapshots_are_isolated_through_ui_and_legacy_protocol(context):
    source = {"nested": {"items": [1, {"value": "before"}]}}
    assert context.biz.function_config_ui.modify_config(source)
    source["nested"]["items"][1]["value"] = "mutated input"

    submitted = context.svc.submitted_config
    assert submitted["nested"]["items"][1]["value"] == "before"
    submitted["nested"]["items"][1]["value"] = "mutated accessor"
    assert context.svc.submitted_config["nested"]["items"][1]["value"] == "before"
    assert context.svc.applied_config["nested"]["items"][1]["value"] == "before"

    legacy_input = {"legacy": {"values": ["original"]}}
    assert context.biz.service_scheduler.send_signal("legacy-config", "config_apply", config=legacy_input)
    legacy_input["legacy"]["values"].append("outside")
    status = context.svc.task_status("legacy-config")
    assert context.svc.applied_config["legacy"]["values"] == ["original"]
    status["result"]["config"]["legacy"]["values"].append("result mutation")
    assert context.svc.submitted_config["legacy"]["values"] == ["original"]


def test_simulation_manual_step_and_periodic_start_stop(context):
    steps = Queue()
    simulation = context.svc.simulation
    simulation.set_interval(0.02)
    simulation.set_step_fn(lambda sim_time, dt: steps.put((sim_time, dt)))
    send = context.biz.service_scheduler.send_signal

    assert send("step", "simulation_step")
    assert steps.get_nowait() == (0.0, 0.02)
    assert simulation.step_count == 1
    assert send("start", "simulation_start")
    assert simulation.running
    assert steps.get(timeout=5) == (0.02, 0.02)
    assert send("stop", "simulation_stop")
    assert not simulation.running
    assert simulation.step_count >= 2


def test_communication_delivers_payloads_to_configured_callbacks(context):
    sent, received = [], []
    context.svc.comm.set_send_fn(sent.append)
    context.svc.comm.set_receive_callback(received.append)

    assert context.biz.service_scheduler.send_signal("send", "comm_send", data={"id": 42})
    assert sent == [{"id": 42}]
    assert context.svc.comm.receive({"id": 43}).result(timeout=5) == {"id": 43}
    assert received == [{"id": 43}]


def test_output_json_round_trip(context, tmp_path):
    output_file = tmp_path / "回归 输出" / "result.json"
    result = {"id": "样例", "points": [[1, 2, 3]]}
    assert context.output.output_to_file(str(output_file), result)
    assert context.file_writer.read_json(str(output_file)) == result
    assert context.file_writer.write_count == 1


@pytest.mark.parametrize("interruption", [None, "write", "replace", "cancel", "stale_at_submission"])
def test_projection_job_reserves_block_and_checks_snapshot_at_commit(context, monkeypatch, interruption):
    from service.execution.one_shot_compute import surface_projection

    entered, resume = Event(), Event()
    vertices, faces = object(), object()
    manager = context.mm.dynamic_memory
    block = manager.allocate("workpiece")
    revision = block.set_many({"mesh": SimpleNamespace(vertices=vertices, faces=faces),
                               "workpiece_frame_id": "frame-1"})
    replies = Queue()
    context.display.set_sink(replies.put)
    expected = {"algorithm_version": "test", "points": [], "contours": []}

    def geometry(input_vertices, input_faces, scene, *, mesh_revision, check_cancelled):
        assert input_vertices is vertices and input_faces is faces
        assert scene == {"schema_version": 1}
        assert mesh_revision == revision
        entered.set()
        assert resume.wait(5)
        check_cancelled()
        return expected

    monkeypatch.setattr(surface_projection, "project_scene", geometry)
    gateway = CommandGateway(context.interactor)
    command = gateway.create(DEFECT_PROJECT_ACTION, project_id="project", ui_generation=3, payload={
        "block": "workpiece", "mesh_revision": revision,
        "workpiece_frame_id": "old-frame" if interruption == "stale_at_submission" else "frame-1",
        "scene": {"schema_version": 1},
    })
    assert gateway.send(command)
    try:
        if interruption != "stale_at_submission":
            assert entered.wait(5)
            assert not context.biz.service_scheduler.send_signal("pose", "model_transform", block_name="workpiece")
        if interruption == "write":
            block.set("mesh", object())
        elif interruption == "replace":
            assert manager.deallocate("workpiece")
            replacement = manager.allocate("workpiece")
            assert replacement.set_many({"mesh": object(), "workpiece_frame_id": "frame-2"}) == revision
        elif interruption == "cancel":
            assert context.svc.cancel_signal(command.request_id)
    finally:
        resume.set()

    published = []
    deadline = monotonic() + 5
    while monotonic() < deadline:
        event = replies.get(timeout=max(0, deadline - monotonic()))
        if isinstance(event, SurfaceProjectionUpdated):
            published.append(event)
        if isinstance(event, TaskEvent) and event.task_id == command.request_id and event.status in {
            "succeeded", "failed", "cancelled",
        }:
            assert event.input_version == revision
            break
    else:
        pytest.fail("Projection did not publish a terminal event")
    if interruption is None:
        assert event.status == "succeeded"
        assert block.version == revision
        assert published == [SurfaceProjectionUpdated(
            command.request_id, command.request_id, "project", 3, "workpiece", revision, "frame-1", expected,
        )]
    elif interruption == "cancel":
        assert event.status == "cancelled"
        assert not published
    else:
        assert event.status == "failed" and event.diagnostics["reason_code"] == "stale_mesh"
        assert not published
