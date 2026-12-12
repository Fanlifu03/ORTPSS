import numpy as np

from interaction.gui.viewport.gizmo_drag_session import GizmoDragSession


def session(mode, axis=None, pivot=None):
    return GizmoDragSession(
        mode=mode,
        axis=np.asarray(axis, dtype=float) if axis is not None else None,
        m0=np.eye(4),
        pivot=np.asarray(pivot if pivot is not None else [0, 0, 0], dtype=float),
        disp_z=0.5,
        start_world=np.array([1.0, 2.0, 3.0]),
    )


def test_axis_translation_projects_delta_to_axis():
    drag = session("translate_axis", [1, 0, 0])
    matrix, _text, handles = drag.transform([4, 8, 3])
    assert np.allclose(matrix[:3, 3], [3, 0, 0])
    assert handles is None


def test_free_translation_preserves_full_delta():
    drag = session("translate_free")
    matrix, _text, handles = drag.transform([4, 1, 8])
    assert np.allclose(matrix[:3, 3], [3, -1, 5])
    assert handles is None


def test_rotation_preserves_pivot_and_signed_angle():
    drag = session("rotate", [0, 0, 1], [2, 0, 0])
    drag.grab_w = np.array([1.0, 0.0, 0.0])
    assert np.isclose(drag.angle_or_last([0.0, 1.0, 0.0], [0, 0, 1]), np.pi / 2)
    matrix, _text, handle_rotation = drag.transform(None)
    assert np.allclose(matrix[:3, 3], [2, -2, 0], atol=1e-9)
    assert np.allclose(handle_rotation[:3, 3], 0)
    assert drag.angle_or_last(None, [0, 0, 1]) == drag.last_angle
