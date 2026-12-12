"""Prepare a lighter display mesh without replacing the model's geometry."""

from __future__ import annotations

import os
from typing import Any


_PREVIEW_THRESHOLD = 2_000_000
_MAX_PREVIEW_FACES = 500_000


def build_viewport_preview(mesh: Any) -> Any | None:
    if len(mesh.faces) < _PREVIEW_THRESHOLD or os.environ.get("ORTPSS_FULL_RES_VIEWPORT") == "1":
        return None

    import pyvista as pv
    from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
    from vtkmodules.vtkFiltersCore import vtkQuadricClustering

    # Borrow the model arrays for the synchronous filter. The GUI receives only
    # the independent output, with no reference to the full VTK input.
    points_data = numpy_to_vtk(mesh.vertices, deep=False)
    connectivity = numpy_to_vtkIdTypeArray(mesh.faces.reshape(-1), deep=False)
    points = vtkPoints()
    points.SetData(points_data)
    cells = vtkCellArray()
    if not cells.SetData(3, connectivity):
        raise ValueError("could not build triangle connectivity for viewport preview")
    full = vtkPolyData()
    full.SetPoints(points)
    full.SetPolys(cells)

    simplifier = vtkQuadricClustering()
    simplifier.SetInputData(full)
    simplifier.AutoAdjustNumberOfDivisionsOff()
    simplifier.UseInputPointsOn()
    for divisions in (64, 32):
        simplifier.SetNumberOfDivisions(divisions, divisions, divisions)
        simplifier.Update()
        output = simplifier.GetOutput()
        if 0 < output.GetNumberOfPolys() <= _MAX_PREVIEW_FACES:
            return pv.wrap(output)
    return None
