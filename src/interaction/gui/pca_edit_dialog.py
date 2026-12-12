"""PCA 编辑对话框 (PcaEditDialog)。

交互层 GUI 组件：数值化编辑选中模型的 PCA（质心 / 主轴旋转 / 主轴缩放），
确认后由 core.geometry.pca_transform.pca_to_transform 推导 4x4 位姿变换矩阵，经
model_transform 信号（交互层 -> 业务层 -> 服务层）写回动态内存。

- 界面布局来自同目录 `pca_edit_dialog.ui`（运行时经 QUiLoader 加载，
  与主窗口同款 base-instance 模式）
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import QFile
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QDoubleSpinBox

# .ui 文件位置（与模块同目录）
_UI_PATH = Path(__file__).resolve().parent / "pca_edit_dialog.ui"


class _UiLoader(QUiLoader):
    """自定义 QUiLoader：将顶层 QDialog 创建为给定的 base_instance。

    使运行时加载的 .ui 界面直接落入 PcaEditDialog 实例
    （与 main_window 的 QMainWindow 模式一致）。
    """

    def __init__(self, base_instance: QDialog) -> None:
        super().__init__()
        self._base = base_instance

    def createWidget(self, class_name: str, parent: Any = None, name: str = "") -> Any:
        # 顶层控件（.ui 的 <class> 为 QDialog）创建为 base_instance；其余正常创建
        if class_name == "QDialog":
            return self._base
        return super().createWidget(class_name, parent, name)


class PcaEditDialog(QDialog):
    """PCA 编辑对话框：数值化修改质心 / 主轴方向 / 主轴缩放。"""

    def __init__(self, pca: Any, parent: Any | None = None) -> None:
        super().__init__(parent)
        self._pca = pca if isinstance(pca, dict) else {}
        self._axes = np.asarray(
            self._pca.get("axes") or np.eye(3), dtype=np.float64
        )
        self._values = list(self._pca.get("values") or [1.0, 1.0, 1.0])

        self._load_ui()

        self._center_spins = [
            self.findChild(QDoubleSpinBox, f"centerSpin{a}") for a in "XYZ"
        ]
        self._rot_spins = [
            self.findChild(QDoubleSpinBox, f"rotSpin{a}") for a in "XYZ"
        ]
        self._scale_spins = [
            self.findChild(QDoubleSpinBox, f"scaleSpin{a}") for a in "XYZ"
        ]
        # 预填当前质心
        center = self._pca.get("center") or [0.0, 0.0, 0.0]
        for spin, value in zip(self._center_spins, center):
            spin.setValue(float(value))

        buttons = self.findChild(QDialogButtonBox, "buttonBox")
        if buttons is not None:
            buttons.accepted.connect(self.accept)
            buttons.rejected.connect(self.reject)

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

    def update_pca(self, pca: Any) -> None:
        """刷新基准 pca（拖拽落地 / 重渲染后主窗口回填）。

        以新 pca 为基线：质心预填新值，旋转 / 缩放框复位（相对新基线的增量归零），
        使数值编辑与拖拽编辑始终作用于同一份最新位姿。
        """
        if not isinstance(pca, dict):
            return
        self._pca = pca
        self._axes = np.asarray(pca.get("axes") or np.eye(3), dtype=np.float64)
        self._values = list(pca.get("values") or [1.0, 1.0, 1.0])
        center = pca.get("center") or [0.0, 0.0, 0.0]
        for spin, value in zip(self._center_spins, center):
            spin.setValue(float(value))
        for spin in self._rot_spins:
            spin.setValue(0.0)
        for spin in self._scale_spins:
            spin.setValue(1.0)

    # ------------------------------------------------------------------
    # 结果
    # ------------------------------------------------------------------

    def target_pca(self) -> dict | None:
        """合成目标 PCA：{"center", "axes", "values"}；非法返回 None。"""
        try:
            center = [float(s.value()) for s in self._center_spins]
            rot = [float(np.deg2rad(s.value())) for s in self._rot_spins]
            scale = [float(s.value()) for s in self._scale_spins]
            if any(v <= 0 for v in scale):
                return None
            cx, sx = np.cos(rot[0]), np.sin(rot[0])
            cy, sy = np.cos(rot[1]), np.sin(rot[1])
            cz, sz = np.cos(rot[2]), np.sin(rot[2])
            rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
            ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
            rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
            rot = rz @ ry @ rx
            target_axes = (rot @ self._axes).tolist()
            target_values = [v * s for v, s in zip(self._values, scale)]
            return {
                "center": center,
                "axes": target_axes,
                "values": target_values,
            }
        except Exception:  # noqa: BLE001 — 输入异常
            return None

    def transform(self) -> list[float] | None:
        """由编辑值推导 4x4 位姿矩阵（core.geometry.pca_transform.pca_to_transform 纯函数）。"""
        from core.geometry.pca_transform import (
            pca_to_transform,
        )

        target = self.target_pca()
        if target is None:
            return None
        return pca_to_transform(self._pca, target)
