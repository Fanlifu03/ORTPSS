"""Order reversible workbench inputs independently of asynchronous replies."""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import count
from typing import Callable, Hashable


@dataclass
class HistoryRecord:
    sequence: int
    label: str
    undo: Callable[[], bool | None] | None = None
    redo: Callable[[], bool | None] | None = None
    dependencies: frozenset[Hashable] = frozenset()
    barrier_reason: str | None = None
    disabled_reason: str | None = None


@dataclass
class HistoryMove:
    move_id: int
    direction: str
    target: HistoryRecord
    later: list[HistoryRecord] = field(default_factory=list)
    invalidated: set[Hashable] = field(default_factory=set)


class WorkbenchHistory:
    """One cursor per window and at most one unconfirmed history move."""

    def __init__(self, limit: int = 256):
        if limit < 1:
            raise ValueError("limit must be positive")
        self.limit = limit
        self.records: list[HistoryRecord] = []
        self.cursor = 0
        self.pending: dict[int, HistoryRecord] = {}
        self._ids = count(1)
        self._move: HistoryMove | None = None

    def reserve(self, label: str, dependencies=()) -> int:
        token = next(self._ids)
        self.pending[token] = HistoryRecord(token, label, dependencies=frozenset(dependencies))
        return token

    def complete(self, token: int, *, effective: bool, undo=None, redo=None, label=None,
                 dependencies=None, disabled_reason=None, barrier_reason=None) -> bool:
        record = self.pending.pop(token, None)
        if record is None:
            return False
        if effective:
            record.undo = undo
            record.redo = redo
            if label is not None:
                record.label = label
            if dependencies is not None:
                record.dependencies = frozenset(dependencies)
            record.disabled_reason = disabled_reason
            record.barrier_reason = barrier_reason
            self._insert(record)
        return True

    def record(self, label, undo=None, redo=None, *, dependencies=()) -> int:
        token = self.reserve(label, dependencies)
        self.complete(token, effective=True, undo=undo, redo=redo)
        return token

    def barrier(self, label, reason, *, dependencies=()) -> int:
        token = self.reserve(label, dependencies)
        self.complete(token, effective=True, barrier_reason=reason)
        return token

    def _insert(self, record):
        if self._move is not None:
            self._move.later.append(record)
            return
        applied = self.records[:self.cursor]
        applied.append(record)
        applied.sort(key=lambda item: item.sequence)
        # Replies for earlier inputs do not erase redo created by newer inputs.
        redo = [item for item in self.records[self.cursor:] if item.sequence > record.sequence]
        self.records = applied + redo
        self.cursor = len(applied)
        excess = max(0, len(self.records) - self.limit)
        if excess:
            del self.records[:excess]
            self.cursor = max(0, self.cursor - excess)

    def next_record(self, direction):
        index = self.cursor - 1 if direction == "undo" else self.cursor
        return self.records[index] if 0 <= index < len(self.records) else None

    def reason(self, direction):
        if self._move is not None:
            return f"正在核对「{self._move.target.label}」的结果"
        record = self.next_record(direction)
        latest = max(self.pending.values(), key=lambda item: item.sequence, default=None)
        if latest is not None and (record is None or latest.sequence > record.sequence):
            return f"「{latest.label}」尚在进行，可在任务面板取消"
        if record is None:
            return "没有可撤销的操作" if direction == "undo" else "没有可重做的操作"
        return record.barrier_reason or record.disabled_reason

    @property
    def can_undo(self):
        return self.reason("undo") is None

    @property
    def can_redo(self):
        return self.reason("redo") is None

    @property
    def undo_label(self):
        record = self.next_record("undo")
        return record.label if record else None

    @property
    def redo_label(self):
        record = self.next_record("redo")
        return record.label if record else None

    @property
    def disabled_reason(self):
        return self.reason("undo")

    def begin_move(self, direction: str) -> HistoryMove | None:
        if direction not in {"undo", "redo"}:
            raise ValueError("direction must be undo or redo")
        if self.reason(direction) is not None:
            return None
        record = self.next_record(direction)
        if getattr(record, direction) is None:
            return None
        self._move = HistoryMove(next(self._ids), direction, record)
        return self._move

    def resolve_move(self, move_id: int, *, committed: bool) -> bool:
        move = self._move
        if move is None or move.move_id != move_id:
            return False
        if committed:
            self.cursor += -1 if move.direction == "undo" else 1
        self._move = None
        for dependency in move.invalidated:
            self._drop_records(dependency)
        for record in sorted(move.later, key=lambda item: item.sequence):
            if record.dependencies.isdisjoint(move.invalidated):
                self._insert(record)
        return True

    def _drop_records(self, dependency):
        keep_before = [record for record in self.records[:self.cursor] if dependency not in record.dependencies]
        keep_after = [record for record in self.records[self.cursor:] if dependency not in record.dependencies]
        count_removed = len(self.records) - len(keep_before) - len(keep_after)
        self.records = keep_before + keep_after
        self.cursor = len(keep_before)
        return count_removed

    def invalidate_dependency(self, dependency: Hashable, reason: str) -> int:
        affected = [token for token, record in self.pending.items() if dependency in record.dependencies]
        for token in affected:
            self.pending.pop(token)
        if self._move is not None:
            self._move.invalidated.add(dependency)
            return len(affected) + sum(dependency in record.dependencies for record in self.records + self._move.later)
        return len(affected) + self._drop_records(dependency)

