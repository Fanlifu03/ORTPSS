from __future__ import annotations

import threading
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest

from core.dynamic_memory.block.dynamic_memory_block import DynamicMemoryBlock
from service.execution.one_shot_compute.pose_history import PoseHistoryStore
from service.execution.one_shot_compute.stl_import_module import block_name_for


def test_block_names_use_full_canonical_path_without_collisions(tmp_path):
    first = tmp_path / "a" / "part.stl"
    second = tmp_path / "b" / "part.stl"
    punctuation_a = tmp_path / "a-b.stl"
    punctuation_b = tmp_path / "a_b.stl"

    assert block_name_for(str(first)) == block_name_for(str(first.parent / ".." / "a" / "part.stl"))
    assert block_name_for(str(first)) != block_name_for(str(second))
    assert block_name_for(str(punctuation_a)) != block_name_for(str(punctuation_b))


def test_set_many_validation_failure_does_not_publish_partial_data_or_version():
    block = DynamicMemoryBlock("atomic")
    block.set("existing", 5)
    before = block.snapshot(("existing", "first"))

    with pytest.raises(TypeError):
        block.set_many({"first": 1, object(): 2})

    assert block.snapshot(("existing", "first")) == before




def test_set_accepts_sequence_paths_without_creating_partial_nodes():
    block = DynamicMemoryBlock("sequence-path")
    block.set(["mesh", "metadata", "source"], "part.stl")
    assert block.get("mesh.metadata.source") == "part.stl"
    assert block.version == 1


def test_set_many_and_cas_increment_version_once_and_reject_stale_version():
    block = DynamicMemoryBlock("cas")
    assert block.set_many({"source": "part.stl", "pca": {"x": 1}, "mesh": object()}) == 1
    assert block.set_if_version(0, {"source": "stale"}) is None
    assert block.version == 1
    assert block.set_if_version(1, {"pca": {"x": 2}, "mesh": "new"}) == 2
    assert block.snapshot(("pca", "mesh")) == (2, {"pca": {"x": 2}, "mesh": "new"})


def test_snapshot_observes_values_and_version_from_one_commit():
    block = DynamicMemoryBlock("snapshot")
    block.set_many({"left": 0, "right": 0})
    finished = threading.Event()

    def writer():
        for value in range(1, 200):
            block.set_many({"left": value, "right": value})
        finished.set()

    thread = threading.Thread(target=writer)
    thread.start()
    while not finished.is_set():
        version, values = block.snapshot(("left", "right"))
        assert values["left"] == values["right"]
        assert version >= 1
    thread.join()


def test_pose_history_is_version_scoped_and_moves_only_after_commit():
    block = DynamicMemoryBlock("pose")
    store = PoseHistoryStore(max_history=4)
    block.set("mesh", "initial")
    store.record(block, block.name, ("inverse", None), ("forward", None), 1)
    flags = store.flags(block, 1)
    assert flags == {"can_undo": True, "can_redo": False}

    assert block.set_if_version(1, {"mesh": "restored"}) == 2
    assert store.commit_history_move(block, 2, undo=True)
    assert store.flags(block, 2) == {"can_undo": False, "can_redo": True}
    assert store.get(block, 99) is None
    assert store.flags(block) == {"can_undo": False, "can_redo": True}
    block.set("external", 1)
    assert store.flags(block) == {"can_undo": False, "can_redo": False}




def test_pose_history_query_waits_for_atomic_data_and_history_commit():
    block = DynamicMemoryBlock("pose-race")
    store = PoseHistoryStore(max_history=4)
    block.set("mesh", "initial")
    store.record(block, block.name, ("inverse", None), ("forward", None), 1)
    entered = threading.Event()
    release = threading.Event()
    result = []

    def commit():
        with store.commit_guard(block):
            version = block.set_if_version(1, {"mesh": "updated"})
            entered.set()
            assert release.wait(timeout=2)
            assert store.commit_history_move(block, version, undo=True)

    writer = threading.Thread(target=commit)
    writer.start()
    assert entered.wait(timeout=2)

    reader = threading.Thread(target=lambda: result.append(store.flags(block)))
    reader.start()
    assert reader.is_alive()
    release.set()
    writer.join(timeout=2)
    reader.join(timeout=2)
    assert result == [{"can_undo": False, "can_redo": True}]


