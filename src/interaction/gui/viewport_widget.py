"""3D 视口组件 (ViewportWidget)。

基于 pyvistaqt QtInteractor 的实时 OpenGL 渲染：
- 使用 pyvistaqt.QtInteractor 提供实时可交互 3D 视口（非离屏截图）
- 原生支持鼠标旋转 / 缩放 / 平移等交互（trackball 风格）
- 支持 add_mesh / add_axes_at_origin / render
- 跨线程：渲染操作经 Qt 信号回到 GUI 线程执行
"""

from __future__ import annotations

import threading
from collections.abc import Callable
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
        self._result_actor: Any | None = None   # 当前成果模型 actor
        self._current_source: str | None = None  # 当前模型身份（source 文件名）
        self._bbox_actor: Any | None = None      # 选中包围盒 actor（联动高亮）
        self._pca_ball_actors: list = []         # 三位球 actors（质心球 + 主轴箭头）
        self._picking_enabled = False            # mesh 拾取是否已启用
        self._pick_callback: Callable[[str], None] | None = None  # 拾取回调（视口 -> 面板联动）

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

    def add_mesh(self, mesh: Any, source: str | None = None, **kwargs: Any) -> Any | None:
        """向场景添加网格。

        source：模型身份（source 文件名），用于视口拾取 <-> 面板选中联动。
        """
        with self._lock:
            plotter = self._interactor
        if plotter is None:
            return None
        actor = plotter.add_mesh(mesh, **kwargs)
        with self._lock:
            self._result_actor = actor
            self._current_source = source
        self._enable_mesh_picking()
        return actor

    def _enable_mesh_picking(self) -> None:
        """启用 mesh 拾取（首次添加网格时一次）；左键点击拾取模型。"""
        with self._lock:
            plotter, enabled = self._interactor, self._picking_enabled
        if plotter is None or enabled:
            return
        try:
            plotter.enable_mesh_picking(
                callback=self._on_picked,
                show=False,  # 不用 pyvista 自带高亮，联动高亮统一走 highlight_result（包围盒）
                left_clicking=True,  # 左键直接拾取（默认 False，需改键）
                show_message=False,  # 关闭 pyvista 默认英文提示
            )
            with self._lock:
                self._picking_enabled = True
        except Exception:  # noqa: BLE001 — pyvista 版本差异
            pass

    def _on_picked(self, picked_mesh: Any) -> None:
        """视口拾取到模型：回调当前模型身份（面板选中对应行）。"""
        with self._lock:
            source, callback = self._current_source, self._pick_callback
        if source is not None and callback is not None:
            callback(source)

    def set_pick_callback(self, callback: Callable[[str], None] | None) -> None:
        """设置拾取回调（视口选中模型 -> 面板联动）。"""
        with self._lock:
            self._pick_callback = callback

    def highlight_result(self, on: bool) -> None:
        """高亮 / 取消高亮当前成果模型（面板选中 -> 视口联动）。

        高亮方式：显示模型包围盒线框（模型本身不变色）；取消时移除包围盒。
        """
        with self._lock:
            actor = self._result_actor
            plotter = self._interactor
        if actor is None or plotter is None:
            return
        try:
            if on:
                if self._bbox_actor is not None:
                    try:
                        plotter.remove_actor(self._bbox_actor)
                    except Exception:  # noqa: BLE001 — 已移除
                        pass
                import pyvista as pv

                box = pv.Box(actor.GetBounds())
                self._bbox_actor = plotter.add_mesh(
                    box,
                    style="wireframe",
                    color=(1.0, 0.45, 0.0),
                    line_width=2,
                    name="result_bbox",
                )
            else:
                if self._bbox_actor is not None:
                    try:
                        plotter.remove_actor(self._bbox_actor)
                    except Exception:  # noqa: BLE001 — 已移除
                        pass
                    self._bbox_actor = None
        except Exception:  # noqa: BLE001 — actor 已被移除等
            pass

    def current_source(self) -> str | None:
        """当前渲染模型的身份（source 文件名；无渲染模型为 None）。"""
        with self._lock:
            return self._current_source

    # ------------------------------------------------------------------
    # 三位球（PCA 可视化：质心球 + 三主轴箭头）
    # ------------------------------------------------------------------

    def draw_pca_ball(self, pca: dict) -> None:
        """绘制三位球：质心球 + 三主轴箭头（长度 ∝ 各轴方差，RGB 区分主次轴）。"""
        with self._lock:
            plotter, actor = self._interactor, self._result_actor
        if plotter is None:
            return
        self.remove_pca_ball()
        try:
            import numpy as np
            import pyvista as pv

            center = np.asarray(pca.get("center"), dtype=np.float64)
            axes = pca.get("axes") or []
            values = pca.get("values") or []
            if not len(axes) or not len(values):
                return
            # 箭头等长：均为模型包围盒对角线的 40%（RGB 区分第一/二/三主轴）
            diag = 0.0
            if actor is not None:
                b = actor.GetBounds()
                diag = float(
                    np.linalg.norm([b[1] - b[0], b[3] - b[2], b[5] - b[4]])
                )
            if diag <= 0:
                diag = 1.0
            L = 0.4 * diag
            colors = ((0.9, 0.15, 0.1), (0.1, 0.55, 0.9), (0.15, 0.75, 0.2))
            with self._lock:
                self._pca_ball_actors = []
            sphere = pv.Sphere(radius=0.05 * diag, center=center)
            self._pca_ball_actors.append(
                plotter.add_mesh(
                    sphere, color=(1.0, 0.8, 0.0), opacity=0.5,
                    name="pca_ball_center",
                )
            )
            for i, axis in enumerate(axes, 1):
                direction = np.asarray(axis, dtype=np.float64)
                norm = float(np.linalg.norm(direction))
                if norm == 0:
                    continue
                arrow = pv.Arrow(
                    start=center,
                    direction=direction / norm,
                    scale=L,
                )
                self._pca_ball_actors.append(
                    plotter.add_mesh(
                        arrow, color=colors[(i - 1) % 3], name=f"pca_ball_axis{i}"
                    )
                )
        except Exception:  # noqa: BLE001 — 数据异常 / 无 GL 等
            with self._lock:
                self._pca_ball_actors = []

    def remove_pca_ball(self) -> None:
        """移除三位球 actor（勾选关闭 / 模型切换时）。"""
        with self._lock:
            plotter, actors = self._interactor, self._pca_ball_actors
            self._pca_ball_actors = []
        if plotter is None:
            return
        for actor in actors:
            try:
                plotter.remove_actor(actor)
            except Exception:  # noqa: BLE001 — 已移除
                pass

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

