"""Surface-constrained strip interpolation of ordered thickness measurements."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from math import cos, radians

import numpy as np
from scipy.spatial import cKDTree

from .thickness_anchors import Anchors, locate_points
from .thickness_passes import detect_passes
from .thickness_polygons import intersect_convex, polygon_area, subtract_convex


ALGORITHM_VERSION = "strip-surface-v1.1"
_STEP_WINDOW = .30
_TURN_LIMIT = cos(radians(30))
_EPS = 1e-9
_FACE_CHUNK = 8192
_MAX_LOCAL_FACES = 300_000
_MAX_FIELD_CELLS = 250_000


@dataclass(frozen=True, slots=True)
class CoverageSource:
    sweep_pair: tuple[int, int]
    source_lines: tuple[int, ...]

    def __str__(self):
        first, second = self.sweep_pair
        lines = "、".join(map(str, sorted(set(self.source_lines))))
        return f"扫线 {first}–{second} · 文件行 {lines}"


@dataclass(frozen=True)
class Sample:
    value_um: float | None
    reason: str
    source_lines: tuple[int, ...] = ()
    source_weights: tuple[float, ...] = ()
    coverage_sources: tuple[CoverageSource, ...] = ()


@dataclass(frozen=True)
class _Patch:
    polygon: np.ndarray
    source: CoverageSource
    weights: np.ndarray
    readings: np.ndarray

    def provenance(self, barycentric):
        weights = np.maximum(0, barycentric @ self.weights)
        weights /= weights.sum()
        return weights

    def sample(self, barycentric):
        weights = self.provenance(barycentric)
        used = weights > _EPS
        return Sample(float(weights @ self.readings), "interpolated",
                      tuple(np.asarray(self.source.source_lines)[used]), tuple(weights[used]))


@dataclass(frozen=True)
class ThicknessField:
    # These coordinates use the same length unit as the input vertices.
    vertices_mm: np.ndarray
    faces: np.ndarray
    values_um: np.ndarray
    source_face: np.ndarray
    source_barycentric: np.ndarray
    anchors: Anchors
    diagnostics: tuple[str, ...]
    _source_triangles: dict[int, np.ndarray]
    _patches: dict[int, tuple[_Patch, ...]]
    _ambiguous: dict[int, tuple[tuple[np.ndarray, tuple[CoverageSource, CoverageSource]], ...]]

    def sample(self, point_mm, face_index=None) -> Sample:
        point = np.asarray(point_mm, dtype=float)
        if point.shape != (3,) or not np.isfinite(point).all():
            return Sample(None, "uncovered")
        ids = self._source_triangles if face_index is None else (face_index,)
        matches = []
        ambiguous = []
        for face in ids:
            tri = self._source_triangles.get(face)
            if tri is None:
                continue
            basis = (tri[1:] - tri[0]).T
            uv = np.linalg.lstsq(basis, point - tri[0], rcond=None)[0]
            if np.linalg.norm(basis @ uv + tri[0] - point) > _EPS * max(1, np.linalg.norm(basis)):
                continue
            for polygon, sources in self._ambiguous.get(face, ()):
                if _contains(polygon, uv):
                    ambiguous.extend(sources)
            barycentric = np.array([1 - uv.sum(), *uv])
            for patch in self._patches.get(face, ()):
                if _contains(patch.polygon, uv):
                    matches.append((patch.source.sweep_pair, patch.sample(barycentric)))
        if ambiguous:
            return _ambiguous_sample(ambiguous)
        if not matches:
            return Sample(None, "uncovered")
        first = matches[0][1]
        if any(not _same_support(first, other) for _, other in matches[1:]):
            return _ambiguous_sample(CoverageSource(pair, match.source_lines) for pair, match in matches)
        return first


def _ambiguous_sample(sources):
    by_pair = defaultdict(set)
    for source in sources:
        by_pair[source.sweep_pair].update(source.source_lines)
    coverage = tuple(CoverageSource(pair, tuple(sorted(lines))) for pair, lines in sorted(by_pair.items()))
    all_lines = tuple(sorted(set().union(*by_pair.values())))
    return Sample(None, "ambiguous_coverage", all_lines, coverage_sources=coverage)


def _same_support(a, b):
    left = dict(zip(a.source_lines, a.source_weights))
    right = dict(zip(b.source_lines, b.source_weights))
    return left.keys() == right.keys() and all(abs(left[key] - right[key]) < 5 * _EPS for key in left)


def _contains(poly, point):
    edges = np.roll(poly, -1, axis=0) - poly
    offsets = point - poly
    cross = edges[:, 0] * offsets[:, 1] - edges[:, 1] * offsets[:, 0]
    tolerance = _EPS * np.linalg.norm(edges, axis=1)
    return bool(np.all(cross >= -tolerance) or np.all(cross <= tolerance))


def _cross2(a, b):
    return a[0] * b[1] - a[1] * b[0]


def _check(cancel):
    if cancel is not None and cancel():
        raise InterruptedError("surface thickness cancelled")


def _unit(vector):
    size = np.linalg.norm(vector)
    return vector / size if size > np.finfo(float).eps else None


class _LocalFaces:
    """Bounded index of faces whose boxes intersect the measurement neighborhood."""

    def __init__(self, vertices, faces, points, padding, cancel):
        indices = []
        bound_lo, bound_hi = points.min(axis=0) - padding, points.max(axis=0) + padding
        size = 0
        for offset in range(0, len(faces), _FACE_CHUNK):
            _check(cancel)
            tri = vertices[faces[offset:offset + _FACE_CHUNK]]
            overlaps = np.all(tri.max(axis=1) >= bound_lo, axis=1) & np.all(tri.min(axis=1) <= bound_hi, axis=1)
            ids = np.flatnonzero(overlaps) + offset
            size += len(ids)
            if size > _MAX_LOCAL_FACES:
                raise ValueError("膜厚局部网格过大，请缩小扫测区域后重试。")
            indices.append(ids)
        self.ids = np.concatenate(indices) if indices else np.empty(0, dtype=int)
        self.faces = faces
        self.vertices = vertices
        self.triangles = vertices[faces[self.ids]]
        self.lo = self.triangles.min(axis=1)
        self.hi = self.triangles.max(axis=1)
        centers = (self.lo + self.hi) * .5
        self.max_radius = float(np.max(np.linalg.norm(self.hi - centers, axis=1), initial=0.))
        self.tree = cKDTree(centers) if len(centers) else None
        self.offsets = {int(face): i for i, face in enumerate(self.ids)}

    def nearby(self, corners, padding):
        if self.tree is None:
            return ()
        low, high = corners.min(axis=0) - padding, corners.max(axis=0) + padding
        center = (low + high) * .5
        ids = np.asarray(self.tree.query_ball_point(center, np.linalg.norm(high - center) + self.max_radius),
                         dtype=np.int64)
        keep = np.all(self.lo[ids] <= high, axis=1) & np.all(self.hi[ids] >= low, axis=1)
        return sorted(int(idx) for idx in ids[keep])


def _conflicting_duplicates(points, readings, lines):
    seen, conflicts = {}, set()
    for index, point in enumerate(points):
        if not np.isfinite(readings[index]) or not np.isfinite(point).all():
            continue
        seen.setdefault(tuple(point), []).append(index)
    diagnostics = []
    for ids in seen.values():
        values = readings[ids]
        if np.ptp(values) > _EPS:
            conflicts.update(ids)
            diagnostics.append("重复位置读数冲突，文件行 " + "、".join(str(lines[i]) for i in ids))
    return conflicts, diagnostics


def _edges(indices, points, valid, axis, step):
    projection = points @ axis
    edges = []
    for i, j in zip(indices, indices[1:]):
        if j != i + 1 or not valid[i] or not valid[j]:
            continue
        length = np.linalg.norm(points[j] - points[i])
        if not (1 - _STEP_WINDOW) * step <= length <= (1 + _STEP_WINDOW) * step:
            continue
        if abs(projection[j] - projection[i]) < length * _TURN_LIMIT:
            continue
        if projection[i] > projection[j]:
            i, j = j, i
        edges.append((float(projection[i]), float(projection[j]), i, j))
    return sorted(edges)


def _overlaps(first, second):
    i = j = 0
    while i < len(first) and j < len(second):
        a, b = first[i], second[j]
        start, end = max(a[0], b[0]), min(a[1], b[1])
        if end - start > np.finfo(float).eps * max(1., abs(start), abs(end)) * 8:
            yield a, b, start, end
        if a[1] <= b[1]:
            i += 1
        else:
            j += 1


def _corner_weights(first, second, lo, hi):
    weights = np.zeros((4, 4))
    for i, (edge, bound) in enumerate(((first, lo), (first, hi), (second, lo), (second, hi))):
        t = np.clip((bound - edge[0]) / (edge[1] - edge[0]), 0, 1)
        col = 0 if i < 2 else 2
        weights[i, col:col + 2] = 1 - t, t
    return weights


def _supported_chart(index, corners, exact, axis, normals, span, cancel):
    normal = _unit(normals.sum(axis=0))
    if normal is None or np.any(normals @ normal < .65):
        return ()
    along = _unit(axis - normal * (axis @ normal))
    if along is None:
        return ()
    across = np.cross(normal, along)
    if (corners[2] - corners[0]) @ across < 0:
        across = -across
    axes = np.column_stack((along, across))
    origin = corners[0]
    chart = (corners - origin) @ axes
    if _cross2(chart[1] - chart[0], chart[2] - chart[0]) <= 0 or _cross2(chart[3] - chart[1], chart[2] - chart[1]) <= 0:
        return ()
    quad = chart[[0, 1, 3, 2]]
    geometry = {}
    edge_faces = defaultdict(list)
    pad = 0.45 * span
    extent = (corners - origin) @ normal
    for offset in index.nearby(corners, pad):
        _check(cancel)
        tri = index.triangles[offset]
        face_axis = _unit(np.cross(tri[1] - tri[0], tri[2] - tri[0]))
        if face_axis is None or face_axis @ normal < .5:
            continue
        projected = (tri - origin) @ axes
        overlap = intersect_convex(projected, quad)
        if not len(overlap):
            continue
        barycentric = _coordinates(overlap, projected)
        offsets = (barycentric @ tri - origin) @ normal
        # Long source triangles extend beyond the chart; test only the cropped section.
        if offsets.min() < extent.min() - pad or offsets.max() > extent.max() + pad:
            continue
        supported_corners = set()
        for corner, point in enumerate(chart):
            if _contains(overlap, point):
                landed = _coordinates(point.reshape(1, 2), projected)[0] @ tri
                tolerance = _EPS * max(1, span) if exact[corner] else pad
                if np.linalg.norm(landed - corners[corner]) <= tolerance:
                    supported_corners.add(corner)
        geometry[offset] = projected, overlap, face_axis, supported_corners
        ids = index.faces[index.ids[offset]]
        for i in range(3):
            edge_faces[tuple(sorted((int(ids[i]), int(ids[(i + 1) % 3]))))].append(offset)

    neighbors = defaultdict(set)
    for touching in edge_faces.values():
        if len(touching) == 2:
            a, b = touching
            if geometry[a][2] @ geometry[b][2] > .5:
                neighbors[a].add(b)
                neighbors[b].add(a)
    seen, components = set(), []
    for start in geometry:
        if start in seen:
            continue
        queue = deque([start])
        seen.add(start)
        reached = [start]
        covered = set()
        while queue:
            active = queue.popleft()
            covered.update(geometry[active][3])
            for face in neighbors[active] - seen:
                seen.add(face)
                reached.append(face)
                queue.append(face)
        if len(covered) == 4:
            components.append(reached)
    if len(components) != 1:
        return ()
    clipped = [(offset, geometry[offset][0], geometry[offset][1]) for offset in sorted(components[0])]
    # A chart through an overhang is not single valued. Ordinary source triangles meet only on edges.
    for i, j in _box_pairs([entry[2] for entry in clipped]):
        if polygon_area(intersect_convex(clipped[i][2], clipped[j][2])) > 1e-9 * span * span:
            return ()
    return chart, clipped


def _coordinates(points, tri):
    basis = (tri[1:] - tri[0]).T
    relative = np.linalg.solve(basis, (points - tri[0]).T).T
    return np.column_stack((1 - relative.sum(axis=1), relative))


def _band(index, coordinates, anchors, readings, lines, pair, first, second, lo, hi, axis, spacing, cancel):
    ids = np.array([first[2], first[3], second[2], second[3]], dtype=int)
    weights = _corner_weights(first, second, lo, hi)
    corners = weights @ coordinates[ids]
    delta = corners[2:] - corners[:2]
    across = delta - (delta @ axis)[:, None] * axis
    distances = np.linalg.norm(across, axis=1)
    if np.any(distances < spacing * (1 - _STEP_WINDOW)) or np.any(distances > spacing * (1 + _STEP_WINDOW)):
        return
    faces = tuple(int(x) for x in anchors.face_index[ids])
    triangles = index.vertices[index.faces[list(faces)]]
    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    exact = np.count_nonzero(weights > _EPS, axis=1) == 1
    chart = _supported_chart(index, corners, exact, axis, normals, max(hi - lo, spacing), cancel)
    if not chart:
        return
    projected_corners, supported = chart
    source = CoverageSource(pair, tuple(int(line) for line in lines[ids]))
    source_readings = readings[ids]
    for offset, projected, overlap in supported:
        for corners_ids in ((0, 1, 3), (0, 3, 2)):
            use = list(corners_ids)
            triangle = projected_corners[use]
            polygon = intersect_convex(overlap, triangle)
            if len(polygon):
                try:
                    poly = _coordinates(polygon, projected)[:, 1:]
                    if polygon_area(poly) <= 1e-15:
                        continue
                    original_weights = _coordinates(projected, triangle) @ weights[use]
                except np.linalg.LinAlgError:
                    continue
                face = int(index.ids[offset])
                yield face, _Patch(poly, source, original_weights, source_readings)


def _box_pairs(polygons):
    boxes = [(polygon.min(axis=0), polygon.max(axis=0)) for polygon in polygons]
    sweep = sorted(range(len(boxes)), key=lambda i: (boxes[i][0][0], i))
    for ordinal, i in enumerate(sweep):
        low, high = boxes[i]
        for index in range(ordinal + 1, len(sweep)):
            j = sweep[index]
            next_low, next_high = boxes[j]
            if next_low[0] >= high[0]:
                break
            if next_low[1] < high[1] and low[1] < next_high[1]:
                yield i, j


def _masked_candidates(candidates, cancel, max_cells):
    filtered, masks = {}, {}
    mask_count = output_count = 0
    for face, entries in sorted(candidates.items()):
        _check(cancel)
        masked = []
        for i, j in _box_pairs([entry.polygon for entry in entries]):
            _check(cancel)
            left, right = entries[i], entries[j]
            if left.source.sweep_pair == right.source.sweep_pair:
                continue
            mask = intersect_convex(left.polygon, right.polygon)
            if polygon_area(mask) > 1e-13:
                sources = (left.source, right.source)
                if left.source.sweep_pair > right.source.sweep_pair:
                    sources = (right.source, left.source)
                masked.append((mask, sources))
                mask_count += 1
                if mask_count > max_cells:
                    raise ValueError("膜厚重叠候选过多，无法在预算内生成。")
        if masked:
            masks[face] = tuple(masked)
        visible = []
        for entry in entries:
            polygons = [entry.polygon]
            for mask, _ in masked:
                polygons = [new for part in polygons for new in subtract_convex(part, mask)]
                if len(polygons) > max_cells:
                    raise ValueError("膜厚裁剪单元过多，无法在预算内生成。")
            visible.extend(_Patch(polygon, entry.source, entry.weights, entry.readings)
                           for polygon in polygons)
            output_count += len(polygons)
            if output_count > max_cells:
                raise ValueError("膜厚裁剪单元过多，无法在预算内生成。")
        if visible:
            filtered[face] = tuple(visible)
    return filtered, masks


def _make_field(index, anchors, diagnostics, patches, masks, max_cells):
    points, triangles, values, sources, barycentric = [], [], [], [], []
    source_triangles = {}
    for face in sorted(patches.keys() | masks.keys()):
        base = index.triangles[index.offsets[face]]
        source_triangles[face] = base.copy()
        for patch in patches.get(face, ()):
            bary = np.column_stack((1 - patch.polygon.sum(axis=1), patch.polygon))
            bary = np.maximum(0, bary)
            bary /= bary.sum(axis=1, keepdims=True)
            start = len(points)
            points.extend(bary @ base)
            values.extend(patch.provenance(w) @ patch.readings for w in bary)
            barycentric.extend(bary)
            for i in range(1, len(bary) - 1):
                triangles.append((start, start + i, start + i + 1))
                sources.append(face)
            if len(triangles) > max_cells:
                raise ValueError("膜厚单元过多，请缩小范围后重试。")
    arrays = (np.asarray(points, float).reshape(-1, 3), np.asarray(triangles, int).reshape(-1, 3),
              np.asarray(values, float), np.asarray(sources, int), np.asarray(barycentric, float).reshape(-1, 3))
    for array in arrays:
        array.setflags(write=False)
    return ThicknessField(*arrays, anchors, tuple(diagnostics), source_triangles, patches, masks)


def generate_field(vertices_mm, faces, xyz_mm, thickness_um, source_lines=None, step_mm=1.,
                   row_spacing_mm=1., tolerance_mm=0., cancel=None, *, max_cells=_MAX_FIELD_CELLS) -> ThicknessField:
    vertices = np.asarray(vertices_mm, dtype=float)
    faces = np.asarray(faces, dtype=np.int64)
    points = np.asarray(xyz_mm, dtype=float)
    readings = np.asarray(thickness_um, dtype=float)
    lines = np.arange(1, len(points) + 1) if source_lines is None else np.asarray(source_lines, dtype=np.int64)
    anchors, passes, coordinates, valid, diagnostics = _scan_state(
        vertices, faces, points, readings, lines, step_mm, row_spacing_mm, tolerance_mm, cancel,
    )
    located = coordinates[anchors.face_index >= 0]
    if not len(located):
        return _make_field(None, anchors, diagnostics, {}, {}, max_cells)
    index = _LocalFaces(vertices, faces, located, max(step_mm, row_spacing_mm) * 1.5 + tolerance_mm, cancel)
    candidates = defaultdict(list)
    total = 0
    for run, (first, second) in enumerate(zip(passes, passes[1:]), start=1):
        _check(cancel)
        if first is None or second is None:
            continue
        u = _unit(points[first[-1]] - points[first[0]])
        v = _unit(points[second[0]] - points[second[-1]])
        if u is None or v is None or u @ v < _TURN_LIMIT:
            continue
        axis = _unit(u + v)
        for a, b, lo, hi in _overlaps(_edges(first, coordinates, valid, axis, step_mm),
                                      _edges(second, coordinates, valid, axis, step_mm)):
            for face, piece in _band(index, coordinates, anchors, readings, lines, (run, run + 1),
                                     a, b, lo, hi, axis, row_spacing_mm, cancel):
                candidates[face].append(piece)
                total += 1
                if total > max_cells:
                    raise ValueError("膜厚候选单元过多，请缩小范围后重试。")
    patches, masks = _masked_candidates(candidates, cancel, max_cells)
    for entries in masks.values():
        for _, sources in entries:
            diagnostics.append("扫线覆盖歧义 · " + " / ".join(map(str, sources)))
    return _make_field(index, anchors, diagnostics, patches, masks, max_cells)


def inspect_sweeps(vertices, faces, points, readings, lines, step, spacing, tolerance, cancel=None):
    *_, diagnostics = _scan_state(vertices, faces, points, readings, lines, step, spacing, tolerance, cancel)
    return tuple(diagnostics)


def _scan_state(vertices, faces, points, readings, lines, step_mm, row_spacing_mm, tolerance_mm, cancel):
    if readings.shape != (len(points),) or lines.shape != (len(points),):
        raise ValueError("膜厚、坐标与源行号的数量必须相等。")
    anchors = locate_points(vertices, faces, points, lines, tolerance_mm, cancel)
    passes, reasons = detect_passes(points, step_mm, row_spacing_mm, cancel=cancel)
    diagnostics = [f"算法 {ALGORITHM_VERSION} · 步距及行距窗口 ±30% · 转角上限 30°", *reasons]
    conflicts, duplicate_notes = _conflicting_duplicates(points, readings, lines)
    diagnostics.extend(duplicate_notes)
    coordinates = anchors.projected(vertices)
    valid = (anchors.face_index >= 0) & np.isfinite(readings) & (readings >= 0)
    if conflicts:
        valid[list(conflicts)] = False
    for number, run in enumerate(passes, 1):
        if run is None:
            diagnostics.append("行归属未定，区间两侧不配对")
            continue
        for first, last in _segments(run, valid, coordinates, step_mm):
            diagnostics.append(f"扫线 {number} · 有效段文件行 {lines[first]}–{lines[last]}")
    return anchors, passes, coordinates, valid, diagnostics


def _segments(run, valid, points, step):
    previous = start = None
    for row in run:
        continuous = (previous is not None and row == previous + 1 and valid[row]
                      and .7 * step <= np.linalg.norm(points[row] - points[previous]) <= 1.3 * step)
        if not continuous:
            if start is not None and previous != start:
                yield start, previous
            start = row if valid[row] else None
        previous = row if valid[row] else None
    if start is not None and previous != start:
        yield start, previous