def _service_with_memory():
    from core.external_dynamic_memory_manager.external_dynamic_memory_manager import ExternalDynamicMemoryManager
    from core.memory_manager.memory_manager import MemoryManager
    from core.dynamic_memory.manager.dynamic_memory_manager import DynamicMemoryManager
    from service.service_manager import ServiceManager

    dynamic = DynamicMemoryManager()
    external = ExternalDynamicMemoryManager(dynamic)
    memory = MemoryManager(dynamic_memory_manager=dynamic, external_dynamic_memory_manager=external)
    service = ServiceManager(memory_manager=memory, max_workers=2)
    service.start()
    return dynamic, service


def _wait_service_task(service, task_id, timeout=15):
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = service.task_status(task_id)
        if task and task["status"] in {"succeeded", "failed", "cancelled"}:
            return task
        time.sleep(0.01)
    raise AssertionError(f"service task did not finish: {task_id}")


def _write_box_stl(path, trimesh, extents):
    path.parent.mkdir(parents=True, exist_ok=True)
    trimesh.creation.box(extents=extents).export(path)


def test_stl_service_keeps_same_named_models_separate_and_reimport_replaces(tmp_path):
    np = pytest.importorskip("numpy")
    trimesh = pytest.importorskip("trimesh")
    dynamic, service = _service_with_memory()
    first_path = tmp_path / "left" / "part.stl"
    second_path = tmp_path / "right" / "part.stl"
    try:
        _write_box_stl(first_path, trimesh, (1, 1, 1))
        _write_box_stl(second_path, trimesh, (2, 1, 1))
        assert service.receive_signal("import-left", "stl_import", path=str(first_path))
        assert _wait_service_task(service, "import-left")["status"] == "succeeded"
        assert service.receive_signal("import-right", "stl_import", path=str(second_path))
        assert _wait_service_task(service, "import-right")["status"] == "succeeded"
        first_name, second_name = block_name_for(str(first_path)), block_name_for(str(second_path))
        first = dynamic.get_block(first_name)
        second = dynamic.get_block(second_name)
        assert first is not None and second is not None and first is not second
        assert not np.allclose(first.get("mesh").extents, second.get("mesh").extents)

        _write_box_stl(first_path, trimesh, (3, 1, 1))
        assert service.receive_signal("reimport-left", "stl_import", path=str(first_path))
        assert _wait_service_task(service, "reimport-left")["status"] == "succeeded"
        assert dynamic.get_block(first_name) is first
        np.testing.assert_allclose(first.get("mesh").extents, [3, 1, 1])
        assert dynamic.get_block(second_name) is second
    finally:
        service.stop()


@pytest.mark.parametrize("simplified_view", [False, True])
def test_real_stl_pose_undo_redo_round_trip(tmp_path, monkeypatch, simplified_view):
    np = pytest.importorskip("numpy")
    trimesh = pytest.importorskip("trimesh")
    dynamic, service = _service_with_memory()
    path = tmp_path / "pose.stl"
    try:
        if simplified_view:
            pytest.importorskip("pyvista")
            from service.execution.one_shot_compute import viewport_preview

            monkeypatch.delenv("ORTPSS_FULL_RES_VIEWPORT", raising=False)
            monkeypatch.setattr(viewport_preview, "_PREVIEW_THRESHOLD", 1)
            trimesh.creation.uv_sphere(count=[84, 84]).export(path)
        else:
            _write_box_stl(path, trimesh, (1, 2, 3))
        assert service.receive_signal("pose-import", "stl_import", path=str(path))
        assert _wait_service_task(service, "pose-import")["status"] == "succeeded"
        block_name = block_name_for(str(path))
        block = dynamic.get_block(block_name)
        original = block.get("mesh").vertices.copy()
        preview = block.get("viewport_mesh")
        if simplified_view:
            assert 0 < preview.n_cells < len(block.get("mesh").faces)
            preview_points = preview.points.copy()
        transform = np.eye(4)
        transform[:3, 3] = [4, -2, 1]
        assert service.receive_signal("pose-move", "model_transform", block_name=block_name, matrix=transform.ravel().tolist())
        assert _wait_service_task(service, "pose-move")["status"] == "succeeded"
        moved = block.get("mesh").vertices.copy()
        assert not np.allclose(original, moved)
        if simplified_view:
            np.testing.assert_allclose(block.get("viewport_mesh").points, preview_points + transform[:3, 3], atol=1e-6)
        assert service.receive_signal("pose-undo", "model.pose.undo", block_name=block_name)
        assert _wait_service_task(service, "pose-undo")["status"] == "succeeded"
        np.testing.assert_allclose(block.get("mesh").vertices, original, atol=1e-12)
        if simplified_view:
            np.testing.assert_allclose(block.get("viewport_mesh").points, preview_points, atol=1e-6)
        assert service.receive_signal("pose-redo", "model.pose.redo", block_name=block_name)
        assert _wait_service_task(service, "pose-redo")["status"] == "succeeded"
        np.testing.assert_allclose(block.get("mesh").vertices, moved)
    finally:
        service.stop()


