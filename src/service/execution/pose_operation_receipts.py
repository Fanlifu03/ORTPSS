"""Thread-safe idempotency ledger for workbench pose history operations.

Receipts contain only plain values so they can safely cross service/UI boundaries.
"""
from __future__ import annotations

import threading
from copy import deepcopy
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class BeginResult:
    status: str
    receipt: dict[str, Any] | None = None


class PoseOperationReceipts:
    """Session-scoped operation deduplication with bounded outstanding state.

    Retired operation numbers are represented by a contiguous prefix and sparse
    set, so acknowledged receipts need not remain resident indefinitely.
    """
    def __init__(self, *, max_outstanding: int = 256) -> None:
        self._guard = threading.RLock()
        self._max = max(1, int(max_outstanding))
        self._sessions: dict[str, dict[str, Any]] = {}

    def _session(self, sid: str) -> dict[str, Any]:
        return self._sessions.setdefault(str(sid), {
            "receipts": {}, "pending": {}, "retired_prefix": 0, "retired_sparse": set(), "closed": False,
        })

    def begin(self, session_id: str, operation_number: int, fingerprint: str) -> BeginResult:
        n = int(operation_number)
        if n <= 0:
            raise ValueError("operation_number must be positive")
        with self._guard:
            s = self._session(session_id)
            if s["closed"]:
                return BeginResult("closed")
            if n <= s["retired_prefix"] or n in s["retired_sparse"]:
                return BeginResult("retired")
            old = s["receipts"].get(n)
            if old is not None:
                if old["fingerprint"] != fingerprint:
                    return BeginResult("conflict")
                return BeginResult("duplicate", deepcopy(old["receipt"]))
            pending = s["pending"].get(n)
            if pending is not None:
                return BeginResult("pending" if pending == fingerprint else "conflict")
            if len(s["pending"]) + len(s["receipts"]) >= self._max:
                return BeginResult("limit")
            s["pending"][n] = str(fingerprint)
            return BeginResult("new")

    def finish(self, session_id: str, operation_number: int, fingerprint: str, receipt: dict[str, Any]) -> bool:
        """Retain terminal receipt. False means request was no longer pending."""
        n = int(operation_number)
        with self._guard:
            s = self._session(session_id)
            if s["pending"].get(n) != fingerprint:
                return False
            plain = deepcopy(receipt)
            s["receipts"][n] = {"fingerprint": str(fingerprint), "receipt": plain}
            del s["pending"][n]
            return True

    def query(self, session_id: str, operation_number: int) -> BeginResult:
        n = int(operation_number)
        with self._guard:
            s = self._sessions.get(session_id)
            if s is None:
                return BeginResult("unknown")
            if s["closed"]:
                return BeginResult("closed")
            if n <= s["retired_prefix"] or n in s["retired_sparse"]:
                return BeginResult("retired")
            if n in s["pending"]:
                return BeginResult("pending")
            row = s["receipts"].get(n)
            return BeginResult("duplicate", deepcopy(row["receipt"])) if row else BeginResult("not_received")

    def ack(self, session_id: str, operation_number: int) -> bool:
        n = int(operation_number)
        with self._guard:
            s = self._sessions.get(session_id)
            if s is None or s["closed"]:
                return False
            if n <= s["retired_prefix"] or n in s["retired_sparse"]:
                return True
            if n not in s["receipts"]:
                return False
            del s["receipts"][n]
            s["retired_sparse"].add(n)
            while s["retired_prefix"] + 1 in s["retired_sparse"]:
                s["retired_prefix"] += 1
                s["retired_sparse"].remove(s["retired_prefix"])
            return True

    def close_session(self, session_id: str) -> None:
        with self._guard:
            s = self._session(session_id)
            s["closed"] = True
            s["receipts"].clear()
            s["pending"].clear()

