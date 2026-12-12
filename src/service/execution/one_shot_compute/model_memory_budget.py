"""Windows memory sampling and integer history/display admission estimates."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
from datetime import datetime, timezone

MIB = 1 << 20
GIB = 1 << 30
FALLBACK = 512 * MIB
UINT64_MAX = (1 << 64) - 1


@dataclass(frozen=True)
class MemorySample:
    total_bytes: int | None = None
    available_bytes: int | None = None
    commit_available_bytes: int | None = None
    total_pagefile_bytes: int | None = None
    sampled_at: str | None = None
    reason: str | None = None
    valid_fields: tuple[str, ...] = ()
    contradictory: bool = False

    @property
    def complete(self):
        return (all(_uint(v) for v in (self.total_bytes, self.available_bytes, self.commit_available_bytes))
                and self.total_bytes > 0 and not self.contradictory
                and self.available_bytes <= self.total_bytes
                and (not _uint(self.total_pagefile_bytes) or self.commit_available_bytes <= self.total_pagefile_bytes))


@dataclass(frozen=True)
class BudgetDecision:
    pressure_ok: bool
    history_ok: bool
    details: dict = field(default_factory=dict)


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32)] + [
        (name, ctypes.c_ulonglong) for name in (
            "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile",
            "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual")]


def sample_windows_memory(api=None):
    """Read one GlobalMemoryStatusEx sample; API injection supports deterministic tests."""
    now = datetime.now(timezone.utc).isoformat()
    if api is None:
        if not hasattr(ctypes, "WinDLL") or ctypes.sizeof(ctypes.c_void_p) != 8:
            return MemorySample(sampled_at=now, reason="Windows API unavailable")
        try:
            api = ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx
        except Exception as exc:
            return MemorySample(sampled_at=now, reason=f"API unavailable: {exc}")
    status = _MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(status)
    try:
        api.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
        api.restype = ctypes.c_int
        ok = api(ctypes.byref(status))
    except Exception as exc:
        return MemorySample(sampled_at=now, reason=f"API error: {exc}")
    if not ok or status.dwLength != ctypes.sizeof(status) or ctypes.sizeof(status) != 64:
        return MemorySample(sampled_at=now, reason="API failed or MEMORYSTATUSEX layout mismatch")
    vals = {"T": status.ullTotalPhys, "A": status.ullAvailPhys,
            "K": status.ullAvailPageFile, "pagefile": status.ullTotalPageFile}
    valid = tuple(k for k, v in vals.items() if type(v) is int and 0 <= v <= UINT64_MAX and (k != "T" or v > 0))
    t, a, k, total_pf = (vals[x] if x in valid else None for x in ("T", "A", "K", "pagefile"))
    contradiction = (t is not None and a is not None and a > t) or (k is not None and total_pf is not None and k > total_pf)
    return MemorySample(t, a, k, total_pf, now, "contradictory fields" if contradiction else None, valid, contradiction)


def _uint(value):
    return type(value) is int and 0 <= value <= UINT64_MAX


def display_size(mesh):
    return 2 * (int(mesh.vertices.nbytes) + int(mesh.faces.nbytes)) + 64 * MIB


def evaluate_budget(sample, *, retained_bytes, added_bytes, retained_items, max_items=64,
                    max_bytes=None, pending_bytes=0, display_bytes=0, display_only=False,
                    last_full_sample=None):
    """Evaluate pressure and history independently; caller owns synchronization."""
    now = sample.sampled_at
    valid = {"T": sample.total_bytes, "A": sample.available_bytes, "K": sample.commit_available_bytes}
    valid = {k: v for k, v in valid.items() if _uint(v) and (k != "T" or v > 0)}
    t, a, k = (valid.get(x) for x in ("T", "A", "K"))
    contradiction = sample.contradictory or (t is not None and a is not None and a > t) or (
        k is not None and _uint(sample.total_pagefile_bytes) and k > sample.total_pagefile_bytes)
    partial = not all(x is not None for x in (t, a, k))
    r = max(2 * GIB, (t + 7) // 8) if t is not None else 2 * GIB
    c = min(t // 2 if t is not None else FALLBACK, 32 * GIB)
    if partial:
        c = min(c, FALLBACK)
    if max_bytes is not None:
        c = min(c, max(0, int(max_bytes)))
    bounds = {field: value - r for field, value in (("A", a), ("K", k)) if value is not None}
    if partial:
        bounds["fallback"] = FALLBACK
    last_time = None
    if partial and last_full_sample is not None and last_full_sample.complete:
        old_t = last_full_sample.total_bytes
        old_r = max(2 * GIB, (old_t + 7) // 8)
        bounds["last_full"] = min(last_full_sample.available_bytes, last_full_sample.commit_available_bytes) - old_r
        last_time = last_full_sample.sampled_at
    p = max(0, int(pending_bytes))
    usable = min(bounds.values())
    h = usable - p
    u, d, n, v = max(0, int(retained_bytes)), int(added_bytes), int(retained_items), max(0, int(display_bytes))
    pressure_ok = h >= v
    limit = min(c, u + max(0, h))
    history_ok = display_only or (n < int(max_items) and u + max(0, d) <= limit)
    reason = "pressure" if not pressure_ok else ("items" if not display_only and n >= max_items else ("bytes" if not history_ok else None))
    details = {"T": t, "A": a, "K": k, "U": u, "D": d, "n": n, "C": c, "L": limit,
               "R": r, "P": p, "V": v, "H": h, "reason": reason, "time": now,
               "fields": tuple(valid), "mode": "full" if sample.complete else "fallback",
               "last_full_time": last_time, "sample_reason": sample.reason,
               "pressure_limits": tuple(key for key, bound in bounds.items() if bound == usable)}
    if contradiction:
        details.update(reason="contradictory sample", mode="invalid", L=None, H=None)
        return BudgetDecision(False, False, details)
    return BudgetDecision(pressure_ok, history_ok, details)

