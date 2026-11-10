"""Capability discovery and explicit replies for disconnected actions."""

from collections.abc import Callable, Iterable
from dataclasses import asdict
from typing import Any

from core.contracts.ui_messages import (
    CAPABILITIES_ACTION,
    PREVIEW_SCENE_ACTION,
    Capability,
    CommandReply,
)

NOT_CONNECTED = "该功能尚未接入。"
PREVIEW_LEGACY_DISABLED = "该功能仅在普通模式可用。"


def reply_to(signal: dict, *, status: str, source: str, **details: Any) -> CommandReply:
    request = signal.get("request", {})
    if not isinstance(request, dict):
        raise ValueError("request must be a mapping")
    return CommandReply(
        message_type="command_reply",
        request_id=signal.get("task_id"),
        action_id=signal.get("kind"),
        project_id=request.get("project_id"),
        ui_generation=request.get("ui_generation", 0),
        status=status,
        source=source,
        **details,
    )


class UnavailableFeatureHandler:
    def __init__(
        self,
        reply_sink: Callable[[CommandReply], None],
        *,
        source: str = "live",
        message: str = NOT_CONNECTED,
        reason_code: str = "not_connected",
        status: str = "not_connected",
    ) -> None:
        self._reply_sink = reply_sink
        self._source = source
        self._message = message
        self._reason_code = reason_code
        self._status = status

    def __call__(self, signal: dict) -> bool:
        try:
            reply = reply_to(
                signal, status=self._status, source=self._source,
                reason_code=self._reason_code, message=self._message,
            )
        except (TypeError, ValueError):
            return False
        self._reply_sink(reply)
        return False


def register_ui_handlers(
    biz: Any,
    unsupported_action_ids: Iterable[str],
    legacy_action_ids: Iterable[str],
    *,
    mode: str,
    connected_handlers: dict | None = None,
) -> None:
    preview = mode == "preview"
    source = "sample" if preview else "live"
    unavailable = UnavailableFeatureHandler(biz.on_result, source=source)
    preview_disabled = UnavailableFeatureHandler(
        biz.on_result, source=source, message=PREVIEW_LEGACY_DISABLED,
        reason_code="preview_disabled",
    )
    capabilities = []
    for action_id in unsupported_action_ids:
        handler = None if preview else (connected_handlers or {}).get(action_id)
        biz.register_handler(action_id, handler or unavailable)
        capabilities.append(
            Capability(action_id, True) if handler
            else Capability(action_id, False, "not_connected", NOT_CONNECTED)
        )
    for action_id in legacy_action_ids:
        # Legacy GUI actions remain local, but direct gateway submission is
        # explicitly rejected here rather than leaking into the service layer.
        local_only = UnavailableFeatureHandler(
            biz.on_result, source=source, status="rejected", reason_code="local_only",
            message="该入口由本地界面处理，不能通过命令网关执行。",
        )
        biz.register_handler(action_id, preview_disabled if preview else local_only)
        if preview:
            capabilities.append(Capability(action_id, False, "preview_disabled", PREVIEW_LEGACY_DISABLED))
        else:
            capabilities.append(Capability(
                action_id, False, "local_only", "该入口由本地界面处理，不能通过命令网关执行。",
            ))
    if not preview:
        biz.register_handler(PREVIEW_SCENE_ACTION, unavailable)

    def query_capabilities(signal: dict) -> bool:
        try:
            reply = reply_to(
                signal, status="succeeded", source=source,
                payload={"capabilities": [asdict(capability) for capability in capabilities]},
            )
        except (TypeError, ValueError):
            return False
        biz.on_result(reply)
        return True

    biz.register_handler(CAPABILITIES_ACTION, query_capabilities)
