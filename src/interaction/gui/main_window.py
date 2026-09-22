"""主窗口 (MainWindow)。

ORTPSS GUI 主窗口（基于 PySide6，界面由 Qt Designer 的 .ui 文件定义）：
- 界面布局来自 `interaction/gui/main_window.ui`（运行时经 QUiLoader 加载）
- 界面仅保留「导入 STL」功能：文件菜单动作、3D 视口容器、状态栏
- 主窗口类负责：注入 3D 视口、连接「导入 STL」动作信号

交互方式：
- 导入 STL -> 交互层 FileHandler -> 业务层（3D 视口显示）
- 成果显示 -> 交互层 Display -> 视口（跨线程经 Qt 信号）
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QFile, Signal
from PySide6.QtGui import QAction
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import (
    QDockWidget,
    QMainWindow,
    QVBoxLayout,
    QWidget,
)

from .file_import_dialog import FileImportDialog
from .pca_edit_dialog import PcaEditDialog
from .resource_monitor_panel import ResourceMonitorPanel
from .viewport_widget import ViewportWidget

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
    """ORTPSS 主窗口（界面来自 .ui 文件，仅保留「导入 STL」功能）。"""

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
    ) -> None:
        super().__init__(parent)
        self._log_service = log_service
        self._biz = business
        self._ii = input_interactor
        self._oi = output_interactor
        self._display = display
        self._fh = file_handler
        self._vi = viewport_interaction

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
        if display is not None:
            display.set_sink(self._display_signal.emit)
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
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self._resource_dock)
        self._resource_dock.hide()
        self._act_resource_monitor = self.findChild(QAction, "act_resource_monitor")
        if self._act_resource_monitor is not None:
            self._act_resource_monitor.toggled.connect(self._toggle_resource_panel)
            self._resource_dock.visibilityChanged.connect(
                self._sync_resource_action
            )

        # 联动：视口拾取模型 -> 面板选中对应行 + 发起 pca 请求；面板选中行 -> 视口高亮模型
        self._viewport.set_pick_callback(self._on_model_picked)
        self._resource_panel.set_select_callback(self._on_panel_model_selected)

        # 三位球（PCA 可视化）与「编辑 PCA」：视图菜单控制；当前模型块由
        # 主窗口自跟踪（不依赖资源监控面板是否打开）
        self._pca_ball_enabled = False
        self._pca_cache: dict | None = None
        self._current_block: str | None = None
        self._act_pca_ball = self.findChild(QAction, "act_pca_ball")
        if self._act_pca_ball is not None:
            self._act_pca_ball.toggled.connect(self._on_toggle_pca_ball)
        self._act_edit_pca = self.findChild(QAction, "act_edit_pca")
        if self._act_edit_pca is not None:
            self._act_edit_pca.triggered.connect(self._on_edit_pca)

        # 8. 状态栏提示就绪（基础场景由 ViewportWidget 自动添加）
        self.statusBar().showMessage("就绪")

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

    def _sync_resource_action(self, visible: bool) -> None:
        """停靠可见性变化（如用户关闭停靠）同步按钮勾选态。"""
        if self._act_resource_monitor is not None:
            self._act_resource_monitor.setChecked(visible)

    # ------------------------------------------------------------------
    # 联动：视口拾取 <-> 面板选中（身份 = source 文件名）
    # ------------------------------------------------------------------

    def _on_model_picked(self, source: str) -> None:
        """3D 视口拾取模型：面板选中对应行 + 视口高亮反馈。"""
        if self._resource_panel.select_model_by_name(source):
            self.statusBar().showMessage(f"已选中模型: {source}", 2000)
        self._viewport.highlight_result(True)

    def _on_panel_model_selected(
        self, filename: str | None, block_name: str | None = None
    ) -> None:
        """面板选中行变化：记录当前块 + 视口高亮 + 三位球 pca 请求（若已开启）。"""
        if block_name:
            self._current_block = block_name
        self._viewport.highlight_result(
            filename is not None and filename == self._viewport.current_source()
        )
        if filename is not None and self._pca_ball_enabled:
            self._request_pca()

    # ------------------------------------------------------------------
    # 三位球（PCA 可视化）：视图菜单勾选；pca 经 display 信号从内存读取
    # ------------------------------------------------------------------

    def _on_toggle_pca_ball(self, checked: bool) -> None:
        """视图菜单「三位球」勾选：开启绘制 / 移除三位球（不依赖资源监控面板）。"""
        self._pca_ball_enabled = checked
        if checked:
            self._request_pca()
        else:
            self._viewport.remove_pca_ball()

    def _request_pca(self, block_name: str | None = None) -> None:
        """发起 pca 读取请求（display 信号，非阻塞；结果沿成果通路回传）。

        块名缺省时按主窗口跟踪的当前模型块（默认 stl_models）。
        """
        block = block_name or self._current_block or "stl_models"
        if self._ii is not None:
            self._ii.handle_display(block, "pca")

    def _on_edit_pca(self) -> None:
        """编辑 PCA：打开对话框数值化修改，确认后经 model_transform 信号落地。"""
        pca = self._pca_cache
        if not pca:
            self._request_pca()
            self.statusBar().showMessage("编辑 PCA：正在读取 PCA，请稍候再试", 3000)
            return
        dialog = PcaEditDialog(pca, parent=self)
        if dialog.exec() != PcaEditDialog.DialogCode.Accepted:
            return
        matrix = dialog.transform()
        if matrix is None:
            self.statusBar().showMessage("编辑 PCA：目标值非法", 3000)
            return
        if self._ii is not None:
            self._ii.handle_model_transform(
                self._current_block or "stl_models", matrix
            )
            self.statusBar().showMessage("PCA 位姿变换应用中…", 3000)

    def _draw_pca_ball(self, pca: dict) -> None:
        """依据 pca（质心 / 主轴 / 方差）绘制三位球。"""
        self._viewport.draw_pca_ball(pca)
        self.statusBar().showMessage("三位球已更新", 2000)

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
            f"导入 STL: {path}（{'成功' if ok else '失败'}）",
            4000,
        )

    # ------------------------------------------------------------------
    # 成果显示（跨线程 -> GUI 线程）
    # ------------------------------------------------------------------

    def _log_exception(self, message: str, exc: Exception) -> None:
        """记录异常到日志服务（若可用）。"""
        if self._log_service is not None:
            self._log_service.error(message, error=str(exc))

    def _on_display_gui(self, content: Any) -> None:
        """GUI 线程内处理成果显示：网格渲染到视口，否则状态栏提示。

        服务层以 trimesh 解析并存储 STL 模型，此处兼容两种网格：
        - pyvista DataSet：直接渲染；
        - trimesh.Trimesh：转换为 pyvista PolyData 后渲染。
        资源监控快照（list[dict]）转发给资源监控面板；
        pca dict（三位球 display 信号回传）缓存并绘制三位球。
        """
        # pca dict（三位球 display 信号回传）→ 缓存 + 绘制三位球
        if (
            isinstance(content, dict)
            and "axes" in content
            and "center" in content
        ):
            self._pca_cache = content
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
            if not isinstance(content, pv.DataSet):
                # trimesh 网格 -> pyvista PolyData（面片需带顶点数前缀）
                import trimesh

                if not isinstance(content, trimesh.Trimesh):
                    self.statusBar().showMessage(f"成果: {content}", 3000)
                    return
                render_source = content.metadata.get("source")  # 模型身份（联动）
                faces = np.hstack(
                    [
                        np.full((len(content.faces), 1), 3, dtype=np.int64),
                        content.faces,
                    ]
                )
                render_mesh = pv.PolyData(content.vertices, faces.ravel())
            # reset_camera=True：自动重置相机，确保模型进入视野
            self._viewport.add_mesh(
                render_mesh, source=render_source, name="result", reset_camera=True
            )
            self._viewport.render()
            self.statusBar().showMessage("已渲染成果到 3D 视口", 3000)
            # 三位球开启时自动重读 pca 重绘（位姿落地 / 重新导入后主轴随模型更新）
            if self._pca_ball_enabled:
                self._request_pca()
            # 位姿已落地进顶点，恢复相机交互样式（拖拽预览结束）
            return
        except Exception as exc:  # noqa: BLE001
            self._log_exception("渲染成果失败", exc)
        self.statusBar().showMessage(f"成果: {content}", 3000)
