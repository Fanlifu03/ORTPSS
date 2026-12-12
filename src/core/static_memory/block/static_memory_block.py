"""静态内存块 (StaticMemoryBlock)。

存储系统级全局共享数据的存储单元，采用**树状层级结构**：
- 由一个「最大标签」统领整个存储区
- 每个标签下可放多个子标签（逐级嵌套）
- 标签可层层细分，直到存放具体值
- 通过「标签路径」访问数据（如 "robot_model.joint"）

线程安全：所有操作经内部 RLock 保护（多读单写）。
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
    """将标签路径拆分为标签列表。

    支持两种格式：
    - 字符串："a.b.c" -> ["a", "b", "c"]
    - 序列：["a", "b", "c"] -> 原样
    """
    if isinstance(path, str):
        return [] if path == "" else path.split(".")
    if isinstance(path, Sequence):
        return [str(p) for p in path]
    raise TypeError(f"invalid path type: {type(path)!r}")


class StaticMemoryBlock:
    """静态内存块：树状层级结构的共享数据存储。

    示例：
        block = StaticMemoryBlock("default")
        block.set("robot_system", None)                  # 最大标签统领
        block.set("robot_system.robot_model", model)     # 标签
        block.set("robot_system.robot_model.joint", j)   # 子标签（嵌套）
        block.get("robot_system.robot_model.joint")      # 按路径读取
    """

    def __init__(self, name: str = "default") -> None:
        self._name = name
        self._lock = threading.RLock()
        # 虚拟根节点；其子节点为顶层标签（首个即「最大标签」）
        self._root = _TagNode("")

    @property
    def name(self) -> str:
        """内存块名称。"""
        return self._name

    # ------------------------------------------------------------------
    # 内部：路径解析
    # ------------------------------------------------------------------

    def _resolve(self, path: str | Sequence[str]) -> _TagNode | None:
        """沿路径解析节点；任一层缺失返回 None。"""
        node = self._root
        for tag in _split_path(path):
            node = node.children.get(tag)
            if node is None:
                return None
        return node

    def _ensure(self, path: str | Sequence[str]) -> _TagNode:
        """沿路径创建（或复用）节点，返回末端节点。"""
        node = self._root
        for tag in _split_path(path):
            child = node.children.get(tag)
            if child is None:
                child = _TagNode(tag)
                node.children[tag] = child
            node = child
        return node

    # ------------------------------------------------------------------
    # 数据操作（按标签路径）
    # ------------------------------------------------------------------

    def set(self, path: str | Sequence[str], value: Any) -> None:
        """按标签路径存数据；路径上的标签不存在时自动创建。"""
        with self._lock:
            node = self._ensure(path)
            node.value = value

    def get(self, path: str | Sequence[str], default: Any = None) -> Any:
        """按标签路径取数据；路径不存在或未设置值时返回 default。"""
        with self._lock:
            node = self._resolve(path)
            if node is None or not node.has_value:
                return default
            return node.value

    def delete(self, path: str | Sequence[str]) -> bool:
        """删除标签路径（连同其整棵子树）；路径不存在时返回 False。"""
        parts = _split_path(path)
        if not parts:
            return False
        with self._lock:
            parent = self._resolve(parts[:-1])
            if parent is None:
                return False
            return parent.children.pop(parts[-1], None) is not None

    def contains(self, path: str | Sequence[str]) -> bool:
        """判断标签路径是否存在。"""
        with self._lock:
            return self._resolve(path) is not None

    def keys(self, path: str | Sequence[str] = "") -> list[str]:
        """返回指定路径下的子标签名列表；路径为空表示根。"""
        with self._lock:
            node = self._resolve(path)
            if node is None:
                return []
            return list(node.children.keys())

    def top_tags(self) -> list[str]:
        """返回顶层标签列表（首个即「最大标签」）。"""
        return self.keys("")

    def clear(self) -> None:
        """清空全部数据。"""
        with self._lock:
            self._root.children.clear()

    def __len__(self) -> int:
        """统计全部标签节点数量。"""
        with self._lock:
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
            return f"StaticMemoryBlock(name={self._name!r}, nodes={len(self)})"

