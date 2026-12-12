import json
from pathlib import Path

import numpy as np
import pytest
import trimesh

from service.execution.one_shot_compute.surface_projection import project_point, project_scene


FIXTURE = Path(__file__).parent / "fixtures" / "surface_projection"


def _brown_forward(x, y, coefficients):
    values = list(coefficients) + [0.0] * (8 - len(coefficients))
    k1, k2, p1, p2, k3, k4, k5, k6 = values
    r2 = x*x + y*y
    radial = (1 + k1*r2 + k2*r2*r2 + k3*r2*r2*r2) / (1 + k4*r2 + k5*r2*r2 + k6*r2*r2*r2)
    return (x*radial + 2*p1*x*y + p2*(r2 + 2*x*x),
            y*radial + p1*(r2 + 2*y*y) + 2*p2*x*y)


def _distorted_plane_scene(coefficients, *, contour=False):
    scene = json.loads((FIXTURE / "scene.json").read_text(encoding="utf-8"))
    scene["camera"]["distortion_model"] = "brown_conrady"
    scene["camera"]["distortion_coefficients"] = list(coefficients)
    camera_matrix = np.asarray(scene["camera"]["K"], float)
    transform = np.asarray(scene["camera"]["T_camera_from_workpiece"], float)
    points = [[-20., -10., 0.], [25., -8., 0.], [2., 24., 0.]]
    pixels = []
    for xyz in points:
        camera_point = transform[:3, :3] @ xyz + transform[:3, 3]
        x, y = camera_point[0] / camera_point[2], camera_point[1] / camera_point[2]
        xd, yd = _brown_forward(x, y, coefficients)
        pixels.append([float(camera_matrix[0, 0] * xd + camera_matrix[0, 2]),
                       float(camera_matrix[1, 1] * yd + camera_matrix[1, 2])])
    if contour:
        scene["annotations"] = [{"id":"curve", "kind":"contour", "closed":False,
                                 "rings":[{"id":"r", "role":"outer", "pixels":[pixels[0], pixels[1]]}]}]
    else:
        scene["annotations"] = [{"id":str(i), "kind":"point", "pixel":pixel} for i,pixel in enumerate(pixels)]
    return scene, points, pixels


@pytest.mark.parametrize("coefficients", [
    [0.12, -0.03, 0.004, -0.002],
    [0.12, -0.03, 0.004, -0.002, 0.01],
    [0.12, -0.03, 0.004, -0.002, 0.01, 0.015, -0.004, 0.001],
    [0.7, 0.2, 0.01, -0.02, 0.03],
])
def test_brown_conrady_scene_recovers_points_and_raw_contour_pixels(coefficients):
    vertices = np.array([[-100, -75, 0], [100, -75, 0], [100, 75, 0], [-100, 75, 0]], float)
    faces = np.array([[0, 2, 1], [0, 3, 2]], dtype=np.int64)
    scene, truth, raw_pixels = _distorted_plane_scene(coefficients)
    result = project_scene(vertices, faces, scene)
    for hit, expected, raw in zip(result["points"], truth, raw_pixels):
        assert hit["status"] == "hit"
        assert np.linalg.norm(np.asarray(hit["workpiece_xyz_mm"]) - expected) <= 1e-6
        assert hit["pixel"] == raw

    scene, _, _ = _distorted_plane_scene(coefficients, contour=True)
    result = project_scene(vertices, faces, scene)
    ring = result["contours"][0]["rings"][0]
    assert ring["status"] in ("valid", "valid_closed")
    camera_matrix = np.asarray(scene["camera"]["K"], float)
    transform = np.asarray(scene["camera"]["T_camera_from_workpiece"], float)
    for sample in ring["points"]:
        xyz = np.asarray(sample["workpiece_xyz_mm"])
        camera_point = transform[:3, :3] @ xyz + transform[:3, 3]
        xd, yd = _brown_forward(camera_point[0] / camera_point[2], camera_point[1] / camera_point[2], coefficients)
        reprojection = [camera_matrix[0, 0] * xd + camera_matrix[0, 2],
                        camera_matrix[1, 1] * yd + camera_matrix[1, 2]]
        assert np.linalg.norm(np.asarray(reprojection) - sample["pixel"]) <= 1e-6


