"""Typed, process-local results produced by model data operations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


MODEL_DISPLAY_CONTROL = "model.display.control"
MODEL_DISPLAY_PROTOCOL = 1


@dataclass(frozen=True)
class ModelDisplayIdentity:
    session: str
    generation: int
    block: str
    frame: str
    version: int


@dataclass(frozen=True)
class ModelDisplayNotice:
    """A committed model description without a mesh reference."""

    identity: ModelDisplayIdentity
    operation: str
    source: str
    source_path: str | None
    restoring_pose: bool
    reservation_id: str | None
    state: str
    reason: str | None = None

    @classmethod
    def from_data(cls, data: dict) -> ModelDisplayNotice:
        return cls(**{**data, "identity": ModelDisplayIdentity(**data["identity"])})


@dataclass(frozen=True)
class ModelUpdated:
    block: str
    source: str
    version: int
    mesh: Any
    restoring_pose: bool = False
    workpiece_frame_id: str | None = None
    source_path: str | None = None
    display_identity: ModelDisplayIdentity | None = None
    reservation_id: str | None = None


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
