"""Create deterministic camera/mesh/annotation fixtures and independent truth."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image, ImageDraw


OUT = Path(__file__).parent
W, H = 640, 480
K = np.array([[700.0, 0.0, 320.0], [0.0, 700.0, 240.0], [0.0, 0.0, 1.0]])
# Camera sees the XY plane from z=500, looking in camera +z; plane at workpiece z=0.
T_CW = np.eye(4)
T_CW[2, 3] = 500.0


def project(point: np.ndarray) -> list[float]:
    camera = T_CW[:3, :3] @ point + T_CW[:3, 3]
    p = K @ (camera / camera[2])
    return [float(p[0]), float(p[1])]


def main() -> None:
    # Two triangles, deliberately wound so geometric normal is -Z.
    vertices = np.array([[-100, -75, 0], [100, -75, 0], [100, 75, 0], [-100, 75, 0]], dtype=float)
    faces = np.array([[0, 2, 1], [0, 3, 2]], dtype=np.int64)
    mesh = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
    mesh.export(OUT / "plane.stl")
    # A triangulated cylinder is included as a second, curved surface fixture.
    cyl = trimesh.creation.cylinder(radius=60, height=120, sections=48)
    cyl.export(OUT / "cylinder.stl")

    points3d = {"center": np.array([0., 0., 0.]), "off_axis": np.array([35., 20., 0.])}
    annotations = [{"id": key, "kind": "point", "pixel": project(p)} for key, p in points3d.items()]
    ring3d = [np.array(p, dtype=float) for p in [(-30,-20,0),(30,-20,0),(30,20,0),(-30,20,0)]]
    annotations.append({"id":"outline", "kind":"contour", "closed":True,
                        "rings":[{"id":"outer-1","role":"outer","pixels":[project(p) for p in ring3d]}]})
    image = Image.new("RGB", (W, H), (205, 215, 222))
    draw = ImageDraw.Draw(image)
    polygon = [tuple(map(round, project(np.array(p, dtype=float)))) for p in ring3d]
    draw.polygon(polygon, outline=(220, 30, 30), width=2)
    for p in points3d.values():
        u, v = map(round, project(p)); draw.ellipse((u-4,v-4,u+4,v+4), fill=(20,20,20))
    image.save(OUT / "scene.png")
    metadata = {"schema_version":1,"fixture_id":"synthetic-plane-01","image":{"image_id":"synthetic-image-plane-01","uri":"scene.png","width":W,"height":H,"pixel_origin":"top_left_pixel_center","pixel_axes":"u_right_v_down"},
      "camera":{"camera_id":"synthetic-camera-plane-01","model":"pinhole","distortion_model":"none","K":K.tolist(),"T_camera_from_workpiece":T_CW.tolist(),"length_unit":"mm","camera_axes":"opencv"},
      "mesh":{"uri":"plane.stl","mesh_id":"plane-01","mesh_revision":1,"length_unit":"mm","matching":{"geometry":"two-triangle rectangle z=0","bounds_mm":[[-100,-75,0],[100,75,0]]}},"annotations":annotations}
    (OUT/"scene.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    truth = {"fixture_id":"synthetic-plane-01","method":"analytic plane intersection from authored 3D points; independent of tested backprojection","points":[{"annotation_id":key,"pixel":project(p),"xyz_mm":p.tolist(),"normal_workpiece":[0.,0.,-1.]} for key,p in points3d.items()],"contours":[{"annotation_id":"outline","ring_id":"outer-1","xyz_mm":[p.tolist() for p in ring3d]}]}
    (OUT/"truth.json").write_text(json.dumps(truth, indent=2), encoding="utf-8")

    # Side-view cylindrical scene with analytically authored visible surface points.
    cyl_K=K.copy(); cyl_R=np.array([[0,0,1],[0,1,0],[-1,0,0]],dtype=float)
    cyl_T=np.eye(4); cyl_T[:3,:3]=cyl_R; cyl_T[:3,3]=-cyl_R@np.array([220.,0.,0.])
    cyl_points={"side-center":np.array([60.,0.,0.]),"side-upper":np.array([60.,0.,25.]),"side-lower":np.array([60.,0.,-25.])}
    cyl_annotations=[{"id":name,"kind":"point","pixel":project_cylinder(p,cyl_K,cyl_T)} for name,p in cyl_points.items()]
    cyl_ring=[np.array([60*np.cos(a),60*np.sin(a),0.]) for a in np.linspace(-0.45,0.45,9)]
    cyl_annotations.append({"id":"arc","kind":"contour","closed":False,"rings":[{"id":"side-arc","role":"outer","pixels":[project_cylinder(p,cyl_K,cyl_T) for p in cyl_ring]}]})
    cyl_meta={"schema_version":1,"fixture_id":"synthetic-cylinder-01","image":{"image_id":"synthetic-image-cylinder-01","uri":"cylinder.png","width":W,"height":H,"pixel_origin":"top_left_pixel_center","pixel_axes":"u_right_v_down"},
      "camera":{"camera_id":"synthetic-camera-cylinder-01","model":"pinhole","distortion_model":"none","K":cyl_K.tolist(),"T_camera_from_workpiece":cyl_T.tolist(),"length_unit":"mm","camera_axes":"opencv"},
      "mesh":{"uri":"cylinder.stl","mesh_id":"cylinder-01","mesh_revision":1,"length_unit":"mm","matching":{"geometry":"radius 60 mm, height 120 mm, 48 sections"}},"annotations":cyl_annotations}
    cylinder_image=Image.new("RGB",(W,H),(205,215,222)); cd=ImageDraw.Draw(cylinder_image)
    silhouette=[(0.,-60.,-60.),(0.,60.,-60.),(0.,60.,60.),(0.,-60.,60.)]
    outline=[tuple(map(round,project_cylinder(np.asarray(p),cyl_K,cyl_T))) for p in silhouette]
    cd.polygon(outline,fill=(145,157,166),outline=(30,40,50),width=3)
    arc_outline=[tuple(map(round,project_cylinder(np.array([60*np.cos(a),60*np.sin(a),z]),cyl_K,cyl_T))) for z in (-60.,60.) for a in np.linspace(-np.pi/2,np.pi/2,65)]
    cd.line(arc_outline[:65],fill=(100,110,118),width=2);cd.line(arc_outline[65:],fill=(100,110,118),width=2)
    for p in cyl_points.values():
        u,v=map(round,project_cylinder(p,cyl_K,cyl_T)); cd.ellipse((u-4,v-4,u+4,v+4),fill=(20,20,20))
    cylinder_image.save(OUT/"cylinder.png")
    (OUT/"cylinder_scene.json").write_text(json.dumps(cyl_meta,indent=2),encoding="utf-8")
    cyl_truth={"fixture_id":"synthetic-cylinder-01","analytic_surface":"x^2+y^2=3600, -60<=z<=60","method":"authored analytic cylinder points projected by independent forward pinhole equations","points":[{"annotation_id":name,"pixel":project_cylinder(p,cyl_K,cyl_T),"xyz_mm":p.tolist()} for name,p in cyl_points.items()]}
    (OUT/"cylinder_truth.json").write_text(json.dumps(cyl_truth,indent=2),encoding="utf-8")


def project_cylinder(point: np.ndarray, K: np.ndarray, T: np.ndarray) -> list[float]:
    camera=T[:3,:3]@point+T[:3,3]
    p=K@(camera/camera[2])
    return [float(p[0]),float(p[1])]


if __name__ == "__main__":
    main()
