"""Choose and remember the data directory used by the preview workbench."""

from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QFileDialog, QWidget


class PreviewDirectory:
    def __init__(self, default: Path) -> None:
        self._settings = QSettings("ORTPSS", "preview-data")
        self.path = Path(self._settings.value("directory", str(default), type=str))

    def choose(self, parent: QWidget) -> Path | None:
        directory = QFileDialog.getExistingDirectory(parent, "选择预览测试数据目录", str(self.path))
        if not directory:
            return None
        self.path = Path(directory)
        self._settings.setValue("directory", str(self.path))
        return self.path
