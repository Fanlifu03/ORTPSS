"""动态内存管理器 (DynamicMemoryManager)。

组合各功能子组件，对外提供统一接口：
- 动态内存块生命周期（分配 / 释放）
- 线程处理器许可控制
- 静态内存访问（经同意）
- 动态块生命周期与访问许可（历史由上层领域模块负责）
- 分配完成通知
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any

from .allocator.allocator import Allocator
from .deallocator.deallocator import Deallocator
from .notify_signal.notify_signal import NotifySignal
from .permit_manager.permit_manager import PermitManager
from .static_access.static_access import StaticAccess


class DynamicMemoryManager:
    """动态内存管理器。"""

    def __init__(self, static_memory_manager: Any | None = None) -> None:
        self._lock = threading.RLock()
        self._blocks: dict[str, Any] = {}
        self._allocator = Allocator()
        self._deallocator = Deallocator()
        self._permit = PermitManager()
        self._static = StaticAccess(static_memory_manager)
        self._notify = NotifySignal()

    # ------------------------------------------------------------------
    # 块生命周期（外部动态内存管理器发起分配）
    # ------------------------------------------------------------------

    def allocate(self, name: str) -> Any:
        """分配动态内存块，分配完成后发送分配完成信号。"""
        with self._lock:
            block = self._allocator.allocate(name)
            self._blocks[name] = block
            self._notify.notify(name)
            return block

    def deallocate(self, name: str) -> bool:
        """释放动态内存块。"""
        with self._lock:
            block = self._blocks.pop(name, None)
            if block is None:
                return False
            self._deallocator.deallocate(block)
            return True

    def detach_block(self, name: str, expected_block: Any) -> bool:
        """Remove an active name while preserving the exact block object."""
        with self._lock:
            if self._blocks.get(name) is not expected_block:
                return False
            self._blocks.pop(name)
            return True

    def attach_block(self, name: str, block: Any) -> bool:
        """Reattach a retained block without allocating or changing its identity."""
        with self._lock:
            if block is None or getattr(block, "closed", False):
                return False
            current = self._blocks.get(name)
            if current is not None and current is not block:
                return False
            self._blocks[name] = block
            return True

    @contextmanager
    def guard_lifecycle(self):
        """Serialize attach/detach decisions with manager lifecycle changes."""
        with self._lock:
            yield

    def get_block(self, name: str) -> Any | None:
        """获取动态内存块。"""
        with self._lock:
            return self._blocks.get(name)

    @contextmanager
    def guard_block_version(self, name: str, block: Any, version: int):
        """Keep a current block and version stable across a derived-result commit."""
        with self._lock:
            if self._blocks.get(name) is not block:
                yield False
                return
            with block.guard_version(version) as current:
                yield current

    def block_names(self) -> list[str]:
        """返回全部动态内存块名称。"""
        with self._lock:
            return list(self._blocks.keys())

    # ------------------------------------------------------------------
    # 许可控制
    # ------------------------------------------------------------------

    def request_permit(self, requester: str) -> bool:
        """线程处理器申请同意。"""
        return self._permit.request(requester)

    def grant_permit(self, requester: str) -> bool:
        """授予许可（同意）。"""
        return self._permit.grant(requester)

    def revoke_permit(self, requester: str) -> None:
        """回收许可。"""
        self._permit.revoke(requester)

    def has_permit(self, requester: str) -> bool:
        """判断是否持有许可。"""
        return self._permit.has_permit(requester)

    # ------------------------------------------------------------------
    # 静态内存访问
    # ------------------------------------------------------------------

    def request_static_access(self, requester: str) -> bool:
        """向静态内存管理器申请同意。"""
        return self._static.request_access(requester)

    def read_static(
        self,
        requester: str,
        key: str,
        default: Any = None,
        block_name: str = "default",
    ) -> Any:
        """经同意后读取静态内存块数据。"""
        return self._static.read(requester, key, default, block_name)

    def write_static(
        self,
        requester: str,
        key: str,
        value: Any,
        block_name: str = "default",
    ) -> None:
        """经同意后写入静态内存块数据。"""
        self._static.write(requester, key, value, block_name)

    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # 分配完成通知
    # ------------------------------------------------------------------

    def set_notify_callback(self, callback) -> None:
        """设置分配完成回调（外部动态内存管理器）。"""
        self._notify.set_callback(callback)

    def __repr__(self) -> str:
        with self._lock:
            return f"DynamicMemoryManager(blocks={len(self._blocks)})"
