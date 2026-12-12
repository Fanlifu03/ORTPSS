"""Pose-specific history storage, backed by the shared HistoryManager."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from copy import deepcopy
from uuid import uuid4
from weakref import WeakKeyDictionary

from core.dynamic_memory.history import ChangeRecord, HistoryManager


@dataclass
class _BlockHistory:
    version: int
    steps: HistoryManager
    snapshots: dict = field(default_factory=dict)
    snapshot_bytes: int = 0
    logical_endpoint: str | None = None
    branch: str = field(default_factory=lambda: uuid4().hex)
    operations: dict = field(default_factory=dict)


class PoseHistoryStore:
    """Keep pose undo records scoped to live blocks and their current version."""

    def __init__(self, max_history: int = 32, snapshot_budget_bytes: int = 64 * 1024 * 1024) -> None:
        self._lock = threading.RLock()
        self._max_history = max_history
        self._snapshot_budget_bytes = snapshot_budget_bytes
        self._by_block: WeakKeyDictionary = WeakKeyDictionary()

    def get(self, block, version: int) -> HistoryManager | None:
        with self._lock:
            current_version = block.version
            if version != current_version:
                return None
            entry = self._by_block.get(block)
            if entry is not None and entry.version != current_version:
                self._by_block.pop(block, None)
                return None
            return entry.steps if entry is not None else None

    @contextmanager
    def commit_guard(self, block):
        """Keep history queries from observing the data/history commit gap."""
        with self._lock:
            yield

    def invalidate(self, block) -> None:
        with self._lock:
            self._by_block.pop(block, None)

    def record(self, block, block_name: str, old_value, new_value, version: int) -> None:
        with self._lock:
            entry = self._by_block.get(block)
            if entry is None or entry.version != version - 1:
                entry = _BlockHistory(version, HistoryManager(self._max_history))
                self._by_block[block] = entry
            entry.steps.record_change(
                block_name, "mesh.pose", old_value, new_value, version=version,
            )
            entry.version = version

    def prepare_record(self, block_name: str, old_value, new_value, version: int) -> ChangeRecord:
        """Allocate and populate a pose record before the model data is committed."""
        return ChangeRecord(
            block_name=block_name,
            path="mesh.pose",
            old_value=old_value,
            new_value=new_value,
            version=version,
        )

    def record_prepared(self, block, record: ChangeRecord, version: int) -> None:
        with self._lock:
            entry = self._by_block.get(block)
            if entry is None or entry.version != version - 1:
                entry = _BlockHistory(version, HistoryManager(self._max_history))
                self._by_block[block] = entry
            if entry.steps.can_redo():
                entry.branch = uuid4().hex
            entry.steps.record(record)
            entry.version = version

    def commit_history_move(self, block, version: int, *, undo: bool) -> bool:
        with self._lock:
            entry = self._by_block.get(block)
            if entry is None or entry.version != version - 1:
                return False
            moved = entry.steps.undo() if undo else entry.steps.redo()
            if moved is None:
                return False
            entry.version = version
            return True

    def flags(self, block, version: int | None = None) -> dict[str, bool]:
        with self._lock:
            current_version = block.version
            entry = self._by_block.get(block)
            if entry is not None and entry.version != current_version:
                self._by_block.pop(block, None)
                entry = None
            steps = entry.steps if entry is not None else None
            return {
                "can_undo": steps is not None and steps.can_undo(),
                "can_redo": steps is not None and steps.can_redo(),
            }

    def menu_snapshot(self, block, version: int) -> dict:
        """Return the full pose-menu branch and cursor at a committed version."""
        with self._lock:
            entry = self._by_block.get(block)
            if entry is None or entry.version != version:
                return {"ordered_ids": [], "cursor": 0, "logical_endpoint": None}
            records, cursor = self._active_branch(entry.steps)
            return {"ordered_ids": [getattr(record, "pose_operation_id", None) for record in records],
                    "cursor": cursor, "logical_endpoint": entry.logical_endpoint}

    @staticmethod
    def _active_branch(steps: HistoryManager):
        with steps._lock:
            undo = tuple(steps._undo_stack)
            redo = tuple(reversed(steps._redo_stack))
            return undo + redo, len(undo)

    def capture_branch(self, block, version: int):
        with self._lock:
            entry = self._by_block.get(block)
            if entry is None or entry.version != version:
                return {"records": (), "cursor": 0, "logical_endpoint": None, "branch": None}
            records, cursor = self._active_branch(entry.steps)
            return {"records": tuple(deepcopy(records)), "cursor": cursor,
                    "logical_endpoint": entry.logical_endpoint, "branch": entry.branch}

    def capture_model_state(self, block, version: int, frame) -> dict:
        with self._lock:
            state = self.capture_branch(block, version)
            entry = self._by_block.get(block)
            if entry is None or entry.version != version:
                return dict(state, operations={}, snapshots={})
            operations = {key: value for key, value in entry.operations.items()
                          if value.get("frame") == frame}
            snapshots = {key: value for key, value in entry.snapshots.items() if key in operations}
            return dict(state, operations=operations, snapshots=snapshots)

    def reset_menu(self, block, version: int) -> None:
        with self._lock:
            entry = self._by_block.get(block)
            if entry is None:
                entry = _BlockHistory(version, HistoryManager(self._max_history))
                self._by_block[block] = entry
            entry.steps = HistoryManager(self._max_history)
            entry.version = version
            entry.branch = uuid4().hex

    def retain_snapshot(self, block, operation_id: str, before, after) -> bool:
        """Retain exact mesh/PCA endpoints while within the bounded snapshot budget."""
        before_ref = (before[0], deepcopy(before[1]))
        after_ref = (after[0], deepcopy(after[1]))
        size = 0
        for mesh in (before[0], after[0]):
            vertices = getattr(mesh, "vertices", None)
            faces = getattr(mesh, "faces", None)
            size += int(getattr(vertices, "nbytes", 0)) + int(getattr(faces, "nbytes", 0))
        with self._lock:
            entry = self._by_block.get(block)
            if entry is None:
                entry = _BlockHistory(block.version, HistoryManager(self._max_history))
                self._by_block[block] = entry
            retained = sum(item.snapshot_bytes for item in self._by_block.values())
            if retained + size > self._snapshot_budget_bytes:
                return False
            entry.snapshots[operation_id] = (before_ref, after_ref, size)
            entry.snapshot_bytes += size
            return True

    def snapshot_for(self, block, operation_id: str, direction: str):
        with self._lock:
            entry = self._by_block.get(block)
            item = entry.snapshots.get(operation_id) if entry else None
            if item is None or direction not in ("undo", "redo"):
                return None
            mesh, pca = item[0 if direction == "undo" else 1]
            return mesh, deepcopy(pca)

    def set_logical_endpoint(self, block, operation_id: str | None, expected_version: int) -> None:
        with self._lock:
            entry = self._by_block.get(block)
            if entry is None or entry.version != expected_version:
                return
            entry.logical_endpoint = operation_id

    def prepare_menu(self, snapshot: dict, version: int) -> HistoryManager:
        """Build the target menu before publishing any restored geometry."""
        records, cursor = snapshot["records"], snapshot["cursor"]
        if not 0 <= cursor <= len(records) <= self._max_history:
            raise ValueError("位姿菜单游标已失效")
        replacement = HistoryManager(self._max_history)
        for saved_record in records:
            record = deepcopy(saved_record)
            record.version = version
            replacement.record(record)
        for _ in range(len(records) - cursor):
            replacement.undo()
        return replacement

    def install_menu(self, block, snapshot: dict, version: int, replacement: HistoryManager) -> None:
        with self._lock:
            entry = self._by_block.get(block)
            if entry is None:
                entry = _BlockHistory(version, HistoryManager(self._max_history))
                self._by_block[block] = entry
            entry.steps = replacement
            entry.version = version
            entry.logical_endpoint = snapshot.get("logical_endpoint")
            entry.branch = snapshot["branch"] or uuid4().hex
            # Model content snapshots restore the pose branch, but operation
            # receipts/snapshots are keyed history shared across branches.
            # Replacing them with an older branch snapshot loses later pose
            # operations needed by the unified undo/redo sequence.

    def store_operation_state(self, block, operation_id: str, state: dict) -> str | None:
        with self._lock:
            entry = self._by_block[block]
            entry.operations[operation_id] = state
            if len(entry.operations) <= 256:
                return None
            evicted = next(iter(entry.operations))
            self._drop_operation(entry, evicted)
            return evicted

    def discard_operation(self, block, operation_id: str) -> None:
        with self._lock:
            entry = self._by_block.get(block)
            if entry is not None:
                self._drop_operation(entry, operation_id)

    def discard_frame_operations(self, block, frames) -> None:
        frames = set(frames)
        with self._lock:
            entry = self._by_block.get(block)
            if entry is None:
                return
            for operation_id, state in tuple(entry.operations.items()):
                if state.get("frame") in frames:
                    self._drop_operation(entry, operation_id)

    def operation_state(self, block, operation_id: str):
        with self._lock:
            entry = self._by_block.get(block)
            return entry.operations.get(operation_id) if entry is not None else None

    @staticmethod
    def _drop_operation(entry, operation_id):
        entry.operations.pop(operation_id, None)
        snapshot = entry.snapshots.pop(operation_id, None)
        if snapshot is not None:
            entry.snapshot_bytes -= snapshot[2]

    def release_session(self, session: str) -> None:
        with self._lock:
            prefix = f"{session}:"
            for entry in self._by_block.values():
                for operation_id in tuple(entry.operations):
                    if operation_id.startswith(prefix):
                        self._drop_operation(entry, operation_id)