def test_import_cas_rejects_external_write_during_real_stl_parse(tmp_path, monkeypatch):
    import threading
    trimesh = pytest.importorskip("trimesh")

    path = tmp_path / "slow.stl"
    _write_box_stl(path, trimesh, (1, 1, 1))
    dynamic, service = _service_with_memory()
    block = dynamic.allocate(block_name_for(str(path)))
    entered = threading.Event()
    resume = threading.Event()
    actual_load = trimesh.load

    def blocked_load(*args, **kwargs):
        entered.set()
        assert resume.wait(timeout=10)
        return actual_load(*args, **kwargs)

    monkeypatch.setattr(trimesh, "load", blocked_load)
    try:
        assert service.receive_signal("slow-import", "stl_import", path=str(path))
        assert entered.wait(timeout=5)
        before = block.snapshot_metadata(("source", "pca", "mesh"))
        block.set("external_marker", "concurrent")
        resume.set()
        assert _wait_service_task(service, "slow-import")["status"] == "failed"
        after = block.snapshot_metadata(("source", "pca", "mesh", "external_marker"))
        assert after["version"] == before["version"] + 1
        assert after["values"]["source"] == before["values"]["source"]
        assert after["values"]["mesh"] is before["values"]["mesh"]
        assert after["values"]["external_marker"] == "concurrent"
    finally:
        resume.set()
        service.stop()


def test_cancelled_stl_parse_does_not_commit_model(tmp_path, monkeypatch):
    import threading
    trimesh = pytest.importorskip("trimesh")

    path = tmp_path / "cancel.stl"
    _write_box_stl(path, trimesh, (1, 1, 1))
    dynamic, service = _service_with_memory()
    entered = threading.Event()
    resume = threading.Event()
    actual_load = trimesh.load

    def blocked_load(*args, **kwargs):
        entered.set()
        assert resume.wait(timeout=10)
        return actual_load(*args, **kwargs)

    monkeypatch.setattr(trimesh, "load", blocked_load)
    block_name = block_name_for(str(path))
    try:
        assert service.receive_signal("cancel-import", "stl_import", path=str(path))
        assert entered.wait(timeout=5)
        assert service.cancel_signal("cancel-import")
        resume.set()
        assert _wait_service_task(service, "cancel-import")["status"] == "cancelled"
        assert dynamic.get_block(block_name) is None
    finally:
        resume.set()
        service.stop()


