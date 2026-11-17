"""Read the fixed sample scene used by GUI preview mode."""
from __future__ import annotations

import json
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

PREVIEW_SCENE_FILENAME = "ORTPSS-PREVIEW-001.json"
DEFAULT_PREVIEW_DATA_DIR = Path(__file__).resolve().parents[2] / "tests" / "data" / "fixed_id"
_LISTS = ("entities", "layers", "points", "tasks")
_SCALARS = {
    "entities": {"entity_id": str, "name": str, "kind": str, "source": str},
    "layers": {"layer_id": str, "name": str, "visible": bool, "opacity": (int, float), "source": str},
    "points": {"point_id": str, "index": int, "block_id": str, "frame": str, "unit": str, "segment_type": str},
    "tasks": {"task_id": str, "action_id": str, "status": str, "message": str, "source": str},
}


class PreviewSceneReader:
    """Load and validate the bundled preview scene from a selectable directory."""

    def __init__(self, root: Path | Callable[[], Path]) -> None:
        self._root = root

    @property
    def path(self) -> Path:
        directory = self._root() if callable(self._root) else self._root
        return directory / PREVIEW_SCENE_FILENAME

    def read(self) -> dict[str, Any]:
        path = self.path
        try:
            with path.open("r", encoding="utf-8") as stream:
                scene = json.load(stream)
        except (OSError, ValueError, RecursionError) as exc:
            raise ValueError(f"Could not read preview scene at {path}: {exc}") from exc
        try:
            _validate_scene(scene, path)
        except RecursionError as exc:
            raise _invalid(path, "scene", "is nested too deeply") from exc
        return scene


def _invalid(path: Path, where: str, requirement: str) -> ValueError:
    return ValueError(f"Invalid preview scene at {path}: {where} {requirement}")


def _validate_scene(scene: Any, path: Path) -> None:
    if not isinstance(scene, dict):
        raise _invalid(path, "top level", "must be an object")
    for key in ("scene_id", "project_id", *_LISTS):
        if key not in scene:
            raise _invalid(path, "scene", f"is missing required field '{key}'")
    if scene["scene_id"] != "sample":
        raise _invalid(path, "'scene_id'", "must be 'sample'")
    if scene["project_id"] is not None and not isinstance(scene["project_id"], str):
        raise _invalid(path, "'project_id'", "must be a string or null")
    for collection in _LISTS:
        rows = scene[collection]
        if not isinstance(rows, list):
            raise _invalid(path, f"'{collection}'", "must be a list")
        seen = set()
        id_field = {"entities": "entity_id", "layers": "layer_id"}.get(collection)
        for index, row in enumerate(rows):
            where = f"'{collection}[{index}]'"
            if not isinstance(row, dict):
                raise _invalid(path, where, "must be an object")
            for field, expected in _SCALARS[collection].items():
                if field not in row:
                    raise _invalid(path, where, f"is missing required field '{field}'")
                value = row[field]
                if not isinstance(value, expected) or (type(value) is bool and expected is not bool):
                    label = "a number" if field == "opacity" else expected.__name__
                    raise _invalid(path, f"{where}.{field}", f"must be {label}")
                if field == "opacity" and not 0 <= value <= 1:
                    raise _invalid(path, f"{where}.opacity", "must be between 0 and 1")
            if id_field:
                if row[id_field] in seen:
                    raise _invalid(path, where, f"duplicates {id_field} '{row[id_field]}'")
                seen.add(row[id_field])
            if collection == "entities":
                for field in ("parent_id", "layer_id"):
                    if field in row and row[field] is not None and not isinstance(row[field], str):
                        raise _invalid(path, f"{where}.{field}", "must be a string or null")
                if "geometry" in row and row["geometry"] is not None and not isinstance(row["geometry"], dict):
                    raise _invalid(path, f"{where}.geometry", "must be an object")
                if "properties" in row and not isinstance(row["properties"], dict):
                    raise _invalid(path, f"{where}.properties", "must be an object")
                _validate_geometry(row.get("geometry") or {}, path, where)
            if collection == "points" and "xyz" in row:
                _validate_coordinates(row["xyz"], path, f"{where}.xyz")
            if collection == "tasks" and row.get("progress") is not None:
                progress = row["progress"]
                if type(progress) not in (int, float) or not 0 <= progress <= 1:
                    raise _invalid(path, f"{where}.progress", "must be between 0 and 1")
    if not _is_json_value(scene):
        raise _invalid(path, "scene", "must contain only finite JSON values")


def _validate_geometry(geometry: dict, path: Path, where: str) -> None:
    for field in ("points", "coordinates", "bounds"):
        if field in geometry:
            value = geometry[field]
            if not isinstance(value, list):
                raise _invalid(path, f"{where}.geometry.{field}", "must be a list")
            if field == "coordinates" and value and isinstance(value[0], (int, float)):
                _validate_coordinates(value, path, f"{where}.geometry.{field}")
            else:
                for i, point in enumerate(value):
                    _validate_coordinates(point, path, f"{where}.geometry.{field}[{i}]")
    holes = geometry.get("holes", [])
    if not isinstance(holes, list):
        raise _invalid(path, f"{where}.geometry.holes", "must be a list")
    for index, hole in enumerate(holes):
        if not isinstance(hole, list):
            raise _invalid(path, f"{where}.geometry.holes[{index}]", "must be a list")
        for point_index, point in enumerate(hole):
            _validate_coordinates(point, path, f"{where}.geometry.holes[{index}][{point_index}]")


def _validate_coordinates(value: Any, path: Path, where: str) -> None:
    if (not isinstance(value, list) or len(value) != 3
            or any(type(n) not in (int, float) or not -math.inf < n < math.inf for n in value)):
        raise _invalid(path, where, "must be a three-number coordinate")


def _is_json_value(value: Any) -> bool:
    if value is None or isinstance(value, (str, bool, int)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_is_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(key, str) and _is_json_value(item) for key, item in value.items())
    return False

