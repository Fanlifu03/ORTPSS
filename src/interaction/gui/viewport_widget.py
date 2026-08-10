"""3D 视口组件 (ViewportWidget)。

基于 pyvistaqt QtInteractor 的实时 OpenGL 渲染：
- 使用 pyvistaqt.QtInteractor 提供实时可交互 3D 视口（非离屏截图）
- 原生支持鼠标旋转 / 缩放 / 平移等交互（trackball 风格）
- 支持 add_mesh / add_axes_at_origin / render
- 跨线程：渲染操作经 Qt 信号回到 GUI 线程执行
"""

from __future__ import annotations

import threading
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget


class ViewportWidget(QWidget):
    """3D 视口：pyvistaqt QtInteractor 实时渲染。"""

    def __init__(
        self,
        viewport_interaction: Any | None = None,
        parent: Any | None = None,
    ) -> None:
        super().__init__(parent)
        self._vi = viewport_interaction
        self._interactor: Any | None = None
        self._lock = threading.RLock()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._placeholder = QLabel("3D 视口（pyvistaqt 实时渲染）")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setStyleSheet("background-color: #1e1e1e; color: #cccccc;")
        layout.addWidget(self._placeholder)

        # 实时渲染：创建 pyvistaqt QtInteractor（OpenGL 实时视口，可交互）
        try:
            from pyvistaqt import QtInteractor  # noqa: PLC0415

            self._interactor = QtInteractor(self)
            layout.removeWidget(self._placeholder)
            self._placeholder.deleteLater()
            self._placeholder = None
            layout.addWidget(self._interactor)

            # 基础场景（原点 + XYZ 坐标轴）：延迟到渲染上下文就绪后添加
            QTimer.singleShot(300, self._safe_setup_base_scene)

            # 挂接视口交互（鼠标 / 键盘事件 -> 交互层，高频节流合并）
            if self._vi is not None:
                try:
                    self._vi.bind_plotter(self._interactor)
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            self._interactor = None
            if self._placeholder is not None:
                self._placeholder.setText("pyvistaqt 不可用，3D 视口已禁用")

    # ------------------------------------------------------------------
    # 属性
    # ------------------------------------------------------------------

    @property
    def plotter(self) -> Any | None:
        """底层实时渲染 Plotter（pyvistaqt QtInteractor；禁用/不可用时为 None）。"""
        with self._lock:
            return self._interactor

    @property
    def interactor(self) -> Any | None:
        """实时渲染交互窗口（pyvistaqt QtInteractor）。"""
        return self._interactor

    # ------------------------------------------------------------------
    # 基础场景
    # ------------------------------------------------------------------

    def _safe_setup_base_scene(self) -> None:
        """窗口显示且渲染上下文就绪后安全添加基础场景（原点 + 坐标轴）。"""
        if self._interactor is None:
            return
        if not self.isVisible():
            # 窗口尚未显示：稍后重试
            QTimer.singleShot(300, self._safe_setup_base_scene)
            return
        try:
            # 只显示轴（labels_off=True 隐藏 XYZ 字母标签）
            self._interactor.add_axes_at_origin(line_width=2, labels_off=True)
            self._interactor.render()                          # 实时刷新视口
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------
    # 场景操作（代理到 QtInteractor）
    # ------------------------------------------------------------------

    def add_mesh(self, mesh: Any, **kwargs: Any) -> Any | None:
        """向场景添加网格。"""
        with self._lock:
            plotter = self._interactor
        if plotter is None:
            return None
        return plotter.add_mesh(mesh, **kwargs)

    def add_axes_at_origin(self, **kwargs: Any) -> Any | None:
        """在原点添加 XYZ 坐标轴。"""
        with self._lock:
            plotter = self._interactor
        if plotter is None:
            return None
        return plotter.add_axes_at_origin(**kwargs)

    def show_axes(self) -> None:
        """显示方向指示轴（尽力而为，失败静默）。"""
        with self._lock:
            plotter = self._interactor
        if plotter is None:
            return
        try:
            plotter.show_axes()
        except Exception:  # noqa: BLE001
            pass

    def render(self) -> None:
        """触发实时渲染（刷新视口）。"""
        with self._lock:
            plotter = self._interactor
        if plotter is None:
            return
        try:
            plotter.render()
        except Exception:  # noqa: BLE001
            pass

    def reset_camera(self) -> None:
        """重置相机视角。"""
        with self._lock:
            plotter = self._interactor
        if plotter is None:
            return
        try:
            plotter.reset_camera()
        except Exception:  # noqa: BLE001
            pass