def test_zero_brown_conrady_matches_legacy_none():
    scene = json.loads((FIXTURE / "scene.json").read_text(encoding="utf-8"))
    vertices = np.array([[-100, -75, 0], [100, -75, 0], [100, 75, 0], [-100, 75, 0]], float)
    faces = np.array([[0, 2, 1], [0, 3, 2]])
    legacy = project_scene(vertices, faces, scene)
    scene["camera"]["distortion_model"] = "brown_conrady"
    scene["camera"]["distortion_coefficients"] = [0,0,0,0]
    assert project_scene(vertices, faces, scene) == legacy


def test_distortion_validation_and_aliases():
    from core.contracts.surface_projection import validate_scene
    base = json.loads((FIXTURE / "scene.json").read_text(encoding="utf-8"))
    for bad in (None, [1,2,3], [True,0,0,0], [float("nan"),0,0,0], [float("inf"),0,0,0], [[0,0,0,0]]):
        scene = json.loads(json.dumps(base))
        scene["camera"].update(distortion_model="brown_conrady")
        if bad is None:
            scene["camera"].pop("distortion_coefficients", None)
        else:
            scene["camera"]["distortion_coefficients"] = bad
        with pytest.raises(ValueError):
            validate_scene(scene)
    scene = json.loads(json.dumps(base))
    scene["camera"].update(distortion_model="fisheye")
    with pytest.raises(ValueError, match="distortion_model"):
        validate_scene(scene)
    scene = json.loads(json.dumps(base))
    scene["camera"].update(distortion_model="brown_conrady", distortion_coefficients=[0.1,0,0,0], distortion=[0.2,0,0,0])
    with pytest.raises(ValueError, match="match"):
        validate_scene(scene)
    for camera in ({"distortion_model":"brown_conrady","distortion":[.1,0,0,0]},
                   {"distortion_model":"brown_conrady","distortion_coefficients":[.1,0,0,0],"distortion":[.1,0,0,0]}):
        scene = json.loads(json.dumps(base))
        scene["camera"].update(camera)
        validate_scene(scene)


def test_noninvertible_distortion_is_invalid_input():
    vertices = np.array([[-100, -75, 0], [100, -75, 0], [100, 75, 0], [-100, 75, 0]], float)
    faces = np.array([[0, 2, 1], [0, 3, 2]])
    scene = json.loads((FIXTURE / "scene.json").read_text(encoding="utf-8"))
    coefficients = [0, 0, 0, 0, 0, -100, 0, 0]
    scene["camera"]["distortion_model"] = "brown_conrady"
    scene["camera"]["distortion_coefficients"] = coefficients
    scene["annotations"] = [{"id":"bad","kind":"point","pixel":[500,240]}]
    hit = project_scene(vertices, faces, scene)["points"][0]
    assert hit["status"] == "invalid_input"
    assert hit["reason"] == "distortion_not_invertible"
    assert hit["workpiece_xyz_mm"] is None
    central = project_point(vertices, faces, scene["camera"]["K"], scene["camera"]["T_camera_from_workpiece"],
                            [320, 240], (640, 480), distortion_model="brown_conrady",
                            distortion_coefficients=coefficients)
    assert central["status"] == "hit"


def test_synthetic_plane_projection_matches_independent_truth():
    scene = json.loads((FIXTURE / "scene.json").read_text(encoding="utf-8"))
    truth = json.loads((FIXTURE / "truth.json").read_text(encoding="utf-8"))
    # Reconstruct the authored rectangle in exactly the fixture's two-triangle order.
    vertices = np.array([[-100,-75,0],[100,-75,0],[100,75,0],[-100,75,0]], dtype=float)
    faces = np.array([[0,2,1],[0,3,2]], dtype=np.int64)
    result = project_scene(vertices, faces, scene, mesh_revision=1)
    assert result["camera_id"] == scene["camera"]["camera_id"]
    assert result["source_image_id"] == scene["image"]["image_id"]
    assert result["mesh_id"] == scene["mesh"]["mesh_id"]
    by_id = {p["annotation_id"]:p for p in result["points"]}
    for expected in truth["points"]:
        actual = by_id[expected["annotation_id"]]
        assert actual["status"] == "hit"
        assert np.linalg.norm(np.asarray(actual["workpiece_xyz_mm"]) - expected["xyz_mm"]) <= 1e-6
        assert np.allclose(actual["normal_workpiece"], expected["normal_workpiece"], atol=1e-12, rtol=0)
    assert result["contours"][0]["status"] == "valid_closed"


