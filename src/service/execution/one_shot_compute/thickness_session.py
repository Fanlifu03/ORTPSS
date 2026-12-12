"""Snapshot, bind and budget the ordered thickness operations for one service."""

from dataclasses import dataclass
from functools import cached_property
from math import isfinite
from pathlib import Path
from threading import RLock
from uuid import uuid4
from weakref import WeakKeyDictionary, WeakValueDictionary

import numpy as np

from core.contracts.thickness_messages import ThicknessTarget
from core.contracts.workpiece_geometry import geometry_for, move_points
from .thickness_input import read_thickness_csv

_MIB = 1 << 20


@dataclass(frozen=True)
class ThicknessPreview:
    token: str
    target: ThicknessTarget
    model_name: str
    batch: object
    scale_mm: float
    uncertainty: tuple | None
    memory: object

    @cached_property
    def summary(self):
        rows = self.batch.rows
        valid_count = sum(row.thickness_um is not None and row.xyz_mm is not None and not row.issues for row in rows)
        valid_xyz = [row.xyz for row in rows if row.xyz is not None]
        ranges = {axis: [min(column), max(column)] for axis, column in zip("xyz", zip(*valid_xyz))}
        problems = [{"line": row.line, "reason": "，".join(row.issues)} for row in rows if row.issues]
        return {
            "token": self.token, "target_name": self.model_name, "scale_diagnostic": f"1 STL = {self.scale_mm:g} mm",
            "valid_count": valid_count, "total_count": len(rows), "ranges": ranges,
            "sample": [{"line": row.line, "xyz": row.xyz, "thickness": row.thickness} for row in rows[:8]],
            "problems": problems, "coordinate_unit": self.batch.coordinate_unit,
            "thickness_unit": self.batch.thickness_unit, "sha256": self.batch.digest,
        }


@dataclass(frozen=True)
class Measurement:
    preview: ThicknessPreview
    anchors: object | None
    memory: object

    @property
    def token(self):
        return self.preview.token


@dataclass(frozen=True)
class SurfaceThickness:
    measurement: Measurement
    settings: tuple
    field: object
    anchors: object
    source_faces: np.ndarray
    source_vertex_ids: np.ndarray
    reference_pose: tuple
    memory: object

    def key(self):
        return self.measurement.token, self.settings


