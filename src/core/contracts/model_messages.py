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


@dataclass(frozen=True)
class PcaUpdated:
    block: str
    request: int
    pca: dict | None
    version: int | None = None
