"""Task registration metadata used by ServiceManager coordination."""

from functools import partial
from dataclasses import dataclass, replace
from typing import Any, Callable, Literal
from core.contracts.model_messages import MODEL_DISPLAY_CONTROL
from core.contracts.thickness_messages import THICKNESS_GENERATE, THICKNESS_IMPORT
from core.contracts.ui_messages import (
    POSE_PLAYBACK_ACTION, POSE_RECEIPT_ACK, POSE_RECEIPT_QUERY, POSE_REDO_ACTION,
    POSE_SESSION_CLOSE, POSE_UNDO_ACTION,
)
from .execution.one_shot_compute.stl_import_module import block_name_for

ExecutionMode = Literal["short", "long", "direct"]


@dataclass(frozen=True)
class TaskSpec:
    handler: Callable[..., Any]
    execution_mode: ExecutionMode = "short"
    action_id: str | None = None
    block_policy: str = "none"
    pose_state: bool = False
    monitor_after: bool = False
    clear_params: bool = False

    def __post_init__(self) -> None:
        if self.execution_mode not in {"short", "long", "direct"}:
            raise ValueError(f"unsupported execution mode: {self.execution_mode!r}")
        if self.execution_mode == "long" and not self.action_id:
            raise ValueError("long task specs require action_id")

    def resolve_block(self, params: dict[str, Any]) -> str | None:
        block = params.get("block_name")
        if self.block_policy == "default":
            return params.get("block_name", "default")
        if self.block_policy == "stl":
            return block or (block_name_for(params["path"]) if params.get("path") else None)
        if self.block_policy == "pose":
            return block or "stl_models"
        return block


def build_task_specs(manager: Any, overrides: dict[str, Callable[..., Any]] | None = None,
                     registrations: dict[str, TaskSpec] | None = None) -> dict[str, TaskSpec]:
    """Build fresh bound specs for one manager, then apply injected registrations."""
    specs = {
        "compute": TaskSpec(manager._handle_compute, "long", "compute"),
        "stl_import": TaskSpec(manager._handle_stl_import, "long", "import.workpiece", "stl", pose_state=True),
        "simulation_start": TaskSpec(manager._handle_simulation_start),
        "simulation_stop": TaskSpec(manager._handle_simulation_stop),
        "simulation_step": TaskSpec(manager._handle_simulation_step),
        "comm_send": TaskSpec(manager._handle_comm_send),
        "allocate": TaskSpec(manager._handle_allocate, block_policy="default"),
        "read": TaskSpec(manager._handle_read),
        "write": TaskSpec(manager._handle_write, block_policy="default", monitor_after=True),
        "display": TaskSpec(manager._handle_display),
        "resource_monitor": TaskSpec(manager._handle_resource_monitor, execution_mode="direct"),
        "resource_release": TaskSpec(manager._handle_resource_release, execution_mode="direct"),
        "model_transform": TaskSpec(manager._handle_model_transform, "long", "model.transform", "pose", pose_state=True),
        "surface_projection": TaskSpec(manager._handle_surface_projection, "long", "defect.project", clear_params=True),
        "thickness_import": TaskSpec(manager._handle_thickness, "long", THICKNESS_IMPORT, clear_params=True),
        "thickness_generate": TaskSpec(manager._handle_thickness, "long", THICKNESS_GENERATE, clear_params=True),
        "thickness_control": TaskSpec(manager._handle_thickness_control, "direct"),
        POSE_UNDO_ACTION: TaskSpec(partial(manager._handle_model_transform, history_action=POSE_UNDO_ACTION), "long", POSE_UNDO_ACTION, "pose", pose_state=True),
        POSE_REDO_ACTION: TaskSpec(partial(manager._handle_model_transform, history_action=POSE_REDO_ACTION), "long", POSE_REDO_ACTION, "pose", pose_state=True),
        POSE_PLAYBACK_ACTION: TaskSpec(manager._handle_model_transform, "long", POSE_PLAYBACK_ACTION, "pose", pose_state=True),
        POSE_RECEIPT_QUERY: TaskSpec(partial(manager._handle_pose_receipt, action=POSE_RECEIPT_QUERY), "direct"),
        POSE_RECEIPT_ACK: TaskSpec(partial(manager._handle_pose_receipt, action=POSE_RECEIPT_ACK), "direct"),
        POSE_SESSION_CLOSE: TaskSpec(partial(manager._handle_pose_receipt, action=POSE_SESSION_CLOSE), "direct"),
        MODEL_DISPLAY_CONTROL: TaskSpec(manager._handle_model_display, "direct"),
        "config_apply": TaskSpec(manager._handle_config_apply),
    }
    for kind, handler in (overrides or {}).items():
        if kind in specs:
            specs[kind] = replace(specs[kind], handler=handler)
        else:
            specs[kind] = TaskSpec(handler)
    specs.update(registrations or {})
    return specs
