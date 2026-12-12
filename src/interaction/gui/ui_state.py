"""GUI-only state for the first workbench batch."""

from dataclasses import dataclass, field
from typing import Any


@dataclass
class WorkbenchState:
    mode: str = "normal"
    project_id: str | None = None
    generation: int = 0
    selected_id: str | None = None
    entities: dict[str, dict[str, Any]] = field(default_factory=dict)
    layers: dict[str, dict[str, Any]] = field(default_factory=dict)
