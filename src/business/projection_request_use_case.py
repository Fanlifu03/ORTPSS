"""Qt-free correlation and stale-result rules for projection requests."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.contracts.model_messages import SurfaceProjectionUpdated
from core.contracts.ui_messages import DEFECT_PROJECT_ACTION, UiCommand


@dataclass(frozen=True)
class ProjectionIntent:
    block: str
    mesh_revision: int
    frame_id: str
    scene: dict[str, Any]

    def to_payload(self) -> dict[str, Any]:
        return {"block": self.block, "mesh_revision": self.mesh_revision,
                "workpiece_frame_id": self.frame_id, "scene": self.scene}


@dataclass(frozen=True)
class ProjectionResult:
    status: str
    request_id: str
    result: SurfaceProjectionUpdated | None = None


@dataclass
class _ProjectionRequest:
    project_id: str | None
    block: str
    revision: int
    frame_id: str
    task_id: str


class ProjectionRequestUseCase:
    """Track only small projection identity metadata, never the scene payload."""
    def __init__(self) -> None:
        self._requests: dict[str, _ProjectionRequest] = {}

    def track_command(self, command: UiCommand) -> bool:
        if command.action_id != DEFECT_PROJECT_ACTION:
            return False
        payload = command.payload
        try:
            block, revision, frame = (payload["block"], payload["mesh_revision"],
                                      payload["workpiece_frame_id"])
            if not isinstance(block, str) or type(revision) is not int or not isinstance(frame, str):
                return False
        except (KeyError, TypeError):
            return False
        self._requests[command.request_id] = _ProjectionRequest(
            command.project_id, block, revision, frame, command.request_id,
        )
        return True

    def correlate_task(self, request_id: str, task_id: str) -> bool:
        if request_id not in self._requests:
            return False
        self._requests[request_id].task_id = task_id
        return True

    def cancel_payload(self, request_id: str) -> dict[str, str] | None:
        request = self._requests.pop(request_id, None)
        if request is None:
            return None
        return {"task_id": request.task_id}

    def forget(self, request_id: str) -> None:
        self._requests.pop(request_id, None)

    def accept_result(self, message: SurfaceProjectionUpdated) -> ProjectionResult:
        identity = self._requests.get(message.request_id)
        if identity is None:
            return ProjectionResult("stale", message.request_id)
        if (message.task_id != identity.task_id or message.project_id != identity.project_id
                or (message.block, message.mesh_revision, message.workpiece_frame_id)
                != (identity.block, identity.revision, identity.frame_id)):
            return ProjectionResult("stale", message.request_id)
        self.forget(message.request_id)
        return ProjectionResult("accepted", message.request_id, message)
