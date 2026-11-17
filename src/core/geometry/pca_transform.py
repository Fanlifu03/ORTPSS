from __future__ import annotations



def pca_to_transform(current: dict, target: dict) -> list[float] | None:
    """Derive a row-major 4x4 transform aligning current PCA to target PCA."""
    try:
        import numpy as np

        target_center = np.asarray(target.get("center"), dtype=np.float64)
        target_axes = np.asarray(target.get("axes"), dtype=np.float64)
        target_values = np.asarray(target.get("values"), dtype=np.float64)
        if target_center.shape != (3,) or target_axes.shape != (3, 3):
            return None
        current_axes = current.get("axes") if isinstance(current, dict) else None
        current_center = current.get("center") if isinstance(current, dict) else None
        c = np.asarray(current_center, dtype=np.float64) if current_center is not None else np.zeros(3)
        A = np.asarray(current_axes, dtype=np.float64) if current_axes is not None else np.eye(3)
        sigma = np.ones(3)
        current_values = current.get("values") if isinstance(current, dict) else None
        if current_values is not None and len(current_values) == 3:
            for i, (tv, cv) in enumerate(zip(target_values, current_values)):
                sigma[i] = float(np.sqrt(tv / cv)) if cv > 0 else 1.0
        else:
            for i, tv in enumerate(target_values):
                sigma[i] = float(np.sqrt(tv)) if tv > 0 else 1.0
        L = target_axes.T @ np.diag(sigma) @ A
        T = np.eye(4)
        T[:3, :3] = L
        T[:3, 3] = target_center - L @ c
        if not np.isfinite(T).all():
            return None
        return [float(v) for v in T.ravel()]
    except Exception:
        return None