def test_out_of_bounds_pixel_is_invalid_input():
    scene = json.loads((FIXTURE / "scene.json").read_text(encoding="utf-8"))
    scene["annotations"] = [{"id":"bad","kind":"point","pixel":[640,20]}]
    vertices = np.array([[-100,-75,0],[100,-75,0],[100,75,0],[-100,75,0]], dtype=float)
    faces = np.array([[0,2,1],[0,3,2]], dtype=np.int64)
    result = project_scene(vertices, faces, scene)
    assert result["points"][0]["status"] == "invalid_input"
    assert result["points"][0]["workpiece_xyz_mm"] is None


def test_manifest_rejects_nonzero_distortion_and_repeated_closed_endpoint():
    import pytest
    from core.contracts.surface_projection import validate_scene
    scene=json.loads((FIXTURE/"scene.json").read_text(encoding="utf-8"))
    scene["camera"]["distortion_coefficients"]=[0,0,0.01]
    with pytest.raises(ValueError,match="distortion"):
        validate_scene(scene)
    scene=json.loads((FIXTURE/"scene.json").read_text(encoding="utf-8"))
    ring=scene["annotations"][-1]["rings"][0]
    ring["pixels"].append(ring["pixels"][0])
    with pytest.raises(ValueError,match="repeat its first pixel"):
        validate_scene(scene)


def test_cylinder_mesh_projection_returns_face_on_surface():
    mesh = trimesh.creation.cylinder(radius=60, height=120, sections=96)
    # Camera centered above the cylinder; central ray meets its top cap.
    K = [[700,0,320],[0,700,240],[0,0,1]]
    T = np.diag([1.,-1.,-1.,1.]); T[2,3] = 300
    result = project_scene(mesh.vertices, mesh.faces, {
        "schema_version":1,"image":{"width":640,"height":480,"image_id":"test-image","pixel_origin":"top_left_pixel_center","pixel_axes":"u_right_v_down"},
        "camera":{"camera_id":"test-camera","model":"pinhole","distortion_model":"none","K":K,"T_camera_from_workpiece":T.tolist(),"length_unit":"mm"},
        "mesh":{"mesh_id":"test-mesh","mesh_revision":3,"length_unit":"mm"},"annotations":[{"id":"top","kind":"point","pixel":[320,240]}]}, mesh_revision=3)
    hit = result["points"][0]
    assert hit["status"] == "hit"
    assert hit["face_id"] is not None
    assert np.isclose(np.linalg.norm(hit["normal_workpiece"]),1)
    assert np.isclose(hit["workpiece_xyz_mm"][2], 60.0, atol=1e-6, rtol=0)


def test_cylinder_side_hit_tracks_triangulated_surface():
    mesh=trimesh.creation.cylinder(radius=60,height=120,sections=96)
    # Camera at +X looking toward -X; center ray hits the cylindrical side.
    rotation=np.array([[0,0,1],[0,1,0],[-1,0,0]],float)
    T=np.eye(4); T[:3,:3]=rotation; T[:3,3]=-rotation @ np.array([200,0,0])
    result=project_scene(mesh.vertices,mesh.faces,{"schema_version":1,"image":{"width":640,"height":480,"image_id":"test-image","pixel_origin":"top_left_pixel_center","pixel_axes":"u_right_v_down"},"camera":{"camera_id":"test-camera","model":"pinhole","distortion_model":"none","K":[[700,0,320],[0,700,240],[0,0,1]],"T_camera_from_workpiece":T.tolist(),"length_unit":"mm"},"mesh":{"mesh_id":"test-mesh","length_unit":"mm"},"annotations":[{"id":"side","kind":"point","pixel":[320,240]}]})
    hit=result["points"][0]
    assert hit["status"]=="hit"
    x,y,z=hit["workpiece_xyz_mm"]
    assert np.isclose(np.hypot(x,y),60,atol=0.1)
    assert abs(x)>59


