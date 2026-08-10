"""主窗口 (MainWindow)。

ORTPSS GUI 主窗口（基于 PySide6，界面由 Qt Designer 的 .ui 文件定义）：
- 界面布局来自 `interaction/gui/main_window.ui`（运行时经 QUiLoader 加载）
- 工具栏 / 菜单动作、3D 视口容器、日志面板、状态栏均在 .ui 中定义
- 主窗口类负责：装配交互层组件、连接动作信号、注入 3D 视口与日志面板

交互方式：
- 按钮点击 -> 交互层 Button -> 输入交互器 -> 业务层 / 服务层
- 文件打开 / 保存 -> 交互层 FileHandler / OutputInteractor
- 视口鼠标 -> 交互层 ViewportInteraction -> 高频节流
- 成果显示 -> 交互层 Display -> 视口（跨线程经 Qt 信号）
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QFile, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import (
    QFileDialog,
    QMainWindow,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..input.button import Button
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
    """ORTPSS 主窗口（界面来自 .ui 文件）。"""

    # 成果显示信号（跨线程安全：显示回调可能来自线程处理器）
    _display_signal = Signal(object)
    # 日志追加信号（跨线程安全：日志可能来自任意线程）
    _log_append_signal = Signal(str)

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
        self._log_text_edit = self.findChild(QPlainTextEdit, "logTextEdit")
        self._log_panel = self._log_text_edit  # 兼容别名
        self._act_start = self.findChild(QAction, "act_start")
        self._act_stop = self.findChild(QAction, "act_stop")
        self._act_alloc = self.findChild(QAction, "act_alloc")
        self._act_release = self.findChild(QAction, "act_release")
        self._act_compute = self.findChild(QAction, "act_compute")
        self._act_clear_log = self.findChild(QAction, "act_clear_log")
        self._act_open = self.findChild(QAction, "act_open")
        self._act_import_stl = self.findChild(QAction, "act_import_stl")
        self._act_save = self.findChild(QAction, "act_save")
        self._act_exit = self.findChild(QAction, "act_exit")

        # 3. 交互层按钮组件（点击 -> 输入交互器 -> 业务层）
        self._btn_start = Button(
            "start_sim", kind="simulation_start", payload={"interval": 0.05},
            input_interactor=input_interactor, log_service=log_service,
        )
        self._btn_stop = Button(
            "stop_sim", kind="simulation_stop",
            input_interactor=input_interactor, log_service=log_service,
        )
        self._btn_alloc = Button(
            "alloc", kind="allocate", payload={"block_name": "task_main"},
            input_interactor=input_interactor, log_service=log_service,
        )
        self._btn_release = Button(
            "release", kind="release", payload={"block_name": "task_main"},
            input_interactor=input_interactor, log_service=log_service,
        )
        self._btn_compute = Button(
            "compute", kind="compute",
            payload={"fn": self._demo_compute, "args": (12,)},
            input_interactor=input_interactor, log_service=log_service,
        )

        # 4. 成果显示绑定（跨线程 -> GUI 线程）
        if display is not None:
            display.set_sink(self._display_signal.emit)
        self._display_signal.connect(self._on_display_gui)

        # 5. 日志面板绑定（跨线程 -> GUI 线程）
        self._log_append_signal.connect(self._log_text_edit.appendPlainText)
        if log_service is not None:
            log_service.add_sink(self._log_append_signal.emit)

        # 6. 注入 3D 视口到 .ui 的视口容器（复用 .ui 中已定义的布局）
        #   实时渲染：pyvistaqt QtInteractor（OpenGL 实时视口，可交互）。
        self._viewport = ViewportWidget(
            viewport_interaction=viewport_interaction,
        )
        if self._viewport_container is not None:
            layout = self._viewport_container.layout()
            if layout is None:
                layout = QVBoxLayout(self._viewport_container)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(self._viewport)

        # 7. 连接动作信号
        self._connect_actions()

        # 8. 基础场景（原点 + XYZ 坐标轴）：
        #    延迟到窗口显示且渲染上下文就绪后添加，避免过早 OpenGL 渲染崩溃。
        QTimer.singleShot(300, self._safe_setup_base_scene)
        self.statusBar().showMessage("就绪")

    def _safe_setup_base_scene(self) -> None:
        """窗口显示后安全添加基础场景（原点 + 坐标轴），并处理可选演示场景。"""
        if not self.isVisible():
            # 窗口尚未显示：稍后重试
            QTimer.singleShot(300, self._safe_setup_base_scene)
            return
        try:
            self._setup_base_scene()
        except Exception:  # noqa: BLE001
            pass
        # 可选演示场景（ORTPSS_DEMO_SCENE=1 时追加球体 / 箭头 / 地面）
        if os.environ.get("ORTPSS_DEMO_SCENE"):
            QTimer.singleShot(0, self._safe_demo_scene)

    def _setup_base_scene(self) -> None:
        """向视口添加原点与 XYZ 坐标轴（pyvistaqt 实时渲染）。"""
        if self._viewport.plotter is None:
            return
        try:
            self._viewport.add_axes_at_origin(line_width=2)  # 原点 XYZ 坐标轴
            self._viewport.render()                          # 实时刷新视口
        except Exception:  # noqa: BLE001
            pass

    def _safe_demo_scene(self) -> None:
        """事件循环就绪后安全渲染演示场景（仅 ORTPSS_DEMO_SCENE=1 时自动调用）。"""
        try:
            self._demo_scene()
        except Exception:  # noqa: BLE001
            pass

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
        self._act_start.triggered.connect(self._btn_start.click)
        self._act_stop.triggered.connect(self._btn_stop.click)
        self._act_alloc.triggered.connect(self._btn_alloc.click)
        self._act_release.triggered.connect(self._btn_release.click)
        self._act_compute.triggered.connect(self._btn_compute.click)
        self._act_clear_log.triggered.connect(self._on_clear_log)
        self._act_open.triggered.connect(self._on_open_project)
        self._act_import_stl.triggered.connect(self._on_import_stl)
        self._act_save.triggered.connect(self._on_save_result)
        self._act_exit.triggered.connect(self.close)

    # ------------------------------------------------------------------
    # 演示内容
    # ------------------------------------------------------------------

    @staticmethod
    def _demo_compute(n: int) -> int:
        """演示一次性计算：第 n 个斐波那契数。"""
        a, b = 0, 1
        for _ in range(n):
            a, b = b, a + b
        return a

    def _demo_scene(self) -> None:
        """启动时在视口添加演示网格。"""
        try:
            import pyvista as pv

            if self._viewport.plotter is not None:
                self._viewport.add_mesh(
                    pv.Sphere(radius=0.6), name="demo_sphere",
                    color="lightblue", smooth_shading=True,
                )
                self._viewport.add_mesh(
                    pv.Arrow(scale=1.2), name="demo_arrow", color="orange"
                )
                self._viewport.add_mesh(
                    pv.Plane(i_size=4, j_size=4), name="demo_ground",
                    color="gray", opacity=0.3,
                )
                self._viewport.render()
        except Exception:  # noqa: BLE001
            pass

    def _on_import_stl(self) -> None:
        """导入 STL 模型文件（经交互层 FileHandler 进入业务层）。"""
        path, _ = QFileDialog.getOpenFileName(
            self,
            "导入 STL 模型",
            "",
            "STL 文件 (*.stl);;所有文件 (*)",
        )
        if not path:
            return
        ok = self._fh.import_stl(path) if self._fh is not None else False
        self.statusBar().showMessage(
            f"导入 STL: {path}（{'成功' if ok else '失败'}）",
            4000,
        )

    # ------------------------------------------------------------------
    # 菜单动作
    # ------------------------------------------------------------------

    def _on_open_project(self) -> None:
        """打开工程文件（加载链路入口）。"""
        path, _ = QFileDialog.getOpenFileName(
            self, "打开工程", "", "ORTPSS 工程 (*.ort *.json);;所有文件 (*)"
        )
        if not path:
            return
        ok = self._fh.open_file(path) if self._fh is not None else False
        self.statusBar().showMessage(f"打开工程: {path}（{'成功' if ok else '失败'}）", 4000)

    def _on_save_result(self) -> None:
        """保存成果到文件（持久化链路）。"""
        path, _ = QFileDialog.getSaveFileName(
            self, "保存成果", "result.json", "JSON 文件 (*.json)"
        )
        if not path:
            return
        payload = {"saved_at": time.time(), "demo": True, "source": "ORTPSS GUI"}
        ok = self._oi.output_to_file(path, payload) if self._oi is not None else False
        self.statusBar().showMessage(f"保存成果: {path}（{'成功' if ok else '失败'}）", 4000)

    def _on_clear_log(self) -> None:
        """清空日志面板。"""
        self._log_text_edit.clear()

    # ------------------------------------------------------------------
    # 成果显示（跨线程 -> GUI 线程）
    # ------------------------------------------------------------------

    def _on_display_gui(self, content: Any) -> None:
        """GUI 线程内处理成果显示：网格渲染到视口，否则状态栏提示。"""
        try:
            import pyvista as pv

            if isinstance(content, pv.DataSet) and self._viewport.plotter is not None:
                self._viewport.add_mesh(content, name="result", reset_camera=False)
                self._viewport.render()
                self.statusBar().showMessage("已渲染成果到 3D 视口", 3000)
                return
        except Exception:  # noqa: BLE001
            pass
        self.statusBar().showMessage(f"成果: {content}", 3000)
