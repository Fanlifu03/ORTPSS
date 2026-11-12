from pathlib import Path
import struct
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from service.execution.one_shot_compute import binary_stl


def test_chunked_binary_stl_matches_trimesh(tmp_path, monkeypatch):
    import trimesh

    path = tmp_path / "tiny-binary.stl"
    header = b"fixture header".ljust(80, b"\0")
    triangles = [
        (np.array([0, 0, 1], dtype="<f4"), np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype="<f4"), 7),
        (np.array([0, 0, 1], dtype="<f4"), np.array([[0, 0, 0], [0, 1, 0], [-1, 0, 0]], dtype="<f4"), 9),
    ]
    with path.open("wb") as stream:
        stream.write(header + struct.pack("<I", len(triangles)))
        for normal, vertices, attribute in triangles:
            stream.write(struct.pack("<12fH", *normal, *vertices.ravel(), attribute))
    monkeypatch.setattr(binary_stl, "BINARY_STL_THRESHOLD_BYTES", 0)
    monkeypatch.setattr(binary_stl, "CHUNK_TRIANGLES", 1)
    actual = binary_stl.load_large_binary_stl(path)
    expected = trimesh.load(path, force="mesh")
    assert actual is not None
    np.testing.assert_allclose(actual.vertices, expected.vertices)
    np.testing.assert_array_equal(actual.faces, expected.faces)
    np.testing.assert_array_equal(actual.face_attributes["stl"], expected.face_attributes["stl"])
    np.testing.assert_allclose(actual.face_normals, expected.face_normals)
    assert actual.metadata["header"] == expected.metadata["header"]
