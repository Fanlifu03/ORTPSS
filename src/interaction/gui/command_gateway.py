"""Translate typed UI commands to the existing low-frequency input path."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import uuid4

from core.contracts.ui_messages import UiCommand, command_data


class CommandGateway:
    def __init__(self, input_interactor: Any) -> None:
        self._input = input_interactor

    def create(
        self,
        action_id: str,
        *,
        project_id: str | None = None,
        entity_ids: Iterable[str] = (),
        ui_generation: int = 0,
        input_version: str | int | None = None,
        payload: dict[str, Any] | None = None,
        mode: str = "normal",
    ) -> UiCommand:
        return UiCommand(
            schema_version=1,
            request_id=str(uuid4()),
            action_id=action_id,
            project_id=project_id,
            entity_ids=tuple(entity_ids),
            ui_generation=ui_generation,
            input_version=input_version,
            payload={} if payload is None else payload,
            mode=mode,
        )

    def send(self, command: UiCommand) -> bool:
        return self._input.emit_low_frequency({
            "task_id": command.request_id,
            "kind": command.action_id,
            "request": command_data(command),
        })

