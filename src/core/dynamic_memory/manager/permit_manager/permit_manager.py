"""许可管理器 (PermitManager)。

为线程处理器提供「申请同意 / 同意」许可机制，
持许可者才可读写动态内存块。
"""

from __future__ import annotations

import threading


class PermitManager:
    """许可管理器：管理访问者的动态内存读写许可。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._granted: set[str] = set()

    def request(self, requester: str) -> bool:
        """访问者申请同意。"""
        with self._lock:
            self._granted.add(requester)
            return True

    def grant(self, requester: str) -> bool:
        """授予许可（同意）。"""
        return self.request(requester)

    def revoke(self, requester: str) -> None:
        """回收许可。"""
        with self._lock:
            self._granted.discard(requester)

    def has_permit(self, requester: str) -> bool:
        """判断访问者是否持有许可。"""
        with self._lock:
            return requester in self._granted

    def granted(self) -> list[str]:
        """返回持有许可的访问者列表。"""
        with self._lock:
            return list(self._granted)

    def __repr__(self) -> str:
        with self._lock:
            return f"PermitManager(granted={len(self._granted)})"
