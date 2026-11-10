"""3D 视口组件 (ViewportWidget)。

基于 pyvistaqt QtInteractor 的实时 OpenGL 渲染：
- 使用 pyvistaqt.QtInteractor 提供实时可交互 3D 视口（非离屏截图）
- 原生支持鼠标旋转 / 缩放 / 平移等交互（trackball 风格）
- 支持 add_mesh / add_axes_at_origin / render
- 跨线程：渲染操作经 Qt 信号回到 GUI 线程执行
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

# ----------------------------------------------------------------------
# 纯函数：4x4 位姿矩阵工具（行主序语义，与 model_transform 信号约定一致）
# ----------------------------------------------------------------------

def _mat_translate(delta: Any) -> Any:
    """平移矩阵 T(d)。惰性导入 numpy（与文件其余部分一致的导入策略）。"""
    import numpy as np

    m = np.eye(4)
    m[:3, 3] = np.asarray(delta, dtype=np.float64)
    return m


def _mat_rotate_about(axis: Any, angle: float, pivot: Any) -> Any:
    """绕世界轴 axis 过 pivot 点旋转 angle（弧度）的矩阵：T(p)·R·T(-p)。"""
    import numpy as np

    a = np.asarray(axis, dtype=np.float64)
    a = a / np.linalg.norm(a)
    pivot = np.asarray(pivot, dtype=np.float64)
    k = np.array(
        [[0.0, -a[2], a[1]], [a[2], 0.0, -a[0]], [-a[1], a[0], 0.0]]
    )
    r = np.eye(3) + math.sin(angle) * k + (1.0 - math.cos(angle)) * (k @ k)
    m = np.eye(4)
    m[:3, :3] = r
    return _mat_translate(pivot) @ m @ _mat_translate(-pivot)


def _np_to_vtk_matrix(m: Any) -> Any:
    """numpy 4x4 -> vtkMatrix4x4。"""
    import vtk

    vm = vtk.vtkMatrix4x4()
    for r in range(4):
        for c in range(4):
            vm.SetElement(r, c, float(m[r, c]))
    return vm


def _np_from_vtk(vm: Any) -> Any:
    """vtkMatrix4x4 -> numpy 4x4。"""
    import numpy as np

    return np.array(
        [[vm.GetElement(r, c) for c in range(4)] for r in range(4)],
        dtype=np.float64,
    )


def _axis_basis(axis: Any) -> tuple:
    """主轴单位向量的正交基 (u, v)：与 axis 构成右手系，用于构建旋转环。"""
    import numpy as np

    a = np.asarray(axis, dtype=np.float64)
    a = a / np.linalg.norm(a)
    tmp = np.array([1.0, 0.0, 0.0]) if abs(a[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    u = np.cross(a, tmp)
    u = u / np.linalg.norm(u)
    v = np.cross(a, u)
    return u, v


def _make_ring(center: Any, axis: Any, radius: float, tube: float,
               n_theta: int = 48, n_phi: int = 10) -> Any:
    """构建垂直于 axis 的圆环网格（圆环面：半径 radius，管粗 tube）。"""
    import numpy as np
    import pyvista as pv

    a = np.asarray(axis, dtype=np.float64)
    a = a / np.linalg.norm(a)
    u, v = _axis_basis(a)
    center = np.asarray(center, dtype=np.float64)
    theta = np.linspace(0.0, 2.0 * np.pi, n_theta, endpoint=False)
    phi = np.linspace(0.0, 2.0 * np.pi, n_phi, endpoint=False)
    t, p = np.meshgrid(theta, phi, indexing="ij")
    # 广播：(n_theta, n_phi, 1) * (3,) -> (n_theta, n_phi, 3)
    ct, st = np.cos(t)[:, :, None], np.sin(t)[:, :, None]
    cp, sp = np.cos(p)[:, :, None], np.sin(p)[:, :, None]
    radial = ct * u[None, None, :] + st * v[None, None, :]        # 环面径向
    pts = (
        center[None, None, :]
        + radius * radial
        + tube * (cp * radial + sp * a[None, None, :])
    )
    return pv.StructuredGrid(pts[:, :, 0], pts[:, :, 1], pts[:, :, 2])


class ViewportWidget(QWidget):
    """3D 视口：pyvistaqt QtInteractor 实时渲染。"""

    def __init__(
        self,
        parent: Any | None = None,
        *,
        log_service: Any | None = None,
    ) -> None:
        super().__init__(parent)
        self._log_service = log_service
        self._interactor: Any | None = None
        self._closing = False
        self._startup_render_started = False
        self._startup_render_observer: int | None = None
        self._lock = threading.RLock()
        self._models: dict[str, dict] = {}      # 模型注册表：source -> {actor, block, mesh}
        self._result_actor: Any | None = None   # 最近一次添加的模型 actor（尺度兜底）
        self._current_source: str | None = None  # 最近一次添加的模型身份（source 文件名）
        self._selected_source: str | None = None  # 当前选中模型（包围盒高亮归属）
        self._selected_block: str | None = None   # 当前选中模型所属块
        self._bbox_actor: Any | None = None      # 选中包围盒 actor（联动高亮）
        self._pca_ball_actors: list = []         # 三维球 actors（质心球 + 主轴箭头 + 旋转环）
        self._gizmo_parts: dict[Any, tuple] = {}  # 三维球部件身份：actor -> (mode, axis, size)
        self._gizmo_colors: dict[Any, tuple] = {}  # 三维球部件原色（悬停高亮后还原）
        self._hover_actor: Any = None            # 当前悬停的三维球手柄
        self._drag_feedback_callback: Callable[[str], None] | None = None  # 拖拽实时读数（状态栏）
        self._gizmo_parts: dict[Any, tuple] = {}  # 三维球部件身份：actor -> (mode, axis)
        self._pca_center: Any = None             # 当前三维球质心（拖拽锚点）
        self._drag: dict | None = None           # 拖拽会话（GUI 线程独占，None=非拖拽）
        self._pose_edit_active = False           # 位姿编辑会话（仅会话内三维球可拖拽，其余时间视角操作零影响）
        self._transform_callback: Callable[[list[float]], None] | None = None  # 拖拽落地（16 元素行主序矩阵）
        self._gizmo_style_installed = False      # 三维球交互样式是否已替换（会话期间）
        self._prev_style: Any = None             # 会话前的原交互样式（退出时还原）
        self._gizmo_style: Any = None            # 会话期间的三维球感知交互样式实例
        self._gizmo_style_base: Any = None       # 其 pyvista 基类（手动驱动相机用）
        self._last_pca_drawn: dict | None = None  # 最近一次绘制的 pca（内容未变不重建，防闪烁）
        self._origin_actors: list = []           # 原点标志 actors（XYZ 轴线 + 原点球）
        self._origin_scale = 0.0
        self._picking_enabled = False            # mesh 拾取是否已启用
        self._pick_callback: Callable[[str, str | None], None] | None = None  # 拾取回调（source, block）

        layout = QVBoxLayout(self)
        self._frame_timer = QTimer(self)
        self._frame_timer.setSingleShot(True)
        self._frame_timer.timeout.connect(self._render_frame)
        layout.setContentsMargins(0, 0, 0, 0)
        self._placeholder = QLabel("3D 视口（pyvistaqt 实时渲染）")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setStyleSheet("background-color: #1e1e1e; color: #cccccc;")
        layout.addWidget(self._placeholder)

        # 实时渲染：创建 pyvistaqt QtInteractor（OpenGL 实时视口，可交互）
        try:
            from pyvistaqt import QtInteractor

            self._interactor = QtInteractor(self, auto_update=False)
            layout.removeWidget(self._placeholder)
            self._placeholder.deleteLater()
            self._placeholder = None
            layout.addWidget(self._interactor)

        except Exception as exc:  # noqa: BLE001
            self._interactor = None
            if self._log_service is not None:
                self._log_service.warning("render_backend_unavailable", error=str(exc))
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

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        if not self._startup_render_started:
            # Queue behind Qt's show/context creation; no periodic hidden retries.
            self.render()

    def _remove_startup_render_observer(self) -> None:
        observer, self._startup_render_observer = self._startup_render_observer, None
        plotter = self._interactor
        if observer is not None and plotter is not None:
            try:
                plotter.render_window.RemoveObserver(observer)
            except Exception:  # noqa: BLE001
                pass

    def _on_startup_render_end(self, window: Any, _event: str) -> None:
        self._remove_startup_render_observer()
        if self._closing or self._log_service is None:
            return
        try:
            fields = {"window": window.GetClassName()}
            for line in (window.ReportCapabilities() or "").splitlines():
                label, _, value = line.partition(":")
                if label.strip() == "OpenGL renderer string":
                    fields["renderer"] = value.strip()
                elif label.strip() == "OpenGL version string":
                    fields["opengl"] = value.strip()
            self._log_service.info("render_backend", **fields)
        except Exception as exc:  # noqa: BLE001
            self._log_service.warning("render_backend_unavailable", error=str(exc))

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
            if self._origin_actors and math.isclose(diag, self._origin_scale, rel_tol=1e-6):
                return
            for old in self._origin_actors:
                plotter.remove_actor(old, render=False)
            self._origin_actors = []
            self._origin_scale = diag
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
                        render=False, reset_camera=False, pickable=False,
                        name=f"origin_axis_{int(direction[0] * 4 + direction[1] * 2 + direction[2])}",
                    )
                )
            dot = pv.Sphere(radius=0.02 * diag, center=origin)
            self._origin_actors.append(
                plotter.add_mesh(
                    dot, color=(1.0, 1.0, 1.0), name="origin_dot",
                    render=False, reset_camera=False, pickable=False,
                )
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
        kwargs.setdefault("render", False)
        actor = plotter.add_mesh(mesh, **kwargs)
        with self._lock:
            self._result_actor = actor
            identity = block or source
            self._current_source = identity
            if identity is not None:
                self._models[identity] = {"actor": actor, "block": block, "mesh": mesh, "source": source}
        self._ensure_origin_marker()  # 场景变化后保持原点常显（按尺度重绘）
        self._enable_mesh_picking()
        self.render()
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
                use_actor=True,
                show=False,  # 不用 pyvista 自带高亮，联动高亮统一走 highlight_result（包围盒）
                left_clicking=True,  # 左键直接拾取（默认 False，需改键）
                show_message=False,  # 关闭 pyvista 默认英文提示
            )
            with self._lock:
                self._picking_enabled = True
        except Exception:  # noqa: BLE001 — pyvista 版本差异
            pass

    def _on_picked(self, picked_actor: Any) -> None:
        """通过拾取到的 actor 定位注册模型，区分共享几何的对象。"""
        if picked_actor is None:
            return
        with self._lock:
            callback = self._pick_callback
            source = block = None
            for name, meta in self._models.items():
                if meta.get("actor") == picked_actor:
                    source, block = meta.get("source", name), meta.get("block")
                    break
        if source is not None and callback is not None:
            callback(source, block)

    def set_pick_callback(
        self, callback: Callable[[str, str | None], None] | None
    ) -> None:
        """设置拾取回调（视口选中模型 -> 面板联动；参数 source, block）。"""
        with self._lock:
            self._pick_callback = callback

    def remove_model(self, source: str) -> None:
        """Remove a registered model actor and its stale selection state."""
        with self._lock:
            identity = self._resolve_model_identity(source)
            meta = self._models.pop(identity, None) if identity is not None else None
            actor = meta.get("actor") if meta else None
            plotter = self._interactor
            if self._selected_source == identity:
                self._selected_source = None
                self._selected_block = None
            if self._result_actor is actor:
                self._result_actor = None
            if self._current_source == identity:
                self._current_source = next(iter(self._models), None)
        if actor is not None and plotter is not None:
            try:
                plotter.remove_actor(actor, render=False)
                self.render()
            except Exception:  # noqa: BLE001
                pass
        if self._selected_source is None:
            self._show_bbox(plotter, None)

    def remove_model_block(self, block: str) -> None:
        """Remove the actor bound to a released live memory block."""
        with self._lock:
            source = next(
                (key for key, model in self._models.items() if model["block"] == block), None,
            )
        if source is not None:
            self.remove_model(source)
            self._ensure_origin_marker()

    def restore_committed_transform(self, block: str) -> bool:
        """Discard a drag preview when its service-side transform did not commit."""
        with self._lock:
            meta = self._models.get(block)
            actor = meta.get("actor") if meta else None
            gizmos = tuple(self._pca_ball_actors) if self._selected_block == block else ()
            plotter = self._interactor
        if actor is None:
            return False
        try:
            from vtkmodules.vtkCommonMath import vtkMatrix4x4
            matrix = vtkMatrix4x4()
            matrix.Identity()
            actor.SetUserMatrix(matrix)
            # The drag applies the same preview transform to the model and every
            # PCA handle. Restore all of them to their committed geometry.
            for handle in gizmos:
                handle.SetUserMatrix(matrix)
            if plotter is not None:
                plotter.render()
            return True
        except Exception:  # noqa: BLE001 — actor may already be removed
            return False

    def set_selected_model(self, source: str | None) -> None:
        """选中模型：显示其包围盒线框（多模型间互斥高亮）；None 取消高亮。"""
        with self._lock:
            identity = self._resolve_model_identity(source) if source is not None else None
            self._selected_source = identity
            meta = self._models.get(identity) if identity is not None else None
            actor = meta.get("actor") if meta else None
            self._selected_block = meta.get("block") if meta else None
            plotter = self._interactor
        self._show_bbox(plotter, actor)

    def model_block(self, source: str | None) -> str | None:
        """模型所属动态内存块名（未注册 / source 为 None 返回 None）。"""
        with self._lock:
            identity = self._resolve_model_identity(source) if source is not None else None
            meta = self._models.get(identity) if identity is not None else None
            return meta.get("block") if meta else None

    def _resolve_model_identity(self, identity: str) -> str | None:
        """Resolve an internal key or an unambiguous legacy source label."""
        if identity in self._models:
            return identity
        matches = [key for key, model in self._models.items() if model.get("source") == identity]
        return matches[0] if len(matches) == 1 else None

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
                    plotter.remove_actor(self._bbox_actor, render=False)
                    self.render()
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
                pickable=False,
                render=False,
                reset_camera=False,
            )
            self.render()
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
    # 三维球（PCA 可视化 + 拖拽手柄：SW/SE 三重轴语义）
    # ------------------------------------------------------------------

    def draw_pca_ball(self, pca: dict) -> None:
        """绘制三维球三重轴（SW/SE 语义）并作为位姿拖拽手柄。

        - 主轴箭头 ×3：拖动 = 沿该主轴平移（约束到轴线）；
        - 旋转圆环 ×3：拖动 = 绕该主轴旋转（环垂直于所属主轴）；
        - 中心球：拖动 = 相机平行平面内自由平移。
        三箭等长（= 模型包围盒对角线 × 0.4），RGB 区分第一/二/三主轴，
        悬停手柄高亮。尺度基准：当前选中模型（未选中时退回最近添加的模型）。
        """
        with self._lock:
            plotter = self._interactor
            sel = self._models.get(self._selected_source) if self._selected_source else None
            actor = sel.get("actor") if sel else None
            if actor is None:
                actor = self._result_actor
        if plotter is None:
            return
        if self._drag is not None:
            # 拖拽中不重建：点击手柄触发的拾取/pca 回传若在此时删除重建手柄，
            # 会把进行中的拖拽连带杀死；旧球随预览矩阵移动，重建推迟到松手后
            return
        if pca == self._last_pca_drawn and self._pca_ball_actors:
            # pca 内容未变：跳过重建（拾取/选中触发的冗余回传不再闪烁）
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
            self._pca_center = center  # 拖拽锚点（手柄均以质心为基准）
            diag = 0.0
            if actor is not None:
                b = actor.GetBounds()
                diag = float(
                    np.linalg.norm([b[1] - b[0], b[3] - b[2], b[5] - b[4]])
                )
            if diag <= 0:
                diag = 1.0
            arrow_len = 0.4 * diag   # 平移箭头长（穿过旋转环）
            ring_R = 0.25 * diag     # 旋转环半径
            ring_r = 0.016 * diag    # 旋转环管粗
            colors = ((0.9, 0.15, 0.1), (0.1, 0.55, 0.9), (0.15, 0.75, 0.2))
            with self._lock:
                self._pca_ball_actors = []
            for i, axis in enumerate(axes, 1):
                direction = np.asarray(axis, dtype=np.float64)
                norm = float(np.linalg.norm(direction))
                if norm == 0:
                    continue
                unit = direction / norm
                color = colors[(i - 1) % 3]
                # 平移箭头（轴向约束平移手柄）
                arrow = pv.Arrow(start=center, direction=unit, scale=arrow_len)
                arrow_actor = plotter.add_mesh(
                    arrow, color=color, name=f"pca_axis_arrow{i}", render=False, reset_camera=False,
                )
                self._pca_ball_actors.append(arrow_actor)
                self._gizmo_parts[arrow_actor] = ("translate_axis", unit, arrow_len)
                self._gizmo_colors[arrow_actor] = color
                # 旋转环（绕主轴旋转手柄，环面垂直于主轴）
                ring = _make_ring(center, unit, ring_R, ring_r)
                ring_actor = plotter.add_mesh(
                    ring, color=color, name=f"pca_axis_ring{i}", render=False, reset_camera=False,
                )
                self._pca_ball_actors.append(ring_actor)
                self._gizmo_parts[ring_actor] = ("rotate", unit, ring_R)
                self._gizmo_colors[ring_actor] = color
            # 中心球（自由平面平移手柄）
            sphere = pv.Sphere(radius=0.05 * diag, center=center)
            sphere_actor = plotter.add_mesh(
                sphere, color=(1.0, 0.8, 0.0), opacity=0.5,
                name="pca_ball_center",
                render=False, reset_camera=False,
            )
            self._pca_ball_actors.append(sphere_actor)
            self._gizmo_parts[sphere_actor] = ("translate_free", None, 0.05 * diag)
            self._gizmo_colors[sphere_actor] = (1.0, 0.8, 0.0)
            self._last_pca_drawn = pca
            self.render()
        except Exception:  # noqa: BLE001 — 数据异常 / 无 GL 等
            with self._lock:
                self._pca_ball_actors = []

    def remove_pca_ball(self) -> None:
        """移除三维球 actor（勾选关闭 / 模型切换时）。"""
        self._drag = None  # 球被移除即取消拖拽（预览随 actor 重建消失）
        self._last_pca_drawn = None
        with self._lock:
            plotter, actors = self._interactor, self._pca_ball_actors
            self._pca_ball_actors = []
            self._gizmo_parts = {}
            self._gizmo_colors = {}
            self._hover_actor = None
            self._pca_center = None
        if plotter is None:
            return
        for actor in actors:
            try:
                plotter.remove_actor(actor, render=False)
            except Exception:  # noqa: BLE001 — 已移除
                pass
        if actors:
            self.render()

    # ------------------------------------------------------------------
    # 三维球拖拽改位姿（SW/SE 三重轴语义：箭头=轴向平移 / 圆环=绕轴旋转 /
    # 中心球=平面平移；松手经 model_transform 落地，Esc 取消）
    # ------------------------------------------------------------------

    def set_transform_callback(self, callback: Callable[[list[float]], None] | None) -> None:
        """设置拖拽落地回调（视口拖拽 -> 主窗口 -> model_transform 信号链）。"""
        with self._lock:
            self._transform_callback = callback

    def set_drag_feedback_callback(self, callback: Callable[[str], None] | None) -> None:
        """设置拖拽实时读数回调（拖拽中状态栏显示平移量 / 旋转角）。"""
        with self._lock:
            self._drag_feedback_callback = callback

    def set_pose_edit_active(self, active: bool) -> None:
        """位姿编辑会话开关（主窗口「编辑 PCA」打开/关闭对话框时切换）。

        仅会话内三维球手柄可拖拽；会话外按下事件零处理——相机交互不受任何影响。
        """
        with self._lock:
            self._pose_edit_active = bool(active)
        if active:
            self._install_gizmo_style()
        else:
            self._drag = None  # 退出会话即取消拖拽（预览随下一次渲染或落地收敛）
            self._restore_gizmo_style()

    def _install_gizmo_style(self) -> None:
        """进入位姿编辑会话：替换为三维球感知的交互样式（退出时还原）。

        事件接线依据本环境实测：
        - press/release：pyvista 的 InteractorStyleCaptureMixin 在 style 上
          自带观察器并转发到 OnLeftButtonDown/Up（python 覆写可收到）；
        - move：VTK 内部对 OnMouseMove 的 python 虚分发不可靠，且 style 上
          一旦挂 MouseMoveEvent 观察器，C++ trackball 处理即被压制——
          因此 move 由观察器全权接管：拖拽中做预览（相机静止），
          非拖拽时手动驱动基类 trackball（相机旋转，不存在双重处理）。
        """
        with self._lock:
            plotter = self._interactor
        if plotter is None or self._gizmo_style_installed:
            return
        try:
            from pyvista.plotting.render_window_interactor import (
                InteractorStyleTrackballCamera,
            )

            outer = self

            class _GizmoStyle(InteractorStyleTrackballCamera):
                """三维球感知的交互样式（仅会话期间在位，经 iren.style 官方入口安装）。"""

                def OnLeftButtonDown(self) -> None:
                    if outer._gizmo_press():
                        return  # 命中手柄：吞掉，相机不进入旋转
                    InteractorStyleTrackballCamera.OnLeftButtonDown(self)

                def OnLeftButtonUp(self) -> None:
                    if outer._gizmo_release():
                        return  # 拖拽落地：相机状态本就未被改变
                    InteractorStyleTrackballCamera.OnLeftButtonUp(self)

            style = _GizmoStyle(plotter.iren)
            self._prev_style = plotter.iren.style
            self._gizmo_style_base = InteractorStyleTrackballCamera
            # 官方属性入口：setter 同步 _style_class 并 update_style（内部状态一致）
            plotter.iren.style = style
            self._gizmo_style = style
            # 事件分发接管（见上）：mixin.add_observer 走 style 记录式挂载。
            # move 的 OnMouseMove python 虚分发不可靠，用 style 观察器接收
            # （实测可靠）；Esc 取消走 Qt 应用级快捷键（主窗口接线）。
            style.add_observer("MouseMoveEvent", self._on_style_move)
            self._gizmo_style_installed = True
        except Exception:  # noqa: BLE001 — pyvista/VTK 版本差异
            self._gizmo_style_installed = False

    def _on_style_move(self, *_args: Any) -> None:
        """MouseMove 分发接管（style 观察器）：拖拽预览、悬停高亮或驱动相机旋转。"""
        if self._drag is not None:
            self._gizmo_move()
            return
        if self._gizmo_style is not None and self._pose_edit_active:
            try:
                x, y = self._gizmo_style.GetInteractor().GetEventPosition()
                if self._update_hover(x, y):
                    return  # 悬停高亮变化已渲染
            except Exception:  # noqa: BLE001 — 渲染状态异常
                pass
        # 非拖拽：手动驱动 trackball（C++ 处理已被本观察器压制，见安装注释）
        if self._gizmo_style is not None:
            self._gizmo_style_base.OnMouseMove(self._gizmo_style)

    def _restore_gizmo_style(self) -> None:
        """退出位姿编辑会话：还原原交互样式（经 iren.style 官方入口）。"""
        if not self._gizmo_style_installed:
            return
        with self._lock:
            plotter, prev = self._interactor, self._prev_style
        if plotter is not None and prev is not None:
            try:
                plotter.iren.style = prev
            except Exception:  # noqa: BLE001 — 样式状态异常
                pass
        self._gizmo_style_installed = False
        self._prev_style = None

    def is_dragging(self) -> bool:
        """是否正在进行三维球拖拽（主窗口据此抑制拖拽中的 pca 请求）。"""
        return self._drag is not None

    def has_model(self, source: str | None) -> bool:
        """模型是否已在视口注册（用于重渲染时决定是否重置相机）。"""
        with self._lock:
            return source is not None and source in self._models

    def _gizmo_press(self) -> bool:
        """左键按下（自定义 style 调用）：命中三维球手柄即开始拖拽。

        返回 True 表示已处理（style 不再调用相机逻辑）；False 交回 trackball。
        """
        if not self._pose_edit_active:
            return False
        if self._drag is not None:
            return True  # 已在拖拽会话（事件被多重转发时）：幂等吞掉
        with self._lock:
            plotter = self._interactor
        if plotter is None or not self._gizmo_parts:
            return False
        try:
            iren = plotter.iren.interactor
            x, y = iren.GetEventPosition()
            hit = self._pick_gizmo_part(plotter, x, y)
            if hit is None:
                return False
            handle_actor, part = hit
            self._start_drag(plotter, handle_actor, part, x, y)
            return True
        except Exception:  # noqa: BLE001 — 拾取 / 渲染状态异常
            self._drag = None
            return False

    def _gizmo_move(self) -> bool:
        """鼠标移动（拖拽中）：按手柄语义换算世界位移 / 转角，实时预览并读数。

        - translate_axis（箭头）：位移投影到主轴方向（轴线约束，SW 语义）；
        - rotate（圆环）：屏幕扫掠角绕主轴旋转（SE 拖环跟手）；
        - translate_free（中心球）：相机平行平面内自由平移。
        """
        drag = self._drag
        if drag is None:
            return False
        with self._lock:
            plotter = self._interactor
        if plotter is None:
            return False
        try:
            import numpy as np

            iren = plotter.iren.interactor
            x, y = iren.GetEventPosition()
            renderer = plotter.renderer
            mode = drag["mode"]
            if mode in ("translate_axis", "translate_free"):
                # 相机平行平面上的世界位移（屏幕拖多少、模型跟多少）
                p = self._world_at_display(renderer, x, y, drag["disp_z"])
                delta = p - drag["pivot"]
                if mode == "translate_axis":
                    t = float(np.dot(delta, drag["axis"]))
                    vec = np.asarray(drag["axis"]) * t
                    m = _mat_translate(vec) @ drag["m0"]
                    text = f"平移: 沿主轴 {t:+.1f}"
                else:
                    m = _mat_translate(delta) @ drag["m0"]
                    text = (
                        f"平移: Δ[{delta[0]:+.1f}, {delta[1]:+.1f}, {delta[2]:+.1f}]"
                    )
            else:  # rotate
                angle = self._screen_drag_angle(plotter, drag, x, y)
                m = _mat_rotate_about(drag["axis"], angle, drag["pivot"]) @ drag["m0"]
                text = f"旋转: 绕主轴 {math.degrees(angle):+.1f}°"
            vtk_m = _np_to_vtk_matrix(m)
            for actor in drag["actors"]:
                actor.SetUserMatrix(vtk_m)
            plotter.render()  # 预览必须显式刷新：相机逻辑被吞后无自动重渲染
            if self._drag_feedback_callback is not None:
                self._drag_feedback_callback(text)
            return True
        except Exception:  # noqa: BLE001 — 渲染状态异常
            return True  # 拖拽中异常也吞掉，避免模型拖拽与相机旋转叠加

    def _gizmo_release(self) -> bool:
        """左键释放（自定义 style 调用）：拖拽中以累积矩阵经回调落地。"""
        drag = self._drag
        if drag is None:
            return False
        self._drag = None
        with self._lock:
            plotter, callback = self._interactor, self._transform_callback
        self._restore_gizmo_colors()
        try:
            import numpy as np

            m = _np_from_vtk(drag["actor"].GetMatrix())
            if plotter is not None:
                plotter.render()  # 呈现最终预览位姿（服务层重渲染到达前）
            if np.allclose(m, drag["m0"], atol=1e-9):
                return True  # 未移动（仅点击）：不落地
            if callback is not None:
                callback([float(v) for v in m.ravel()])  # 行主序 16 元素
            return True
        except Exception:  # noqa: BLE001 — 矩阵状态异常
            return True

    def _pick_gizmo_part(self, plotter: Any, x: int, y: int) -> tuple | None:
        """三维球手柄命中测试（屏幕空间，无视遮挡，SW/SE 习惯：最近手柄胜出）。

        箭头按轴线段距离、旋转环按投影圆环折线距离、中心球按投影半径；
        全部带 10px 容差，取像素距离最近者。返回 (handle_actor, part)；未命中
        返回 None。质心球在封闭模型内部时 z 序拾取会被表面抢走，故不用 z 序拾取。
        """
        import numpy as np

        with self._lock:
            parts = dict(self._gizmo_parts)
            ball_actors = list(self._pca_ball_actors)
            center = None if self._pca_center is None else np.asarray(self._pca_center)
        if center is None:
            return None
        renderer = plotter.renderer
        cx, cy, _ = self._display_of_world(renderer, center)
        tol_px = 10.0
        cam = plotter.camera
        view = np.asarray(cam.focal_point, dtype=np.float64) - np.asarray(
            cam.position, dtype=np.float64
        )
        up = np.asarray(cam.up, dtype=np.float64)  # pyvista Camera API（VTK: ViewUp）
        right = np.cross(view, up)
        norm = float(np.linalg.norm(right))
        right = right / norm if norm > 1e-9 else np.array([1.0, 0.0, 0.0])

        def _screen_radius(world_r: float) -> float:
            px, py, _ = self._display_of_world(renderer, center + right * world_r)
            return max(math.hypot(px - cx, py - cy), 6.0)

        def _seg_dist(px: float, py: float, ax: float, ay: float,
                      bx: float, by: float) -> float:
            vx, vy = bx - ax, by - ay
            wx, wy = px - ax, py - ay
            denom = vx * vx + vy * vy
            t = max(0.0, min(1.0, (wx * vx + wy * vy) / denom)) if denom > 1e-9 else 0.0
            return math.hypot(px - (ax + t * vx), py - (ay + t * vy))

        best: tuple | None = None
        best_d = tol_px
        for actor in ball_actors:
            part = parts.get(actor)
            if part is None:
                continue
            mode, axis, size = part
            if mode == "translate_axis" and axis is not None:
                # 箭头：沿主轴的线段
                ex = center + np.asarray(axis) * float(size)
                ax, ay, _ = self._display_of_world(renderer, center)
                bx, by, _ = self._display_of_world(renderer, ex)
                d = _seg_dist(float(x), float(y), ax, ay, bx, by)
            elif mode == "rotate" and axis is not None:
                # 旋转环：环圆投影折线的最短距离
                u, v = _axis_basis(axis)
                dist = math.inf
                prev_pt = None
                for k in range(25):
                    th = 2.0 * math.pi * k / 24.0
                    pt = center + float(size) * (
                        math.cos(th) * np.asarray(u) + math.sin(th) * np.asarray(v)
                    )
                    px, py, _ = self._display_of_world(renderer, pt)
                    if prev_pt is not None:
                        dist = min(
                            dist,
                            _seg_dist(float(x), float(y), prev_pt[0], prev_pt[1], px, py),
                        )
                    prev_pt = (px, py)
                d = dist
            else:  # translate_free（中心球）
                d = math.hypot(float(x) - cx, float(y) - cy) - _screen_radius(float(size))
                d = max(d, 0.0)
            if d <= best_d:
                best, best_d = (actor, part), d
        return best

    def _start_drag(self, plotter: Any, handle_actor: Any, part: tuple,
                    x: int, y: int) -> None:
        """建立拖拽会话：记录起始矩阵 / 质心屏幕锚点 / 关联 actor 集合，高亮手柄。"""
        import numpy as np

        with self._lock:
            source = self._selected_source
            meta = self._models.get(source) if source is not None else None
            model_actor = (meta or {}).get("actor") if meta else None
            if model_actor is None:
                model_actor = self._result_actor
            ball_actors = list(self._pca_ball_actors)
            pivot = None if self._pca_center is None else np.asarray(self._pca_center)
        if model_actor is None or pivot is None:
            return
        mode, axis, _size = part
        cx, cy, cz = self._display_of_world(plotter.renderer, pivot)
        self._drag = {
            "mode": mode,
            "axis": None if axis is None else np.asarray(axis, dtype=np.float64),
            "actor": model_actor,
            "m0": _np_from_vtk(model_actor.GetMatrix()),
            "pivot": pivot,
            "cx": cx,
            "cy": cy,
            "disp_z": cz,
            "start_xy": (float(x), float(y)),
            "actors": [model_actor, *ball_actors],
        }
        if mode == "rotate" and axis is not None:
            # 按下瞬间的环面平面交点（旋转起始方向）：必须在此处求，
            # 首个 move 的屏幕插值点不在环上，惰性计算会引入切角误差
            w = self._ray_plane_hit(plotter, x, y, pivot, self._drag["axis"])
            self._drag["grab_w"] = w if w is not None else pivot
            self._drag["last_angle"] = 0.0
        # 拖拽中的手柄高亮（SW：活动手柄变黄）
        self._set_gizmo_color(handle_actor, (1.0, 0.85, 0.1))
        self._hover_actor = None

    def _update_hover(self, x: int, y: int) -> bool:
        """悬停高亮（SW 习惯：手柄悬停变黄）。高亮状态变化时返回 True（已渲染）。"""
        with self._lock:
            plotter = self._interactor
        if plotter is None or self._drag is not None:
            return False
        try:
            hit = self._pick_gizmo_part(plotter, x, y)
            hover_actor = hit[0] if hit is not None else None
            if hover_actor is self._hover_actor:
                return False
            self._restore_gizmo_colors()
            self._hover_actor = hover_actor
            if hover_actor is not None:
                self._set_gizmo_color(hover_actor, (1.0, 0.85, 0.1))
                plotter.render()
            return hover_actor is not None
        except Exception:  # noqa: BLE001 — 渲染状态异常
            return False

    def _restore_gizmo_colors(self) -> None:
        """还原全部三维球手柄为原色。"""
        with self._lock:
            colors = dict(self._gizmo_colors)
            plotter = self._interactor
        if plotter is None:
            return
        for actor, color in colors.items():
            self._set_gizmo_color(actor, color)

    @staticmethod
    def _set_gizmo_color(actor: Any, color: tuple) -> None:
        """设置三维球手柄颜色（悬停高亮 / 还原）。"""
        try:
            actor.GetProperty().SetColor(*color)
        except Exception:  # noqa: BLE001 — actor 已被移除等
            pass

    def cancel_drag(self) -> bool:
        """取消进行中的拖拽（位姿还原为拖拽前，不落地）；无拖拽返回 False。

        由主窗口在 Esc（应用级快捷键）时调用——VTK 按键事件在本环境
        不到达 style（实测），Qt 层快捷键跨环境可靠。
        """
        drag = self._drag
        if drag is None:
            return False
        self._drag = None
        self._restore_gizmo_colors()
        with self._lock:
            plotter = self._interactor
        if plotter is not None:
            try:
                vtk_m = _np_to_vtk_matrix(drag["m0"])
                for actor in drag["actors"]:
                    actor.SetUserMatrix(vtk_m)
                plotter.render()
                if self._drag_feedback_callback is not None:
                    self._drag_feedback_callback("已取消拖拽（位姿未改变）")
            except Exception:  # noqa: BLE001 — 渲染状态异常
                pass
        return True

    def _screen_drag_angle(self, plotter: Any, drag: dict, x: int, y: int) -> float:
        """旋转角（SW/SE 语义）：鼠标射线与环面平面（⊥主轴，过质心）求交，
        以交点相对质心的真实空间转角为旋转角——环面被透视压扁时依然跟手。
        起始方向在按下瞬间记录（grab_w）；射线近似平行于平面时保持上一次角度。
        """
        import numpy as np

        n = np.asarray(drag["axis"], dtype=np.float64)
        n = n / np.linalg.norm(n)
        w = self._ray_plane_hit(plotter, x, y, drag["pivot"], n)
        if w is None:
            return drag.get("last_angle", 0.0)
        v0 = drag["grab_w"] - drag["pivot"]
        v1 = w - drag["pivot"]
        angle = math.atan2(float(np.cross(v0, v1) @ n), float(v0 @ v1))
        drag["last_angle"] = angle
        return angle

    def _ray_plane_hit(self, plotter: Any, x: int, y: int,
                       point: Any, normal: Any) -> Any | None:
        """鼠标射线与平面（过 point，法向 normal）的交点；近平行返回 None。"""
        import numpy as np

        renderer = plotter.renderer
        o = self._world_at_display(renderer, x, y, 0.0)
        p1 = self._world_at_display(renderer, x, y, 1.0)
        d = p1 - o
        n = np.asarray(normal, dtype=np.float64)
        n = n / np.linalg.norm(n)
        denom = float(d @ n)
        if abs(denom) < 1e-9:
            return None
        t = float((np.asarray(point, dtype=np.float64) - o) @ n) / denom
        return o + t * d

    def _display_of_world(self, renderer: Any, p: Any) -> tuple:
        """世界坐标 -> 显示坐标 (x, y, depth)。"""
        renderer.SetWorldPoint(float(p[0]), float(p[1]), float(p[2]), 1.0)
        renderer.WorldToDisplay()
        return renderer.GetDisplayPoint()

    def _world_at_display(self, renderer: Any, x: int, y: int, z: float) -> Any:
        """显示坐标 (x, y, depth) -> 世界坐标（齐次除 w）。"""
        import numpy as np

        renderer.SetDisplayPoint(float(x), float(y), float(z))
        renderer.DisplayToWorld()
        wp = renderer.GetWorldPoint()
        w = wp[3] if wp[3] else 1.0
        return np.array([wp[0] / w, wp[1] / w, wp[2] / w], dtype=np.float64)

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
        """Coalesce scene changes into one frame on the Qt event loop."""
        if not self._closing and self._interactor is not None and not self._frame_timer.isActive():
            self._frame_timer.start(0)

    def _render_frame(self) -> None:
        with self._lock:
            plotter = self._interactor
        if plotter is None or self._closing:
            return
        if not self._startup_render_started:
            if not self.isVisible():
                return
            self._startup_render_started = True
            self._ensure_origin_marker()
            if self._log_service is not None:
                try:
                    self._startup_render_observer = plotter.render_window.AddObserver(
                        "EndEvent", self._on_startup_render_end,
                    )
                except Exception as exc:  # noqa: BLE001 — diagnostics should not block rendering
                    self._log_service.warning("render_backend_unavailable", error=str(exc))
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
            plotter.reset_camera(render=False)
            self.render()
        except Exception:  # noqa: BLE001
            pass

    def focus_model(self, source: str) -> bool:
        """Fit the camera to a single visible registered model."""
        with self._lock:
            actor = self._models.get(source, {}).get("actor")
            plotter = self._interactor
        if plotter is None or actor is None or not actor.GetVisibility():
            return False
        plotter.reset_camera(bounds=actor.GetBounds(), render=False)
        self.render()
        return True

    def closeEvent(self, event: Any) -> None:
        """Stop deferred scene setup before QtInteractor teardown."""
        if self._closing:
            event.accept()
            return
        self._closing = True
        self._remove_startup_render_observer()
        self._frame_timer.stop()
        interactor = self._interactor
        if interactor is not None:
            try:
                interactor.close()
            except Exception:  # noqa: BLE001
                pass
        super().closeEvent(event)

