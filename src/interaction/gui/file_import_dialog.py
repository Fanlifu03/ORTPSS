"""文件导入对话框 (FileImportDialog)。

GUI 层专门负责「导入文件」的窗口组件，基于 QFileDialog 封装：
- 支持多种文件类型（STL / URDF / CSV / 工程 / 图片等），不仅限于 STL
- 通过文件类型键选择过滤器，也可传入自定义过滤器
- 支持多选，供导入工作流逐项提交

使用示例：
    dialog = FileImportDialog(self)
    paths = dialog.get_open_paths(kind="stl")
"""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QFileDialog, QWidget

# 预定义文件类型过滤器（可按需扩展）
FILE_FILTERS: dict[str, str] = {
    "stl": "STL 模型 (*.stl);;所有文件 (*)",
    "urdf": "URDF 机器人 (*.urdf *.xml);;所有文件 (*)",
    "csv": "点云 / 数据文件 (*.csv *.txt);;所有文件 (*)",
    "project": "ORTPSS 工程 (*.ort *.json);;所有文件 (*)",
    "all": "所有文件 (*)",
}


class FileImportDialog:
    """文件导入对话框：显示导入文件窗口，支持多种文件类型。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        self._parent = parent

    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # 多选
    # ------------------------------------------------------------------

    def get_open_paths(
        self,
        kind: str = "all",
        title: str | None = None,
        directory: str = "",
        file_filter: str | None = None,
    ) -> list[str]:
        """弹出导入文件窗口（多选），返回路径列表（可为空）。"""
        filt = file_filter or FILE_FILTERS.get(kind, FILE_FILTERS["all"])
        paths, _ = QFileDialog.getOpenFileNames(
            self._parent,
            title or f"导入文件（{kind}）",
            directory,
            filt,
        )
        return list(paths)

    def __repr__(self) -> str:
        return f"FileImportDialog(parent={'set' if self._parent else 'none'})"