class ThicknessSession:
    def __init__(self, manager, history):
        self.manager = manager
        self.history = history
        self._lock = RLock()
        self._instances = WeakKeyDictionary()
        self._previews = {}
        self._measurements = WeakValueDictionary()
        self._epochs = {}
        self._closed = set()

    def target(self, session, block, name, frame, revision, mesh):
        with self._lock:
            instance = self._instances.get(block)
            if instance is None:
                instance = self._instances[block] = uuid4().hex
        reference = geometry_for(mesh)
        topology = reference.topology if reference is not None and reference.frame == frame else None
        return ThicknessTarget(session, name, frame, revision, instance, topology)

    def discard(self, session, *, token=None, close=False):
        retired = None
        with self._lock:
            if close:
                self._closed.add(session)
            preview = self._previews.get(session)
            if token is None or (preview is not None and preview.token == token):
                retired = self._previews.pop(session, None)
                self._epochs.pop(session, None)
        # The snapshot may release a shared memory reservation when the last reference is dropped.
        del retired

    def _find_measurement(self, target, token):
        with self._lock:
            record = self._measurements.get(token)
        if record is None or record.preview.target.binding != target.binding:
            raise ValueError("当前测量已变更，请重新选择或导入。")
        return record

    def build(self, operation, payload, target, mesh, model_name, check_cancelled):
        from .surface_thickness import generate_field, inspect_sweeps, locate_points

        session = target.session
        reference = geometry_for(mesh)
        trusted = reference is not None and reference.trusted and reference.frame == target.frame
        if operation == "preview":
            epoch = uuid4().hex
            with self._lock:
                if session in self._closed:
                    raise ValueError("膜厚会话已关闭。")
                retired = self._previews.pop(session, None)
                self._epochs[session] = epoch
            del retired
            path = Path(payload["path"])
            size = path.stat().st_size
            scale = _number(payload.get("stl_scale_mm", 1), "工件尺度")
            if reference is not None and reference.scale_mm is not None and scale != reference.scale_mm:
                raise ValueError(f"工件已声明 1 STL 单位 = {reference.scale_mm:g} mm。")
            memory = self.history.reserve_auxiliary_memory(4 * _MIB + size * 96)
            try:
                batch = read_thickness_csv(
                    path, mapping=payload.get("mapping"), coordinate_unit=payload.get("coordinate_unit", "mm"),
                    thickness_unit=payload.get("thickness_unit", "µm"), max_bytes=size, cancel=check_cancelled,
                )
                check_cancelled()
                if not any(row.xyz_mm is not None and row.thickness_um is not None and not row.issues for row in batch.rows):
                    raise ValueError("CSV 没有可导入的有效测点。")
                memory.resize(_MIB + batch.retained_bytes * 4)
                preview = ThicknessPreview(epoch, target, model_name, batch, scale,
                                          _uncertainty(payload.get("uncertainty")), memory)
                preview.summary  # Build preview statistics on the worker, before handing the snapshot to Qt.
                return preview
            except BaseException:
                memory.close()
                raise
        if operation == "confirm":
            token = payload.get("token")
            with self._lock:
                previous = self._measurements.get(token)
                preview = self._previews.get(session)
                if self._epochs.get(session) == token and previous is not None and previous.preview.target == target:
                    return previous
            if preview is None or preview.token != token or preview.target != target:
                raise ValueError("预览已失效，请刷新预览后确认。")
            memory = self.history.reserve_auxiliary_memory(_MIB + 360 * len(preview.batch.rows))
            anchors = None
            try:
                if trusted:
                    spatial = self.history.reserve_auxiliary_memory(12 * _MIB + 240 * len(preview.batch.rows))
                    try:
                        points, _, lines = _input_arrays(preview, reference)
                        anchors = locate_points(mesh.vertices, mesh.faces, points, lines, cancel=check_cancelled)
                    finally:
                        spatial.close()
            except BaseException:
                memory.close()
                raise
            return Measurement(preview, anchors, memory)
        if operation not in {"generate", "inspect"}:
            raise ValueError("未知膜厚操作。")
        measurement = self._find_measurement(target, payload.get("measurement"))
        if not trusted:
            raise ValueError("工件未绑定可信的原始 STL 坐标，请恢复原位姿或重新导入原 STL。")
        settings = (_number(payload.get("d_mm"), "沿线步距"), _number(payload.get("s_mm"), "扫线间距"),
                    _number(payload.get("position_tolerance_mm", 0), "贴面容差", zero=True))
        count = len(measurement.preview.batch.rows)
        if operation == "inspect":
            temporary = self.history.reserve_auxiliary_memory(12 * _MIB + 470 * count)
            try:
                points, readings, lines = _input_arrays(measurement.preview, reference)
                return inspect_sweeps(mesh.vertices, mesh.faces, points, readings, lines,
                                      *(value / measurement.preview.scale_mm for value in settings), cancel=check_cancelled)
            finally:
                temporary.close()
        temporary = self.history.reserve_auxiliary_memory(48 * _MIB + min(192 * _MIB, 160 * len(mesh.faces)) + 480 * count)
        cell_limit = min(250_000, 4 * len(mesh.faces) + 16 * count)
        memory = None
        try:
            memory = self.history.reserve_auxiliary_memory(2 * _MIB + 4_096 * cell_limit + 320 * count)
            points, readings, lines = _input_arrays(measurement.preview, reference)
            scale = measurement.preview.scale_mm
            field = generate_field(mesh.vertices, mesh.faces, points, readings, lines,
                                   *(value / scale for value in settings), cancel=check_cancelled, max_cells=cell_limit)
            check_cancelled()
            source_faces = np.asarray(sorted(field._source_triangles), dtype=np.int64)
            source_vertex_ids = np.asarray(mesh.faces[source_faces]).copy()
            source_faces.setflags(write=False)
            source_vertex_ids.setflags(write=False)
            estimated = (len(field.faces) * 1152 + field.vertices_mm.nbytes * 7 + field.faces.nbytes * 6
                         + 320 * count + source_vertex_ids.nbytes + _MIB)
            memory.resize(estimated)
            return SurfaceThickness(measurement, settings, field, field.anchors, source_faces, source_vertex_ids,
                                    reference.pose, memory)
        except BaseException:
            if memory is not None:
                memory.close()
            raise
        finally:
            temporary.close()

    def publish(self, operation, value, target):
        with self._lock:
            session = target.session
            if session in self._closed:
                raise ValueError("膜厚会话已关闭。")
            if operation == "preview":
                if self._epochs.get(session) != value.token:
                    raise ValueError("预览请求已取消或被替代。")
                self._previews[session] = value
            elif operation == "confirm":
                if self._measurements.get(value.token) is value:
                    return
                if self._previews.get(session) is not value.preview:
                    raise ValueError("预览已取消或被替代。")
                self._measurements[value.token] = value
                self._previews.pop(session, None)

    def release_unpublished(self, operation, value):
        if operation == "confirm":
            with self._lock:
                if self._measurements.get(value.token) is value:
                    return
        if operation != "inspect":
            value.memory.close()


def _number(value, label, *, zero=False):
    if type(value) not in (int, float) or not isfinite(value) or value < 0 or (value == 0 and not zero):
        raise ValueError(f"{label}必须是有效的{'非负数' if zero else '正数'}。")
    return float(value)


def _uncertainty(value):
    if value is None:
        return None
    if not isinstance(value, dict) or not value.get("unit") or not value.get("source"):
        raise ValueError("测量不确定性需要数值、单位和来源。")
    return _number(value.get("value"), "测量不确定性", zero=True), str(value["unit"]), str(value["source"])


def _input_arrays(preview, reference):
    rows = preview.batch.rows
    points = np.asarray([row.xyz_mm if row.xyz_mm is not None else (np.nan,) * 3 for row in rows])
    readings = np.asarray([row.thickness_um if row.thickness_um is not None and not row.issues else np.nan for row in rows])
    lines = np.asarray([row.line for row in rows], dtype=np.int64)
    return move_points(points / preview.scale_mm, reference.pose), readings, lines
