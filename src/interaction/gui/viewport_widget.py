"""3D 视口组件 (ViewportWidget)。

基于 pyvistaqt QtInteractor 的实时 OpenGL 渲染：
- 使用 pyvistaqt.QtInteractor 提供实时可交互 3D 视口（非离屏截图）
- 原生支持鼠标旋转 / 缩放 / 平移等交互（trackball 风格）
- 支持 add_mesh / add_axes_at_origin / render
- 跨线程：渲染操作经 Qt 信号回到 GUI 线程执行
"""

from __future__ import annotations

import math
import os
import threading
from time import perf_counter_ns
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from interaction.gui.viewport.gizmo_drag_session import GizmoDragSession
from interaction.gui.viewport.gizmo_geometry import axis_basis as _axis_basis, ring_points as _ring_points

_PCA_GIZMO_ORIGIN = (0.0, 0.0, 0.0)

# ----------------------------------------------------------------------
# 纯函数：4x4 位姿矩阵工具（行主序语义，与 model_transform 信号约定一致）
# ----------------------------------------------------------------------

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


@dataclass
class _LeftClick:
    start: tuple[int, int]
    renderer: Any
    threshold: float
    generation: int
    dragged: bool = False

    def update(self, position: tuple[int, int]) -> None:
        distance = abs(position[0] - self.start[0]) + abs(position[1] - self.start[1])
        self.dragged = self.dragged or distance >= self.threshold


