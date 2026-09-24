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
        self._models: dict[str, dict] = {}      # 模型注册表：source -> {actor, block, mesh}
        self._result_actor: Any | None = None   # 最近一次添加的模型 actor（尺度兜底）
        self._current_source: str | None = None  # 最近一次添加的模型身份（source 文件名）
        self._selected_source: str | None = None  # 当前选中模型（包围盒高亮归属）
        self._selected_block: str | None = None   # 当前选中模型所属块
        self._bbox_actor: Any | None = None      # 选中包围盒 actor（联动高亮）
        self._pca_ball_actors: list = []         # 三维球 actors（质心球 + 主轴箭头）
        self._origin_actors: list = []           # 原点标志 actors（XYZ 轴线 + 原点球）
        self._picking_enabled = False            # mesh 拾取是否已启用
        self._pick_callback: Callable[[str, str | None], None] | None = None  # 拾取回调（source, block）

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._placeholder = QLabel("3D 视口（pyvistaqt 实时渲染）")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setStyleSheet("background-color: #1e1e1e; color: #cccccc;")
        layout.addWidget(self._placeholder)

        # 实时渲染：创建 pyvistaqt QtInteractor（OpenGL 实时视口，可交互）
        try:
            from pyvistaqt import QtInteractor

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
        """窗口显示且渲染上下文就绪后安全添加基础场景（常显原点标志）。"""
        if self._interactor is None:
            return
        if not self.isVisible():
            # 窗口尚未显示：稍后重试
            QTimer.singleShot(300, self._safe_setup_base_scene)
            return
        self._ensure_origin_marker()
        self._interactor.render()

    def _ensure_origin_marker(self) -> None:
        """保持原点常显：按当前模型尺度重绘 XYZ 轴线与原点球。

        pyvista 的 add_axes_at_origin 为固定世界尺寸（约 1 单位），模型导入
        后相机拉远即小到不可见。此处以当前模型 actor 包围盒对角线为尺度
        重绘标志（轴线长 ≈ 对角线 × 0.3），每次场景变化（add_mesh）后调用；
        无模型时按单位尺度显示。
        """
        with self._lock:
            plotter = self._interactor
            actors = [meta.get("actor") for meta in self._models.values()]
            if not actors and self._result_actor is not None:
                actors = [self._result_actor]
        if plotter is None:
            return
        try:
            import numpy as np
            import pyvista as pv

            for old in self._origin_actors:
                try:
                    plotter.remove_actor(old)
                except Exception:  # noqa: BLE001 — 已移除
                    pass
            self._origin_actors = []

            # 尺度取全部在册模型包围盒对角线的最大值（多模型共存时不被单个模型缩小）
            diag = 1.0
            for actor in actors:
                if actor is None:
                    continue
                try:
                    b = actor.GetBounds()
                    diag = max(
                        diag,
                        float(
                            np.linalg.norm(
                                [b[1] - b[0], b[3] - b[2], b[5] - b[4]]
                            )
                        ),
                    )
                except Exception:  # noqa: BLE001 — actor 状态异常
                    continue
            L = 0.3 * diag if diag > 1e-9 else 1.0

            origin = np.zeros(3)
            for direction, color in (
                (np.array([1.0, 0.0, 0.0]), (0.85, 0.15, 0.1)),
                (np.array([0.0, 1.0, 0.0]), (0.15, 0.7, 0.2)),
                (np.array([0.0, 0.0, 1.0]), (0.15, 0.35, 0.9)),
            ):
                # 纯 PolyData 线段（不经 pv.Line，避免环境依赖）
                axis_mesh = pv.PolyData(np.array([origin, direction * L]))
                axis_mesh.lines = np.array([2, 0, 1])
                self._origin_actors.append(
                    plotter.add_mesh(
                        axis_mesh, color=color, line_width=3,
                        name=f"origin_axis_{int(direction[0] * 4 + direction[1] * 2 + direction[2])}",
                    )
                )
            dot = pv.Sphere(radius=0.02 * diag, center=origin)
            self._origin_actors.append(
                plotter.add_mesh(dot, color=(1.0, 1.0, 1.0), name="origin_dot")
            )
        except Exception:  # noqa: BLE001 — 无 GL / 空场景等
            pass

    # ------------------------------------------------------------------
    # 场景操作（代理到 QtInteractor）
    # ------------------------------------------------------------------

    def add_mesh(
        self,
        mesh: Any,
        source: str | None = None,
        block: str | None = None,
        **kwargs: Any,
    ) -> Any | None:
        """向场景添加网格（多模型共存：异 source 并存，同 source 覆盖注册）。

        source：模型身份（source 文件名），用于视口拾取 <-> 面板选中联动；
        block：模型所属动态内存块（拾取联动 pca / 编辑请求定位）。
        同名 actor 的替换由调用方经 kwargs 的 name 控制（按块命名即可原地更新）。
        """
        with self._lock:
            plotter = self._interactor
        if plotter is None:
            return None
        actor = plotter.add_mesh(mesh, **kwargs)
        with self._lock:
            self._result_actor = actor
            self._current_source = source
            if source is not None:
                self._models[source] = {"actor": actor, "block": block, "mesh": mesh}
        self._ensure_origin_marker()  # 场景变化后保持原点常显（按尺度重绘）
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
        """视口拾取到模型：按注册表定位（source, block）回调（面板选中对应行）。"""
        with self._lock:
            callback = self._pick_callback
            source = block = None
            for name, meta in self._models.items():
                if meta.get("mesh") is picked_mesh:
                    source, block = name, meta.get("block")
                    break
            if source is None:  # 兜底：最近一次添加的模型
                source = self._current_source
                meta = self._models.get(source) if source is not None else None
                block = meta.get("block") if meta else None
        if source is not None and callback is not None:
            callback(source, block)

    def set_pick_callback(
        self, callback: Callable[[str, str | None], None] | None
    ) -> None:
        """设置拾取回调（视口选中模型 -> 面板联动；参数 source, block）。"""
        with self._lock:
            self._pick_callback = callback

    def set_selected_model(self, source: str | None) -> None:
        """选中模型：显示其包围盒线框（多模型间互斥高亮）；None 取消高亮。"""
        with self._lock:
            self._selected_source = source
            meta = self._models.get(source) if source is not None else None
            actor = meta.get("actor") if meta else None
            self._selected_block = meta.get("block") if meta else None
            plotter = self._interactor
        self._show_bbox(plotter, actor)

    def model_block(self, source: str | None) -> str | None:
        """模型所属动态内存块名（未注册 / source 为 None 返回 None）。"""
        with self._lock:
            meta = self._models.get(source) if source is not None else None
            return meta.get("block") if meta else None

    def highlight_result(self, on: bool) -> None:
        """高亮 / 取消高亮当前选中模型（兼容入口，等价 set_selected_model）。"""
        with self._lock:
            source = self._selected_source if on else None
        self.set_selected_model(source)

    def _show_bbox(self, plotter: Any, actor: Any) -> None:
        """显示模型包围盒线框（橙色，模型本身不变色）；actor 为 None 时移除。"""
        if plotter is None:
            return
        try:
            if self._bbox_actor is not None:
                try:
                    plotter.remove_actor(self._bbox_actor)
                except Exception:  # noqa: BLE001 — 已移除
                    pass
                self._bbox_actor = None
            if actor is None:
                return
            import pyvista as pv

            box = pv.Box(actor.GetBounds())
            self._bbox_actor = plotter.add_mesh(
                box,
                style="wireframe",
                color=(1.0, 0.45, 0.0),
                line_width=2,
                name="selected_bbox",
            )
        except Exception:  # noqa: BLE001 — actor 已被移除等
            pass

    def current_source(self) -> str | None:
        """当前渲染模型的身份（source 文件名；无渲染模型为 None）。"""
        with self._lock:
            return self._current_source

    # ------------------------------------------------------------------
    # 位姿交互（PCA 编辑改位姿：拖拽平移 / 旋转 actor，应用后经信号落地）
    # ------------------------------------------------------------------

    def enable_actor_interaction_style(self) -> None:
        """切换为 Actor 交互样式：鼠标拖拽直接平移 / 旋转模型（预览）。"""
        with self._lock:
            plotter = self._interactor
        if plotter is None:
            return
        try:
            plotter.enable_trackball_actor_style()
        except Exception:  # noqa: BLE001 — pyvista 版本差异
            pass

    def restore_camera_style(self) -> None:
        """恢复相机交互样式（旋转 / 缩放 / 平移视角）。"""
        with self._lock:
            plotter = self._interactor
        if plotter is None:
            return
        try:
            plotter.enable_trackball_style()
        except Exception:  # noqa: BLE001 — pyvista 版本差异
            pass

    def get_actor_transform(self) -> list[float] | None:
        """读取当前成果模型的 4x4 位姿矩阵（行主序 16 元素；无模型为 None）。"""
        with self._lock:
            actor = self._result_actor
        if actor is None:
            return None
        try:
            m = actor.GetMatrix()
            return [m.GetElement(r, c) for r in range(4) for c in range(4)]
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------------
    # 三维球（PCA 可视化：质心球 + 三主轴箭头）
    # ------------------------------------------------------------------

    def draw_pca_ball(self, pca: dict) -> None:
        """绘制三维球：质心球 + 三主轴箭头（长度 ∝ 各轴方差，RGB 区分主次轴）。

        尺度基准：当前选中模型（未选中时退回最近添加的模型）。
        """
        with self._lock:
            plotter = self._interactor
            sel = self._models.get(self._selected_source) if self._selected_source else None
            actor = sel.get("actor") if sel else None
            if actor is None:
                actor = self._result_actor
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
        """移除三维球 actor（勾选关闭 / 模型切换时）。"""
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

