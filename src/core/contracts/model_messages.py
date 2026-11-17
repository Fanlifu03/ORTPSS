"""Typed, process-local results produced by model data operations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ModelUpdated:
    block: str
    source: str
    version: int
    mesh: Any
    restoring_pose: bool = False
    viewport_mesh: Any | None = None
    workpiece_frame_id: str | None = None
    source_path: str | None = None


@dataclass(frozen=True)
class PcaUpdated:
    block: str
    request: int
    pca: dict | None
    version: int | None = None


@dataclass(frozen=True)
class SurfaceProjectionUpdated:
    request_id: str
    task_id: str
    project_id: str | None
    ui_generation: int
    block: str
    mesh_revision: int
    workpiece_frame_id: str
    result: dict[str, Any]

    def __post_init__(self) -> None:
        from .ui_messages import _validate_plain

        _validate_plain(self.result)
