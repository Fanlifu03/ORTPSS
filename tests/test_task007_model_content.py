"""Focused service checks for TASK-007 P4 model content recovery."""

from __future__ import annotations

import hashlib
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import numpy as np
import pytest
import trimesh

from core.dynamic_memory.block.dynamic_memory_block import DynamicMemoryBlock
from core.dynamic_memory.manager.dynamic_memory_manager import DynamicMemoryManager
from service.execution.one_shot_compute.model_content_history import (
    ModelContentHistory,
    ModelRetentionError,
)
from service.execution.one_shot_compute.pose_history import PoseHistoryStore


def _data(extents, path, frame):
    mesh = trimesh.creation.box(extents=extents)
    source_digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    mesh.metadata.update(source=str(Path(path).name), source_path=str(Path(path).resolve()),
                         source_sha256=source_digest)
    pca = {"center": np.asarray(mesh.centroid).copy()}
    return {"source": str(Path(path).name), "pca": pca, "mesh": mesh,
            "workpiece_frame_id": frame}


def _fixture(tmp_path, *, max_bytes=64 * 1024 * 1024):
    manager = DynamicMemoryManager()
    block = DynamicMemoryBlock("part")
    manager.attach_block(block.name, block)
    path = tmp_path / "part.stl"
    trimesh.creation.box(extents=(1, 2, 3)).export(path)
    before = _data((1, 2, 3), path, "frame-old")
    version = block.set_many(before)
    poses = PoseHistoryStore()
    history = ModelContentHistory(manager, poses, max_bytes=max_bytes)
    return manager, block, history, path, version, before


def test_same_block_reference_restores_old_new_old_new_and_source_identity(tmp_path):
    manager, block, history, path, version, before = _fixture(tmp_path)
    original_mesh = before["mesh"]
    original_sha = original_mesh.metadata["source_sha256"]
    original_path = original_mesh.metadata["source_path"]

    trimesh.creation.box(extents=(4, 5, 6)).export(path)
    after = _data((4, 5, 6), path, "frame-new")
    receipt = history.commit_import("reimport-1", block, version, after,
                                   expected_version=version, expected_frame="frame-old")
    assert receipt["committed"] and receipt["reversible"]
    assert manager.get_block("part") is block
    assert block.get("mesh") is after["mesh"]
    np.testing.assert_allclose(block.get("mesh").extents, (4, 5, 6))
    assert block.get("mesh").metadata["source_sha256"] != original_sha
    assert block.get("mesh").metadata["source_path"] == str(path.resolve())

    undo = history.play("reimport-1", "undo", "part", block.version, "frame-new")
    assert undo["workpiece_frame_id"] == "frame-old"
    assert block.get("mesh") is original_mesh
    np.testing.assert_allclose(block.get("mesh").extents, (1, 2, 3))
    assert block.get("mesh").metadata["source_sha256"] == original_sha
    assert block.get("mesh").metadata["source_path"] == original_path

    redo = history.play("reimport-1", "redo", "part", block.version, "frame-old")
    assert redo["workpiece_frame_id"] == "frame-new"
    assert manager.get_block("part") is block
    assert block.get("mesh") is after["mesh"]
    np.testing.assert_allclose(block.get("mesh").extents, (4, 5, 6))
    assert block.version == version + 3


def test_insufficient_retention_budget_leaves_original_block_usable(tmp_path):
    manager, block, history, path, version, before = _fixture(tmp_path, max_bytes=0)
    before_digest = before["mesh"].metadata["source_sha256"]
    before_mesh = block.get("mesh")
    before_frame = block.get("workpiece_frame_id")
    before_version = block.version

    trimesh.creation.box(extents=(4, 5, 6)).export(path)
    replacement = _data((4, 5, 6), path, "frame-new")
    with pytest.raises(ModelRetentionError) as error:
        history.commit_import("reimport-no-space", block, version, replacement,
                              expected_version=version, expected_frame=before_frame)

    assert error.value.details["needed_bytes"] > 0
    assert error.value.details["affected_models"] == ["part"]
    assert manager.get_block("part") is block
    assert block.version == before_version
    assert block.get("mesh") is before_mesh
    assert block.get("mesh").metadata["source_sha256"] == before_digest
    assert block.get("workpiece_frame_id") == before_frame
    assert history._operations == {}


def test_overwrite_restores_original_pose_branch_and_retained_snapshots(tmp_path):
    manager, block, history, path, version, before = _fixture(tmp_path)
    poses = history.pose_history
    record = poses.prepare_record(block.name, (np.eye(4), before["pca"]),
                                  (np.eye(4), before["pca"]), version)
    record.pose_operation_id = "pose:old"
    poses.record_prepared(block, record, version)
    poses.set_logical_endpoint(block, "pose:old", version)
    poses.store_operation_state(block, "pose:old", {"frame": before["workpiece_frame_id"]})
    original = block.get("mesh")
    assert poses.retain_snapshot(block, "pose:old", (original, before["pca"]), (original, before["pca"]))

    replacement = _data((4, 5, 6), path, "frame-new")
    history.commit_import("model:session:1", block, version, replacement)
    assert not poses.flags(block)["can_undo"]
    history.play("model:session:1", "undo", block.name, block.version, "frame-new")
    assert manager.get_block(block.name) is block
    assert poses.menu_snapshot(block, block.version) == {
        "ordered_ids": ["pose:old"], "cursor": 1, "logical_endpoint": "pose:old",
    }
    assert poses.operation_state(block, "pose:old")["frame"] == "frame-old"
    assert poses.snapshot_for(block, "pose:old", "undo")[0] is original
    history.play("model:session:1", "redo", block.name, block.version, "frame-old")
    assert not poses.flags(block)["can_undo"]


def test_detached_block_release_and_session_close_preserve_active_generation(tmp_path):
    manager, block, history, path, version, before = _fixture(tmp_path)
    removed = history.remove("model:session:1", block.name, version, "frame-old")
    assert manager.get_block(block.name) is None and not block.closed
    assert removed["version"] == version + 1 and not removed["present"]
    assert history.play("model:session:1", "undo", block.name, block.version, "frame-old")["present"]
    assert manager.get_block(block.name) is block
    assert not history.play("model:session:1", "redo", block.name, block.version, "frame-old")["present"]
    active = manager.allocate(block.name)
    history.commit_import("model:session:2", active, active.version, _data((1, 1, 1), path, "frame-active"))
    assert history.release(block.name, retained=True, expected_version=block.version, frame_id="frame-other") is None
    assert history.release(block.name, retained=True, expected_version=block.version, frame_id="frame-old")
    assert block.closed and manager.get_block(block.name) is active
    history.close_session("session")
    assert history.diagnostics()["retained_items"] == 0
    assert manager.get_block(active.name) is active and not active.closed
    assert active.get("mesh") is not None
