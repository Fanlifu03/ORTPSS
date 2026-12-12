"""Lifecycle and boundedness regressions for service task records."""
from concurrent.futures import Future
from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from core.external_dynamic_memory_manager.external_dynamic_memory_manager import ExternalDynamicMemoryManager
from service.service_manager import ServiceManager
from service.task_registry import TaskSpec
from service.execution.thread_processor import ThreadProcessor


def test_short_read_future_is_completed_and_removed_from_busy_state():
    service = ServiceManager(max_workers=1)
    service.start()
    try:
        assert service.receive_signal("read-1", "read", block_name="missing", path="p")
        assert service.task_status("read-1")["status"] in {"running", "succeeded"}
        future = service.task_status("read-1").get("future")
        if future is not None:
            future.result(timeout=2)
        # Future callbacks run synchronously if already complete, otherwise on its worker.
        for _ in range(100):
            status = service.task_status("read-1")["status"]
            if status == "succeeded":
                break
            threading.Event().wait(0.01)
        assert service.task_status("read-1")["status"] == "succeeded"
    finally:
        service.stop()


@pytest.mark.parametrize("kind", ["read", "display"])
def test_many_short_read_and_display_requests_recycle_task_records(kind):
    service = ServiceManager(max_workers=2)
    service.start()
    errors = []
    service.set_error_callback(lambda task_id, error: errors.append((task_id, error)))
    # Exercise the real receive_signal -> handler -> Future callback lifecycle.
    if kind == "read":
        service._read.read_async = lambda *args, **kwargs: service.thread_processor.submit_control(lambda: None)
    else:
        service._display.display_async = lambda *args, **kwargs: service.thread_processor.submit_control(lambda: None)
    try:
        for index in range(1000):
            assert service.receive_signal(f"{kind}-{index}", kind, block_name="b", path="p")
        for _ in range(1000):
            with service._lock:
                active_count = sum(task["status"] in {"queued", "running", "cancelling"} for task in service._tasks.values())
            if active_count == 0:
                break
            threading.Event().wait(0.01)
        assert active_count == 0
        assert service.task_count() <= 256
        assert not errors
    finally:
        service.stop()


def test_short_task_future_failure_is_visible_to_error_callback():
    service = ServiceManager(max_workers=1)
    service.start()
    failures = []
    service.set_error_callback(lambda task_id, error: failures.append((task_id, str(error))))
    service._read.read_async = lambda *args, **kwargs: service.thread_processor.submit_control(
        lambda: (_ for _ in ()).throw(ValueError("read failed"))
    )
    try:
        assert service.receive_signal("bad-read", "read", block_name="b", path="p")
        for _ in range(100):
            if failures:
                break
            threading.Event().wait(0.01)
        assert failures == [("bad-read", "read failed")]
        assert service.task_status("bad-read")["status"] == "failed"
    finally:
        service.stop()


def test_busy_long_task_is_rejected_without_task_event():
    active = Future()
    service = ServiceManager(max_workers=1, handler_overrides={"model_transform": lambda *a, **k: active})
    events = []
    service.set_task_event_callback(events.append)
    service._tasks["busy"] = {"kind": "model_transform", "status": "running", "block_name": "b"}
    assert not service.receive_signal("rejected", "model_transform", block_name="b", matrix=[1] * 16)
    assert service.task_status("rejected") is None
    assert events == []


def test_task_event_preserves_ui_request_identity():
    future = Future()
    service = ServiceManager(max_workers=1, handler_overrides={"compute": lambda *a, **k: future})
    events = []
    service.set_task_event_callback(events.append)
    assert service.receive_signal(
        "task-x", "compute", fn=lambda: None,
        request_context={"request_id": "req-x", "project_id": "proj", "ui_generation": 7, "input_version": 9},
    )
    assert events[0].request_id == "req-x"
    assert events[0].project_id == "proj"
    assert events[0].ui_generation == 7
    assert events[0].input_version == 9
    future.set_result(None)
    assert events[-1].status == "succeeded"


def test_task_spec_extension_runs_through_long_task_lifecycle_and_cancel():
    events = []
    future = Future()

    owner = {}

    def run_extension(task_id, **params):
        owner["service"]._report_long_task_progress(task_id, 0.25)
        return future

    service = ServiceManager(max_workers=1, task_specs={
        "extension.long": TaskSpec(run_extension, execution_mode="long", action_id="extension.long.run"),
    })
    owner["service"] = service
    service.set_task_event_callback(events.append)
    try:
        assert service.receive_signal("extension-task", "extension.long")
        assert [event.status for event in events] == ["queued", "running"]
        assert all(event.diagnostics["action_id"] == "extension.long.run" for event in events)
        assert service.cancel_signal("extension-task")
        assert any(event.status == "cancelling" for event in events)
        assert events[-2].diagnostics["action_id"] == "extension.long.run"
        assert service.task_status("extension-task")["status"] == "cancelled"
        assert events[-1].status == "cancelled"
    finally:
        service.stop()


