"""Offline calibrated pixel-to-mesh projection (VTK locator + NumPy camera rays)."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from typing import Any, Callable

import numpy as np
import vtk
from vtk.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray

from core.contracts.surface_projection import scene_distortion_coefficients, scene_mesh_revision, validate_scene

ALGORITHM_VERSION = "surface-projection-v1"


def _locator(vertices: Any, faces: Any):
    v = np.asarray(vertices, dtype=np.float64)
    f = np.asarray(faces)
    if v.ndim != 2 or v.shape[1] != 3 or len(v) == 0 or not np.isfinite(v).all():
        raise ValueError("vertices must be a finite Nx3 array")
    if (f.ndim != 2 or f.shape[1] != 3 or len(f) == 0 or not np.issubdtype(f.dtype, np.integer)
            or (f < 0).any() or (f >= len(v)).any()):
        raise ValueError("faces must be an Mx3 triangle index array")
    f = np.ascontiguousarray(f, dtype=np.int64)
    normals = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    areas2 = np.linalg.norm(normals, axis=1)
    degenerate = np.flatnonzero(~np.isfinite(areas2) | (areas2 <= 1e-15))
    if len(degenerate):
        raise ValueError(f"degenerate triangles at face indices {degenerate[:20].tolist()}")
    points = vtk.vtkPoints()
    points.SetDataTypeToDouble()
    points.SetData(numpy_to_vtk(v, deep=True))
    cells = vtk.vtkCellArray()
    ids = np.column_stack((np.full(len(f), 3, dtype=np.int64), f)).reshape(-1)
    cells.SetCells(len(f), numpy_to_vtkIdTypeArray(ids, deep=True))
    poly = vtk.vtkPolyData()
    poly.SetPoints(points)
    poly.SetPolys(cells)
    locator = vtk.vtkStaticCellLocator()
    locator.SetDataSet(poly)
    locator.BuildLocator()
    return v, f, locator, normals / areas2[:, None]


def _validate_camera(K: Any, T: Any):
    k = np.asarray(K, dtype=np.float64)
    t = np.asarray(T, dtype=np.float64)
    if k.shape != (3, 3) or t.shape != (4, 4) or not np.isfinite(k).all() or not np.isfinite(t).all():
        raise ValueError("K and T_camera_from_workpiece must be finite 3x3 and 4x4 matrices")
    if (k[0, 0] <= 0 or k[1, 1] <= 0 or k[0, 1] != 0 or k[1, 0] != 0
            or not np.array_equal(k[2], [0, 0, 1]) or not np.allclose(t[3], [0, 0, 0, 1], atol=1e-9)):
        raise ValueError("camera matrices are singular or malformed")
    r = t[:3,:3]
    if not np.allclose(r.T @ r, np.eye(3), atol=1e-6) or np.linalg.det(r) <= 0:
        raise ValueError("camera extrinsic rotation must be proper rigid rotation")
    return k, t


def _distort_normalized(point, coefficients):
    """Apply OpenCV Brown–Conrady distortion and return its analytic Jacobian."""
    k1, k2, p1, p2, k3, k4, k5, k6 = coefficients
    x, y = point
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        r2 = x*x + y*y
        r4, r6 = r2*r2, r2*r2*r2
        numerator = 1 + k1*r2 + k2*r4 + k3*r6
        denominator = 1 + k4*r2 + k5*r4 + k6*r6
        radial = numerator / denominator
        dr = ((k1 + 2*k2*r2 + 3*k3*r4)*denominator
              - numerator*(k4 + 2*k5*r2 + 3*k6*r4)) / denominator**2
        distorted = np.array([x*radial + 2*p1*x*y + p2*(r2 + 2*x*x),
                              y*radial + p1*(r2 + 2*y*y) + 2*p2*x*y])
        jacobian = np.array([[radial + 2*x*x*dr + 2*p1*y + 6*p2*x,
                              2*x*y*dr + 2*p1*x + 2*p2*y],
                             [2*x*y*dr + 2*p1*x + 2*p2*y,
                              radial + 2*y*y*dr + 6*p1*y + 2*p2*x]])
        determinant = np.linalg.det(jacobian)
    if (not np.isfinite(distorted).all() or not np.isfinite(jacobian).all()
            or not np.isfinite([radial, denominator, determinant]).all()
            or radial <= 0 or denominator <= 0 or determinant <= 1e-15):
        return None
    return distorted, jacobian


def _undistort_normalized(target, coefficients):
    """Invert Brown–Conrady distortion with bounded damped Newton steps."""
    target = np.asarray(target, dtype=np.float64)
    if coefficients is None:
        return target
    point = target.copy()
    for _ in range(30):
        forward = _distort_normalized(point, coefficients)
        if forward is None:
            return None
        residual = forward[0] - target
        error = float(np.linalg.norm(residual, ord=np.inf))
        if error <= 1e-12:
            return point
        try:
            step = np.linalg.solve(forward[1], residual)
        except np.linalg.LinAlgError:
            return None
        accepted = False
        scale = 1.0
        for _ in range(13):
            candidate = point - scale*step
            trial = _distort_normalized(candidate, coefficients)
            if trial is not None and np.linalg.norm(trial[0] - target, ord=np.inf) < error:
                point = candidate
                accepted = True
                break
            scale *= 0.5
        if not accepted:
            return None
    forward = _distort_normalized(point, coefficients)
    if forward is not None and np.linalg.norm(forward[0] - target, ord=np.inf) <= 1e-12:
        return point
    return None


def _make_context(vertices, faces, K, T, *, distortion_model="none", distortion_coefficients=None):
    coefficients = scene_distortion_coefficients({"distortion_model": distortion_model,
                                                   "distortion_coefficients": distortion_coefficients})
    padded_coefficients = None
    if coefficients is not None and any(coefficients):
        padded_coefficients = np.pad(np.asarray(coefficients, dtype=np.float64),
                                     (0, 8 - len(coefficients)))
    k, transform = _validate_camera(K, T)
    v, f, locator, normals = _locator(vertices, faces)
    R = transform[:3, :3]
    lo, hi = v.min(axis=0), v.max(axis=0)
    return {
        "vertices": v, "faces": f, "locator": locator,
        "inverse_K": np.linalg.inv(k), "rotation_transpose": R.T,
        "camera_origin": -R.T @ transform[:3, 3],
        "bounds_min": lo, "bounds_max": hi,
        "ray_margin": max(1e-7, float(np.linalg.norm(hi - lo)) * 1e-9),
        "face_normals": normals,
        "distortion_coefficients": padded_coefficients,
    }


def _hit(pixel, image_size, context):
    locator = context["locator"]
    u, vv = map(float, pixel)
    w, h = image_size
    if not np.isfinite([u, vv]).all() or not (0 <= u < w and 0 <= vv < h):
        return {"status":"invalid_input","reason":"pixel_out_of_bounds","workpiece_xyz_mm":None,"normal_workpiece":None,"face_id":None,"distance_mm":None}
    dc = context["inverse_K"] @ np.array([u, vv, 1.0])
    undistorted = _undistort_normalized(dc[:2], context["distortion_coefficients"])
    if undistorted is None:
        return {"status":"invalid_input","reason":"distortion_not_invertible","workpiece_xyz_mm":None,"normal_workpiece":None,"face_id":None,"distance_mm":None}
    dc[:2] = undistorted
    dc /= np.linalg.norm(dc)
    origin = context["camera_origin"]
    direction = context["rotation_transpose"] @ dc
    lo, hi = context["bounds_min"], context["bounds_max"]
    # Slab intersection establishes a finite locator segment without a hard-coded ray length.
    near, far = -np.inf, np.inf
    for axis in range(3):
        if abs(direction[axis]) < 1e-15:
            if origin[axis] < lo[axis] or origin[axis] > hi[axis]:
                return {"status":"miss","reason":"no_forward_intersection","workpiece_xyz_mm":None,"normal_workpiece":None,"face_id":None,"distance_mm":None}
            continue
        a, b = (lo[axis]-origin[axis])/direction[axis], (hi[axis]-origin[axis])/direction[axis]
        near, far = max(near,min(a,b)), min(far,max(a,b))
    if far < near:
        return {"status":"miss","reason":"no_forward_intersection","workpiece_xyz_mm":None,"normal_workpiece":None,"face_id":None,"distance_mm":None}
    margin = context["ray_margin"]
    start_s = max(near - margin, 1e-8)
    end_s = far + margin
    if end_s <= start_s:
        return {"status":"miss","reason":"no_forward_intersection","workpiece_xyz_mm":None,"normal_workpiece":None,"face_id":None,"distance_mm":None}
    a = origin + start_s*direction; b = origin + end_s*direction
    points = vtk.vtkPoints()
    points.SetDataTypeToDouble()
    cell_ids = vtk.vtkIdList()
    generic_cell = vtk.vtkGenericCell()
    locator.IntersectWithLine(a, b, 1e-9, points, cell_ids, generic_cell)
    candidates = []
    for i in range(points.GetNumberOfPoints()):
        xyz = np.asarray(points.GetPoint(i)); dist = float(np.dot(xyz-origin,direction))
        if dist > 1e-8: candidates.append((dist, xyz, int(cell_ids.GetId(i))))
    if not candidates:
        return {"status":"miss","reason":"no_forward_intersection","workpiece_xyz_mm":None,"normal_workpiece":None,"face_id":None,"distance_mm":None}
    dist, xyz, face_id = min(candidates, key=lambda c:c[0])
    n = context["face_normals"][face_id]
    if not np.isfinite(xyz).all() or not np.isfinite(n).all():
        return {"status":"invalid_front_hit","reason":"degenerate_front_face","workpiece_xyz_mm":None,"normal_workpiece":None,"face_id":None,"distance_mm":None}
    return {"status":"hit","reason":None,"workpiece_xyz_mm":xyz.tolist(),"normal_workpiece":n.tolist(),"face_id":face_id,"distance_mm":dist}


def _faces_share_edge(context, first, second):
    if first == second:
        return True
    vertices, faces = context["vertices"], context["faces"]
    # Binary STL can preserve triangle-local vertex indices. Compare positions
    # to find shared edges without welding or changing the original face IDs.
    a, b = vertices[faces[first]], vertices[faces[second]]
    return np.count_nonzero(np.all(a[:, None] == b, axis=2)) >= 2


def _chord_deviation(first, last, interior):
    chord = last - first
    squared_length = float(chord @ chord)
    delta = np.asarray(interior) - first
    if squared_length > 0.0:
        ratios = np.clip(delta @ chord / squared_length, 0.0, 1.0)
        delta -= ratios[:, None] * chord
    return float(np.max(np.linalg.norm(delta, axis=1)))


def project_point(vertices, faces, K, T_camera_from_workpiece, pixel, image_size, *,
                  distortion_model="none", distortion_coefficients=None):
    """Project one original-image pixel; mesh coordinates and distances are mm."""
    context = _make_context(vertices, faces, K, T_camera_from_workpiece,
                            distortion_model=distortion_model, distortion_coefficients=distortion_coefficients)
    return _hit(pixel, image_size, context)


def project_annotations(vertices, faces, K, T_camera_from_workpiece, annotations, image_size,
                        *, mesh_revision=None, check_cancelled: Callable[[], None] | None = None,
                        surface_tolerance_mm=0.1, max_pixel_step=6.0,
                        max_subdivision_depth=12, max_samples_per_contour=20000,
                        max_normal_change_degrees=20.0, distortion_model="none",
                        distortion_coefficients=None):
    context = _make_context(vertices, faces, K, T_camera_from_workpiece,
                            distortion_model=distortion_model, distortion_coefficients=distortion_coefficients)
    points=[]; contours=[]; diagnostics=[]
    for ann in annotations:
        if check_cancelled: check_cancelled()
        if ann.get("kind", "point") == "point":
            points.append({"annotation_id":ann.get("id"),"pixel":ann.get("pixel"),**_hit(ann.get("pixel",[]),image_size,context)})
        elif ann.get("kind") == "contour":
            rings=[]
            used_samples=0
            for ring in ann.get("rings",[]):
                samples=[]; segments=[]
                pixels=ring.get("pixels",[]); n=len(pixels)
                ring_closed = bool(ring.get("closed", ann.get("closed", False)))
                if n < (3 if ring_closed else 2):
                    rings.append({"ring_id":ring.get("id"),"status":"failed","reason":"insufficient_vertices","points":[],"segments":[]})
                    continue
                edge_count=n if ring_closed else max(0,n-1)
                for ei in range(edge_count):
                    if check_cancelled: check_cancelled()
                    p0=np.asarray(pixels[ei],float); p1=np.asarray(pixels[(ei+1)%n],float)
                    cache={}
                    measured_max_chord_error = 0.0
                    accepted_max_chord_error = 0.0
                    def sample(tau):
                        key=round(float(tau),14)
                        if key not in cache:
                            if used_samples+len(cache)>=max_samples_per_contour:
                                return None
                            q=p0+(p1-p0)*tau
                            cache[key]={"edge_index": ei, "t":float(tau),"pixel":q.tolist(),**_hit(q,image_size,context)}
                        return cache[key]
                    def recurse(ta,tb,depth):
                        if check_cancelled: check_cancelled()
                        sa,sb=sample(ta),sample(tb)
                        if sa is None or sb is None: return [(ta,tb,"failed","sample_budget_exhausted")]
                        mid=(ta+tb)*.5; qs=[sample(ta+(tb-ta)*q) for q in (.25,.5,.75)]
                        if any(q is None for q in qs): return [(ta,tb,"failed","sample_budget_exhausted")]
                        all_samples=[sa,*qs,sb]
                        invalid=[q for q in all_samples if q["status"]!="hit"]
                        if invalid:
                            issue=invalid[0]
                            if depth>=max_subdivision_depth: return [(ta,tb,"failed",issue.get("reason") or "visibility_discontinuity")]
                            return recurse(ta,mid,depth+1)+recurse(mid,tb,depth+1)
                        xyz_a=np.asarray(sa["workpiece_xyz_mm"]); xyz_b=np.asarray(sb["workpiece_xyz_mm"])
                        nonlocal measured_max_chord_error
                        chord_error = _chord_deviation(xyz_a, xyz_b, [q["workpiece_xyz_mm"] for q in qs])
                        measured_max_chord_error = max(measured_max_chord_error, chord_error)
                        normal_change=max(float(np.degrees(np.arccos(np.clip(np.dot(sa["normal_workpiece"],q["normal_workpiece"]),-1,1)))) for q in [*qs,sb])
                        faces_seen=[sa["face_id"],*(q["face_id"] for q in qs),sb["face_id"]]
                        connected = all(_faces_share_edge(context, a, b) for a, b in zip(faces_seen, faces_seen[1:]))
                        depths=[sa["distance_mm"],*(q["distance_mm"] for q in qs),sb["distance_mm"]]
                        depth_jump=max(depths)-min(depths) > max(surface_tolerance_mm*4, 1.0)
                        pixel_span=np.linalg.norm((p1-p0)*(tb-ta))
                        limits = (
                            (depth_jump, "depth_discontinuity"),
                            (not connected, "face_discontinuity"),
                            (normal_change > max_normal_change_degrees, "normal_discontinuity"),
                            (chord_error > surface_tolerance_mm, "surface_tolerance_exceeded"),
                            (pixel_span > max_pixel_step, "pixel_step_exceeded"),
                        )
                        reason = next((reason for exceeded, reason in limits if exceeded), None)
                        if reason:
                            if depth >= max_subdivision_depth:
                                return [(ta, tb, "failed", reason)]
                            return recurse(ta,mid,depth+1)+recurse(mid,tb,depth+1)
                        nonlocal accepted_max_chord_error
                        accepted_max_chord_error = max(accepted_max_chord_error, chord_error)
                        return [(ta,tb,"valid",None)]
                    edge_ranges=recurse(0.,1.,0)
                    used_samples += len(cache)
                    diagnostics.append({"type":"contour_sampling","annotation_id":ann.get("id"),"ring_id":ring.get("id"),"edge_index":ei,"measured_max_chord_deviation_mm":measured_max_chord_error,"max_accepted_chord_deviation_mm":accepted_max_chord_error})
                    sample_parameters = sorted(cache)
                    samples.extend(cache[t] for t in sample_parameters)
                    for a,b,state,reason in edge_ranges:
                        start = bisect_left(sample_parameters, a - 1e-12)
                        stop = bisect_right(sample_parameters, b + 1e-12)
                        selected = [cache[t] for t in sample_parameters[start:stop]]
                        segments.append({"edge_index":ei,"t_start":a,"t_end":b,"status":state,"reason":reason,"samples":selected})
                valid=bool(segments) and all(s["status"]=="valid" for s in segments)
                state="valid_closed" if valid and ring_closed else ("valid" if valid else ("partial" if any(s["status"]=="valid" for s in segments) else "failed"))
                rings.append({"ring_id":ring.get("id"),"role":ring.get("role"),"status":state,"reason":None if valid else "one_or_more_edges_invalid","points":samples,"segments":segments})
            closed=bool(rings) and all(r["status"]=="valid_closed" for r in rings)
            fully_valid=bool(rings) and all(r["status"] in ("valid","valid_closed") for r in rings)
            contour_status="valid_closed" if closed else ("valid" if fully_valid else ("partial" if any(s["status"]=="valid" for r in rings for s in r["segments"]) else "failed"))
            contours.append({"annotation_id":ann.get("id"),"status":contour_status,"reason":None if fully_valid else "contour_not_fully_valid","rings":rings})
        else:
            raise ValueError(f"unsupported annotation kind: {ann.get('kind')}")
    results_statuses = [p["status"] for p in points] + [c["status"] for c in contours]
    if all(state in {"hit", "valid", "valid_closed"} for state in results_statuses):
        overall_status = "ok"
    elif all(state in {"miss", "invalid_input", "invalid_front_hit", "failed"} for state in results_statuses):
        overall_status = "failed"
    else:
        overall_status = "partial"
    return {"algorithm_version":ALGORITHM_VERSION,"mesh_revision":mesh_revision,"status":overall_status,"points":points,"contours":contours,"diagnostics":diagnostics}


def project_scene(vertices, faces, scene, *, mesh_revision=None, check_cancelled=None):
    """Validate a scene manifest and project its annotations against supplied mesh arrays."""
    validate_scene(scene)
    image, camera, mesh = scene["image"], scene["camera"], scene["mesh"]
    distortion_coefficients = scene_distortion_coefficients(camera)
    declared_revision = scene_mesh_revision(scene)
    if mesh_revision is not None and declared_revision != mesh_revision:
        raise ValueError("stale_mesh")
    result = project_annotations(
        vertices, faces, camera["K"], camera["T_camera_from_workpiece"], scene["annotations"],
        (image["width"], image["height"]), mesh_revision=declared_revision, check_cancelled=check_cancelled,
        distortion_model=camera.get("distortion_model", "none"),
        distortion_coefficients=list(distortion_coefficients) if distortion_coefficients is not None else None,
    )
    result.update(
        camera_id=camera.get("camera_id"),
        source_image_id=image.get("image_id"),
        mesh_id=mesh.get("mesh_id"),
    )
    return result
