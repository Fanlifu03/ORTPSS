"""Small, dependency-free messages shared by the workbench layers."""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

CAPABILITIES_ACTION = "workbench.capabilities"
PREVIEW_SCENE_ACTION = "preview.scene"
RESOURCE_RELEASE_ACTION = "resource.release"
TASK_CANCEL_ACTION = "task.cancel"
DEFECT_IMPORT_ACTION = "import.defects"
DEFECT_PROJECT_ACTION = "defect.project"
POSE_UNDO_ACTION = "model.pose.undo"
POSE_REDO_ACTION = "model.pose.redo"
POSE_HISTORY_ACTIONS = (POSE_UNDO_ACTION, POSE_REDO_ACTION)
POSE_PLAYBACK_ACTION = "model.pose.history.apply"
POSE_RECEIPT_QUERY = "model.pose.history.query"
POSE_RECEIPT_ACK = "model.pose.history.ack"
POSE_SESSION_CLOSE = "model.pose.history.close"
POSE_WORKBENCH_ACTIONS = (POSE_PLAYBACK_ACTION, POSE_RECEIPT_QUERY, POSE_RECEIPT_ACK, POSE_SESSION_CLOSE)


@dataclass
class UiCommand:
    schema_version: int
    request_id: str
    action_id: str
    project_id: str | None = None
    entity_ids: tuple[str, ...] = ()
    ui_generation: int = 0
    input_version: str | int | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    mode: str = "normal"

    def __post_init__(self) -> None:
        _validate_identity(self.request_id, self.action_id, self.project_id, self.ui_generation)
        if self.schema_version != 1:
            raise ValueError("unsupported UI command schema")
        if not isinstance(self.entity_ids, (tuple, list)) or not all(
            isinstance(entity_id, str) and entity_id for entity_id in self.entity_ids
        ):
            raise ValueError("entity_ids must contain string IDs")
        if self.mode not in {"normal", "preview"}:
            raise ValueError("mode must be normal or preview")
        _validate_version(self.input_version)
        _validate_mapping(self.payload)


@dataclass
class CommandReply:
    message_type: str
    request_id: str
    action_id: str
    project_id: str | None
    ui_generation: int
    status: str
    source: str
    reason_code: str | None = None
    message: str = ""
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_identity(self.request_id, self.action_id, self.project_id, self.ui_generation)
        if self.message_type != "command_reply" or self.source not in {"live", "sample"}:
            raise ValueError("invalid reply type or source")
        _validate_plain((self.status, self.reason_code, self.message))
        _validate_mapping(self.payload)


@dataclass
class TaskEvent:
    request_id: str
    task_id: str
    project_id: str | None
    ui_generation: int
    input_version: str | int | None
    sequence: int
    status: str
    progress: float | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_identity(self.request_id, self.task_id, self.project_id, self.ui_generation)
        _validate_version(self.input_version)
        if type(self.sequence) is not int or self.sequence < 0:
            raise ValueError("sequence must be a nonnegative integer")
        if self.progress is not None and not (
            isinstance(self.progress, (int, float)) and 0 <= self.progress <= 1
        ):
            raise ValueError("progress must be a fraction in [0, 1]")
        _validate_mapping(self.diagnostics)


@dataclass
class Capability:
    action_id: str
    available: bool
    reason_code: str | None = None
    message: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.action_id, str) or not self.action_id or type(self.available) is not bool:
            raise ValueError("capability requires an action ID and availability")
        _validate_plain((self.reason_code, self.message))


@dataclass
class ResourceSnapshot:
    revision: int
    rows: list[dict[str, Any]]
    history_budget: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        _validate_plain(self.rows)
        _validate_plain(self.history_budget)


def _validate_identity(request_id: str, identity: str, project_id: str | None, generation: int) -> None:
    if not all(isinstance(value, str) and value for value in (request_id, identity)):
        raise ValueError("request and action/task IDs must be nonempty strings")
    if project_id is not None and not isinstance(project_id, str):
        raise ValueError("project_id must be a string or None")
    if type(generation) is not int or generation < 0:
        raise ValueError("ui_generation must be a nonnegative integer")


def _validate_mapping(value: Any) -> None:
    if not isinstance(value, dict):
        raise TypeError("payload or diagnostics must be a mapping")
    _validate_plain(value)


def _validate_version(value: str | int | None) -> None:
    if value is not None and type(value) not in (str, int):
        raise ValueError("input_version must be a string, integer, or None")


def _validate_plain(value: Any) -> None:
    """Accept only finite JSON-compatible data, rejecting runtime objects."""
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float) and math.isfinite(value):
        return
    if isinstance(value, (list, tuple)):
        for child in value:
            _validate_plain(child)
        return
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError("contract mapping keys must be strings")
            _validate_plain(child)
        return
    raise ValueError(f"invalid contract value of type {type(value).__name__}")


def command_data(command: UiCommand) -> dict[str, Any]:
    """Copy a command into the existing plain input envelope."""
    data = asdict(command)
    data["entity_ids"] = list(command.entity_ids)
    return data
