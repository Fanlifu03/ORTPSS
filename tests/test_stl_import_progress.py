import hashlib
from concurrent.futures import CancelledError
from types import SimpleNamespace

import numpy as np
import pytest
import trimesh

from service.execution.one_shot_compute import binary_stl, pca_lib


def test_binary_stl_chunk_progress_preserves_mesh_and_digest(tmp_path, monkeypatch):
    source = tmp_path / "chunked.stl"
    source.write_bytes(trimesh.creation.box().export(file_type="stl"))
    monkeypatch.setattr(binary_stl, "BINARY_STL_THRESHOLD_BYTES", 0)
    monkeypatch.setattr(binary_stl, "CHUNK_TRIANGLES", 5)
    progress = []
    first_digest = hashlib.sha256()
    second_digest = hashlib.sha256()

    actual = binary_stl.load_large_binary_stl(source, digest=first_digest, on_progress=progress.append)
    expected = binary_stl.load_large_binary_stl(source, digest=second_digest)

    assert progress == [5 / 12, 10 / 12, 1.0]
    assert np.array_equal(actual.vertices, expected.vertices)
    assert np.array_equal(actual.faces, expected.faces)
    assert first_digest.digest() == second_digest.digest()


def test_chunked_pca_progress_is_vertex_weighted_and_preserves_result(monkeypatch):
    monkeypatch.setattr(pca_lib, "_CHUNKED_PCA_VERTEX_THRESHOLD", 0)
    monkeypatch.setattr(pca_lib, "_PCA_CHUNK_SIZE", 5)
    mesh = SimpleNamespace(vertices=np.arange(36, dtype=np.float64).reshape(12, 3))
    progress = []

    actual = pca_lib.compute_pca(mesh, on_progress=progress.append)
    expected = pca_lib.compute_pca(mesh)

    assert progress == [5 / 24, 10 / 24, 0.5, 17 / 24, 22 / 24, 1.0]
    assert actual == expected


def test_chunked_pca_propagates_cancelled_error(monkeypatch):
    monkeypatch.setattr(pca_lib, "_CHUNKED_PCA_VERTEX_THRESHOLD", 0)
    monkeypatch.setattr(pca_lib, "_PCA_CHUNK_SIZE", 5)
    mesh = SimpleNamespace(vertices=np.arange(36, dtype=np.float64).reshape(12, 3))

    def cancel(_progress):
        raise CancelledError()

    with pytest.raises(CancelledError):
        pca_lib.compute_pca(mesh, on_progress=cancel)
