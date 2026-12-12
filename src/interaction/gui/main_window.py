"""装配工作台、停靠布局、旧 STL/PCA 通路和窗口生命周期。"""

from __future__ import annotations

from pathlib import Path
from threading import RLock
from time import perf_counter_ns
from typing import Any

from PySide6.QtCore import QFile, QSettings, QSignalBlocker, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QDockWidget,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPlainTextEdit,
    QTabWidget,
    QToolBar,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.contracts.ui_messages import CommandReply, DEFECT_PROJECT_ACTION, POSE_HISTORY_ACTIONS, TaskEvent
from core.contracts.model_messages import MODEL_DISPLAY_CONTROL, ModelDisplayNotice, ModelUpdated, PcaUpdated
from core.contracts.thickness_messages import THICKNESS_GENERATE, THICKNESS_IMPORT, thickness_enabled

from .actions import MENU_OBJECT_NAMES, build_action_registry
from .file_import_dialog import FileImportDialog
from .log_panel import LogPanel
from .panels.workbench_panels import WorkbenchPanels
from .pca_edit_dialog import PcaEditDialog
from .resource_monitor_panel import ResourceMonitorPanel
from .viewport_widget import ViewportWidget
from .workbench_controller import WorkbenchController
from .workbench_model_display import WorkbenchModelDisplay
from .thickness_panel import ThicknessPanel
from .workbench_thickness import WorkbenchThickness

# .ui 文件位置（与模块同目录）
_UI_PATH = Path(__file__).resolve().parent / "main_window.ui"


class _UiLoader(QUiLoader):
    """自定义 QUiLoader：将顶层 QMainWindow 创建为给定的 base_instance。

    使运行时加载的 .ui 界面直接落入 MainWindow 实例（经典 Qt 模式）。
    """

    def __init__(self, base_instance: QMainWindow) -> None:
        super().__init__()
        self._base = base_instance

    def createWidget(self, class_name: str, parent: Any = None, name: str = "") -> Any:
        # 顶层控件（.ui 的 <class> 为 QMainWindow）创建为 base_instance；其余正常创建
        if class_name == "QMainWindow":
            return self._base
        return super().createWidget(class_name, parent, name)


