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


def sample_scene() -> dict:
    workpiece_id = "workpiece.sample"

    def entity(entity_id, kind, name, layer_id, geometry, properties):
        return {
            "entity_id": entity_id,
            "kind": kind,
            "name": name,
            "parent_id": None if entity_id == workpiece_id else workpiece_id,
            "layer_id": layer_id,
            "source": "sample",
            "properties": properties,
            "geometry": geometry,
        }

    layers = [
        {"layer_id": "layer.base", "name": "基材", "visible": True, "opacity": 1.0, "source": "sample"},
        {"layer_id": "layer.coat", "name": "涂层 A", "visible": True, "opacity": 0.85, "source": "sample"},
        {"layer_id": "layer.path", "name": "路径", "visible": True, "opacity": 1.0, "source": "sample"},
    ]
    path_a = [[10, 30, 20.3], [10, 45, 20.3]]
    path_b = [[65, 42, 20.3], [90, 42, 20.3]]
    entities = [
        entity(
            workpiece_id, "mesh", "样例工件", "layer.base",
            {"bounds": [[0, 0, 0], [100, 60, 20]]}, {"坐标系": "工件", "单位": "mm"},
        ),
        entity(
            "defect.pore.001", "point", "微孔", "layer.coat",
            {"coordinates": [25, 20, 20.3]}, {"缺陷编号": "MP-01"},
        ),
        entity(
            "defect.pore.002", "point", "微孔", "layer.coat",
            {"coordinates": [31, 26, 20.3]}, {"缺陷编号": "MP-02"},
        ),
        entity(
            "defect.surface.001", "region", "表面缺陷", "layer.coat",
            {"points": [[40, 10, 20.3], [52, 10, 20.3], [52, 20, 20.3], [40, 20, 20.3]]},
            {"缺陷编号": "SD-01"},
        ),
        entity(
            "repair.sample", "region", "修复区域（含孔洞）", "layer.coat",
            {
                "points": [[60, 10, 20.3], [85, 10, 20.3], [85, 35, 20.3], [60, 35, 20.3]],
                "holes": [[[68, 18, 20.3], [74, 18, 20.3], [74, 24, 20.3], [68, 24, 20.3]]],
            },
            {"孔洞": 1, "坐标系": "工件", "单位": "mm"},
        ),
        entity("block.1", "line", "路径块 1", "layer.path", {"points": path_a}, {"段类型": "喷涂"}),
        entity("block.2", "line", "路径块 2", "layer.path", {"points": path_b}, {"段类型": "移动"}),
    ]
    points = []
    for block_id, coordinates, segment_type in (("block.1", path_a, "喷涂"), ("block.2", path_b, "移动")):
        for xyz in coordinates:
            index = len(points) + 1
            points.append({
                "point_id": f"p.{index:03}", "index": index, "block_id": block_id,
                "xyz": xyz, "frame": "工件", "unit": "mm", "segment_type": segment_type,
            })
    tasks = [
        {"task_id": f"task.sample.{status}", "action_id": action_id,
         "message": message, "status": status, "source": "sample"}
        for status, action_id, message in (
            ("failed", "plan.surface_defect", "缺少修复区域参数"),
            ("cancelled", "path.offset", "已收到样例取消终态"),
            ("stale", "export.execute", "方案版本早于当前样例"),
        )
    ]
    return {
        "scene_id": "sample", "project_id": "project.sample",
        "entities": entities, "layers": layers, "points": points, "tasks": tasks,
    }


class PreviewSceneHandler:
    def __init__(self, reply_sink: Callable[[CommandReply], None]) -> None:
        self._reply_sink = reply_sink

    def __call__(self, signal: dict) -> bool:
        try:
            request = signal["request"]
            scene_id = request["payload"]["scene_id"]
            if request["mode"] != "preview" or scene_id not in ("sample", "empty"):
                raise ValueError("invalid preview scene request")
            scene = empty_scene() if scene_id == "empty" else sample_scene()
            reply = reply_to(signal, status="succeeded", source="sample", payload=scene)
        except (KeyError, TypeError, ValueError):
            return False
        self._reply_sink(reply)
        return True

