"""动态内存块 (DynamicMemoryBlock)。

存储任务数据的存储单元，采用树状标签结构：
- 可被动态内存管理器与线程处理器读写
- 每次写入版本号自增（作为回滚 / 历史追踪依据）
- 线程安全（RLock）
- close 后不可再读写（资源回收）
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from typing import Any

_UNSET = object()  # 哨兵：表示节点未设置值


class _TagNode:
    """标签节点：树状结构中的单个标签。"""

    __slots__ = ("_value", "children", "name")

    def __init__(self, name: str) -> None:
        self.name = name
        self._value: Any = _UNSET
        self.children: dict[str, _TagNode] = {}

    @property
    def has_value(self) -> bool:
        return self._value is not _UNSET

    @property
    def value(self) -> Any:
        return self._value if self.has_value else None

    @value.setter
    def value(self, v: Any) -> None:
        self._value = v


def _split_path(path: str | Sequence[str]) -> list[str]:
    """将标签路径拆分为标签列表。"""
    if isinstance(path, str):
        return [] if path == "" else path.split(".")
    if isinstance(path, Sequence):
        return [str(p) for p in path]
    raise TypeError(f"invalid path type: {type(path)!r}")


class DynamicMemoryBlock:
    """动态内存块：树状标签结构的任务数据存储单元。"""

    def __init__(self, name: str = "default") -> None:
        self._name = name
        self._lock = threading.RLock()
        self._root = _TagNode("")
        self._version = 0
        self._closed = False

    # ------------------------------------------------------------------
    # 属性
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        """内存块名称。"""
        return self._name

    @property
    def version(self) -> int:
        """当前版本号（每次写入自增）。"""
        with self._lock:
            return self._version

    @property
    def closed(self) -> bool:
        """是否已关闭。"""
        with self._lock:
            return self._closed

    # ------------------------------------------------------------------
    # 内部：状态与路径解析
    # ------------------------------------------------------------------

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError(f"dynamic memory block {self._name!r} is closed")

    def _resolve(self, path: str | Sequence[str]) -> _TagNode | None:
        node = self._root
        for tag in _split_path(path):
            node = node.children.get(tag)
            if node is None:
                return None
        return node

    def _ensure(self, path: str | Sequence[str]) -> _TagNode:
        node = self._root
        for tag in _split_path(path):
            child = node.children.get(tag)
            if child is None:
                child = _TagNode(tag)
                node.children[tag] = child
            node = child
        return node

    # ------------------------------------------------------------------
    # 数据操作（写入会使版本号自增）
    # ------------------------------------------------------------------

    def set(self, path: str | Sequence[str], value: Any) -> None:
        """写入数据（版本号自增）。"""
        with self._lock:
            self._ensure_open()
            node = self._ensure(path)
            node.value = value
            self._version += 1

    def get(self, path: str | Sequence[str], default: Any = None) -> Any:
        """读取数据。"""
        with self._lock:
            self._ensure_open()
            node = self._resolve(path)
            if node is None or not node.has_value:
                return default
            return node.value

    def delete(self, path: str | Sequence[str]) -> bool:
        """删除标签（含子树），版本号自增。"""
        with self._lock:
            self._ensure_open()
            parts = _split_path(path)
            if not parts:
                return False
            parent = self._resolve(parts[:-1])
            if parent is None:
                return False
            if parent.children.pop(parts[-1], None) is not None:
                self._version += 1
                return True
            return False

    def contains(self, path: str | Sequence[str]) -> bool:
        """判断标签路径是否存在。"""
        with self._lock:
            self._ensure_open()
            return self._resolve(path) is not None

    def keys(self, path: str | Sequence[str] = "") -> list[str]:
        """返回指定路径下的子标签名列表。"""
        with self._lock:
            self._ensure_open()
            node = self._resolve(path)
            if node is None:
                return []
            return list(node.children.keys())

    def top_tags(self) -> list[str]:
        """返回顶层标签列表（首个即「最大标签」）。"""
        return self.keys("")

    def clear(self) -> None:
        """清空全部数据（版本号自增）。"""
        with self._lock:
            self._ensure_open()
            self._root.children.clear()
            self._version += 1

    def close(self) -> None:
        """关闭内存块（不可再读写）。"""
        with self._lock:
            self._closed = True

    # ------------------------------------------------------------------
    # 运算符与调试
    # ------------------------------------------------------------------

    def __len__(self) -> int:
        """统计标签节点数量。"""
        with self._lock:
            self._ensure_open()
            count = 0
            stack = list(self._root.children.values())
            while stack:
                node = stack.pop()
                count += 1
                stack.extend(node.children.values())
            return count

    def __contains__(self, path: str | Sequence[str]) -> bool:
        return self.contains(path)

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"DynamicMemoryBlock(name={self._name!r}, "
                f"version={self._version}, closed={self._closed})"
            )