def _independent_triangle_hit(vertices, faces, K, T, pixel):
    """Moller-Trumbore reference, intentionally independent of VTK locator."""
    inv=np.linalg.inv(np.asarray(K,float)); R=np.asarray(T,float)[:3,:3]; tr=np.asarray(T,float)[:3,3]
    origin=-R.T@tr; direction=R.T@(inv@np.array([pixel[0],pixel[1],1.])); direction/=np.linalg.norm(direction)
    hits=[]
    for fid,face in enumerate(faces):
        a,b,c=np.asarray(vertices)[face]; e1=b-a; e2=c-a
        p=np.cross(direction,e2); det=np.dot(e1,p)
        if abs(det)<1e-12: continue
        invdet=1/det; tv=origin-a; u=np.dot(tv,p)*invdet
        if u<0 or u>1: continue
        q=np.cross(tv,e1); v=np.dot(direction,q)*invdet
        if v<0 or u+v>1: continue
        dist=np.dot(e2,q)*invdet
        if dist>1e-8: hits.append((dist,origin+dist*direction,fid))
    return min(hits,key=lambda x:x[0]) if hits else None


def test_vtk_hits_match_independent_cylinder_triangle_reference():
    mesh=trimesh.creation.cylinder(radius=60,height=120,sections=32)
    rotation=np.array([[0,0,1],[0,1,0],[-1,0,0]],float); T=np.eye(4);T[:3,:3]=rotation;T[:3,3]=-rotation@np.array([200.,0,0])
    K=[[700,0,320],[0,700,240],[0,0,1]]
    annotations=[{"id":str(i),"kind":"point","pixel":[u,v]} for i,(u,v) in enumerate([(320,240),(315,250),(330,220),(300,260)])]
    scene={"schema_version":1,"image":{"width":640,"height":480,"image_id":"test-image","pixel_origin":"top_left_pixel_center","pixel_axes":"u_right_v_down"},"camera":{"camera_id":"test-camera","model":"pinhole","distortion_model":"none","K":K,"T_camera_from_workpiece":T.tolist(),"length_unit":"mm"},"mesh":{"mesh_id":"test-mesh","length_unit":"mm"},"annotations":annotations}
    actual=project_scene(mesh.vertices,mesh.faces,scene)["points"]
    for ann,hit in zip(annotations,actual):
        reference=_independent_triangle_hit(mesh.vertices,mesh.faces,K,T,ann["pixel"])
        assert reference is not None and hit["status"]=="hit"
        assert np.linalg.norm(np.asarray(hit["workpiece_xyz_mm"]) - reference[1]) <= 1e-6
        tri=mesh.vertices[mesh.faces[hit["face_id"]]]
        target=np.asarray(hit["workpiece_xyz_mm"]); e0=tri[1]-tri[0];e1=tri[2]-tri[0];q=target-tri[0]
        d00=np.dot(e0,e0);d01=np.dot(e0,e1);d11=np.dot(e1,e1);d20=np.dot(q,e0);d21=np.dot(q,e1);den=d00*d11-d01*d01
        b=(d11*d20-d01*d21)/den;c=(d00*d21-d01*d20)/den
        assert abs(np.dot(np.cross(e0,e1),q))/np.linalg.norm(np.cross(e0,e1))<1e-5 and b>=-1e-6 and c>=-1e-6 and b+c<=1+1e-6


