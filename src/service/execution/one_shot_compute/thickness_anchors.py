"""Bounded point-to-triangle anchoring for ordered thickness samples."""

from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree


@dataclass(frozen=True)
class Anchors:
    face_index: np.ndarray
    vertex_ids: np.ndarray
    barycentric: np.ndarray
    distance: np.ndarray
    reason: np.ndarray

    def projected(self, vertices):
        points = np.full((len(self.face_index), 3), np.nan)
        located = self.face_index >= 0
        points[located] = np.einsum("ij,ijk->ik", self.barycentric[located], vertices[self.vertex_ids[located]])
        return points


def _checkpoint(cancel):
    if cancel is not None and cancel():
        raise InterruptedError("surface thickness anchoring cancelled")


def _closest_points(points, triangle):
    a, b, c = triangle
    ab, ac = b - a, c - a
    squared_ab, squared_ac, product = ab @ ab, ac @ ac, ab @ ac
    denominator = np.linalg.norm(np.cross(ab, ac)) ** 2
    relative = points - a
    along_ab, along_ac = relative @ ab, relative @ ac
    b_weight = (squared_ac * along_ab - product * along_ac) / denominator
    c_weight = (squared_ab * along_ac - product * along_ab) / denominator
    weights = np.column_stack((1 - b_weight - c_weight, b_weight, c_weight))
    outside = np.any(weights < 0, axis=1)
    if np.any(outside):
        pending = relative[outside] + a
        best = np.full(len(pending), np.inf)
        edge_weights = np.empty((len(pending), 3))
        for i, j in ((0, 1), (1, 2), (2, 0)):
            origin, direction = triangle[i], triangle[j] - triangle[i]
            fraction = np.clip((pending - origin) @ direction / (direction @ direction), 0, 1)
            squared = np.sum((pending - origin - fraction[:, None] * direction) ** 2, axis=1)
            closer = squared < best
            edge_weights[closer] = 0
            edge_weights[closer, i] = 1 - fraction[closer]
            edge_weights[closer, j] = fraction[closer]
            best[closer] = squared[closer]
        weights[outside] = edge_weights
    projection = weights @ triangle
    return weights, projection, np.linalg.norm(projection - points, axis=1)


def _compatible(best_ids, face_ids, best_normal, normal, best_projection, projection, tolerance, numerical):
    shared = np.count_nonzero(np.isin(best_ids, face_ids))
    distance = np.linalg.norm(best_projection - projection)
    if best_normal @ normal <= .5:
        return False
    return (shared >= 2 and distance <= 2 * tolerance) or (shared == 1 and distance <= numerical)


def locate_points(vertices, faces, xyz, source_lines=None, tolerance_mm=0, cancel=None):
    vertices, faces, points = np.asarray(vertices), np.asarray(faces), np.asarray(xyz, dtype=float)
    if vertices.ndim != 2 or faces.ndim != 2 or points.ndim != 2 or (
        vertices.shape[1], faces.shape[1], points.shape[1]
    ) != (3, 3, 3):
        raise ValueError("工件、三角面与输入坐标的每行须包含三项。")
    if len(faces) and (faces.min() < 0 or faces.max() >= len(vertices)):
        raise ValueError("工件面角索引越界。")
    if source_lines is not None and len(source_lines) != len(points):
        raise ValueError("来源行号与坐标数量不同。")
    if tolerance_mm < 0 or not np.isfinite(tolerance_mm):
        raise ValueError("贴面容差必须是有效的非负数。")

    count = len(points)
    chosen = np.full(count, -1, dtype=np.int64)
    indices = np.zeros((count, 3), dtype=np.int64)
    barycentric = np.full((count, 3), np.nan)
    distances = np.full(count, np.inf)
    projected = np.empty_like(points)
    normals = np.empty_like(points)
    ambiguous = np.zeros(count, dtype=bool)
    valid = np.flatnonzero(np.isfinite(points).all(axis=1))
    reasons = np.full(count, "invalid_coordinate", dtype=object)
    reasons[valid] = "off_surface"

    if len(valid):
        queries = points[valid]
        search = cKDTree(queries)
        numerical = 64 * np.finfo(float).eps * max(1., float(np.abs(queries).max()))
        tolerance = tolerance_mm + numerical
        bounds = queries.min(axis=0) - tolerance, queries.max(axis=0) + tolerance
        for offset in range(0, len(faces), 8192):
            _checkpoint(cancel)
            tile_faces = faces[offset:offset + 8192]
            triangles = vertices[tile_faces]
            low, high = triangles.min(axis=1), triangles.max(axis=1)
            overlap = np.all(low <= bounds[1], axis=1) & np.all(high >= bounds[0], axis=1)
            for index in np.flatnonzero(overlap):
                triangle = triangles[index]
                normal = np.cross(triangle[1] - triangle[0], triangle[2] - triangle[0])
                magnitude = np.linalg.norm(normal)
                if magnitude <= numerical * np.max(np.linalg.norm(triangle - triangle[0], axis=1)):
                    continue
                normal /= magnitude
                center = (low[index] + high[index]) / 2
                radius = np.linalg.norm(high[index] - center) + tolerance
                candidates = search.query_ball_point(center, radius)
                face = offset + int(index)
                # A long STL face can intersect a dense scan. Work through its candidates in bounded batches.
                for start in range(0, len(candidates), 4096):
                    _checkpoint(cancel)
                    ids = valid[np.asarray(candidates[start:start + 4096], dtype=np.int64)]
                    xyz = points[ids]
                    in_box = np.all(xyz >= low[index] - tolerance, axis=1) & np.all(xyz <= high[index] + tolerance, axis=1)
                    ids = ids[in_box]
                    if not len(ids):
                        continue
                    weights, coordinates, distance = _closest_points(points[ids], triangle)
                    within = distance <= tolerance
                    for point_id, weight, xyz_on_face, delta in zip(ids[within], weights[within],
                                                                   coordinates[within], distance[within]):
                        if chosen[point_id] != -1 and not ambiguous[point_id] and not _compatible(
                            indices[point_id], tile_faces[index], normals[point_id], normal,
                            projected[point_id], xyz_on_face, tolerance, numerical,
                        ):
                            ambiguous[point_id] = True
                        if delta < distances[point_id]:
                            distances[point_id] = delta
                            chosen[point_id] = face
                            indices[point_id] = tile_faces[index]
                            barycentric[point_id] = weight
                            projected[point_id] = xyz_on_face
                            normals[point_id] = normal

    reasons[chosen >= 0] = "anchored"
    reasons[ambiguous] = "ambiguous_surface"
    chosen[ambiguous] = -1
    indices[ambiguous] = 0
    barycentric[ambiguous] = np.nan
    distances[~np.isfinite(distances)] = np.nan
    for array in (chosen, indices, barycentric, distances, reasons):
        array.setflags(write=False)
    return Anchors(chosen, indices, barycentric, distances, reasons)