class _CallbackRegistrationFailure:
    def add_done_callback(self, callback):
        raise RuntimeError("callback registration failed")
    def result(self):
        return None
    def cancel(self):
        return False


@pytest.mark.parametrize("bad_result", [object(), _CallbackRegistrationFailure()])
def test_bad_long_handler_result_fails_once_and_releases_block(bad_result):
    events = []
    good = Future()
    def handler(task_id, **params):
        if task_id == "bad":
            return bad_result
        owner["service"]._report_long_task_progress(task_id, 0.25)
        return good
    owner = {}
    service = ServiceManager(max_workers=1, task_specs={
        "extension.long": TaskSpec(handler, execution_mode="long", action_id="extension.run", block_policy="default"),
    })
    owner["service"] = service
    service.set_task_event_callback(events.append)
    service.start()
    try:
        assert service.receive_signal("bad", "extension.long", block_name="b")
        assert [event.status for event in events] == ["queued", "failed"]
        assert service.task_status("bad")["status"] == "failed"
        assert service.receive_signal("good", "extension.long", block_name="b")
        assert [event.status for event in events] == ["queued", "failed", "queued", "running"]
        good.set_result(None)
        for _ in range(100):
            if service.task_status("good")["status"] == "succeeded":
                break
            threading.Event().wait(0.01)
        assert [event.status for event in events] == ["queued", "failed", "queued", "running", "succeeded"]
        assert service.task_status("good")["status"] == "succeeded"
    finally:
        service.stop()


@pytest.mark.parametrize("value", [True, False])
def test_compute_business_inject_progress_keyword_is_not_consumed(value):
    service = ServiceManager(max_workers=1)
    service.start()
    seen = []
    terminal = threading.Event()
    events = []
    def on_event(event):
        events.append(event)
        if event.status in {"failed", "succeeded"}:
            terminal.set()
    service.set_task_event_callback(on_event)
    try:
        def job(*, inject_progress, on_progress, report_progress):
            seen.append((inject_progress, on_progress, report_progress))
            return inject_progress
        assert service.receive_signal(f"kw-{value}", "compute", fn=job,
                                     kwargs={"inject_progress": value, "on_progress": "business",
                                             "report_progress": "also-business"})
        assert terminal.wait(3)
        assert seen == [(value, "business", "also-business")]
        assert events[-1].status == "succeeded"
        assert service.task_status(f"kw-{value}")["status"] == "succeeded"
    finally:
        service.stop()


def test_default_task_registry_has_all_current_kinds():
    service = ServiceManager()
    expected = {
        "compute", "stl_import", "simulation_start", "simulation_stop", "simulation_step",
        "comm_send", "allocate", "read", "write", "display", "resource_monitor",
        "resource_release", "model_transform", "surface_projection", "model.pose.undo",
        "model.pose.redo", "config_apply", "model.pose.history.apply",
        "model.pose.history.query", "model.pose.history.ack", "model.pose.history.close",
        "model.display.control",
    }
    assert set(service._task_specs()) == expected


def test_service_terminal_cache_is_bounded_and_keeps_active_tasks():
    service = ServiceManager(max_workers=1)
    for index in range(300):
        service._tasks[str(index)] = {"kind": "compute", "status": "succeeded"}
    service._tasks["active"] = {"kind": "compute", "status": "running"}
    service._prune_tasks()
    assert len(service._tasks) == 257
    assert "active" in service._tasks
    assert service.task_status("299") is not None


def test_external_allocation_history_is_bounded_and_keeps_allocating():
    manager = ExternalDynamicMemoryManager()
    manager._tasks = {str(i): {"block_name": "b", "status": "allocated"} for i in range(150)}
    manager._tasks["pending"] = {"block_name": "other", "status": "allocating"}
    manager._on_allocated("b")
    assert len([t for t in manager._tasks.values() if t["status"] == "allocated"]) <= manager._TERMINAL_LIMIT
    assert manager.task_status("pending") == "allocating"


def test_control_pool_remains_available_while_compute_workers_are_saturated():
    processor = ThreadProcessor(max_workers=1)
    processor.start()
    gate = threading.Event()
    started = threading.Event()
    try:
        compute = processor.submit(lambda: (started.set(), gate.wait(2)))
        assert started.wait(1)
        control = processor.submit_control(lambda: "responsive")
        assert control.result(timeout=1) == "responsive"
        gate.set()
        compute.result(timeout=2)
    finally:
        gate.set()
        processor.stop()