def test_cylinder_fixture_and_mesh_refinement_convergence():
    scene=json.loads((FIXTURE/"cylinder_scene.json").read_text(encoding="utf-8"))
    truth=json.loads((FIXTURE/"cylinder_truth.json").read_text(encoding="utf-8"))
    mesh=trimesh.creation.cylinder(radius=60,height=120,sections=48)
    result=project_scene(mesh.vertices,mesh.faces,scene)
    actual={p["annotation_id"]:p for p in result["points"]}
    errors=[]
    for expected in truth["points"]:
        hit=actual[expected["annotation_id"]]
        assert hit["status"]=="hit"
        errors.append(np.linalg.norm(np.array(hit["workpiece_xyz_mm"])-expected["xyz_mm"]))
    assert max(errors)<0.1
    ring = {
        "id": "side-loop", "role": "outer", "closed": True,
        "pixels": [[269, 167], [370, 167], [370, 310], [269, 310]],
    }
    loop = {"id": "closed-side", "kind": "contour", "rings": [ring]}
    loop_result = project_scene(mesh.vertices, mesh.faces, {**scene, "annotations": [loop]})
    assert loop_result["contours"][0]["status"] == "valid_closed"
    # Radial chord error of a regular polygon converges quadratically with section count.
    deviations=[]
    for sections in (12,24,48,96):
        m=trimesh.creation.cylinder(radius=60,height=120,sections=sections)
        K=scene["camera"]["K"];T=scene["camera"]["T_camera_from_workpiece"]
        ray_result=project_scene(m.vertices,m.faces,{**scene,"annotations":[{"id":"off-axis","kind":"point","pixel":[320,320]}]})["points"][0]
        radial=np.hypot(*ray_result["workpiece_xyz_mm"][:2])
        deviations.append(abs(60-radial))
    assert all(a>b for a,b in zip(deviations,deviations[1:]))


