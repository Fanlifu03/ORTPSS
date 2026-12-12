"""JSON-only scene manifest validation shared by UI and service layers."""

from sys import float_info


def _finite_number(value) -> bool:
    return type(value) in (float, int) and abs(value) <= float_info.max


def _array(value, size) -> bool:
    return isinstance(value, list) and len(value) == size and all(map(_finite_number, value))


def _matrix(value, size, name) -> None:
    if not isinstance(value, list) or len(value) != size or not all(_array(row, size) for row in value):
        raise ValueError(f"{name} must be a finite {size}x{size} matrix")


def _identifier(row, key) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a nonempty string")
    return value


def scene_mesh_revision(scene: dict) -> int | None:
    """Return the declared calibration revision, accepting either metadata location."""
    source = scene.get("source", {})
    if not isinstance(source, dict):
        raise ValueError("source must be an object")
    revisions = [row["mesh_revision"] for row in (source, scene["mesh"]) if "mesh_revision" in row]
    if any(type(revision) is not int or revision < 1 for revision in revisions) or len(set(revisions)) > 1:
        raise ValueError("mesh_revision must be a consistent positive integer")
    return revisions[0] if revisions else None


def scene_distortion_coefficients(camera: dict) -> tuple | None:
    """Validate the camera's distortion declaration and return OpenCV coefficients."""
    model = camera.get("distortion_model", "none")
    values = [(key, camera.get(key)) for key in ("distortion_coefficients", "distortion")
              if camera.get(key) is not None]
    if model == "none":
        for _, coefficients in values:
            if (not isinstance(coefficients, list)
                    or any(not _finite_number(value) or value != 0 for value in coefficients)):
                raise ValueError("distortion_model none requires zero or absent distortion coefficients")
        return None
    if model != "brown_conrady":
        raise ValueError("distortion_model must be 'none' or 'brown_conrady'")
    if not values:
        raise ValueError("distortion_model brown_conrady requires distortion coefficients")
    validated = []
    for key, coefficients in values:
        if (not isinstance(coefficients, list) or len(coefficients) not in (4, 5, 8)
                or any(not _finite_number(value) for value in coefficients)):
            raise ValueError(f"{key} must be a finite flat OpenCV distortion array of 4, 5, or 8 numbers")
        validated.append(tuple(coefficients))
    if len(validated) > 1 and validated[0] != validated[1]:
        raise ValueError("distortion_coefficients and distortion must match when both are provided")
    return validated[0]


def _validate_camera(camera: dict) -> None:
    if (camera.get("model") != "pinhole" or camera.get("camera_axes", "opencv") != "opencv"):
        raise ValueError("use a pinhole camera with OpenCV axes")
    scene_distortion_coefficients(camera)
    k, transform = camera.get("K"), camera.get("T_camera_from_workpiece")
    _matrix(k, 3, "K")
    _matrix(transform, 4, "T_camera_from_workpiece")
    if k[0][0] <= 0 or k[1][1] <= 0 or k[0][1] != 0 or k[1][0] != 0 or k[2] != [0, 0, 1]:
        raise ValueError("K must have positive focal lengths and zero skew")
    if any(abs(x - y) > 1e-9 for x, y in zip(transform[3], [0, 0, 0, 1])):
        raise ValueError("T_camera_from_workpiece must end with [0, 0, 0, 1]")
    a, b, c = (row[:3] for row in transform[:3])
    rotation = (a, b, c)
    if (any(abs(sum(x * y for x, y in zip(u, v)) - (i == j)) > 1e-6
            for i, u in enumerate(rotation) for j, v in enumerate(rotation))
            or sum(a[i] * (b[(i + 1) % 3] * c[(i + 2) % 3] - b[(i + 2) % 3] * c[(i + 1) % 3])
                   for i in range(3)) <= 0):
        raise ValueError("T_camera_from_workpiece must have a proper rigid rotation")


def _validate_rings(annotation, image) -> None:
    if "closed" in annotation and type(annotation["closed"]) is not bool:
        raise ValueError("contour closed must be a boolean")
    rings = annotation.get("rings")
    if not isinstance(rings, list) or not rings:
        raise ValueError("contour annotation requires rings")
    ring_ids = set()
    for ring in rings:
        if not isinstance(ring, dict) or ring.get("role") not in ("outer", "inner"):
            raise ValueError("ring role must be outer or inner")
        ring_id = _identifier(ring, "id")
        if ring_id in ring_ids:
            raise ValueError(f"duplicate ring id {ring_id}")
        ring_ids.add(ring_id)
        closed = ring.get("closed", annotation.get("closed", False))
        if type(closed) is not bool:
            raise ValueError("ring closed must be a boolean")
        pixels = ring.get("pixels")
        if not isinstance(pixels, list) or not all(_array(pixel, 2) for pixel in pixels):
            raise ValueError("ring pixels must be finite 2D coordinates")
        if not all(0 <= u < image["width"] and 0 <= v < image["height"] for u, v in pixels):
            raise ValueError("ring pixel is outside image bounds")
        if closed and len(pixels) > 1 and pixels[0] == pixels[-1]:
            raise ValueError("closed ring must not repeat its first pixel as the final vertex")
        if any(a == b for a, b in zip(pixels, pixels[1:])):
            raise ValueError("ring must not contain zero-length edges")


def validate_scene(scene: dict) -> None:
    if not isinstance(scene, dict) or type(scene.get("schema_version")) is not int or scene["schema_version"] != 1:
        raise ValueError("unsupported scene schema_version")
    if "results" in scene:
        raise ValueError("projection results belong in a separate document")
    image, camera, mesh = (scene.get(key) for key in ("image", "camera", "mesh"))
    if not all(isinstance(value, dict) for value in (image, camera, mesh)):
        raise ValueError("image, camera, and mesh must be objects")
    if camera.get("length_unit") != "mm" or mesh.get("length_unit") != "mm":
        raise ValueError("camera and mesh units must be mm")
    _identifier(camera, "camera_id")
    _identifier(image, "image_id")
    _identifier(mesh, "mesh_id")
    scene_mesh_revision(scene)
    if image.get("pixel_origin") != "top_left_pixel_center" or image.get("pixel_axes") != "u_right_v_down":
        raise ValueError("unsupported image pixel convention")
    if not all(type(image.get(k)) is int and image[k] > 0 for k in ("width", "height")):
        raise ValueError("image width and height must be positive integers")
    _validate_camera(camera)
    annotations = scene.get("annotations")
    if not isinstance(annotations, list):
        raise ValueError("annotations must be an array")
    annotation_ids = set()
    for annotation in annotations:
        if not isinstance(annotation, dict) or annotation.get("kind") not in ("point", "contour"):
            raise ValueError("annotation kind must be point or contour")
        annotation_id = _identifier(annotation, "id")
        if annotation_id in annotation_ids:
            raise ValueError(f"duplicate annotation id {annotation_id}")
        annotation_ids.add(annotation_id)
        if annotation["kind"] == "contour":
            _validate_rings(annotation, image)
        elif not _array(annotation.get("pixel"), 2):
            raise ValueError("point pixel must contain two finite numbers")
