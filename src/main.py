"""ORTPSS 应用入口（GUI）。

装配四层架构 + 层外日志服务，启动 PySide6 主窗口：
- 核心区：MemoryManager（静态 / 动态 / 外部动态内存管理器）
- 服务层：ServiceManager（调度授权 + 线程处理器）
- 业务层：BusinessScheduler（信号分发 + 成果输出）
- 交互层：InputInteractor / ThrottleCoalescer
          / OutputInteractor / Display / FileWriter
- 层外：LoggingService（一份日志看全局，注入四层）
- GUI：MainWindow（菜单 / 工具栏 / 3D 视口 / 状态栏 / 资源监控面板停靠）
  资源监控面板位于交互层，视图菜单勾选显示；快照请求经交互层 -> 业务层
  （resource_monitor 信号）-> 服务层资源管理器，沿成果通路回传面板

启动自愈：未经 conda activate 启动（如 VSCode 直接 Run）时自动把环境的
Library\\bin 加入 DLL 搜索路径，避免 numpy BLAS/LAPACK 延迟加载致命崩溃；
启动时另有 BLAS 子进程自检，不可用则弹窗提示并写入 crash.log。

运行方式（3D 视口实时渲染）：
    python src/main.py

隔离的界面预览：
    python src/main.py --ui-preview
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

# 将 src/ 加入模块搜索路径（支持 python src/main.py 直接运行）
_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)


def _setup_dll_search_paths() -> None:
    """未激活 conda 环境启动时，自动补全环境的 DLL 搜索路径。

    未经 `conda activate` 启动（如 VSCode 直接 Run）时，环境的
    Library\\bin 不在 PATH 上，numpy 的 BLAS/LAPACK DLL 延迟加载失败
    会以进程级致命异常崩溃（表现为导入模型时程序直接退出）。
    此处在任何 numpy 加载之前，从 sys.executable 反推环境根目录并
    把 Library\\bin 加入 PATH 与 DLL 搜索目录——任何启动方式均自愈。
    """
    env_root = os.path.dirname(os.path.abspath(sys.executable))
    candidates = [
        env_root,
        os.path.join(env_root, "Library", "bin"),
        os.path.join(env_root, "Scripts"),
    ]
    path_parts = os.environ.get("PATH", "").split(os.pathsep)
    for directory in candidates:
        if not os.path.isdir(directory):
            continue
        if directory.lower() not in (p.lower() for p in path_parts):
            path_parts.insert(0, directory)
            os.environ["PATH"] = os.pathsep.join(path_parts)
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(directory)
            except OSError:  # 目录无效等，跳过即可
                pass


_setup_dll_search_paths()

from business.business_scheduler import BusinessScheduler
from business.modules.ui_shell import register_ui_handlers
from core.runtime_cpu import available_cpu_count
from interaction.input.input_interactor import InputInteractor
from interaction.input.throttle_coalescer import ThrottleCoalescer
from interaction.output.display import Display
from interaction.output.file_writer import FileWriter
from interaction.output.output_interactor import OutputInteractor
from logging_service import INFO, LoggingService


def _on_file_open(sig: dict, biz: Any, log_svc: Any) -> bool:
    """文件打开 / 导入：STL 经服务层写入动态内存并显示；其它类型仅记录。

    STL 走完整链路：业务层 -> 服务调度器 -> 服务管理器
    （分配动态内存块 + 线程处理器异步解析 + 内存写入 + 显示回传）。
    """
    path = sig.get("path")
    file_type = sig.get("file_type", "project")
    if file_type == "stl":
        task_id = sig.get("task_id") or f"open_{path}"
        return biz.service_scheduler.send_signal(task_id, "stl_import", path=path)
    log_svc.info("project_open", path=path, file_type=file_type)
    return True


def build_app_context(
    log_file: str | None = None, *, max_workers: int | None = None,
) -> SimpleNamespace:
    """装配四层架构 + 层外日志服务，返回应用上下文。

    / output / display / file_writer 等组件引用。
    """
    from core.dynamic_memory.manager.dynamic_memory_manager import DynamicMemoryManager
    from core.external_dynamic_memory_manager.external_dynamic_memory_manager import (
        ExternalDynamicMemoryManager,
    )
    from core.memory_manager.memory_manager import MemoryManager
    from core.static_memory.manager.static_memory_manager import StaticMemoryManager
    from service.service_manager import ServiceManager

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
    svc = ServiceManager(memory_manager=mm, log_service=log_svc, max_workers=max_workers)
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
    throttle.start()  # 启动定时下发线程（节流文件 / 资源监控等信号）
    interactor = InputInteractor(
        throttle_coalescer=throttle, sink=biz.acquisition.receive, log_service=log_svc
    )
    file_writer = FileWriter(log_service=log_svc)
    display = Display(log_service=log_svc)
    output = OutputInteractor(
        display=display, file_writer=file_writer, log_service=log_svc
    )
    biz.set_output_interactor(output)
    svc.set_task_event_callback(biz.on_result)
    _register_workbench_handlers(biz, "normal")

    # 文件打开 / 导入：统一 file_open 链路，按 file_type 分发（STL 经服务层）
    biz.register_handler(
        "file_open",
        lambda sig: _on_file_open(sig, biz, log_svc),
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
        output=output,
        display=display,
        file_writer=file_writer,
    )


def _register_workbench_handlers(biz: BusinessScheduler, mode: str) -> None:
    from business.modules.ui_operations import workbench_operations
    from core.contracts.model_messages import MODEL_DISPLAY_CONTROL
    from core.contracts.ui_messages import POSE_WORKBENCH_ACTIONS
    from core.contracts.thickness_messages import THICKNESS_ACTIONS, thickness_enabled
    from interaction.gui.actions import ACTION_SPECS

    unsupported = [spec.action_id for spec in ACTION_SPECS if spec.route == "business"]
    unsupported.extend(POSE_WORKBENCH_ACTIONS)
    unsupported.extend(("model.transform", MODEL_DISPLAY_CONTROL))
    legacy = [spec.action_id for spec in ACTION_SPECS if spec.route == "legacy"]
    connected = workbench_operations(biz) if mode == "normal" else None
    if connected and not thickness_enabled():
        for action in THICKNESS_ACTIONS:
            connected.pop(action, None)
    register_ui_handlers(
        biz, unsupported, legacy, mode=mode,
        connected_handlers=connected,
    )


def build_preview_context(data_directory: Path | Callable[[], Path] | None = None) -> SimpleNamespace:
    """沿同一成果通路回传固定样例，不创建内存管理器、服务池或文件写入器。"""
    from business.modules.ui_preview import PreviewSceneHandler
    from core.contracts.ui_messages import PREVIEW_SCENE_ACTION
    from service.preview_scene_reader import DEFAULT_PREVIEW_DATA_DIR, PreviewSceneReader

    reader = PreviewSceneReader(data_directory or DEFAULT_PREVIEW_DATA_DIR)
    log_svc = LoggingService(level=INFO, console=True)
    biz = BusinessScheduler(log_service=log_svc)
    interactor = InputInteractor(sink=biz.acquisition.receive, log_service=log_svc)
    display = Display(log_service=log_svc)
    output = OutputInteractor(display=display, log_service=log_svc)
    biz.set_output_interactor(output)
    _register_workbench_handlers(biz, "preview")
    biz.register_handler(PREVIEW_SCENE_ACTION, PreviewSceneHandler(biz.on_result, reader.read))
    return SimpleNamespace(
        log_svc=log_svc,
        svc=None,
        biz=biz,
        interactor=interactor,
        throttle=None,
        output=output,
        display=display,
        preview_reader=reader,
    )


def _check_blas() -> None:
    """探测 numpy 线性代数库（BLAS/LAPACK）是否可用（子进程试探）。

    未激活 conda 环境时 BLAS DLL 延迟加载失败会以进程级致命异常崩溃
    （Windows fatal exception，try/except 无法捕获）——表现为导入模型
    时程序直接退出。故在启动时用子进程先行探测，失败给出明确提示。
    """
    import subprocess

    code = "import numpy as np; np.linalg.eigh(np.ones((3, 3)))"
    try:
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            timeout=30,
            check=False,  # 探测：以 returncode 判定，非零属预期
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"BLAS/LAPACK 自检超过 30 秒。解释器 {sys.executable}") from exc
    except OSError as exc:
        raise RuntimeError(f"无法启动 BLAS/LAPACK 自检。解释器 {sys.executable}") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        message = (
            f"numpy 线性代数库（BLAS/LAPACK）自检失败，退出码 {result.returncode}。\n"
            f"解释器 {sys.executable}\n"
            "可先执行 conda activate robot_sim，再运行 python src/main.py。"
        )
        if detail:
            message += f"\n子进程 stderr\n{detail[-2000:]}"
        raise RuntimeError(message)


def _positive_int(value: str) -> int:
    result = int(value)
    if result < 1:
        raise argparse.ArgumentTypeError("必须是正整数")
    return result


def _configure_native_threads(cpus: int, workers: int, blas_threads: int | None) -> None:
    """Budget native math threads before importing NumPy or initializing VTK."""
    budget = str(blas_threads if blas_threads is not None else max(1, cpus // workers))
    for setting in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "BLIS_NUM_THREADS", "OMP_NUM_THREADS"):
        if blas_threads is None:
            os.environ.setdefault(setting, budget)
        else:
            os.environ[setting] = budget
    os.environ.setdefault("VTK_SMP_MAX_THREADS", str(cpus))


def _vtk_cpu_backend() -> dict[str, Any]:
    from vtkmodules.vtkCommonCore import vtkSMPTools

    if vtkSMPTools.GetBackend() == "Sequential" and "VTK_SMP_BACKEND_IN_USE" not in os.environ:
        vtkSMPTools.SetBackend("STDThread")
    return {
        "vtk_backend": vtkSMPTools.GetBackend(),
        "vtk_threads": vtkSMPTools.GetEstimatedNumberOfThreads(),
    }


def main(argv: list[str] | None = None) -> int:
    """启动 ORTPSS GUI 应用（带启动错误诊断，避免静默退出）。"""
    import traceback

    parser = argparse.ArgumentParser(description="ORTPSS 工作台")
    parser.add_argument("--ui-preview", action="store_true", help="启动隔离的界面预览")
    parser.add_argument("--workers", type=_positive_int, help="服务线程数，覆盖 ORTPSS_WORKERS")
    parser.add_argument("--blas-threads", type=_positive_int, help="单项任务的 BLAS 线程预算，覆盖 ORTPSS_BLAS_THREADS")
    args = parser.parse_args(argv)
    cpus = available_cpu_count()
    if args.workers is not None:
        workers = args.workers
    elif os.environ.get("ORTPSS_WORKERS"):
        workers = _positive_int(os.environ["ORTPSS_WORKERS"])
    else:
        workers = cpus
    blas_threads = args.blas_threads
    if blas_threads is None and os.environ.get("ORTPSS_BLAS_THREADS"):
        blas_threads = _positive_int(os.environ["ORTPSS_BLAS_THREADS"])
    _configure_native_threads(cpus, workers, blas_threads)
    app = ctx = preview = None
    try:
        from PySide6.QtWidgets import QApplication

        from interaction.gui.preview_window_session import create_workbench_window

        app = QApplication([sys.argv[0]])
        app.setApplicationName("ORTPSS")

        # BLAS/LAPACK 自检：不可用时 PCA 等线性代数运算会致命崩溃
        # （进程级异常无法捕获），提前给出明确提示而非导入时静默退出
        if not args.ui_preview:
            _check_blas()

        try:
            vtk_cpu = _vtk_cpu_backend()
        except ImportError:
            vtk_cpu = {"vtk_backend": "unavailable"}
        if args.ui_preview:
            from interaction.gui.preview_directory import PreviewDirectory
            from interaction.gui.preview_window_session import PreviewWindowSession
            from service.preview_scene_reader import DEFAULT_PREVIEW_DATA_DIR

            preview_directory = PreviewDirectory(DEFAULT_PREVIEW_DATA_DIR)
            preview = PreviewWindowSession(
                lambda: build_preview_context(lambda: preview_directory.path), preview_directory,
            )
            window, ctx = preview.open()
        else:
            ctx = build_app_context(max_workers=workers)
            window = create_workbench_window(ctx, mode="normal")
            window.show()
        ctx.log_svc.info(
            "runtime_parallelism", logical_cpus=cpus, service_workers=0 if args.ui_preview else workers,
            openblas_budget=os.environ["OPENBLAS_NUM_THREADS"],
            mkl_budget=os.environ["MKL_NUM_THREADS"],
            blis_budget=os.environ["BLIS_NUM_THREADS"],
            omp_budget=os.environ["OMP_NUM_THREADS"],
            vtk_smp_max_threads=os.environ["VTK_SMP_MAX_THREADS"], **vtk_cpu,
        )
        ctx.log_svc.info(
            "app_started",
            window="MainWindow",
            platform=str(app.platformName()),
        )
        return app.exec()
    except Exception as e:  # noqa: BLE001
        detail = f"启动失败: {e}\n\n{traceback.format_exc()}"
        print(detail, file=sys.stderr)
        if ctx is not None and getattr(ctx, "log_svc", None) is not None:
            try:
                ctx.log_svc.error("startup_failed", error=detail)
            except Exception:  # noqa: BLE001
                pass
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
    finally:
        if preview is not None:
            preview.close()
        if ctx is not None and not args.ui_preview:
            ctx.display.set_sink(None)
            if ctx.throttle is not None:
                ctx.throttle.stop()
            if ctx.svc is not None:
                ctx.svc.stop()
            ctx.log_svc.close()


if __name__ == "__main__":
    sys.exit(main())