class MainWindow(QMainWindow):
    """ORTPSS 主窗口，使用同一组控件装配普通和预览模式。"""

    # 成果显示信号（跨线程安全：显示回调可能来自线程处理器）
    _display_signal = Signal(object)
    preview_data_directory_requested = Signal()
    workbench_closed = Signal()

    def __init__(
        self,
        log_service: Any | None = None,
        business: Any | None = None,
        input_interactor: Any | None = None,
        output_interactor: Any | None = None,
        display: Any | None = None,
        parent: Any | None = None,
        *,
        mode: str = "normal",
    ) -> None:
        super().__init__(parent)
        self._log_service = log_service
        self._biz = business
        self._ii = input_interactor
        self._oi = output_interactor
        self._display = display
        self._mode = mode
        self._closing = False
        self._model_versions: dict[str, int] = {}
        self._pending_model_draws: dict[str, ModelUpdated] = {}
        self._model_draw_retries: dict[str, tuple[int, int]] = {}
        self._model_draw_retry_limit = 3
        self._model_draw_retry_timer = QTimer(self)
        self._model_draw_retry_timer.setSingleShot(True)
        self._model_draw_retry_timer.setInterval(150)
        self._model_draw_retry_timer.timeout.connect(self._retry_model_draws)
        self._display_lock = RLock()

        # 1. 从 .ui 文件加载界面（self 即 .ui 中的 MainWindow）
        self._load_ui()

        # 2. 从 .ui 中取子控件 / 动作
        self._viewport_container = self.findChild(QWidget, "viewportContainer")
        self._act_import_stl = self.findChild(QAction, "act_import_stl")

        # 3. 注入 3D 视口到 .ui 的视口容器（实时渲染：pyvistaqt QtInteractor）
        self._viewport = ViewportWidget(log_service=log_service)
        if self._viewport_container is not None:
            layout = self._viewport_container.layout()
            if layout is None:
                layout = QVBoxLayout(self._viewport_container)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(self._viewport)

        # 4. 成果显示绑定（跨线程 -> GUI 线程）
        self._display_signal.connect(self._on_display_gui)

        # 5. 文件导入对话框（GUI 层专门负责导入文件窗口，支持多种文件类型）
        self._file_dialog = FileImportDialog(self)

        # 6. 连接动作信号
        self._connect_actions()

        # 7. 资源监控面板（交互层组件，主窗口视图菜单勾选显示；默认隐藏）
        self._resource_panel = ResourceMonitorPanel()
        if self._mode == "normal":
            self._resource_panel.set_request_callback(self._request_resource_snapshot)
        self._resource_dock = QDockWidget("诊断 · 资源监控", self)
        self._resource_dock.setObjectName("resourceMonitorDock")
        self._resource_dock.setWidget(self._resource_panel)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self._resource_dock)
        self._resource_dock.hide()
        self._act_resource_monitor = self.findChild(QAction, "act_resource_monitor")
        if self._act_resource_monitor is not None:
            self._act_resource_monitor.toggled.connect(self._toggle_resource_panel)
            self._resource_dock.visibilityChanged.connect(
                self._sync_resource_action
            )

        # 联动：视口拾取模型 -> 面板选中对应行 + 发起 pca 请求；面板选中行 -> 视口高亮模型；
        # 三维球拖拽（平移 / 旋转）松手 -> model_transform 信号落地
        if self._mode == "normal":
            self._viewport.set_pick_callback(self._on_model_picked)
        self._resource_panel.set_select_callback(self._on_panel_model_selected)
        self._viewport.set_transform_callback(self._on_gizmo_transform)
        self._viewport.set_drag_feedback_callback(
            lambda text: self.statusBar().showMessage(text)
        )
        # Esc（应用级）：拖拽中取消本次拖拽；否则关闭位姿编辑会话对话框
        self._esc_shortcut = QShortcut(QKeySequence(Qt.Key_Escape), self)
        self._esc_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self._esc_shortcut.activated.connect(self._on_escape)

        # 三维球（PCA 可视化）与「编辑 PCA」：视图菜单控制；当前模型块由
        # 主窗口自跟踪（不依赖资源监控面板是否打开）。「编辑 PCA」属于
        # 三维球功能——仅三维球开启时可用。
        self._pca_ball_enabled = False
        self._pca_cache: dict | None = None
        self._pca_request = 0
        self._current_block: str | None = None
        self._pose_dialog: PcaEditDialog | None = None  # 位姿编辑会话（非模态对话框 + 拖拽手柄）
        self._act_pca_ball = self.findChild(QAction, "act_pca_ball")
        if self._act_pca_ball is not None:
            self._act_pca_ball.toggled.connect(self._on_toggle_pca_ball)
        self._act_edit_pca = self.findChild(QAction, "act_edit_pca")
        if self._act_edit_pca is not None:
            self._act_edit_pca.triggered.connect(self._on_edit_pca)
            self._act_edit_pca.setEnabled(False)  # 随三维球开启而可用
        # QUiLoader 不自动挂子菜单：显式把三维球子菜单挂进视图菜单
        menu_view = self.findChild(QMenu, "menuView")
        menu_pca = self.findChild(QMenu, "menuPcaBall")
        if menu_view is not None and menu_pca is not None:
            menu_view.addMenu(menu_pca)

        self.statusBar().showMessage("就绪")
        self._assemble_workbench()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        if hasattr(self, "_model_display"):
            self._model_display.window_shown()
        if self._pending_model_draws:
            for block, result in self._pending_model_draws.items():
                self._model_draw_retries[block] = (result.version, 0)
            self._model_draw_retry_timer.start(0)

    def hideEvent(self, event: Any) -> None:
        if hasattr(self, "_model_display"):
            self._model_display.window_hidden()
        super().hideEvent(event)

    def _retry_model_draws(self) -> None:
        if self._closing:
            return
        for block, result in tuple(self._pending_model_draws.items()):
            if self._pending_model_draws.get(block) is not result:
                continue
            version, count = self._model_draw_retries.get(block, (result.version, 0))
            if version != result.version:
                version, count = result.version, 0
            if count >= self._model_draw_retry_limit:
                continue
            self._model_draw_retries[block] = (version, count + 1)
            self._render_committed_model(
                result, select=self._controller.state.selected_id == f"live:{block}",
            )

    def _assemble_workbench(self) -> None:
        self.setWindowTitle("ORTPSS 涂装修复工作台")
        self.setDockNestingEnabled(True)
        self.setTabPosition(Qt.DockWidgetArea.BottomDockWidgetArea, QTabWidget.TabPosition.North)
        panels = WorkbenchPanels(self)
        self._log_panel = LogPanel(self._log_service, self)
        area = Qt.DockWidgetArea
        self._workbench_docks = {
            "view.project_tree": self._dock("工程资源", "projectTreeDock", panels.project_tree, area.LeftDockWidgetArea),
            "view.properties": self._dock("属性", "propertiesDock", panels.properties, area.RightDockWidgetArea),
            "view.layers": self._dock("图层", "layersDock", panels.layers, area.RightDockWidgetArea),
            "view.path_table": self._dock("路径点表", "pathDock", panels.path_points, area.BottomDockWidgetArea),
            "view.tasks": self._dock("任务", "taskDock", panels.tasks, area.BottomDockWidgetArea),
            "view.logs": self._dock("日志", "logDock", self._log_panel, area.BottomDockWidgetArea),
        }
        path_dock = self._workbench_docks["view.path_table"]
        for dock in (self._workbench_docks["view.tasks"], self._workbench_docks["view.logs"], self._resource_dock):
            self.tabifyDockWidget(path_dock, dock)
        self._resource_dock.hide()
        path_dock.raise_()
        self.resizeDocks(
            [self._workbench_docks["view.project_tree"], self._workbench_docks["view.properties"]],
            [210, 260], Qt.Orientation.Horizontal,
        )
        self.resizeDocks([path_dock], [180], Qt.Orientation.Vertical)

        self._selection_label = QLabel("未选择对象", self)
        self._selection_label.setMaximumWidth(240)
        self.statusBar().addPermanentWidget(self._selection_label)
        if self._mode == "preview":
            badge = QLabel("界面预览 / 样例数据 · 工件坐标（mm）", self)
            badge.setStyleSheet("background: #fff1c2; color: #553604; padding: 6px; font-weight: bold;")
            self._viewport_container.layout().insertWidget(0, badge)
        mode_label = "界面预览 / 样例数据" if self._mode == "preview" else "普通模式"
        self.statusBar().addPermanentWidget(QLabel(mode_label, self))
        self._controller = WorkbenchController(
            self, self._ii, self._viewport, mode=self._mode, tree=panels.project_tree,
            properties=panels.properties, layers=panels.layers, path_points=panels.path_points,
            tasks=panels.tasks, selection_label=self._selection_label, on_live_select=self._set_selection,
            resources=self._resource_panel, on_release=self._remove_released_model,
            pose_context_available=self._pose_context_available,
        )
        self._model_display = WorkbenchModelDisplay(self, self._controller, self._viewport)
        self._action_registry = build_action_registry(self, include_preview=self._mode == "preview")
        self._thickness = None
        if self._mode == "normal" and thickness_enabled():
            thickness_panel = ThicknessPanel(self)
            dock = self._dock("膜厚测量", "thicknessDock", thickness_panel, area.BottomDockWidgetArea)
            self.tabifyDockWidget(path_dock, dock)
            dock.hide()
            self._workbench_docks["view.thickness"] = dock
            self._thickness = WorkbenchThickness(self, self._controller, self._viewport, thickness_panel, dock)
            self._controller.availability_changed.connect(self._thickness.sync)
            self._thickness.sync()
        self._connect_workbench_actions()
        self._history_shortcuts = []
        if self._mode == "normal":
            for key, direction in (("Ctrl+Z", "undo"), ("Ctrl+Y", "redo"), ("Ctrl+Shift+Z", "redo")):
                shortcut = QShortcut(QKeySequence(key), self)
                shortcut.setAutoRepeat(False)
                shortcut.activated.connect(lambda direction=direction: self._move_workbench_history(direction))
                self._history_shortcuts.append(shortcut)
            undo_session = self._controller._undo_session
            self._viewport.camera_interaction_started.connect(lambda label: undo_session.begin_camera(label, self._viewport))
            self._viewport.camera_interaction_finished.connect(lambda: undo_session.end_camera(self._viewport))
            self._viewport.camera_interaction_cancelled.connect(
                lambda: undo_session.end_camera(self._viewport, cancelled=True),
            )
        actions = self._action_registry.actions
        self._resource_panel.set_release_action(actions["resource.release"])
        panels.tasks.set_cancel_action(actions["task.cancel"])
        panels.tasks.set_rerun_action(actions["task.rerun"])
        self._controller.availability_changed.connect(self._sync_operation_actions)
        QApplication.instance().focusChanged.connect(self._on_shortcut_focus_changed)
        self._resource_dock.visibilityChanged.connect(self._sync_operation_actions)
        self._sync_operation_actions()
        self._settings = QSettings("ORTPSS", f"workbench-{self._mode}")
        self._default_layout = self.saveState(1)
        if geometry := self._settings.value("geometry"):
            self.restoreGeometry(geometry)
        if layout := self._settings.value("layout"):
            self.restoreState(layout, 1)
        if self._mode == "preview":
            self._resource_dock.hide()
        if self._display is not None:
            self._display.set_sink(self._forward_display)
        self._controller.start()

    def _dock(self, title, object_name, widget, area) -> QDockWidget:
        dock = QDockWidget(title, self)
        dock.setObjectName(object_name)
        dock.setWidget(widget)
        self.addDockWidget(area, dock)
        return dock

    def _connect_workbench_actions(self) -> None:
        menus = {title: self.findChild(QMenu, name) for title, name in MENU_OBJECT_NAMES.items()}
        self._action_registry.add_to_menus({title: menu for title, menu in menus.items() if menu})
        toolbar = self.findChild(QToolBar, "workbenchToolBar")
        self._action_registry.add_to_toolbar(toolbar)
        for spec in self._action_registry.specs:
            action_id = spec.action_id
            action = self._action_registry.actions[action_id]
            if action_id in {THICKNESS_IMPORT, THICKNESS_GENERATE, "view.thickness"} and self._thickness is None:
                action.setEnabled(False)
                action.setVisible(False)
                continue
            if action_id in {"import.workpiece", "view.resource_monitor", "view.pca_ball", "view.edit_pca"}:
                if self._mode == "preview":
                    action.setEnabled(False)
                    action.setStatusTip("界面预览不使用真实 STL、PCA 或资源监控")
                continue
            if action_id == "preview.data_directory":
                action.triggered.connect(lambda _checked=False: self.preview_data_directory_requested.emit())
            elif action_id == THICKNESS_IMPORT:
                action.triggered.connect(self._thickness.open_import)
            elif action_id == THICKNESS_GENERATE:
                action.triggered.connect(self._thickness.open_generate)
            elif action_id == "preview.close":
                action.triggered.connect(self.close)
            elif action_id in self._workbench_docks:
                self._connect_dock_toggle(action, self._workbench_docks[action_id])
            elif action_id == "view.reset_layout":
                action.triggered.connect(lambda: self.restoreState(self._default_layout, 1))
            elif action_id == "app.exit":
                action.triggered.connect(self.close)
            else:
                action.triggered.connect(
                    lambda _checked=False, aid=action_id, text=spec.text: self._controller.dispatch(aid, text)
                )
        if self._mode != "preview" and (preview_menu := menus["预览"]) is not None:
            self.menuBar().removeAction(preview_menu.menuAction())

    @staticmethod
    def _connect_dock_toggle(action: QAction, dock: QDockWidget) -> None:
        action.setCheckable(True)
        action.setChecked(not dock.isHidden())

        def show_panel(checked: bool) -> None:
            dock.setVisible(checked)
            if checked:
                dock.raise_()

        action.triggered.connect(show_panel)
        dock.visibilityChanged.connect(lambda _visible: action.setChecked(not dock.isHidden()))

    def _forward_display(self, content: Any) -> None:
        with self._display_lock:
            if not self._closing:
                self._display_signal.emit(content)

    def closeEvent(self, event: Any) -> None:
        if not self._closing and self.isVisible() and not self._controller.confirm_model_history_close():
            event.ignore()
            return
        if self._thickness is not None:
            self._thickness.close()
        self._model_display.close()
        self._controller._undo_session.close()
        with self._display_lock:
            self._closing = True
        if self._display is not None:
            self._display.set_sink(None)
        self._settings.setValue("geometry", self.saveGeometry())
        self._settings.setValue("layout", self.saveState(1))
        self._log_panel.detach()
        self._resource_panel.stop()
        self._controller.close_projection()
        if self._pose_dialog is not None:
            self._pose_dialog.close()
        self._viewport.close()
        self._model_draw_retry_timer.stop()
        self._model_draw_retries.clear()
        self._pending_model_draws.clear()
        super().closeEvent(event)
        if event.isAccepted():
            self.workbench_closed.emit()

    def reload_preview(self) -> None:
        """Reload the sample scene in a preview workbench."""
        self._controller.load_preview("sample")

    # ------------------------------------------------------------------
    # 资源监控面板（视图菜单勾选显示；快照经成果通路回传后转发）
    # ------------------------------------------------------------------

    def _request_resource_snapshot(self) -> bool:
        """面板周期请求：经输入交互器 -> 节流 -> 业务层 -> 服务层快照。"""
        if self._ii is None:
            return False
        return self._ii.handle_resource_monitor()

    def _sync_operation_actions(self, _visible=None) -> None:
        actions = self._action_registry.actions
        actions["task.cancel"].setEnabled(self._controller.can_cancel_task())
        actions["task.rerun"].setEnabled(self._controller.can_rerun_task())
        actions["resource.release"].setEnabled(self._controller.can_release_resource())
        actions["resource.remove"].setEnabled(self._controller.can_remove_model())
        actions[DEFECT_PROJECT_ACTION].setEnabled(self._controller.projection_available(DEFECT_PROJECT_ACTION))
        self._sync_pose_actions()

    def _sync_pose_actions(self) -> None:
        for action_id in POSE_HISTORY_ACTIONS:
            self._action_registry.actions[action_id].setEnabled(self._controller.can_change_pose(action_id))
        history = self._controller._undo_session.history
        available = self._mode == "normal" and self._pose_context_available()
        for direction, verb, key in (("undo", "撤销", "Ctrl+Z"), ("redo", "重做", "Ctrl+Y")):
            action = self._action_registry.actions[f"history.{direction}"]
            record = history.next_record(direction)
            reason = history.reason(direction)
            action.setText(f"{verb} {record.label}\t{key}" if record else f"{verb}\t{key}")
            action.setEnabled(available and reason is None)
            action.setStatusTip(reason or f"{verb}工作台操作")
        for shortcut in self._history_shortcuts:
            shortcut.setEnabled(available)

    def _move_workbench_history(self, direction: str) -> None:
        if self._pose_context_available() and QApplication.activeModalWidget() is None:
            self._viewport.finish_camera_wheel()
            self._controller._undo_session.move(direction)

    def _on_shortcut_focus_changed(self, _previous, _current) -> None:
        if not self._closing:
            self._sync_pose_actions()

    def _pose_context_available(self) -> bool:
        focus = QApplication.focusWidget()
        editing_text = isinstance(focus, (QLineEdit, QAbstractSpinBox, QTextEdit, QPlainTextEdit))
        if editing_text and not focus.isReadOnly():
            return False
        return (self._pose_dialog is None and not self._viewport.is_dragging()
                and not self._viewport.camera_drag_active()
                and self._controller._opacity_gesture is None)

    def _remove_released_model(self, block: str, *, retained_version=None) -> None:
        if self._thickness is not None:
            self._thickness.remove(block, retain=retained_version is not None)
        self._model_display.discard(block, version=retained_version)
        if retained_version is None:
            self._model_versions.pop(block, None)
        else:
            self._model_versions[block] = retained_version
        self._pending_model_draws.pop(block, None)
        self._model_draw_retries.pop(block, None)
        if self._current_block == block:
            self._set_selection(None)
        self._viewport.remove_model_block(block)
        self._viewport.render()

    def _toggle_resource_panel(self, checked: bool) -> None:
        """按钮切换：显示 / 隐藏资源监控面板。"""
        self._resource_dock.setVisible(checked)
        if checked:
            self._resource_dock.raise_()

    def _sync_resource_action(self, _visible: bool) -> None:
        """停靠可见性变化（如用户关闭停靠）同步按钮勾选态。"""
        if self._act_resource_monitor is not None:
            with QSignalBlocker(self._act_resource_monitor):
                self._act_resource_monitor.setChecked(not self._resource_dock.isHidden())

    # ------------------------------------------------------------------
    # 联动：视口拾取 <-> 面板选中（身份 = source 文件名）
    # ------------------------------------------------------------------

    def _on_model_picked(self, source: str, block: str | None = None) -> None:
        """3D 视口拾取模型：统一选中入口（面板行同步 + 包围盒 + 三维球跟随）。"""
        if block is None and self._controller.select_projection_annotation(source):
            return
        self._controller.select_user_model(source, block)
        self.statusBar().showMessage(f"已选中模型: {source}", 2000)

    def _on_panel_model_selected(
        self, filename: str | None, block_name: str | None = None
    ) -> None:
        """面板选中行变化：统一选中入口（视口包围盒 + 当前块 + 三维球跟随）。"""
        selected = self._resource_panel.selected_resource()
        if selected and selected.get("retained"):
            return
        self._controller.select_user_model(filename, block_name)

    def _set_selection(self, source: str | None, block: str | None = None) -> None:
        """统一选中入口：视口包围盒高亮 + 面板行同步 + 当前块跟踪 + 三维球跟随。

        3D 视口可同时存在多个模型（每个导入文件独立渲染、独立内存块），
        「选中」决定包围盒归属与三维球 / 编辑 PCA 的目标块。面板行已处于
        选中态时跳过重选，避免视口 <-> 面板联动回调往复；三维球拖拽进行中
        跳过 pca 请求（回传重建会杀死拖拽，松手落地后自动刷新）。
        """
        if source and not block:
            block = self._viewport.model_block(source)
        has_model = bool(block and self._viewport.has_model(block))
        active_block = block if has_model else None
        if active_block != self._current_block:
            if self._pose_dialog is not None:
                self._pose_dialog.close()
            self._pca_cache = None
            self._pca_request += 1
            self._viewport.remove_pca_ball()
        self._current_block = active_block
        if hasattr(self, "_controller"):
            if source and block and not has_model:
                self._controller.record_live_resource(source, block)
            self._controller.select_live_model(block if source else None)
        self._viewport.set_selected_model(block or source)
        if self._resource_panel.selected_block() != block:
            self._resource_panel.select_block(block)
        if has_model and self._pca_ball_enabled and not self._viewport.is_dragging():
            self._request_pca()

    # ------------------------------------------------------------------
    # 三维球（PCA 可视化）：视图菜单勾选；pca 经 display 信号从内存读取
    # ------------------------------------------------------------------

    def _on_toggle_pca_ball(self, checked: bool) -> None:
        """视图菜单「三维球」勾选：开启绘制 / 移除三维球（不依赖资源监控面板）。

        「编辑 PCA」属于三维球功能，随勾选启用 / 置灰。
        """
        self._pca_ball_enabled = checked
        if self._act_edit_pca is not None:
            self._act_edit_pca.setEnabled(checked)
        if checked:
            self.statusBar().showMessage(
                "三维球显示在视口左下角。点击「编辑 PCA」后可拖动手柄", 6000
            )
            self._request_pca()
        else:
            self._viewport.remove_pca_ball()

    def _request_pca(self, block_name: str | None = None) -> None:
        """发起 pca 读取请求（display 信号，非阻塞；结果沿成果通路回传）。

        块名缺省时按主窗口跟踪的当前模型块；未选中模型时不发请求。
        """
        block = block_name or self._current_block
        if block is None:
            self.statusBar().showMessage("请先导入模型", 3000)
            return
        if self._ii is not None:
            self._pca_request += 1
            self._ii.handle_display(block, "pca", pca_request=self._pca_request)

    def _on_edit_pca(self) -> None:
        """编辑 PCA：打开位姿编辑会话（数值对话框 + 三维球拖拽手柄，二合一）。

        非模态对话框打开期间可拖动左下角三维球（拖箭头或中心球平移、拖圆环旋转），
        数值编辑与拖拽编辑共用同一条 model_transform 落地管道；
        拖拽落地重渲染后对话框预填值实时刷新。关闭对话框 / Esc 退出会话。
        """
        if self._pose_dialog is not None:
            self._pose_dialog.raise_()  # 已在编辑会话中：前置对话框即可
            return
        pca = self._pca_cache
        if not pca:
            self._request_pca()
            self.statusBar().showMessage("编辑 PCA：正在读取 PCA，请稍候再试", 3000)
            return
        block = self._current_block
        if block is None:
            self.statusBar().showMessage("编辑 PCA：请先选择模型", 3000)
            return
        dialog = PcaEditDialog(pca, parent=self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.accepted.connect(self._on_pose_dialog_applied)
        dialog.finished.connect(self._on_pose_dialog_finished)
        self._pose_dialog = dialog
        self._sync_operation_actions()
        self._viewport.set_pose_edit_active(True)
        dialog.show()
        self.statusBar().showMessage(
            "位姿编辑中：拖动左下角的箭头或中心球平移，拖动圆环旋转。也可在对话框中输入数值",
            8000,
        )

    def _on_pose_dialog_applied(self) -> None:
        """对话框确认：数值推导 4x4 矩阵，经 model_transform 落地（与拖拽同管道）。"""
        dialog = self._pose_dialog
        if dialog is None:
            return
        matrix = dialog.transform()
        if matrix is None:
            self.statusBar().showMessage("编辑 PCA：目标值非法", 3000)
            return
        self._apply_model_transform(matrix)

    def _on_escape(self) -> None:
        """Esc（应用级）：拖拽中取消本次拖拽；否则关闭位姿编辑对话框。"""
        self._viewport.cancel_click_selection()
        if self._viewport.cancel_drag():
            return
        if self._viewport.cancel_camera_interaction():
            return
        if self._controller._layers.cancel_opacity_gesture() or self._controller._tree.cancel_filter():
            return
        projection = self._controller._projection_dialog
        if projection is not None and projection.isActiveWindow() and projection.cancel_input_edit():
            return
        if self._pose_dialog is not None:
            self._pose_dialog.close()

    def _on_pose_dialog_finished(self, _result: int) -> None:
        """对话框关闭（确认 / 取消 / Esc）：结束位姿编辑会话。"""
        self._pose_dialog = None
        self._sync_operation_actions()
        self._viewport.set_pose_edit_active(False)
        self.statusBar().showMessage("位姿编辑已结束", 3000)

    def _apply_model_transform(self, matrix: list[float]) -> None:
        """统一落地入口：经 model_transform 信号分层应用 4x4 矩阵。"""
        block = self._current_block
        if block is None:
            self.statusBar().showMessage("请先导入模型", 3000)
            return
        self._controller.submit("model.transform", {"block": block, "matrix": matrix})

    def _on_gizmo_transform(self, matrix: list[float]) -> None:
        """三维球拖拽落地：以累积 4x4 矩阵经 model_transform 信号分层应用。

        服务层单任务读-变-写（位姿固化进顶点 + 重算 PCA）后经成果通路
        重渲染，actor 重建、三维球按新 pca 重绘；期间视口保持拖拽预览位姿。
        """
        self._apply_model_transform(matrix)

    def _draw_pca_ball(self, pca: dict) -> None:
        """依据 pca（质心 / 主轴 / 方差）绘制三维球。"""
        self._viewport.draw_pca_ball(pca)
        self.statusBar().showMessage("三维球已更新", 2000)

    @property
    def resource_panel(self) -> ResourceMonitorPanel | None:
        """资源监控面板（快照经成果通路回传后由主窗口转发）。"""
        return self._resource_panel

    # ------------------------------------------------------------------
    # .ui 加载
    # ------------------------------------------------------------------

    def _load_ui(self) -> None:
        """从 .ui 文件加载界面到当前实例。"""
        loader = _UiLoader(self)
        file = QFile(str(_UI_PATH))
        if not file.open(QFile.OpenModeFlag.ReadOnly):
            raise RuntimeError(f"无法打开 UI 文件: {_UI_PATH}")
        try:
            loaded = loader.load(file)
            if loaded is not self:
                raise RuntimeError(f"加载 UI 文件失败（未落入当前实例）: {_UI_PATH}")
        finally:
            file.close()

    # ------------------------------------------------------------------
    # 动作连接
    # ------------------------------------------------------------------

    def _connect_actions(self) -> None:
        """将 .ui 中的动作连接到交互层逻辑。"""
        self._act_import_stl.triggered.connect(self._on_import_stl)

    # ------------------------------------------------------------------
    # 功能：导入 STL
    # ------------------------------------------------------------------

    def _on_import_stl(self) -> None:
        """导入 STL 模型文件（经工作台命令进入业务层）。"""
        paths = self._file_dialog.get_open_paths(kind="stl", title="导入 STL 模型（可多选）")
        if not paths:
            return
        task_dock = self._workbench_docks.get("view.tasks")
        if task_dock is not None:
            task_dock.show()
            task_dock.raise_()
        self._controller.import_workpieces(paths)

    # ------------------------------------------------------------------
    # 成果显示（跨线程 -> GUI 线程）
    # ------------------------------------------------------------------

    def _log_exception(self, message: str, exc: Exception) -> None:
        """记录异常到日志服务（若可用）。"""
        if self._log_service is not None:
            self._log_service.error(message, error=str(exc))

    @Slot(object)
    def _on_display_gui(self, content: Any) -> None:
        if self._closing:
            return
        if isinstance(content, CommandReply) and content.action_id == MODEL_DISPLAY_CONTROL:
            self._model_display.handle_reply(content)
            return
        if isinstance(content, ModelDisplayNotice):
            self._model_display.accept(content)
            return
        if (isinstance(content, TaskEvent)
                and content.status in {"failed", "cancelled"}
                and content.diagnostics.get("action_id") == "model.transform"):
            block = content.diagnostics.get("block")
            if isinstance(block, str):
                self._viewport.restore_committed_transform(block)
                if block == self._current_block and self._pca_cache is not None and self._pose_dialog is not None:
                    self._pose_dialog.update_pca(self._pca_cache)
        thickness = getattr(self, "_thickness", None)
        if thickness is not None and thickness.handle_result(content):
            return
        if self._closing or self._controller.handle_result(content):
            return
        if self._mode != "normal":
            return
        if isinstance(content, PcaUpdated):
            if content.block != self._current_block or content.request != self._pca_request:
                return
            if content.version is not None and content.version < self._model_versions.get(content.block, -1):
                return
            self._pca_cache = content.pca
            if content.pca is None:
                self._viewport.remove_pca_ball()
            else:
                if self._pose_dialog is not None:
                    self._pose_dialog.update_pca(content.pca)
                if self._pca_ball_enabled:
                    self._draw_pca_ball(content.pca)
            return
        if isinstance(content, ModelUpdated):
            self._display_model(content)
            return
        # Unknown results are diagnostic text, never guessed into geometry/PCA.
        self.statusBar().showMessage(f"成果: {content}", 3000)

    def _display_model(self, result: ModelUpdated) -> None:
        if result.display_identity is not None:
            self._model_display.receive_geometry(result)
            return
        if self._model_display.supersedes_legacy(result.block, result.version):
            return
        identity = result.block, result.workpiece_frame_id
        if identity in self._controller._discarded_frames:
            return
        minimum = self._model_versions.get(result.block, -1)
        models = self._controller._undo_session.models
        retained = models.retained.get(identity)
        confirmed = models.presentations.get(identity) == result.version
        in_flight = models.preserves_frame(result.block)
        entity = self._controller.state.entities.get(f"live:{result.block}", {})
        if (identity in self._controller._saved_visibility and entity.get("workpiece_frame_id") != identity[1]
                and not in_flight and not confirmed):
            return
        if result.version < minimum:
            fresh_import = (models.has_retained(result.block) and retained is None
                            and result.block in self._controller._undo_session._imports_by_block)
            if not (fresh_import or confirmed or (retained and in_flight and result.version > retained[2])):
                return
        if retained and result.version <= retained[2]:
            return
        if result.version > minimum:
            self._model_display.discard(result.block, version=result.version - 1)
        previous = self._pending_model_draws.get(result.block)
        if previous is None or result.version > previous.version:
            self._model_draw_retries[result.block] = (result.version, 0)
        self._model_versions[result.block] = result.version
        self._pending_model_draws[result.block] = result
        self._controller.record_live_model(result.source, result.block)
        if result.workpiece_frame_id is not None:
            self._controller.record_projection_target(
                result.block, result.source, result.version, result.workpiece_frame_id, result.source_path,
            )
        if result.restoring_pose:
            select = self._controller.state.selected_id == f"live:{result.block}"
            fit = False
        else:
            select, fit = self._controller._undo_session.import_presentation(result.block)
        self._render_committed_model(result, select=select, fit=fit)
        models.presentations.pop(identity, None)
        models.model_presented((f"live:{result.block}", result.workpiece_frame_id))

    def _install_model_geometry(self, result: ModelUpdated, *, fit: bool) -> int:
        import pyvista as pv
        import trimesh

        mesh = result.mesh
        started = perf_counter_ns()
        if isinstance(mesh, trimesh.Trimesh):
            mesh = pv.PolyData.from_regular_faces(mesh.vertices, mesh.faces)
        if not isinstance(mesh, pv.DataSet):
            raise TypeError("unsupported model geometry")
        if result.reservation_id is not None and self._log_service is not None:
            self._log_service.info("model_display_conversion", block=result.block, version=result.version,
                                   reservation_id=result.reservation_id, start_ns=started, end_ns=perf_counter_ns())
        managed = {"model_identity": result.display_identity, "reservation_id": result.reservation_id}
        actor = self._viewport.add_mesh(
            mesh, source=result.source, block=result.block,
            name=f"model_{result.block}", reset_camera=fit and not self._viewport.has_model(result.block),
            **(managed if result.display_identity is not None else {}),
        )
        if actor is None:
            raise RuntimeError("视口尚未就绪")
        entity = self._controller.state.entities.get(f"live:{result.block}", {})
        self._viewport.set_model_visible(result.block, entity.get("visible", True))
        if self._thickness is not None:
            self._thickness.geometry_ready(result)
        return mesh.n_cells

    def _render_committed_model(self, result: ModelUpdated, *, select: bool, fit: bool = False) -> None:
        """Draw via the legacy workbench display path."""
        try:
            cells = self._install_model_geometry(result, fit=fit)
        except Exception as exc:
            self._viewport.remove_model_block(result.block)
            if select:
                self._set_selection(result.source, result.block)
            self._log_exception("渲染成果失败", exc)
            self.statusBar().showMessage(f"渲染成果失败: {exc}", 5000)
            version, count = self._model_draw_retries.get(result.block, (result.version, 0))
            if version != result.version:
                version, count = result.version, 0
            if self.isVisible() and count < self._model_draw_retry_limit:
                self._model_draw_retries[result.block] = (version, count)
                if not self._model_draw_retry_timer.isActive():
                    self._model_draw_retry_timer.start(150)
            return

        self._pending_model_draws.pop(result.block, None)
        self._model_draw_retries.pop(result.block, None)
        if select:
            self._set_selection(result.source, result.block)
        self._viewport.render()
        self._log_model_ready(result.block, result.version, cells)

    def _log_model_ready(self, block, version, cells, **details):
        if self._log_service is not None:
            self._log_service.info(
                "model_viewport_ready", block=block, version=version, rendered_cells=cells, **details,
            )
