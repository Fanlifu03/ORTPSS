"""Stable entity-ID adapter for preview and workbench viewport scenes."""
from __future__ import annotations

from typing import Any, Callable


class ViewportAdapter:
    """Translate plain scene rows into actors on the existing ViewportWidget.

    Geometry is data-only: mesh/region use ``points`` and optional VTK-style
    ``faces``; line uses ``points``; point uses ``coordinates`` (or one point).
    """

    def __init__(self, viewport: Any, on_pick: Callable[[str], None] | None = None,
                 on_clear_selection: Callable[[], None] | None = None) -> None:
        self.viewport = viewport
        self.on_pick = on_pick
        self.on_clear_selection = on_clear_selection
        self._actors: dict[str, Any] = {}
        self._rows: dict[str, dict] = {}
        self._projection_actors: dict[str, str] = {}
        self._projection_kinds: dict[str, str] = {}
        self._projection_opacity = {"point": 1.0, "contour": 1.0}
        # The widget preserves its legacy pick path; this adapter is used by preview.
        if on_pick is not None and hasattr(viewport, "set_pick_callback"):
            viewport.set_pick_callback(self._picked)

    @property
    def actor_ids(self) -> tuple[str, ...]:
        return tuple(self._actors)

    def set_model_visible(self, block: str, visible: bool) -> None:
        """Forward live model visibility changes to the native viewport."""
        self.viewport.set_model_visible(block, visible)

    def _picked(self, entity_id: str, _block: str | None = None) -> None:
        if entity_id in self._rows and self.on_pick:
            self.on_pick(entity_id)

    @staticmethod
    def _mesh(row: dict) -> Any:
        import numpy as np
        import pyvista as pv

        kind = row.get("kind")
        geo = row.get("geometry") or {}
        if kind == "point":
            coords = geo.get("coordinates", geo.get("points", [0, 0, 0]))
            coords = np.asarray(coords, dtype=float).reshape((-1, 3))
            return pv.PolyData(coords)
        if kind == "mesh" and geo.get("bounds"):
            bounds = np.asarray(geo["bounds"], dtype=float)
            if bounds.shape == (2, 3):
                return pv.Box(bounds=(bounds[0, 0], bounds[1, 0], bounds[0, 1], bounds[1, 1], bounds[0, 2], bounds[1, 2]))
        pts = np.asarray(geo.get("points", []), dtype=float)
        if pts.size == 0:
            return None
        pts = pts.reshape((-1, 3))
        mesh = pv.PolyData(pts)
        faces = geo.get("faces")
        if faces:
            mesh.faces = np.asarray(faces, dtype=np.int64)
        elif kind in ("line", "region") and len(pts) > 1:
            indices = list(range(len(pts)))
            if kind == "region" and len(pts) > 2:
                indices.append(0)
            mesh.lines = np.asarray([len(indices), *indices], dtype=np.int64)
        return mesh

    def load_scene(self, entities: list[dict]) -> bool:
        self.clear()
        rows = [dict(r) for r in entities]
        self._rows = {r["entity_id"]: r for r in rows if r.get("entity_id")}
        plotter = getattr(self.viewport, "plotter", None)
        if plotter is None:
            return False
        try:
            for entity_id, row in self._rows.items():
                mesh = self._mesh(row)
                if mesh is None:
                    continue
                kind = row.get("kind")
                style = dict(row.get("properties", {}).get("style", {}))
                color = style.pop("color", {"mesh": "lightgray", "point": "tomato", "line": "gold", "region": "limegreen"}.get(kind, "lightgray"))
                kwargs = {"color": color, "name": f"ui_entity_{entity_id}"}
                if kind == "point":
                    kwargs["render_points_as_spheres"] = True
                    kwargs["point_size"] = style.pop("point_size", 12)
                elif kind in ("line", "region") and not row.get("geometry", {}).get("faces"):
                    kwargs["line_width"] = style.pop("line_width", 3)
                else:
                    kwargs["show_edges"] = style.pop("show_edges", False)
                kwargs.update(style)
                actor = self.viewport.add_mesh(mesh, source=entity_id, block=None, **kwargs)
                if actor is not None:
                    self._actors[entity_id] = actor
                    # Inner boundaries are independent closed polylines so holes
                    # remain visible without inventing filled triangulation.
                    if kind == "region":
                        for index, hole in enumerate(row.get("geometry", {}).get("holes", [])):
                            if len(hole) < 3:
                                continue
                            hactor = plotter.add_mesh(
                                self._closed_polyline(hole), color=color,
                                line_width=kwargs.get("line_width", 3), pickable=False,
                                name=f"ui_entity_{entity_id}_hole_{index}", render=False,
                            )
                            row.setdefault("_hole_actors", []).append(hactor)
            self.viewport.reset_camera()
            self.viewport.render()
            return True
        except Exception:
            self.clear()
            return False

    @staticmethod
    def _closed_polyline(points: Any) -> Any:
        import numpy as np
        import pyvista as pv
        pts = np.asarray(points, dtype=float)
        mesh = pv.PolyData(pts)
        ids = list(range(len(pts)))
        if len(pts) > 2:
            ids.append(0)
        mesh.lines = np.asarray([len(ids), *ids], dtype=np.int64)
        return mesh

    def show_projection(self, result: dict) -> bool:
        """Replace the current point and line overlays, retaining contour gaps."""
        import numpy as np
        import pyvista as pv

        self.clear_projection(render=False)
        if getattr(self.viewport, "plotter", None) is None:
            return False

        def add(annotation_id, kind, geometry, **style):
            name = f"surface_projection_{len(self._projection_actors)}"
            actor = self.viewport.add_overlay(name, geometry, opacity=self._projection_opacity[kind], **style)
            if actor is not None:
                self._projection_actors[name] = annotation_id
                self._projection_kinds[name] = kind

        try:
            for point in result["points"]:
                if point["status"] == "hit":
                    mesh = self._mesh({"kind": "point", "geometry": {"coordinates": point["workpiece_xyz_mm"]}})
                    add(point["annotation_id"], "point", mesh, color="tomato", render_points_as_spheres=True, point_size=11)
            for contour in result["contours"]:
                points, cells = [], []
                for ring in contour["rings"]:
                    for segment in ring["segments"]:
                        if segment["status"] != "valid":
                            continue
                        xyz = [point["workpiece_xyz_mm"] for point in segment["samples"]]
                        if len(xyz) >= 2:
                            cells.extend([len(xyz), *range(len(points), len(points) + len(xyz))])
                            points.extend(xyz)
                if cells:
                    geometry = pv.PolyData(np.asarray(points, dtype=float))
                    geometry.lines = np.asarray(cells, dtype=np.int64)
                    add(contour["annotation_id"], "contour", geometry, color="gold", line_width=4)
        except (KeyError, TypeError, RuntimeError, ValueError):
            self.clear_projection()
            return False
        self.viewport.render()
        return True

    def clear_projection(self, *, render=True) -> None:
        if not self._projection_actors:
            return
        for name in self._projection_actors:
            self.viewport.remove_overlay(name)
        self._projection_actors.clear()
        self._projection_kinds.clear()
        if render:
            self.viewport.render()

    def projection_annotation(self, actor_name: str) -> str | None:
        return self._projection_actors.get(actor_name)

    def projection_opacity(self, kind: str) -> float | None:
        return self._projection_opacity.get(kind)

    def set_projection_opacity(self, kind: str, opacity: float) -> None:
        opacity = max(0.0, min(1.0, float(opacity)))
        self._projection_opacity[kind] = opacity
        for name, actor in getattr(self.viewport, "_overlays", {}).items():
            if self._projection_kinds.get(name) == kind:
                actor.GetProperty().SetOpacity(opacity)
                if opacity == 0:
                    actor.PickableOff()
                else:
                    actor.PickableOn()
        self.viewport.render()

    def set_selected(self, entity_id: str | None) -> None:
        actor = self._actors.get(entity_id)
        self.viewport.set_selected_model(entity_id if actor and actor.GetVisibility() else None)

    def set_layer_visible(self, layer_id: str, visible: bool) -> None:
        for eid, row in self._rows.items():
            if row.get("layer_id") == layer_id and eid in self._actors:
                self._actors[eid].SetVisibility(bool(visible))
                for aux in row.get("_hole_actors", []):
                    aux.SetVisibility(bool(visible))
        self.viewport.render()

    def set_layer_opacity(self, layer_id: str, opacity: float) -> None:
        opacity = max(0.0, min(1.0, float(opacity)))
        for eid, row in self._rows.items():
            if row.get("layer_id") == layer_id and eid in self._actors:
                self._actors[eid].GetProperty().SetOpacity(opacity)
                for aux in row.get("_hole_actors", []):
                    aux.GetProperty().SetOpacity(opacity)
        self.viewport.render()

    def focus(self, entity_id: str) -> bool:
        return self.viewport.focus_model(entity_id)

    def fit(self) -> None:
        self.viewport.reset_camera()

    def reset_camera(self) -> None:
        if self.viewport.plotter is not None:
            self.viewport.plotter.view_isometric()

    def clear(self) -> None:
        plotter = getattr(self.viewport, "plotter", None)
        if plotter is not None:
            for row in self._rows.values():
                for actor in row.get("_hole_actors", []):
                    plotter.remove_actor(actor, render=False)
        for entity_id in tuple(self._actors):
            self.viewport.remove_model(entity_id)
        self._actors.clear()
        self._rows.clear()
        self.viewport.set_selected_model(None)
        if self.on_clear_selection:
            self.on_clear_selection()
