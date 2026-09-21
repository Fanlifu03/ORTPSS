"""PCA 编辑对话框 (PcaEditDialog)。

交互层 GUI 组件：数值化编辑选中模型的 PCA（质心 / 主轴旋转 / 主轴缩放），
确认后由 pca_lib.pca_to_transform 推导 4x4 位姿变换矩阵，经
model_transform 信号（交互层 -> 业务层 -> 服务层）写回动态内存。

输入约定（合成目标 PCA）：
- 质心 xyz：模型目标质心（平移）；
- 旋转 rx/ry/rz（度）：当前主轴系绕世界轴的旋转（合成目标主轴基 A'）；
- 缩放 sx/sy/sz：沿（旋转后）主轴的长度比例（σ，默认 1 = 不缩放）。
"""

from __future__ import annotations

from typing import Any

import numpy as np
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QVBoxLayout,
    QWidget,
)


class PcaEditDialog(QDialog):
    """PCA 编辑对话框：数值化修改质心 / 主轴方向 / 主轴缩放。"""

    def __init__(self, pca: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("编辑 PCA（改变模型位姿）")
        self._pca = pca if isinstance(pca, dict) else {}
        self._axes = np.asarray(
            self._pca.get("axes") or np.eye(3), dtype=np.float64
        )
        self._values = list(self._pca.get("values") or [1.0, 1.0, 1.0])

        form = QFormLayout()
        self._center_spins = [
            self._add_spin(form, f"质心 {axis}", -1e6, 1e6,
                           float(self._pca.get("center", [0, 0, 0])[i]))
            for i, axis in enumerate(("X", "Y", "Z"))
        ]
        self._rot_spins = [
            self._add_spin(form, f"主轴旋转 {axis}（度）", -360, 360, 0.0)
            for axis in ("X", "Y", "Z")
        ]
        self._scale_spins = [
            self._add_spin(form, f"主轴缩放 {axis}", 0.01, 100.0, 1.0, 2)
            for axis in ("X", "Y", "Z")
        ]

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    @staticmethod
    def _add_spin(
        form: QFormLayout, label: str, lo: float, hi: float,
        value: float, decimals: int = 3,
    ) -> QDoubleSpinBox:
        """向表单添加一个数值输入框。"""
        spin = QDoubleSpinBox()
        spin.setRange(lo, hi)
        spin.setDecimals(decimals)
        spin.setValue(value)
        form.addRow(label, spin)
        return spin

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
        """由编辑值推导 4x4 位姿矩阵（pca_lib.pca_to_transform 纯函数）。"""
        from service.execution.one_shot_compute.pca_lib import (  # noqa: PLC0415 — 纯函数跨层引用（无状态副作用）
            pca_to_transform,
        )

        target = self.target_pca()
        if target is None:
            return None
        return pca_to_transform(self._pca, target)
