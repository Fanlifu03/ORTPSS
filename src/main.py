"""ORTPSS 应用入口（GUI）。

装配四层架构 + 层外日志服务，启动 PySide6 主窗口：
- 核心区：MemoryManager（静态 / 动态 / 外部动态内存管理器）
- 服务层：ServiceManager（调度授权 + 线程处理器）
- 业务层：BusinessScheduler（信号分发 + 成果输出）
- 交互层：InputInteractor / ThrottleCoalescer / FileHandler / ViewportInteraction
          / OutputInteractor / Display / FileWriter
- 层外：LoggingService（一份日志看全局，注入四层）
- GUI：MainWindow（工具栏 / 菜单 / 3D 视口 / 日志面板）

运行方式（3D 视口实时渲染）：
    python src/main.py

可选演示场景：
    set ORTPSS_DEMO_SCENE=1
    python src/main.py
"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace
from typing import Any

# 将 src/ 加入模块搜索路径（支持 python src/main.py 直接运行）
_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from business.business_scheduler import BusinessScheduler
from core.dynamic_memory.manager.dynamic_memory_manager import DynamicMemoryManager
from core.external_dynamic_memory_manager.external_dynamic_memory_manager import (
    ExternalDynamicMemoryManager,
)
from core.memory_manager.memory_manager import MemoryManager
from core.static_memory.manager.static_memory_manager import StaticMemoryManager
from interaction.input.file_handler import FileHandler
from interaction.input.input_interactor import InputInteractor
from interaction.input.throttle_coalescer import ThrottleCoalescer
from interaction.input.viewport_interaction import ViewportInteraction
from interaction.output.display import Display
from interaction.output.file_writer import FileWriter
from interaction.output.output_interactor import OutputInteractor
from logging_service import INFO, LoggingService
from service.service_manager import ServiceManager


def _import_stl_to_display(path: str, output: Any, log_svc: Any) -> bool:
    """读取 STL 模型并输出到显示（3D 视口渲染）。"""
    try:
        import pyvista as pv

        mesh = pv.read(path)
        output.output_to_display(mesh)
        log_svc.info("stl_import_ok", path=path)
        return True
    except Exception as exc:  # noqa: BLE001
        log_svc.error("stl_import_failed", path=path, error=str(exc))
        return False


def _on_file_open(sig: dict, output: Any, log_svc: Any) -> bool:
    """文件打开 / 导入：按 file_type 分发处理。"""
    path = sig.get("path")
    file_type = sig.get("file_type", "project")
    if file_type == "stl":
        return _import_stl_to_display(path, output, log_svc)
    log_svc.info("project_open", path=path, file_type=file_type)
    return True


def build_app_context(log_file: str | None = None) -> SimpleNamespace:
    """装配四层架构 + 层外日志服务，返回应用上下文。

    上下文包含：log_svc / svc / biz / interactor / throttle / file_handler
    / viewport / output / display / file_writer 等组件引用。
    """
    # ---- 层外：日志服务（一份日志看全局，注入四层） ----
    log_svc = LoggingService(level=INFO, console=True, file_path=log_file)

    # ---- 核心区 ----
    mm = MemoryManager(log_service=log_svc)
    smgr = StaticMemoryManager()
    dmgr = DynamicMemoryManager(static_memory_manager=smgr)
    ext = ExternalDynamicMemoryManager(dynamic_memory_manager=dmgr)
    mm.set_static_memory_manager(smgr)
    mm.set_dynamic_memory_manager(dmgr)
    mm.set_external_dynamic_memory_manager(ext)

    # ---- 服务层 ----
    svc = ServiceManager(memory_manager=mm, log_service=log_svc, max_workers=4)
    svc.start()

    # ---- 业务层 ----
    biz = BusinessScheduler(
        service_manager=svc,
        log_service=log_svc,
        default_config={"sim_interval": 0.05, "mode": "auto"},
    )

    # ---- 交互层 ----
    throttle = ThrottleCoalescer(
        interval=0.05, sink=biz.acquisition.receive, log_service=log_svc
    )
    throttle.start()  # 启动定时下发线程（文件 / 视口信号经节流后进入业务层）
    interactor = InputInteractor(
        throttle_coalescer=throttle, sink=biz.acquisition.receive, log_service=log_svc
    )
    file_handler = FileHandler(input_interactor=interactor, log_service=log_svc)
    viewport = ViewportInteraction(input_interactor=interactor, log_service=log_svc)
    file_writer = FileWriter(log_service=log_svc)
    display = Display(log_service=log_svc)
    output = OutputInteractor(
        display=display, file_writer=file_writer, log_service=log_svc
    )
    biz.set_output_interactor(output)

    # 注册交互层信号的业务模块处理器
    biz.register_handler(
        "viewport",
        lambda sig: log_svc.info(
            "viewport_event", x=sig.get("x"), y=sig.get("y"), event=sig.get("event")
        ),
    )
    # 文件打开 / 导入：统一 file_open 链路，按 file_type 分发
    biz.register_handler(
        "file_open",
        lambda sig: _on_file_open(sig, output, log_svc),
    )
    biz.register_handler(
        "file_save",
        lambda sig: log_svc.info("project_save", path=sig.get("path")),
    )

    return SimpleNamespace(
        log_svc=log_svc,
        mm=mm,
        svc=svc,
        biz=biz,
        interactor=interactor,
        throttle=throttle,
        file_handler=file_handler,
        viewport=viewport,
        output=output,
        display=display,
        file_writer=file_writer,
    )


def main() -> int:
    """启动 ORTPSS GUI 应用（带启动错误诊断，避免静默退出）。"""
    import traceback

    app = None
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        from interaction.gui.main_window import MainWindow

        app = QApplication(sys.argv)
        app.setApplicationName("ORTPSS")
        ctx = build_app_context()
        window = MainWindow(
            log_service=ctx.log_svc,
            business=ctx.biz,
            input_interactor=ctx.interactor,
            output_interactor=ctx.output,
            display=ctx.display,
            file_handler=ctx.file_handler,
            viewport_interaction=ctx.viewport,
        )
        window.show()
        ctx.log_svc.info(
            "app_started",
            window="MainWindow",
            platform=str(app.platformName()),
        )
        code = app.exec()
        ctx.svc.stop()
        ctx.throttle.stop()
        return code
    except Exception as e:  # noqa: BLE001
        detail = f"启动失败: {e}\n\n{traceback.format_exc()}"
        print(detail, file=sys.stderr)
        # 将崩溃详情写入文件，便于无终端场景下定位
        try:
            crash_path = os.path.join(os.path.dirname(_SRC_DIR), "crash.log")
            with open(crash_path, "w", encoding="utf-8") as f:
                f.write(detail)
        except Exception:  # noqa: BLE001
            print("警告: 无法写入崩溃日志", file=sys.stderr)
        # 弹窗提示（若 GUI 可用）
        try:
            if app is not None:
                from PySide6.QtWidgets import QMessageBox

                QMessageBox.critical(None, "ORTPSS 启动失败", detail)
        except Exception:  # noqa: BLE001
            print("警告: 无法弹出错误对话框", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
