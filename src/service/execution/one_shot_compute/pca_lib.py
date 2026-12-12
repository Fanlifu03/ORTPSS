"""PCA 共享计算 (pca_lib)。

顶点协方差矩阵特征分解（NumPy + np.linalg.eigh），
供 STL 导入落块与模型位姿落地后的重算共用——PCA 计算统一走本模块，
不在各功能模块重复实现。
另提供 pca_to_transform：由当前与目标 PCA 推导位姿变换矩阵
（PCA 编辑改位姿功能的数学核心，纯函数、可离线单测）。
"""

from __future__ import annotations

from typing import Any


# Above this size, avoid materializing both a full float64 vertex array and its
# centered copy.
_CHUNKED_PCA_VERTEX_THRESHOLD = 250_000
_PCA_CHUNK_SIZE = 65_536


def compute_pca(mesh: Any) -> dict | None:
    """顶点协方差 PCA：特征分解得主轴方向、各轴方差与质心。

    返回 {"center": 质心, "axes": [主轴方向...]（方差降序）,
    "values": [各轴方差...]（降序）}；退化网格（顶点不足等）返回 None。
    """
    try:
        import numpy as np

        vertices = np.asarray(mesh.vertices)
        if vertices.shape[0] < 3:
            return None
        if len(vertices) <= _CHUNKED_PCA_VERTEX_THRESHOLD:
            vertices = np.asarray(vertices, dtype=np.float64)
            center = vertices.mean(axis=0)
            centered = vertices - center
            centered -= centered.mean(axis=0)
            covariance = (centered.T @ centered) / (len(centered) - 1)
        else:
            # Two-pass centered covariance, bounded temporary storage.
            center = np.zeros(3, dtype=np.float64)
            for start in range(0, len(vertices), _PCA_CHUNK_SIZE):
                center += np.asarray(vertices[start:start + _PCA_CHUNK_SIZE], dtype=np.float64).sum(axis=0)
            center /= len(vertices)
            covariance = np.zeros((3, 3), dtype=np.float64)
            residual = np.zeros(3, dtype=np.float64)
            for start in range(0, len(vertices), _PCA_CHUNK_SIZE):
                chunk = np.asarray(vertices[start:start + _PCA_CHUNK_SIZE], dtype=np.float64) - center
                residual += chunk.sum(axis=0)
                covariance += chunk.T @ chunk
            covariance = (covariance - np.outer(residual, residual) / len(vertices)) / (len(vertices) - 1)
        values, vectors = np.linalg.eigh(covariance)
        order = np.argsort(values)[::-1]  # eigh 升序 -> 主成分在前
        return {
            "center": center.tolist(),
            "axes": vectors[:, order].T.tolist(),
            "values": values[order].tolist(),
        }
    except Exception:  # noqa: BLE001 — 退化网格 / 数值异常
        return None


def pca_to_transform(current: dict, target: dict) -> list[float] | None:
    """由当前与目标 PCA 推导模型位姿变换矩阵（行主序 4x4，16 元素列表）。

    线性部分 L = A'·diag(σ)·A^T（A / A' 分别为当前 / 目标主轴基，正交归一，
    σi = sqrt(v'i / vi)——改 values 即沿主轴缩放，未改时 σ=1 纯旋转）；
    平移 t = c' - L·c。
    current 缺失（None / 无 axes）时取 L = I（仅平移到目标质心）。
    校验失败（轴不正交、σ 非正、元素非有限）返回 None。
    """
    try:
        import numpy as np

        target_center = np.asarray(target.get("center"), dtype=np.float64)
        target_axes = np.asarray(target.get("axes"), dtype=np.float64)
        target_values = np.asarray(target.get("values"), dtype=np.float64)
        if target_center.shape != (3,) or target_axes.shape != (3, 3):
            return None

        current_axes = current.get("axes") if isinstance(current, dict) else None
        current_center = current.get("center") if isinstance(current, dict) else None
        c = (
            np.asarray(current_center, dtype=np.float64)
            if current_center is not None
            else np.zeros(3)
        )
        if current_axes is not None:
            A = np.asarray(current_axes, dtype=np.float64)
        else:
            A = np.eye(3)

        sigma = np.ones(3)
        current_values = current.get("values") if isinstance(current, dict) else None
        if current_values is not None and len(current_values) == 3:
            for i, (tv, cv) in enumerate(zip(target_values, current_values)):
                sigma[i] = float(np.sqrt(tv / cv)) if cv > 0 else 1.0
        else:
            for i, tv in enumerate(target_values):
                sigma[i] = float(np.sqrt(tv)) if tv > 0 else 1.0

        L = target_axes.T @ np.diag(sigma) @ A
        t = target_center - L @ c
        T = np.eye(4)
        T[:3, :3] = L
        T[:3, 3] = t
        if not np.isfinite(T).all():
            return None
        return [float(v) for v in T.ravel()]
    except Exception:  # noqa: BLE001 — 形状 / 数值异常
        return None
