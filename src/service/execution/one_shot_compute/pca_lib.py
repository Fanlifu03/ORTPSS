"""PCA 共享计算 (pca_lib)。

顶点协方差矩阵特征分解（库函数：np.cov + np.linalg.eigh），
供 STL 导入落块与模型位姿落地后的重算共用——PCA 计算统一走本模块，
不在各功能模块重复实现。
"""

from __future__ import annotations

from typing import Any


def compute_pca(mesh: Any) -> dict | None:
    """顶点协方差 PCA：特征分解得主轴方向、各轴方差与质心。

    返回 {"center": 质心, "axes": [主轴方向...]（方差降序）,
    "values": [各轴方差...]（降序）}；退化网格（顶点不足等）返回 None。
    """
    try:
        import numpy as np

        vertices = np.asarray(mesh.vertices, dtype=np.float64)
        if vertices.shape[0] < 3:
            return None
        center = vertices.mean(axis=0)
        values, vectors = np.linalg.eigh(np.cov((vertices - center).T))
        order = np.argsort(values)[::-1]  # eigh 升序 -> 主成分在前
        return {
            "center": center.tolist(),
            "axes": vectors[:, order].T.tolist(),
            "values": values[order].tolist(),
        }
    except Exception:  # noqa: BLE001 — 退化网格 / 数值异常
        return None
