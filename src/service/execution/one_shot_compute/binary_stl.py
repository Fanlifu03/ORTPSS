"""Chunked reader for large, standard binary STL files."""

from __future__ import annotations

import os
import struct
from typing import Any, Callable


BINARY_STL_THRESHOLD_BYTES = 256 * 1024 * 1024
CHUNK_TRIANGLES = 131_072


def load_large_binary_stl(
    path: str | os.PathLike[str], digest: Any = None,
    *, on_progress: Callable[[float], None] | None = None,
) -> Any | None:
    """Return a process=True trimesh mesh, optionally hashing exact consumed bytes."""
    with open(path, "rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        if size < BINARY_STL_THRESHOLD_BYTES or size < 84:
            return None
        header = stream.read(80)
        count_data = stream.read(4)
        if len(header) != 80 or len(count_data) != 4:
            return None
        count = struct.unpack("<I", count_data)[0]
        if count == 0 or size != 84 + 50 * count:
            return None
        if digest is not None:
            digest.update(header)
            digest.update(count_data)
        import numpy as np
        import trimesh

        record_dtype = np.dtype([
            ("normal", "<f4", (3,)), ("vertices", "<f4", (3, 3)), ("attribute", "<u2"),
        ])
        vertices = np.empty((count, 3, 3), dtype=np.float64)
        normals = np.empty((count, 3), dtype=np.float64)
        attributes = np.empty(count, dtype=np.uint16)
        for first in range(0, count, CHUNK_TRIANGLES):
            end = min(first + CHUNK_TRIANGLES, count)
            records = np.fromfile(stream, dtype=record_dtype, count=end - first)
            if len(records) != end - first:
                raise OSError("binary STL was truncated while reading")
            if digest is not None:
                digest.update(memoryview(records).cast("B"))
            vertices[first:end] = records["vertices"]
            normals[first:end] = records["normal"]
            attributes[first:end] = records["attribute"]
            if on_progress is not None:
                on_progress(end / count)

    metadata = {}
    try:
        metadata["header"] = trimesh.util.decode_text(header).strip()
    except (LookupError, UnicodeError, ValueError):
        pass
    mesh = trimesh.Trimesh(
        vertices=vertices.reshape(-1, 3),
        faces=np.arange(count * 3, dtype=np.int64).reshape(-1, 3),
        face_normals=normals,
        face_attributes={"stl": attributes},
        metadata=metadata,
        process=False,
    )
    del vertices, normals, attributes
    return mesh.process()