class ViewportWidget(QWidget):
    """3D 视口：pyvistaqt QtInteractor 实时渲染。"""

    camera_interaction_started = Signal(str)
    camera_interaction_finished = Signal()
    camera_interaction_cancelled = Signal()
    model_drag_changed = Signal(bool)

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
        self._frame_callback: Callable[[int, tuple, bool], None] | None = None
        self._frame_number = 0
        self._withdraw_cover: QLabel | None = None
        self._withdraw_after_frame = 0
        self._overlays: dict[str, Any] = {}
        self._result_actor: Any | None = None   # 最近一次添加的模型 actor（尺度兜底）
        self._current_source: str | None = None  # 最近一次添加的模型身份（source 文件名）
        self._selected_source: str | None = None  # 当前选中模型（包围盒高亮归属）
        self._selected_block: str | None = None   # 当前选中模型所属块
        self._bbox_actor: Any | None = None      # 选中包围盒 actor（联动高亮）
        self._pca_ball_actors: list = []         # 三维球 actors（质心球 + 主轴箭头 + 旋转环）
        self._pca_renderer: Any | None = None
        self._pca_render_observer: int | None = None
        self._gizmo_parts: dict[Any, tuple] = {}  # 三维球部件身份：actor -> (mode, axis, size)
        self._gizmo_colors: dict[Any, tuple] = {}  # 三维球部件原色（悬停高亮后还原）
        self._hover_actor: Any = None            # 当前悬停的三维球手柄
        self._drag_feedback_callback: Callable[[str], None] | None = None  # 拖拽实时读数（状态栏）
        self._pca_center: Any = None             # 当前三维球质心（拖拽锚点）
        self._drag_actor = None
        self._drag_handle_matrix = None
        self._drag: GizmoDragSession | None = None           # 拖拽会话（GUI 线程独占，None=非拖拽）
        self._pose_edit_active = False           # 位姿编辑会话（仅会话内三维球可拖拽，其余时间视角操作零影响）
        self._transform_callback: Callable[[list[float]], None] | None = None  # 拖拽落地（16 元素行主序矩阵）
        self._prev_style: Any = None
        self._interaction_style: Any = None
        self._move_observer: int | None = None
        self._camera_start_observer: int | None = None
        self._camera_end_observer: int | None = None
        self._camera_before: tuple | None = None
        self._wheel_before: tuple | None = None
        self._handling_wheel = False
        self._left_click: _LeftClick | None = None
        self._click_generation = 0
        self._gizmo_owns_left = False
        # Target-machine latency acceptance is required before enabling by default.
        self._release_picking = os.environ.get("ORTPSS_RELEASE_PROP_PICKING") == "1"
        self._last_pca_drawn: dict | None = None  # 最近一次绘制的 pca（内容未变不重建，防闪烁）
        self._origin_marker: Any | None = None
        self._pick_callback: Callable[[str, str | None], None] | None = None  # 拾取回调（source, block）
        self.thickness_pick = None

        layout = QVBoxLayout(self)
        self._frame_timer = QTimer(self)
        self._frame_timer.setSingleShot(True)
        self._frame_timer.timeout.connect(self._render_frame)
        self._wheel_timer = QTimer(self)
        self._wheel_timer.setSingleShot(True)
        self._wheel_timer.setInterval(250)
        self._wheel_timer.timeout.connect(self.finish_camera_wheel)
        layout.setContentsMargins(0, 0, 0, 0)
        self._placeholder = QLabel("3D 视口（pyvistaqt 实时渲染）")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setStyleSheet("background-color: #1e1e1e; color: #cccccc;")
        layout.addWidget(self._placeholder)

        # 实时渲染：创建 pyvistaqt QtInteractor（OpenGL 实时视口，可交互）
        try:
            from pyvistaqt import QtInteractor

            viewport = self

            class _ViewportInteractor(QtInteractor):
                def focusOutEvent(self, event: Any) -> None:
                    viewport.cancel_click_selection()
                    viewport.finish_camera_wheel()
                    super().focusOutEvent(event)

                def leaveEvent(self, event: Any) -> None:
                    viewport.cancel_click_selection()
                    viewport.finish_camera_wheel()
                    super().leaveEvent(event)

                def wheelEvent(self, event: Any) -> None:
                    viewport._camera_wheel(event, super().wheelEvent)

                def keyPressEvent(self, event: Any) -> None:
                    reset = event.key() == Qt.Key.Key_R and event.modifiers() in (
                        Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier,
                    )
                    if not reset or viewport.camera_drag_active():
                        super().keyPressEvent(event)
                        return
                    viewport.finish_camera_wheel()
                    viewport.camera_interaction_started.emit("适配视图")
                    try:
                        super().keyPressEvent(event)
                    finally:
                        viewport.camera_interaction_finished.emit()

            self._interactor = _ViewportInteractor(self, auto_update=False)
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
        else:
            try:
                self._install_interaction_style()
            except Exception as exc:
                self._restore_interaction_style()
                if self._log_service is not None:
                    self._log_service.warning("viewport_interaction_style_unavailable", error=str(exc))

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

    def camera_state(self) -> tuple | None:
        plotter = self._interactor
        if plotter is None:
            return None
        camera = plotter.renderer.GetActiveCamera()
        return (camera.GetPosition(), camera.GetFocalPoint(), camera.GetViewUp(),
                camera.GetParallelProjection(), camera.GetParallelScale(), camera.GetViewAngle(),
                camera.GetClippingRange(), camera.GetWindowCenter(), camera.GetUseHorizontalViewAngle())

    def restore_camera_state(self, state: tuple) -> bool:
        if self._interactor is None or self._closing:
            return False
        camera = self._interactor.renderer.GetActiveCamera()
        position, focal_point, view_up, parallel, scale, angle, clipping, center, horizontal = state
        camera.SetPosition(*position)
        camera.SetFocalPoint(*focal_point)
        camera.SetViewUp(*view_up)
        camera.SetParallelProjection(parallel)
        camera.SetParallelScale(scale)
        camera.SetViewAngle(angle)
        camera.SetClippingRange(*clipping)
        camera.SetWindowCenter(*center)
        camera.SetUseHorizontalViewAngle(horizontal)
        self.render()
        return True

    def camera_drag_active(self) -> bool:
        return self._camera_before is not None

    def _camera_wheel(self, event, handle) -> None:
        if self._closing or self.camera_drag_active() or self.is_dragging():
            event.ignore()
            return
        phase = event.phase()
        if phase == Qt.ScrollPhase.ScrollBegin:
            self.finish_camera_wheel()
        if self._wheel_before is None and phase != Qt.ScrollPhase.ScrollEnd:
            self._wheel_before = self.camera_state()
            if self._wheel_before is not None:
                self.camera_interaction_started.emit("缩放视图")
        self._handling_wheel = True
        try:
            handle(event)
        finally:
            self._handling_wheel = False
        if phase == Qt.ScrollPhase.ScrollEnd:
            self.finish_camera_wheel()
        elif phase == Qt.ScrollPhase.NoScrollPhase and self._wheel_before is not None:
            self._wheel_timer.start()

    def finish_camera_wheel(self) -> None:
        self._wheel_timer.stop()
        if self._wheel_before is not None:
            self._wheel_before = None
            self.camera_interaction_finished.emit()

    def cancel_camera_interaction(self) -> bool:
        before = self._camera_before if self._camera_before is not None else self._wheel_before
        if before is None:
            return False
        style = self._interaction_style
        dragging = self.camera_drag_active()
        self._camera_before = self._wheel_before = None
        self._wheel_timer.stop()
        self.cancel_click_selection()
        if dragging and style is not None:
            style.StopState()
        self.restore_camera_state(before)
        self.camera_interaction_cancelled.emit()
        return True

    # ------------------------------------------------------------------
    # 基础场景
    # ------------------------------------------------------------------

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        if not self._startup_render_started:
            # Queue behind Qt's show/context creation; no periodic hidden retries.
            self.render()

    def _corner_viewports(self) -> tuple[tuple[float, ...], tuple[float, ...]]:
        """左下角两块相邻的正方形区域，单位为归一化视口坐标。"""
        width, height = max(self.width(), 1), max(self.height(), 1)
        size = min(120.0, width * 0.18, height * 0.22)
        margin = min(6.0, size * 0.1)
        left, middle, right = (x / width for x in (margin, margin + size, margin + size * 2))
        bottom, top = margin / height, (margin + size) / height
        return (left, bottom, middle, top), (middle, bottom, right, top)

    def resizeEvent(self, event: Any) -> None:
        self.cancel_click_selection()
        super().resizeEvent(event)
        if self._withdraw_cover is not None:
            self._withdraw_cover.setGeometry(self.rect())
        axes, pca = self._corner_viewports()
        if self._origin_marker is not None and self._interactor is not None:
            self._interactor.renderer.axes_widget.SetViewport(*axes)
        if self._pca_renderer is not None:
            self._pca_renderer.SetViewport(*pca)

    def hideEvent(self, event: Any) -> None:
        self.cancel_click_selection()
        super().hideEvent(event)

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
        """保持左下角的屏幕空间 XYZ 方向标记常显。"""
        with self._lock:
            plotter = self._interactor
        if plotter is None or self._origin_marker is not None:
            return
        try:
            axes, _ = self._corner_viewports()
            self._origin_marker = plotter.add_axes(
                interactive=False,
                viewport=axes,
                xlabel="X", ylabel="Y", zlabel="Z",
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
        *,
        model_identity: Any = None,
        reservation_id: Any = None,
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
        self.cancel_click_selection()
        kwargs.setdefault("render", False)
        try:
            actor = plotter.add_mesh(mesh, **kwargs)
        except Exception:
            name = kwargs.get("name")
            if name is not None:
                # An interrupted add may already have registered the new actor.
                plotter.remove_actor(name, render=False)
            raise
        with self._lock:
            self._result_actor = actor
            identity = block or source
            self._current_source = identity
            if identity is not None:
                self._models[identity] = {"actor": actor, "block": block, "mesh": mesh, "source": source,
                                          "model_identity": model_identity, "reservation_id": reservation_id}
        self.render()
        return actor

    def set_model_frame_callback(self, callback: Callable[[int, tuple, bool], None] | None) -> None:
        """Receive actual VTK frame completion and the registered members frozen at frame start."""
        self._frame_callback = callback

    def _model_frame_members(self) -> tuple:
        return tuple((model["model_identity"], model["reservation_id"]) for model in self._models.values()
                     if model.get("reservation_id") is not None and model["actor"].GetVisibility())

    def _render_model_frame(self, plotter: Any, members: tuple) -> None:
        """Match a Start/End pair inside this call, excluding native picks and skipped renders."""
        from vtkmodules.vtkCommonCore import vtkOutputWindow

        self._frame_number += 1
        frame_number = self._frame_number
        window = plotter.render_window
        output = vtkOutputWindow.GetInstance()
        owner = threading.get_ident()
        started = ended = start_ns = end_ns = 0
        failed = False

        def start(_object, _event):
            nonlocal started, start_ns, members
            started += 1
            start_ns = perf_counter_ns()
            members = self._model_frame_members()

        def end(_object, _event):
            nonlocal ended, end_ns
            if started == 1:
                ended += 1
                end_ns = perf_counter_ns()

        def error(_object, _event):
            nonlocal failed
            if threading.get_ident() == owner:
                failed = True

        observers = []
        try:
            for target, event, callback in ((window, "StartEvent", start), (window, "EndEvent", end),
                                            (window, "ErrorEvent", error), (output, "ErrorEvent", error)):
                observers.append((target, target.AddObserver(event, callback)))
            plotter.render()
            failed = failed or bool(window.GetAbortRender()) or bool(window.GetNeverRendered())
        except Exception:
            failed = True
        finally:
            for target, observation in observers:
                target.RemoveObserver(observation)
        succeeded = not failed and started == ended == 1
        if succeeded and frame_number > self._withdraw_after_frame:
            self._dismiss_withdraw_cover()
        if self._log_service is not None and members:
            self._log_service.info("model_display_frame", frame_number=frame_number, start_ns=start_ns,
                                   end_ns=end_ns, reservation_ids=[number for _, number in members], success=succeeded)
        if self._frame_callback is not None:
            self._frame_callback(frame_number, members, succeeded)

    def _dismiss_withdraw_cover(self) -> None:
        cover, self._withdraw_cover = self._withdraw_cover, None
        if cover is not None:
            cover.hide()
            cover.deleteLater()

    def model_presentation_identity(self, block: str) -> Any:
        """Return the registered presentation identity for a block, including hidden actors."""
        with self._lock:
            meta = next((m for m in self._models.values() if m.get("block") == block), None)
            return None if meta is None else meta.get("model_identity")

    def model_presentation_actor(self, block: str, expected_identity: Any) -> Any | None:
        """Return the registered actor, visible or hidden, only for an exact identity match."""
        with self._lock:
            meta = next((m for m in self._models.values() if m.get("block") == block
                         and m.get("model_identity") == expected_identity), None)
            return None if meta is None else meta.get("actor")

    def finish_model_presentation(self, identity: Any, reservation_id: str) -> None:
        with self._lock:
            model = self._models.get(identity.block)
            if (model is not None and model.get("model_identity") == identity
                    and model.get("reservation_id") == reservation_id):
                model["reservation_id"] = None

    def withdraw_model_presentation(self, block: str, expected_identity: Any) -> bool:
        """Withdraw only the actor whose current registration matches expected_identity."""
        self.cancel_click_selection()
        with self._lock:
            entry = next(((key, meta) for key, meta in self._models.items()
                          if meta.get("block") == block and meta.get("model_identity") == expected_identity), None)
            if entry is None:
                return False
            key, meta = entry
            actor, plotter = meta["actor"], self._interactor
            if self._withdraw_cover is None:
                cover = QLabel("显示更新中", self)
                cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
                cover.setStyleSheet("background-color: #1e1e1e; color: #cccccc;")
                cover.setGeometry(self.rect())
                cover.raise_()
                cover.show()
                self._withdraw_cover = cover
            self._withdraw_after_frame = self._frame_number
            selected = self._selected_source == key
            actor.SetVisibility(False)
            actor.PickableOff()
            del self._models[key]
            if self._result_actor is actor:
                self._result_actor = None
            if self._current_source == key:
                self._current_source = next(iter(self._models), None)
            if selected:
                self._selected_source = self._selected_block = None
        if plotter is not None:
            try:
                plotter.remove_actor(actor, render=False)
            except Exception:
                pass  # The old actor was already made invisible and unpickable.
            if selected:
                self.cancel_drag()
                self._show_bbox(plotter, None)
                self.remove_pca_ball()
            self.render()
        return True

    def add_overlay(self, name: str, mesh: Any, **style: Any) -> Any | None:
        """Add pickable geometry without affecting model selection or camera bounds."""
        plotter = self.plotter
        if plotter is None:
            return None
        self.cancel_click_selection()
        actor = plotter.add_mesh(mesh, name=name, reset_camera=False, render=False, **style)
        if float(style.get("opacity", 1.0)) <= 0:
            actor.PickableOff()
        actor.UseBoundsOff()
        mapper = actor.GetMapper()
        mapper.SetResolveCoincidentTopologyToPolygonOffset()
        mapper.SetRelativeCoincidentTopologyLineOffsetParameters(0, -4)
        mapper.SetRelativeCoincidentTopologyPointOffsetParameter(-4)
        with self._lock:
            self._overlays[name] = actor
        return actor

    def remove_overlay(self, name: str) -> None:
        self.cancel_click_selection()
        with self._lock:
            actor = self._overlays.pop(name, None)
            plotter = self._interactor
        if actor is not None and plotter is not None:
            plotter.remove_actor(actor, render=False)

    def _pick_identity(self, prop: Any) -> tuple[str, str | None] | None:
        """Route the single picked prop through the current actor registry."""
        if prop is None or not prop.GetPickable() or not prop.GetVisibility():
            return None
        for name, actor in self._overlays.items():
            if actor == prop:
                return name, None
        for name, info in self._models.items():
            if info["actor"] == prop:
                return info.get("source", name), info.get("block")
        return None

    def cancel_click_selection(self) -> None:
        """Invalidate the pending click without consuming the native release."""
        self._left_click = None
        self._click_generation += 1

    def _pick_on_release(self, position: tuple[int, int], renderer: Any) -> None:
        thickness_pick = getattr(self, "thickness_pick", None)
        if thickness_pick is not None and thickness_pick(position, renderer):
            return
        if not self._release_picking or self._pick_callback is None:
            return
        generation = self._click_generation
        identity = self._pick_identity(self._pick_scene_prop(position, renderer))
        if identity is not None and generation == self._click_generation and self._pick_callback is not None:
            self._pick_callback(*identity)

    @staticmethod
    def _pick_scene_prop(position: tuple[int, int], renderer: Any) -> Any:
        """Read the visible prop ID from one hardware selection pixel."""
        from vtkmodules.vtkCommonDataModel import vtkSelectionNode
        from vtkmodules.vtkRenderingOpenGL2 import vtkOpenGLHardwareSelector

        x, y = position
        selector = vtkOpenGLHardwareSelector()
        selector.SetRenderer(renderer)
        selector.SetArea(x, y, x, y)
        selector.SetActorPassOnly(True)
        selector.SetCaptureZValues(False)
        selection = selector.Select()
        node = selection.GetNode(0) if selection is not None else None
        return node.GetProperties().Get(vtkSelectionNode.PROP()) if node is not None else None

    def set_pick_callback(
        self, callback: Callable[[str, str | None], None] | None
    ) -> None:
        """设置拾取回调（视口选中模型 -> 面板联动；参数 source, block）。"""
        with self._lock:
            self._pick_callback = callback

    def remove_model(self, source: str) -> None:
        """Remove a registered model actor and its stale selection state."""
        self.cancel_click_selection()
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

    def set_model_visible(self, block: str, visible: bool) -> bool:
        """Toggle a live model actor without removing its geometry registration."""
        self.cancel_click_selection()
        with self._lock:
            identity = next((key for key, model in self._models.items()
                             if model.get("block") == block), None)
            meta = self._models.get(identity) if identity is not None else None
            actor = meta.get("actor") if meta else None
            plotter = self._interactor
        if actor is None:
            return False
        actor.SetVisibility(bool(visible))
        if not visible and self._selected_block == block:
            self._show_bbox(plotter, None)
        elif visible and self._selected_block == block:
            self._show_bbox(plotter, actor)
        self.render()
        return True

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
            # Restore the model and the orientation preview of its PCA handles.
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
            if not actor.GetVisibility():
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

    def _create_pca_renderer(self, plotter: Any) -> Any:
        from vtkmodules.vtkRenderingCore import vtkRenderer

        renderer = vtkRenderer()
        _, viewport = self._corner_viewports()
        renderer.SetViewport(*viewport)
        renderer.SetLayer(1)
        renderer.InteractiveOff()
        camera = renderer.GetActiveCamera()
        camera.ParallelProjectionOn()
        camera.SetParallelScale(0.48)
        camera.SetClippingRange(1.0, 5.0)
        camera.SetFocalPoint(*_PCA_GIZMO_ORIGIN)

        window = plotter.render_window
        window.SetNumberOfLayers(max(window.GetNumberOfLayers(), 2))
        window.AddRenderer(renderer)
        self._pca_renderer = renderer
        self._pca_render_observer = window.AddObserver("StartEvent", self._sync_pca_camera)
        self._sync_pca_camera(window, "StartEvent")
        return renderer

    def _sync_pca_camera(self, _window: Any, _event: str) -> None:
        """同步主视口的方向，三维球的屏幕位置和大小独立于主视口的平移与缩放。"""
        plotter, renderer = self._interactor, self._pca_renderer
        if plotter is None or renderer is None:
            return
        main_camera = plotter.renderer.GetActiveCamera()
        camera = renderer.GetActiveCamera()
        camera.SetPosition(*(-3.0 * component for component in main_camera.GetDirectionOfProjection()))
        camera.SetViewUp(*main_camera.GetViewUp())

    def draw_pca_ball(self, pca: dict) -> None:
        """绘制三维球三重轴（SW/SE 语义）并作为位姿拖拽手柄。

        - 主轴箭头 ×3：拖动 = 沿该主轴平移（约束到轴线）；
        - 旋转圆环 ×3：拖动 = 绕该主轴旋转（环垂直于所属主轴）；
        - 中心球：拖动 = 相机平行平面内自由平移。
        三维球固定在视口左下角，手柄保留选中模型的主轴方向和质心。
        """
        with self._lock:
            plotter = self._interactor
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
            self._pca_center = center  # 模型在主场景中的旋转中心及平移深度
            renderer = self._create_pca_renderer(plotter)
            arrow_len = 0.4
            ring_radius = 0.25
            ring_tube = 0.016
            sphere_radius = 0.05
            colors = ((0.9, 0.15, 0.1), (0.1, 0.55, 0.9), (0.15, 0.75, 0.2))

            def add_handle(mesh: Any, color: tuple, part: tuple, opacity: float = 1.0) -> None:
                actor = pv.Actor(mapper=pv.DataSetMapper(dataset=mesh))
                actor.prop.color = color
                actor.prop.opacity = opacity
                renderer.AddActor(actor)
                self._pca_ball_actors.append(actor)
                self._gizmo_parts[actor] = part
                self._gizmo_colors[actor] = color

            for i, axis in enumerate(axes, 1):
                direction = np.asarray(axis, dtype=np.float64)
                norm = float(np.linalg.norm(direction))
                if norm == 0:
                    continue
                unit = direction / norm
                color = colors[(i - 1) % 3]
                # 平移箭头（轴向约束平移手柄）
                arrow = pv.Arrow(start=_PCA_GIZMO_ORIGIN, direction=unit, scale=arrow_len)
                add_handle(arrow, color, ("translate_axis", unit, arrow_len))
                # 旋转环（绕主轴旋转手柄，环面垂直于主轴）
                import pyvista as pv
                ring_xyz = _ring_points(_PCA_GIZMO_ORIGIN, unit, ring_radius, ring_tube)
                ring = pv.StructuredGrid(ring_xyz[:, :, 0], ring_xyz[:, :, 1], ring_xyz[:, :, 2])
                add_handle(ring, color, ("rotate", unit, ring_radius))
            # 中心球（自由平面平移手柄）
            sphere = pv.Sphere(radius=sphere_radius, center=_PCA_GIZMO_ORIGIN)
            add_handle(
                sphere, (1.0, 0.8, 0.0), ("translate_free", None, sphere_radius), opacity=0.5,
            )
            self._last_pca_drawn = pca
            self.render()
        except Exception:  # noqa: BLE001 — 数据异常 / 无 GL 等
            self.remove_pca_ball()

    def remove_pca_ball(self) -> None:
        """移除三维球 actor（勾选关闭 / 模型切换时）。"""
        self.cancel_drag()
        self._last_pca_drawn = None
        with self._lock:
            self._pca_ball_actors = []
            self._gizmo_parts = {}
            self._gizmo_colors = {}
            self._hover_actor = None
            self._pca_center = None
        if self._pca_renderer is not None:
            self._remove_pca_renderer()
            self.render()

    def _remove_pca_renderer(self) -> None:
        renderer, self._pca_renderer = self._pca_renderer, None
        observer, self._pca_render_observer = self._pca_render_observer, None
        if renderer is not None and self._interactor is not None:
            window = self._interactor.render_window
            if observer is not None:
                window.RemoveObserver(observer)
            window.RemoveRenderer(renderer)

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
        """Toggle gizmo behavior without replacing the shared camera style."""
        self.cancel_click_selection()
        self._pose_edit_active = bool(active)
        if not active:
            self.cancel_drag()
            self._restore_gizmo_colors()
            self._hover_actor = None

    def _install_interaction_style(self) -> None:
        from pyvista.plotting.render_window_interactor import InteractorStyleTrackballCamera
        from vtkmodules.vtkRenderingCore import VTKIS_DOLLY, VTKIS_PAN, VTKIS_ROTATE, VTKIS_SPIN, VTKIS_ZOOM

        plotter = self._interactor
        viewport = self
        camera_labels = {
            VTKIS_ROTATE: "旋转视图", VTKIS_PAN: "平移视图", VTKIS_SPIN: "调整视图方向",
            VTKIS_DOLLY: "缩放视图", VTKIS_ZOOM: "缩放视图",
        }

        class _ViewportStyle(InteractorStyleTrackballCamera):
            def _camera_start(self, *_args: Any) -> None:
                if not (viewport._gizmo_owns_left or viewport._handling_wheel or viewport._closing):
                    viewport.finish_camera_wheel()
                    viewport._camera_before = viewport.camera_state()
                    if viewport._camera_before is not None:
                        label = camera_labels.get(self.GetState(), "调整视角")
                        viewport.camera_interaction_started.emit(label)

            def _camera_end(self, *_args: Any) -> None:
                before, viewport._camera_before = viewport._camera_before, None
                if before is not None and not viewport._closing:
                    viewport.camera_interaction_finished.emit()

            # PyVista's capture mixin already delivers press and release here.
            def OnLeftButtonDown(self) -> None:
                viewport.cancel_click_selection()
                viewport._gizmo_owns_left = viewport._gizmo_press()
                if viewport._gizmo_owns_left:
                    return
                x, y = self.GetInteractor().GetEventPosition()
                generation = viewport._click_generation
                super().OnLeftButtonDown()
                renderer = self.GetCurrentRenderer()
                if renderer == plotter.renderer and generation == viewport._click_generation:
                    logical_distance = QApplication.startDragDistance() or 10
                    viewport._left_click = _LeftClick(
                        (x, y), renderer, logical_distance * plotter.devicePixelRatioF(), generation,
                    )

            def OnLeftButtonUp(self) -> None:
                gesture, viewport._left_click = viewport._left_click, None
                if viewport._gizmo_owns_left:
                    viewport._gizmo_owns_left = False
                    viewport._gizmo_release()
                    return
                iren = self.GetInteractor()
                position = iren.GetEventPosition()
                renderer = self.GetCurrentRenderer()
                width, height = iren.GetSize()
                if gesture is not None:
                    gesture.update(position)
                # VTK StopState renders a full frame even when the camera never moved.
                skip_redraw = (viewport._release_picking and gesture is not None
                               and not gesture.dragged and iren.GetEnableRender())
                if skip_redraw:
                    iren.EnableRenderOff()
                try:
                    super().OnLeftButtonUp()
                finally:
                    if skip_redraw:
                        iren.EnableRenderOn()
                if gesture is None:
                    return
                x, y = position
                if (not viewport._closing and not gesture.dragged and renderer == gesture.renderer
                        and gesture.generation == viewport._click_generation
                        and renderer == plotter.renderer and 0 <= x < width and 0 <= y < height):
                    left, bottom, right, top = renderer.GetViewport()
                    if left <= x / width < right and bottom <= y / height < top:
                        viewport._pick_on_release(position, renderer)

            def on_move(self, *_args: Any) -> None:
                if viewport._gizmo_owns_left:
                    viewport._gizmo_move()
                    return
                position = self.GetInteractor().GetEventPosition()
                gesture = viewport._left_click
                if gesture is not None:
                    gesture.update(position)
                    if not gesture.dragged:
                        return
                elif viewport._pose_edit_active:
                    viewport._update_hover(*position)
                super().OnMouseMove()

        style = _ViewportStyle(plotter.iren)
        self._prev_style = plotter.iren.style
        self._move_observer = style.AddObserver("MouseMoveEvent", style.on_move)
        self._camera_start_observer = style.AddObserver("StartInteractionEvent", style._camera_start)
        self._camera_end_observer = style.AddObserver("EndInteractionEvent", style._camera_end)
        self._interaction_style = style
        plotter.iren.style = style

    def _restore_interaction_style(self) -> None:
        style, self._interaction_style = self._interaction_style, None
        observer, self._move_observer = self._move_observer, None
        start_observer, self._camera_start_observer = self._camera_start_observer, None
        end_observer, self._camera_end_observer = self._camera_end_observer, None
        previous, self._prev_style = self._prev_style, None
        self.cancel_click_selection()
        self._gizmo_owns_left = False
        if style is None:
            return
        if observer is not None:
            style.RemoveObserver(observer)
        if start_observer is not None:
            style.RemoveObserver(start_observer)
        if end_observer is not None:
            style.RemoveObserver(end_observer)
        self._camera_before = None
        self._wheel_before = None
        self._wheel_timer.stop()
        plotter = self._interactor
        if plotter is not None and plotter.iren.style is style:
            plotter.iren.style = previous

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
            hit = self._pick_gizmo_part(x, y)
            if hit is None:
                return False
            handle_actor, part = hit
            self._start_drag(plotter, handle_actor, part, x, y)
            return self._drag is not None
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
            p = None if drag.mode == "rotate" else self._world_at_display(renderer, x, y, drag.disp_z)
            angle = self._screen_drag_angle(drag, x, y) if drag.mode == "rotate" else None
            m, text, rotation = drag.transform(p, angle)
            if rotation is not None:
                handle_matrix = _np_to_vtk_matrix(rotation @ self._drag_handle_matrix)
                for handle in self._pca_ball_actors:
                    handle.SetUserMatrix(handle_matrix)
            self._drag_actor.SetUserMatrix(_np_to_vtk_matrix(m))
            self.render()  # 合并高频鼠标移动产生的预览帧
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

            actor = self._drag_actor
            m = _np_from_vtk(actor.GetMatrix())
            self._drag_actor = None
            self._drag_handle_matrix = None
            if plotter is not None:
                self.render()  # 保留松手时最终预览，同时走 Qt 帧合并队列
            if np.allclose(m, drag.m0, atol=1e-9):
                self.model_drag_changed.emit(False)
                return True  # 未移动（仅点击）：不落地
            if callback is not None:
                callback([float(v) for v in m.ravel()])  # 行主序 16 元素
            else:
                self.model_drag_changed.emit(False)
            return True
        except Exception:  # noqa: BLE001 — 矩阵状态异常
            self.model_drag_changed.emit(False)
            return True

    def _pick_gizmo_part(self, x: int, y: int) -> tuple | None:
        """三维球手柄命中测试（屏幕空间，无视遮挡，SW/SE 习惯：最近手柄胜出）。

        箭头按轴线段距离、旋转环按投影圆环折线距离、中心球按投影半径；
        取像素距离最近者。返回 (handle_actor, part)，未命中返回 None。
        """
        import numpy as np

        renderer = self._pca_renderer
        if renderer is None or not renderer.IsInViewport(x, y) or not self._pca_ball_actors:
            return None
        center = np.asarray(_PCA_GIZMO_ORIGIN)
        cx, cy, _ = self._display_of_world(renderer, center)
        cam = renderer.GetActiveCamera()
        view = np.asarray(cam.GetDirectionOfProjection())
        up = np.asarray(cam.GetViewUp())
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
        best_d = 6.0 * self.devicePixelRatioF()
        orientation = _np_from_vtk(self._pca_ball_actors[0].GetMatrix())[:3, :3]
        for actor, (mode, axis, size) in self._gizmo_parts.items():
            axis = orientation @ axis if axis is not None else None
            if mode == "translate_axis" and axis is not None:
                # 箭头：沿主轴的线段
                ex = center + np.asarray(axis) * float(size)
                bx, by, _ = self._display_of_world(renderer, ex)
                d = _seg_dist(float(x), float(y), cx, cy, bx, by)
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
                best, best_d = (actor, (mode, axis, size)), d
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
            pivot = None if self._pca_center is None else np.asarray(self._pca_center)
        if model_actor is None or pivot is None:
            return
        mode, axis, _size = part
        m0 = _np_from_vtk(model_actor.GetMatrix())
        pivot = m0[:3, :3] @ pivot + m0[:3, 3]
        cz = self._display_of_world(plotter.renderer, pivot)[2] if mode != "rotate" else 0.5
        self._drag_actor = model_actor
        self._drag_handle_matrix = _np_from_vtk(handle_actor.GetMatrix())
        self._drag = GizmoDragSession(
            mode=mode,
            axis=None if axis is None else np.asarray(axis, dtype=np.float64),
            m0=m0,
            pivot=pivot,
            disp_z=cz,
            start_world=None if mode == "rotate" else self._world_at_display(plotter.renderer, x, y, cz),
        )
        if mode == "rotate" and axis is not None:
            # 按下瞬间的环面平面交点（旋转起始方向）：必须在此处求，
            # 首个 move 的屏幕插值点不在环上，惰性计算会引入切角误差
            self._drag.grab_w = self._ray_plane_hit(
                self._pca_renderer, x, y, _PCA_GIZMO_ORIGIN, axis,
            )
            self._drag.last_angle = 0.0
        # 拖拽中的手柄高亮（SW：活动手柄变黄）
        self._set_gizmo_color(handle_actor, (1.0, 0.85, 0.1))
        self._hover_actor = None
        self.model_drag_changed.emit(True)

    def _update_hover(self, x: int, y: int) -> bool:
        """悬停高亮（SW 习惯：手柄悬停变黄）。高亮状态变化时返回 True（已渲染）。"""
        with self._lock:
            plotter = self._interactor
        if plotter is None or self._drag is not None:
            return False
        try:
            hit = self._pick_gizmo_part(x, y)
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
                actor = self._drag_actor
                actor.SetUserMatrix(_np_to_vtk_matrix(drag.m0))
                self._drag_actor = None
                handle_matrix = _np_to_vtk_matrix(self._drag_handle_matrix)
                for handle in self._pca_ball_actors:
                    handle.SetUserMatrix(handle_matrix)
                plotter.render()
                if self._drag_feedback_callback is not None:
                    self._drag_feedback_callback("已取消拖拽（位姿未改变）")
            except Exception:  # noqa: BLE001 — 渲染状态异常
                pass
        self.model_drag_changed.emit(False)
        return True

    def _screen_drag_angle(self, drag: GizmoDragSession, x: int, y: int) -> float:
        """将鼠标射线投到三维球的圆环平面，求绕所选主轴的角度。
        起始方向在按下瞬间记录（grab_w）；射线近似平行于平面时保持上一次角度。
        """
        import numpy as np

        n = np.asarray(drag.axis, dtype=np.float64)
        n = n / np.linalg.norm(n)
        w = self._ray_plane_hit(self._pca_renderer, x, y, _PCA_GIZMO_ORIGIN, n)
        return drag.angle_or_last(w, n)

    def _ray_plane_hit(self, renderer: Any, x: int, y: int,
                       point: Any, normal: Any) -> Any | None:
        """鼠标射线与平面（过 point，法向 normal）的交点；近平行返回 None。"""
        import numpy as np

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
        members = self._model_frame_members()
        if members or self._withdraw_cover is not None:
            self._render_model_frame(plotter, members)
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
        self.cancel_drag()
        self._restore_interaction_style()
        self._remove_startup_render_observer()
        self._remove_pca_renderer()
        self._frame_timer.stop()
        self._dismiss_withdraw_cover()
        interactor = self._interactor
        if interactor is not None:
            try:
                interactor.close()
            except Exception:  # noqa: BLE001
                pass
        super().closeEvent(event)
