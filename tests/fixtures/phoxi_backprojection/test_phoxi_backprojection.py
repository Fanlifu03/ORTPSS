"""Acceptance on native distorted pixels and camera/table-frame STL geometry."""
import json
from pathlib import Path

import numpy as np
import pytest
import trimesh
from PIL import Image

from service.execution.one_shot_compute.surface_projection import project_scene


ROOT = Path(__file__).resolve().parent


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def scene_pairs():
    index = read_json(ROOT / "index.json")
    for case in index["cases"] + index["camera_frame_cases"]:
        for kind in ("scan", "field", "rim"):
            if kind + "_scene" in case:
                yield pytest.param(case[kind + "_scene"], case[kind + "_truth"],
                                   id=f"{case['frame']}-{kind}-{case.get('coordinate_frame', 'table')}")


def native_pixels(workpiece_xyz, camera):
    """Forward projection used only to check the output of ORTPSS."""
    transform = np.asarray(camera["T_camera_from_workpiece"])
    xyz = np.atleast_2d(workpiece_xyz) @ transform[:3, :3].T + transform[:3, 3]
    assert np.all(xyz[:, 2] > 0)
    x, y = (xyz[:, :2] / xyz[:, 2:]).T
    k1, k2, p1, p2, k3 = camera["distortion_coefficients"]
    r2 = x*x + y*y
    scale = 1 + r2 * (k1 + r2 * (k2 + k3*r2))
    xd = x*scale + 2*p1*x*y + p2*(r2 + 2*x*x)
    yd = y*scale + p1*(r2 + 2*y*y) + 2*p2*x*y
    k = np.asarray(camera["K"])
    return np.column_stack((k[0, 0]*xd + k[0, 2], k[1, 1]*yd + k[1, 2]))


@pytest.mark.parametrize(("scene_name", "truth_name"), list(scene_pairs()))
def test_phoxi_projection(scene_name, truth_name):
    path = ROOT / scene_name
    scene, truth = read_json(path), read_json(ROOT / truth_name)
    assert scene["fixture_id"] == truth["fixture_id"]
    ref_camera = read_json(ROOT / "index.json")["raw_camera"]
    camera = scene["camera"]
    assert camera["distortion_model"] == ref_camera["distortion_model"] == "brown_conrady"
    assert camera["distortion_coefficients"] == ref_camera["dist_coeffs"]
    assert any(camera["distortion_coefficients"])
    assert camera["distortion_order"] == ["k1", "k2", "p1", "p2", "k3"]
    assert camera["K"] == ref_camera["K"]
    is_camera_frame = truth.get("coordinate_frame") == "camera"
    expected_transform = np.eye(4).tolist() if is_camera_frame else ref_camera["T_camera_from_workpiece"]
    assert camera["T_camera_from_workpiece"] == expected_transform
    if is_camera_frame:
        table_scene = read_json(ROOT / truth["source_table_scene"])
        table_truth = read_json(ROOT / truth["source_table_truth"])
        assert scene["annotations"] == table_scene["annotations"]
        transform = np.asarray(table_scene["camera"]["T_camera_from_workpiece"])
        table_mesh = trimesh.load_mesh(path.parent / table_scene["mesh"]["uri"], process=False)
        camera_mesh = trimesh.load_mesh(path.parent / scene["mesh"]["uri"], process=False)
        transformed_vertices = table_mesh.vertices @ transform[:3, :3].T + transform[:3, 3]
        assert np.array_equal(table_mesh.faces, camera_mesh.faces)
        assert np.linalg.norm(camera_mesh.vertices - transformed_vertices, axis=1).max() <= 0.0003
        for camera_ref, table_ref in zip(truth["points"], table_truth["points"], strict=True):
            if camera_ref["status"] == "hit":
                expected_xyz = transform[:3, :3] @ table_ref["xyz_mm"] + transform[:3, 3]
                assert np.allclose(camera_ref["xyz_mm"], expected_xyz, rtol=0, atol=1e-8)
                if "measured_camera_xyz_mm" in camera_ref:
                    assert camera_ref["xyz_mm"] == camera_ref["measured_camera_xyz_mm"]
    image_path = path.parent / scene["image"]["uri"]
    point_refs = {ref["annotation_id"]: ref for ref in truth["points"]}
    with Image.open(image_path) as photo:
        assert photo.size == tuple(ref_camera["image_size_wh"])
        assert photo.size == (scene["image"]["width"], scene["image"]["height"])
        for annotation in scene["annotations"]:
            if annotation["kind"] == "point":
                ref = point_refs[annotation["id"]]
                assert annotation["pixel"] == ref["pixel"] == ref["raw_uv_px"]
                rgb = photo.getpixel(tuple(round(v) for v in annotation["pixel"]))
                assert max(rgb) - min(rgb) >= 64, annotation["id"]

    mesh = trimesh.load_mesh(path.parent / scene["mesh"]["uri"])
    result = project_scene(mesh.vertices, mesh.faces, scene, mesh_revision=1)
    assert result["status"] == truth["expected_scene_status"]
    tolerance = truth["max_position_error_mm"]
    actual = {hit["annotation_id"]: hit for hit in result["points"]}
    assert actual.keys() == point_refs.keys()
    for key, ref in point_refs.items():
        hit = actual[key]
        assert hit["status"] == ref["status"] and hit["pixel"] == ref["pixel"], key
        if ref["status"] == "miss":
            assert hit["workpiece_xyz_mm"] is None and hit["face_id"] is None
            continue
        xyz = np.asarray(hit["workpiece_xyz_mm"])
        assert np.linalg.norm(xyz - ref["xyz_mm"]) <= tolerance, key
        assert np.linalg.norm(native_pixels(xyz, camera)[0] - ref["raw_uv_px"]) <= 0.05, key
        if "normal_workpiece" in ref:
            assert np.allclose(hit["normal_workpiece"], ref["normal_workpiece"], atol=1e-6, rtol=0)

    contours = {c["annotation_id"]: c for c in result["contours"]}
    assert set(contours) == {ref["annotation_id"] for ref in truth["contours"]}
    for ref in truth["contours"]:
        contour = contours[ref["annotation_id"]]
        ring, = contour["rings"]
        assert contour["status"] == ring["status"] == ref["status"]
        assert ring["ring_id"] == ref["ring_id"]
        vertices = np.asarray(ref["xyz_mm"])
        uv = np.asarray(ref["raw_uv_px"])
        normal = np.asarray(point_refs["P0"]["normal_workpiece"])
        for i, start in enumerate(vertices):
            j = (i + 1) % len(vertices)
            samples = [s for s in ring["points"] if s["edge_index"] == i]
            t = np.asarray([s["t"] for s in samples])
            xyz = np.asarray([s["workpiece_xyz_mm"] for s in samples])
            assert t[0] == 0 and t[-1] == 1
            assert np.linalg.norm(xyz[0] - start) <= tolerance
            assert np.linalg.norm(xyz[-1] - vertices[j]) <= tolerance
            assert np.abs((xyz - start) @ normal).max() <= tolerance
            expected_uv = uv[i] + t[:, None] * (uv[j] - uv[i])
            error_px = np.linalg.norm(native_pixels(xyz, camera) - expected_uv, axis=1)
            assert error_px.max() <= 0.05



