"""Manage one independent preview window and its context."""

from collections.abc import Callable
from types import SimpleNamespace

from PySide6.QtCore import Qt

from .main_window import MainWindow
from .preview_directory import PreviewDirectory


def create_workbench_window(context: SimpleNamespace, *, mode: str) -> MainWindow:
    return MainWindow(
        log_service=context.log_svc, business=context.biz, input_interactor=context.interactor,
        output_interactor=context.output, display=context.display, mode=mode,
    )


class PreviewWindowSession:
    def __init__(self, build_context: Callable[[], SimpleNamespace], directory: PreviewDirectory) -> None:
        self._build_context = build_context
        self._directory = directory
        self._active: tuple[MainWindow, SimpleNamespace] | None = None

    def open(self) -> tuple[MainWindow, SimpleNamespace]:
        if self._active is not None:
            window, context = self._active
            window.reload_preview()
            if window.isMinimized():
                window.showNormal()
            window.raise_()
            window.activateWindow()
            return window, context

        context = self._build_context()
        try:
            window = create_workbench_window(context, mode="preview")
        except Exception:
            context.display.set_sink(None)
            context.log_svc.close()
            raise
        self._active = window, context
        window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        window.preview_data_directory_requested.connect(self._choose_directory)
        window.workbench_closed.connect(self._release)
        window.show()
        return window, context

    def _choose_directory(self) -> None:
        active = self._active
        if active is None:
            return
        window, _ = active
        directory = self._directory.choose(window)
        if directory is not None and self._active is active:
            window.reload_preview()

    def close(self) -> None:
        if self._active is not None:
            self._active[0].close()

    def _release(self) -> None:
        if self._active is None:
            return
        _, context = self._active
        self._active = None
        context.display.set_sink(None)
        context.log_svc.close()