def test_adaptive_cylinder_contour_reports_deviation_and_passes_dense_check():
    scene=json.loads((FIXTURE/"cylinder_scene.json").read_text(encoding="utf-8"))
    mesh=trimesh.creation.cylinder(radius=60,height=120,sections=96)
    scene["annotations"]=[a for a in scene["annotations"] if a["kind"]=="contour"]
    result=project_scene(mesh.vertices,mesh.faces,scene)
    assert result["status"]=="ok"
    metrics=[d["measured_max_chord_deviation_mm"] for d in result["diagnostics"]]
    # Diagnostic records the maximum before subdivision, while accepted leaf intervals
    # should meet the tolerance when checked densely below.
    assert metrics and max(metrics)>0.1
    assert max(d["max_accepted_chord_deviation_mm"] for d in result["diagnostics"])<=0.1
    ring=scene["annotations"][0]["rings"][0]
    projected=result["contours"][0]["rings"][0]
    T=np.asarray(scene["camera"]["T_camera_from_workpiece"]); invK=np.linalg.inv(scene["camera"]["K"])
    origin=-T[:3,:3].T@T[:3,3]
    dense_max=0.0
    check_points = []
    for edge_index in range(len(ring["pixels"])-1):
        edge_segments=[s for s in projected["segments"] if s["edge_index"]==edge_index and s["status"]=="valid"]
        for segment_group in edge_segments:
            samples=sorted({s["t"]:s["workpiece_xyz_mm"] for s in segment_group["samples"]}.items())
            if len(samples)<2: continue
            ts=np.array([x[0] for x in samples]); xyz=np.array([x[1] for x in samples])
            check_points.extend(np.linspace(a, b, 9) for a, b in zip(xyz, xyz[1:]))
            p0=np.asarray(ring["pixels"][edge_index]);p1=np.asarray(ring["pixels"][edge_index+1])
            for tau in np.linspace(ts[0],ts[-1],101):
                pixel=p0+(p1-p0)*tau;dc=invK@np.array([pixel[0],pixel[1],1.]);direction=T[:3,:3].T@dc;direction/=np.linalg.norm(direction)
                ox,oy=origin[:2];dx,dy=direction[:2]
                aa=dx*dx+dy*dy;bb=2*(ox*dx+oy*dy);cc=ox*ox+oy*oy-60*60
                disc=bb*bb-4*aa*cc
                if disc<0: continue
                roots=[(-bb-np.sqrt(disc))/(2*aa),(-bb+np.sqrt(disc))/(2*aa)]
                positive=[x for x in roots if x>0]
                if not positive: continue
                exact=origin+min(positive)*direction
                i=min(max(np.searchsorted(ts,tau,side="right")-1,0),len(ts)-2)
                alpha=(tau-ts[i])/(ts[i+1]-ts[i]);approx=(1-alpha)*xyz[i]+alpha*xyz[i+1]
                dense_max=max(dense_max,float(np.linalg.norm(exact-approx)))
    assert dense_max<=0.1
    dense_points = np.concatenate(check_points)
    mesh_deviation = max(trimesh.proximity.closest_point_naive(mesh, chunk)[1].max()
                         for chunk in np.array_split(dense_points, 1 + len(dense_points) // 128))
    assert mesh_deviation <= 0.1


def test_independent_outer_and_inner_rings_close_on_unwelded_stl():
    scene = json.loads((FIXTURE / "scene.json").read_text(encoding="utf-8"))
    mesh = trimesh.load(FIXTURE / "plane.stl", process=False)
    contour = scene["annotations"][-1]
    contour["rings"] += [
        {"id": "hole", "role": "inner", "pixels": [[310, 230], [330, 230], [330, 250], [310, 250]]},
        {"id": "other", "role": "outer", "pixels": [[220, 235], [240, 235], [230, 250]]},
    ]
    result = project_scene(mesh.vertices, mesh.faces, scene)
    mapped = result["contours"][0]
    assert mapped["status"] == "valid_closed"
    assert [(ring["ring_id"], ring["role"], ring["status"]) for ring in mapped["rings"]] == [
        ("outer-1", "outer", "valid_closed"), ("hole", "inner", "valid_closed"), ("other", "outer", "valid_closed"),
    ]


def test_contour_keeps_a_gap_at_an_occlusion_depth_jump():
    scene = json.loads((FIXTURE / "scene.json").read_text(encoding="utf-8"))
    scene["annotations"] = [{"id": "jump", "kind": "contour", "rings": [
        {"id": "r", "role": "outer", "pixels": [[285, 225], [350, 225]]},
    ]}]
    vertices = [[-50, -50, 0], [0, -50, 0], [0, 50, 0], [-50, 50, 0],
                [-50, -50, 20], [50, -50, 20], [50, 50, 20], [-50, 50, 20]]
    faces = [[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]]
    result = project_scene(vertices, faces, scene)
    assert result["status"] == "partial"
    segments = result["contours"][0]["rings"][0]["segments"]
    assert any(segment["reason"] == "depth_discontinuity" for segment in segments)
    depths = [{round(sample["workpiece_xyz_mm"][2]) for sample in segment["samples"]}
              for segment in segments if segment["status"] == "valid"]
    assert {0} in depths and {20} in depths and {0, 20} not in depths


def test_nearest_front_surface_wins_over_back_surface():
    verts=np.array([[-5,-5,0],[5,-5,0],[5,5,0],[-5,5,0],[-5,-5,-10],[5,-5,-10],[5,5,-10],[-5,5,-10]],float)
    faces=np.array([[0,2,1],[0,3,2],[4,6,5],[4,7,6]])
    result=project_scene(verts,faces,{"schema_version":1,"image":{"width":20,"height":20,"image_id":"test-image","pixel_origin":"top_left_pixel_center","pixel_axes":"u_right_v_down"},"camera":{"camera_id":"test-camera","model":"pinhole","distortion_model":"none","K":[[10,0,10],[0,10,10],[0,0,1]],"T_camera_from_workpiece":np.array([[1,0,0,0],[0,-1,0,0],[0,0,-1,20],[0,0,0,1]]).tolist(),"length_unit":"mm"},"mesh":{"mesh_id":"test-mesh","length_unit":"mm"},"annotations":[{"id":"front","kind":"point","pixel":[10,10]}]})
    hit=result["points"][0]
    assert hit["status"]=="hit" and np.isclose(hit["workpiece_xyz_mm"][2],0)
    assert hit["face_id"] in (0,1)


def test_freeform_single_triangle_matches_authored_3d_target():
    vertices=np.array([[-20,-10,0],[25,-8,12],[2,24,5]],float)
    faces=np.array([[0,1,2]])
    expected=0.2*vertices[0]+0.3*vertices[1]+0.5*vertices[2]
    K=np.array([[800.,0,320],[0,800,240],[0,0,1]])
    T=np.eye(4); T[:3,3]=[0,0,500]
    camera=T[:3,:3]@expected+T[:3,3]
    pixel=(K@camera/camera[2])[:2]
    result=project_scene(vertices,faces,{"schema_version":1,"image":{"width":640,"height":480,"image_id":"test-image","pixel_origin":"top_left_pixel_center","pixel_axes":"u_right_v_down"},"camera":{"camera_id":"test-camera","model":"pinhole","distortion_model":"none","K":K.tolist(),"T_camera_from_workpiece":T.tolist(),"length_unit":"mm"},"mesh":{"mesh_id":"test-mesh","length_unit":"mm"},"annotations":[{"id":"tri","kind":"point","pixel":pixel.tolist()}]})
    hit=result["points"][0]
    assert hit["status"]=="hit" and hit["face_id"]==0
    assert np.linalg.norm(np.asarray(hit["workpiece_xyz_mm"]) - expected) <= 1e-6


def test_stale_revision_and_degenerate_mesh_rejected():
    scene=json.loads((FIXTURE/"scene.json").read_text(encoding="utf-8"))
    vertices=np.array([[-100,-75,0],[100,-75,0],[100,75,0],[-100,75,0]],float)
    faces=np.array([[0,2,1],[0,3,2]])
    import pytest
    with pytest.raises(ValueError,match="stale_mesh"):
        project_scene(vertices,faces,scene,mesh_revision=2)
    with pytest.raises(ValueError,match="degenerate triangles"):
        project_scene(np.array([[0.,0,0],[1,0,0],[2,0,0]]),np.array([[0,1,2]]),scene)


def test_contour_budget_returns_partial_never_false_closed():
    scene=json.loads((FIXTURE/"scene.json").read_text(encoding="utf-8"))
    vertices=np.array([[-100,-75,0],[100,-75,0],[100,75,0],[-100,75,0]],float)
    faces=np.array([[0,2,1],[0,3,2]])
    result=project_scene(vertices,faces,scene)
    assert result["contours"][0]["status"]=="valid_closed"
    # Explicitly constrain the contour budget to verify the non-success state.
    from service.execution.one_shot_compute.surface_projection import project_annotations
    constrained=project_annotations(vertices,faces,scene["camera"]["K"],scene["camera"]["T_camera_from_workpiece"],scene["annotations"],(640,480),max_samples_per_contour=3)
    assert constrained["contours"][0]["status"] in ("partial","failed")
    assert constrained["contours"][0]["status"]!="valid_closed"


def test_contour_crossing_mesh_hole_preserves_valid_ranges_and_gap():
    # Two coplanar islands separated by a 2 mm opening under a single photo edge.
    vertices=np.array([[-5,-5,0],[-1,-5,0],[-1,5,0],[-5,5,0],[1,-5,0],[5,-5,0],[5,5,0],[1,5,0]],float)
    faces=np.array([[0,2,1],[0,3,2],[4,6,5],[4,7,6]])
    K=np.array([[1000.,0,320],[0,1000,240],[0,0,1]])
    T=np.eye(4);T[2,3]=500
    def pix(x):
        c=T[:3,:3]@np.array([x,0.,0])+T[:3,3];q=K@c/c[2];return q[:2].tolist()
    scene={"schema_version":1,"image":{"width":640,"height":480,"image_id":"test-image","pixel_origin":"top_left_pixel_center","pixel_axes":"u_right_v_down"},"camera":{"camera_id":"test-camera","model":"pinhole","distortion_model":"none","K":K.tolist(),"T_camera_from_workpiece":T.tolist(),"length_unit":"mm"},"mesh":{"mesh_id":"test-mesh","length_unit":"mm"},"annotations":[{"id":"across-hole","kind":"contour","closed":False,"rings":[{"id":"r","role":"outer","pixels":[pix(-5),pix(5)]}]}]}
    result=project_scene(vertices,faces,scene)
    ring=result["contours"][0]["rings"][0]
    assert result["contours"][0]["status"]=="partial"
    assert any(s["status"]=="valid" for s in ring["segments"])
    assert any(s["status"]=="failed" for s in ring["segments"])
    assert all(not (s["status"]=="valid" and any(q["status"]!="hit" for q in s["samples"])) for s in ring["segments"])
