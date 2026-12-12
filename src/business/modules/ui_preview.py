"""Deterministic scene replies for the isolated UI preview mode."""
from __future__ import annotations
from collections.abc import Callable
from core.contracts.ui_messages import CommandReply

from .ui_shell import reply_to


def empty_scene() -> dict:
    return {
        "scene_id": "empty", "project_id": None,
        "entities": [], "layers": [], "points": [], "tasks": [],
    }


class PreviewSceneHandler:
    def __init__(
        self, reply_sink: Callable[[CommandReply], None], read_sample: Callable[[], dict],
    ) -> None:
        self._reply_sink = reply_sink
        self._read_sample = read_sample

    def __call__(self, signal: dict) -> bool:
        try:
            request = signal["request"]
            scene_id = request["payload"]["scene_id"]
            if request["mode"] != "preview" or scene_id not in ("sample", "empty"):
                return False
        except (KeyError, TypeError):
            return False

        try:
            scene = empty_scene() if scene_id == "empty" else self._read_sample()
        except ValueError as error:
            self._reply_sink(reply_to(
                signal, status="failed", source="sample",
                reason_code="preview_data_unavailable", message=f"无法载入预览测试数据。{error}",
            ))
            return False

        self._reply_sink(reply_to(signal, status="succeeded", source="sample", payload=scene))
        return True
