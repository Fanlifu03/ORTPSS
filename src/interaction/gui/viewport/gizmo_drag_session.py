from __future__ import annotations
from dataclasses import dataclass
from typing import Any
import math

from interaction.gui.viewport.gizmo_geometry import mat_rotate_about, mat_translate

@dataclass
class GizmoDragSession:
    mode: str
    axis: Any
    m0: Any
    pivot: Any
    disp_z: float
    start_world: Any
    grab_w: Any = None
    last_angle: float = 0.0

    def angle_or_last(self, hit: Any, axis: Any) -> float:
        import numpy as np
        if hit is None or self.grab_w is None:
            return self.last_angle
        direction = np.asarray(axis, dtype=np.float64)
        direction /= np.linalg.norm(direction)
        self.last_angle = math.atan2(float(np.cross(self.grab_w, hit) @ direction), float(self.grab_w @ hit))
        return self.last_angle

    def transform(self, world_position: Any, angle: float | None = None) -> tuple[Any, str, Any | None]:
        """Return preview model matrix, feedback text, and rotation-only handle matrix."""
        import numpy as np
        if self.mode == "translate_axis":
            delta = np.asarray(world_position) - self.start_world
            distance = float(np.dot(delta, self.axis))
            return mat_translate(np.asarray(self.axis) * distance) @ self.m0, f"平移: 沿主轴 {distance:+.1f}", None
        if self.mode == "translate_free":
            delta = np.asarray(world_position) - self.start_world
            return mat_translate(delta) @ self.m0, f"平移: Δ[{delta[0]:+.1f}, {delta[1]:+.1f}, {delta[2]:+.1f}]", None
        angle = self.last_angle if angle is None else angle
        rotation = mat_rotate_about(self.axis, angle, self.pivot)
        model = rotation @ self.m0
        rotation[:3, 3] = 0.0
        return model, f"旋转: 绕主轴 {math.degrees(angle):+.1f}°", rotation
