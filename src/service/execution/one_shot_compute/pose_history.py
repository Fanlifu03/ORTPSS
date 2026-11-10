"""Pose-specific history storage, backed by the shared HistoryManager."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass
from weakref import WeakKeyDictionary

from core.dynamic_memory.history import ChangeRecord, HistoryManager


@dataclass
class _BlockHistory:
    version: int
    steps: HistoryManager


class PoseHistoryStore:
    """Keep pose undo records scoped to live blocks and their current version."""

    def __init__(self, max_history: int = 32) -> None:
        self._lock = threading.RLock()
        self._max_history = max_history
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
