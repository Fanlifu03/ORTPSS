"""装配工作台、停靠布局、旧 STL/PCA 通路和窗口生命周期。"""

from __future__ import annotations

from pathlib import Path
from threading import RLock
from typing import Any

from PySide6.QtCore import QFile, QSettings, QSignalBlocker, Qt, Signal, Slot
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import (
    QDockWidget,
    QLabel,
    QMainWindow,
    QMenu,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from .actions import ACTION_SPECS, MENU_OBJECT_NAMES, build_action_registry
from .file_import_dialog import FileImportDialog
from .log_panel import LogPanel
from .panels.workbench_panels import WorkbenchPanels
from .pca_edit_dialog import PcaEditDialog
from .resource_monitor_panel import ResourceMonitorPanel
from .viewport_widget import ViewportWidget
from .workbench_controller import WorkbenchController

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

    def __init__(
        self,
        log_service: Any | None = None,
        business: Any | None = None,
        input_interactor: Any | None = None,
        output_interactor: Any | None = None,
        display: Any | None = None,
        file_handler: Any | None = None,
        viewport_interaction: Any | None = None,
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
        self._fh = file_handler
        self._vi = viewport_interaction
        self._mode = mode
        self._closing = False
        self._display_lock = RLock()

        # 1. 从 .ui 文件加载界面（self 即 .ui 中的 MainWindow）
        self._load_ui()

        # 2. 从 .ui 中取子控件 / 动作
        self._viewport_container = self.findChild(QWidget, "viewportContainer")
        self._act_import_stl = self.findChild(QAction, "act_import_stl")

        # 3. 注入 3D 视口到 .ui 的视口容器（实时渲染：pyvistaqt QtInteractor）
        self._viewport = ViewportWidget(viewport_interaction=viewport_interaction)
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
        self._resource_panel.set_request_callback(self._request_resource_snapshot)
        self._resource_dock = QDockWidget("资源监控（动态内存）", self)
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
        if self._mode == "normal":
            self.statusBar().addPermanentWidget(QLabel("新增业务功能待接入", self))
        self._controller = WorkbenchController(
            self, self._ii, self._viewport, mode=self._mode, tree=panels.project_tree,
            properties=panels.properties, layers=panels.layers, path_points=panels.path_points,
            tasks=panels.tasks, selection_label=self._selection_label, on_live_select=self._set_selection,
        )
        self._action_registry = build_action_registry(self)
        self._connect_workbench_actions()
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
        for spec in ACTION_SPECS:
            action_id = spec.action_id
            action = self._action_registry.actions[action_id]
            if spec.route == "legacy":
                if self._mode == "preview":
                    action.setEnabled(False)
                    action.setStatusTip("界面预览不使用真实 STL、PCA 或资源监控")
                continue
            if action_id in self._workbench_docks:
                self._connect_dock_toggle(action, self._workbench_docks[action_id])
            elif action_id == "view.reset_layout":
                action.triggered.connect(lambda: self.restoreState(self._default_layout, 1))
            elif action_id == "app.exit":
                action.triggered.connect(self.close)
            else:
                action.triggered.connect(
                    lambda _checked=False, aid=action_id, text=spec.text: self._controller.dispatch(aid, text)
                )
            if action_id.startswith("preview."):
                action.setVisible(self._mode == "preview")
        if menus["预览"] is not None:
            menus["预览"].menuAction().setVisible(self._mode == "preview")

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
        with self._display_lock:
            self._closing = True
        if self._display is not None:
            self._display.set_sink(None)
        self._settings.setValue("geometry", self.saveGeometry())
        self._settings.setValue("layout", self.saveState(1))
        self._log_panel.detach()
        self._resource_panel.stop()
        if self._pose_dialog is not None:
            self._pose_dialog.close()
        self._viewport.close()
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # 资源监控面板（视图菜单勾选显示；快照经成果通路回传后转发）
    # ------------------------------------------------------------------

    def _request_resource_snapshot(self) -> bool:
        """面板周期请求：经输入交互器 -> 节流 -> 业务层 -> 服务层快照。"""
        if self._ii is None:
            return False
        return self._ii.handle_resource_monitor()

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
        self._set_selection(source, block)
        self.statusBar().showMessage(f"已选中模型: {source}", 2000)

    def _on_panel_model_selected(
        self, filename: str | None, block_name: str | None = None
    ) -> None:
        """面板选中行变化：统一选中入口（视口包围盒 + 当前块 + 三维球跟随）。"""
        self._set_selection(filename, block_name)

    def _set_selection(self, source: str | None, block: str | None = None) -> None:
        """统一选中入口：视口包围盒高亮 + 面板行同步 + 当前块跟踪 + 三维球跟随。

        3D 视口可同时存在多个模型（每个导入文件独立渲染、独立内存块），
        「选中」决定包围盒归属与三维球 / 编辑 PCA 的目标块。面板行已处于
        选中态时跳过重选，避免视口 <-> 面板联动回调往复；三维球拖拽进行中
        跳过 pca 请求（回传重建会杀死拖拽，松手落地后自动刷新）。
        """
        if source and not block:
            block = self._viewport.model_block(source)
        if block:
            self._current_block = block
        if hasattr(self, "_controller"):
            self._controller.select_live_model(block if source else None)
        self._viewport.set_selected_model(source)
        if source is not None and self._resource_panel.selected_filename() != source:
            self._resource_panel.select_model_by_name(source)
        if source is not None and self._pca_ball_enabled and not self._viewport.is_dragging():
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
                "三维球已开启：点击「编辑 PCA」进入位姿编辑（可拖动球体 / 箭头）", 6000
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
            self._ii.handle_display(block, "pca")

    def _on_edit_pca(self) -> None:
        """编辑 PCA：打开位姿编辑会话（数值对话框 + 三维球拖拽手柄，二合一）。

        非模态对话框打开期间三维球可拖拽（拖球体平移 / 拖箭头旋转），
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
        self._viewport.set_pose_edit_active(True)
        dialog.show()
        self.statusBar().showMessage(
            "位姿编辑中：拖动三维球球体平移 / 拖动箭头旋转，或在对话框中数值编辑；Esc 退出",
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
        if self._viewport.cancel_drag():
            return
        if self._pose_dialog is not None:
            self._pose_dialog.close()

    def _on_pose_dialog_finished(self, _result: int) -> None:
        """对话框关闭（确认 / 取消 / Esc）：结束位姿编辑会话。"""
        self._pose_dialog = None
        self._viewport.set_pose_edit_active(False)
        self.statusBar().showMessage("位姿编辑已结束", 3000)

    def _apply_model_transform(self, matrix: list[float]) -> None:
        """统一落地入口：经 model_transform 信号分层应用 4x4 矩阵。"""
        block = self._current_block
        if block is None:
            self.statusBar().showMessage("请先导入模型", 3000)
            return
        if self._ii is not None:
            self._ii.handle_model_transform(block, matrix)
            self.statusBar().showMessage("位姿应用中…（服务层落地后自动重渲染）", 4000)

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
        """导入 STL 模型文件（经交互层 FileHandler 进入业务层）。"""
        path = self._file_dialog.get_open_path(kind="stl", title="导入 STL 模型")
        if not path:
            return
        ok = self._fh.open_file(path, file_type="stl") if self._fh is not None else False
        self.statusBar().showMessage(
            f"导入 STL: {path}（{'请求已提交' if ok else '提交失败'}）",
            4000,
        )

    # ------------------------------------------------------------------
    # 成果显示（跨线程 -> GUI 线程）
    # ------------------------------------------------------------------

    def _log_exception(self, message: str, exc: Exception) -> None:
        """记录异常到日志服务（若可用）。"""
        if self._log_service is not None:
            self._log_service.error(message, error=str(exc))

    @Slot(object)
    def _on_display_gui(self, content: Any) -> None:
        if self._closing or self._controller.handle_result(content):
            return
        if self._mode == "normal":
            self._handle_legacy_result(content)

    def _handle_legacy_result(self, content: Any) -> None:
        """GUI 线程内处理成果显示：网格渲染到视口，否则状态栏提示。

        服务层以 trimesh 解析并存储 STL 模型，此处兼容两种网格：
        - pyvista DataSet：直接渲染；
        - trimesh.Trimesh：转换为 pyvista PolyData 后渲染。
        多模型共存：按块命名 actor（同文件重导入原地替换，异文件并存），
        mesh.metadata 携带 source / block（联动身份）。
        资源监控快照（list[dict]）转发给资源监控面板；
        pca dict（三维球 display 信号回传）缓存并绘制三维球。
        """
        # pca dict（三维球 display 信号回传）→ 缓存 + 绘制三维球
        if (
            isinstance(content, dict)
            and "axes" in content
            and "center" in content
        ):
            self._pca_cache = content
            if self._pose_dialog is not None:
                self._pose_dialog.update_pca(content)  # 编辑会话中：预填值实时刷新
            if self._pca_ball_enabled:
                self._draw_pca_ball(content)
            return
        # 资源监控快照（resource_monitor 信号 -> 成果通路回传）转发面板
        if (
            isinstance(content, list)
            and content
            and isinstance(content[0], dict)
            and "block" in content[0]
        ):
            self._resource_panel.update_snapshot(content)
            self.statusBar().showMessage("资源监控快照已更新", 2000)
            return
        try:
            import numpy as np
            import pyvista as pv

            if self._viewport.plotter is None:
                self.statusBar().showMessage(f"成果: {content}", 3000)
                return
            render_mesh = content
            render_source = None
            render_block = None
            if not isinstance(content, pv.DataSet):
                # trimesh 网格 -> pyvista PolyData（面片需带顶点数前缀）
                import trimesh

                if not isinstance(content, trimesh.Trimesh):
                    self.statusBar().showMessage(f"成果: {content}", 3000)
                    return
                render_source = content.metadata.get("source")  # 模型身份（联动）
                render_block = content.metadata.get("block")  # 所属块（pca / 编辑定位）
                faces = np.hstack(
                    [
                        np.full((len(content.faces), 1), 3, dtype=np.int64),
                        content.faces,
                    ]
                )
                render_mesh = pv.PolyData(content.vertices, faces.ravel())
            # 按块命名 actor：同文件重导入原地替换，不同文件多模型并存；
            # 相机仅在模型首次出现时重置（位姿落地重渲染不打断当前视角）
            is_new_model = render_source is not None and not self._viewport.has_model(
                render_source
            )
            self._viewport.add_mesh(
                render_mesh,
                source=render_source,
                block=render_block,
                name=f"model_{render_block}" if render_block else "result",
                reset_camera=is_new_model,
            )
            self._viewport.render()
            if render_source and render_block:
                self._controller.record_live_model(render_source, render_block)
            # 新导入模型自动成为当前选中（先选择再显示的默认归属）
            self._set_selection(render_source, render_block)
            self.statusBar().showMessage("已渲染成果到 3D 视口", 3000)
            return
        except Exception as exc:  # noqa: BLE001
            self._log_exception("渲染成果失败", exc)
        self.statusBar().showMessage(f"成果: {content}", 3000)