def test_pose_history_bookkeeping_failure_keeps_data_success_and_logs(tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    trimesh = pytest.importorskip("trimesh")
    from types import SimpleNamespace

    from core.dynamic_memory.manager.dynamic_memory_manager import DynamicMemoryManager
    from service.execution.one_shot_compute.model_transform_module import ModelTransformModule

    mesh = trimesh.creation.box()
    block = DynamicMemoryBlock("history-bookkeeping")
    block.set_many({"source": "test.stl", "pca": None, "mesh": mesh})
    dynamic = DynamicMemoryManager()
    dynamic._blocks[block.name] = block
    dynamic.grant_permit("test")
    logs = []
    module = ModelTransformModule(
        thread_processor=SimpleNamespace(has_permit=lambda requester: True),
        dynamic_memory_manager=dynamic,
        log_service=logs.append,
    )

    def fail_record(*args, **kwargs):
        raise RuntimeError("injected history persistence failure")

    monkeypatch.setattr(module._pose_history, "record_prepared", fail_record)
    transform = np.eye(4)
    transform[0, 3] = 2
    before_version = block.version
    before_vertices = mesh.vertices.copy()
    module._transform_job("test", block.name, transform.ravel().tolist())

    assert block.version == before_version + 1
    assert not np.allclose(block.get("mesh").vertices, before_vertices)
    assert module.history_flags(block.name)["can_undo"] is False
    assert any(item["event"] == "pose_history_record_failed" for item in logs)


def test_pose_history_bookkeeping_failure_keeps_data_success_and_logs(tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    trimesh = pytest.importorskip("trimesh")
    from types import SimpleNamespace

    from core.dynamic_memory.manager.dynamic_memory_manager import DynamicMemoryManager
    from service.execution.one_shot_compute.model_transform_module import ModelTransformModule

    mesh = trimesh.creation.box()
    block = DynamicMemoryBlock("history-bookkeeping")
    block.set_many({"source": "test.stl", "pca": None, "mesh": mesh})
    dynamic = DynamicMemoryManager()
    dynamic._blocks[block.name] = block
    dynamic.grant_permit("test")
    logs = []
    module = ModelTransformModule(
        thread_processor=SimpleNamespace(has_permit=lambda requester: True),
        dynamic_memory_manager=dynamic,
        log_service=logs.append,
    )

    def fail_record(*args, **kwargs):
        raise RuntimeError("injected history persistence failure")

    monkeypatch.setattr(module._pose_history, "record_prepared", fail_record)
    transform = np.eye(4)
    transform[0, 3] = 2
    before_version = block.version
    before_vertices = mesh.vertices.copy()
    module._transform_job("test", block.name, transform.ravel().tolist())

    assert block.version == before_version + 1
    assert not np.allclose(block.get("mesh").vertices, before_vertices)
    assert module.history_flags(block.name)["can_undo"] is False
    assert any(item["event"] == "pose_history_record_failed" for item in logs)

def test_builtin_container_values_are_isolated_across_writes_and_reads():
    import numpy as np
    block = DynamicMemoryBlock("container-ownership")
    mesh = object()
    source = {"items": [{"value": 1}], "mesh": mesh, "array": np.arange(3)}
    block.set("payload", source)
    committed_version = block.version
    source["items"][0]["value"] = 99
    assert block.get("payload")["items"][0]["value"] == 1

    read = block.get("payload")
    read["items"][0]["value"] = 2
    version, snap = block.snapshot(("payload",))
    assert snap["payload"]["items"][0]["value"] == 1
    snap["payload"]["items"][0]["value"] = 3
    metadata = block.snapshot_metadata(("payload",))
    assert metadata["values"]["payload"]["items"][0]["value"] == 1
    metadata["values"]["payload"]["items"][0]["value"] = 4
    assert block.get("payload")["items"][0]["value"] == 1
    value = block.get("payload")
    assert value["mesh"] is mesh
    assert value["array"] is source["array"]
    assert block.version == committed_version


def test_compare_and_set_clones_nested_containers_and_preserves_opaque_identity():
    import numpy as np
    block = DynamicMemoryBlock("cas-container")
    opaque = np.arange(4)
    block.set("versioned", {"nested": [0], "opaque": opaque})
    version = block.version
    replacement = {"nested": [1], "opaque": opaque}
    assert block.set_if_version(version, {"versioned": replacement}) == version + 1
    replacement["nested"][0] = 9
    assert block.get("versioned")["nested"] == [1]
    assert block.get("versioned")["opaque"] is opaque
    assert block.set_if_version(version, {"versioned": {"nested": [2]}}) is None
