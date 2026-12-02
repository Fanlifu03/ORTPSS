"""Batched actor rendering and depth-aware query mode for thickness layers."""

from dataclasses import dataclass

import numpy as np


@dataclass
class _Layers:
    raw: object = None
    field: object = None
    raw_indices: object = None
    constant: float | None = None


class ThicknessViewport:
    def __init__(self, viewport, on_raw, on_face):
        self.viewport = viewport
        self.on_raw = on_raw
        self.on_face = on_face
        self._layers = {}
        self._query_target = None
        self._query_marker = None
        self._legend_target = None
        self._legend = None

    @staticmethod
    def _name(block, layer):
        return f"thickness_{layer}_{block}"

    def set_layers(self, block, *, raw_xyz=None, raw_indices=None, field_vertices=None, field_triangles=None,
                   field_values=None, raw_visible=True, field_visible=True):
        import pyvista as pv

        self.remove(block)
        layers = self._layers[block] = _Layers()
        try:
            if raw_xyz is not None and len(raw_xyz):
                cloud = pv.PolyData(raw_xyz)
                layers.raw_indices = np.arange(len(raw_xyz)) if raw_indices is None else raw_indices
                layers.raw = self.viewport.add_overlay(
                    self._name(block, "raw"), cloud, color="#ff6b35", point_size=10,
                    render_points_as_spheres=True, lighting=False,
                )
                if layers.raw is None:
                    raise RuntimeError("视口尚未就绪")
            if field_triangles is not None and len(field_triangles):
                mesh = pv.PolyData.from_regular_faces(field_vertices, field_triangles)
                mesh.point_data["thickness_um"] = field_values
                low, high = float(np.min(field_values)), float(np.max(field_values))
                if np.isclose(low, high, rtol=1e-12, atol=1e-12):
                    layers.constant = low
                layers.field = self.viewport.add_overlay(
                    self._name(block, "field"), mesh, scalars="thickness_um",
                    cmap="viridis", show_scalar_bar=False, lighting=False,
                )
                if layers.field is None:
                    raise RuntimeError("视口尚未就绪")
                # The clipped field lies on the STL surface. Bias only its mapper in depth.
                layers.field.GetMapper().SetRelativeCoincidentTopologyPolygonOffsetParameters(0, -16)
            self.set_visibility(block, raw_visible, field_visible)
        except Exception:
            self.remove(block)
            raise

    def set_visibility(self, block, raw_visible, field_visible):
        layers = self._layers.get(block)
        changed = False
        if layers is not None:
            for actor, shown in ((layers.raw, raw_visible), (layers.field, field_visible)):
                if actor is not None and bool(actor.GetVisibility()) != shown:
                    actor.SetVisibility(shown)
                    changed = True
        if changed:
            self.viewport.cancel_click_selection()
            if self._query_target == block:
                self._clear_query_marker()
            self._sync_legend()
            self.viewport.render()

    def remove(self, block):
        layers = self._layers.pop(block, None)
        if layers is not None:
            self._sync_legend()
            for layer in ("raw", "field"):
                self.viewport.remove_overlay(self._name(block, layer))
            self.viewport.render()
        if self._query_target == block:
            self._query_target = None
            self._clear_query_marker()

    def set_query_target(self, block):
        if self._query_target != block:
            self._query_target = block
            self.viewport.cancel_click_selection()
            self._clear_query_marker()

    def _clear_query_marker(self):
        if self._query_marker is not None:
            renderer, dot, caption, _ = self._query_marker
            renderer.RemoveActor(dot)
            renderer.RemoveViewProp(caption)
            self._query_marker = None
            self.viewport.render()

    def _show_query_marker(self, renderer, point, reading):
        if self._query_marker is None:
            import pyvista as pv
            from vtkmodules.vtkRenderingCore import vtkActor, vtkCoordinate, vtkPolyDataMapper, vtkTextActor

            mapper = vtkPolyDataMapper()
            mapper.SetInputData(pv.PolyData(np.zeros((1, 3))))
            mapper.SetRelativeCoincidentTopologyPointOffsetParameter(-12)
            dot = vtkActor()
            dot.SetMapper(mapper)
            dot.PickableOff()
            dot.UseBoundsOff()
            style = dot.GetProperty()
            style.SetPointSize(14)
            style.SetColor(1, .18, .24)
            style.SetRenderPointsAsSpheres(True)
            style.LightingOff()
            renderer.AddActor(dot)

            anchor = vtkCoordinate()
            anchor.SetCoordinateSystemToWorld()
            caption = vtkTextActor()
            caption.PickableOff()
            caption.UseBoundsOff()
            caption.SetTextScaleModeToNone()
            position = caption.GetPositionCoordinate()
            position.SetCoordinateSystemToDisplay()
            position.SetReferenceCoordinate(anchor)
            position.SetValue(14, 13)
            text = caption.GetTextProperty()
            text.SetFontSize(15)
            text.SetColor(.97, .98, 1)
            text.SetBackgroundColor(.10, .14, .20)
            text.SetBackgroundOpacity(.94)
            renderer.AddViewProp(caption)
            self._query_marker = renderer, dot, caption, anchor
        _, dot, caption, anchor = self._query_marker
        dot.SetPosition(*point)
        anchor.SetValue(*point)
        x, y, z = point
        caption.SetInput(f"{reading or '—'}\nX {x:.5g}  Y {y:.5g}  Z {z:.5g}")
        self.viewport.render()

    def set_legend_target(self, block):
        self._legend_target = block
        self._sync_legend()

    def _sync_legend(self):
        plotter = self.viewport.plotter
        layers = self._layers.get(self._legend_target)
        actor = layers.field if layers is not None else None
        if actor is not None and not actor.GetVisibility():
            actor = None
        if plotter is None or (self._legend[0] if self._legend is not None else None) is actor:
            return
        if self._legend is not None:
            plotter.remove_scalar_bar(self._legend[1], render=False)
            self._legend = None
        if actor is not None:
            constant = layers.constant
            title = "膜厚（μm）" if constant is None else f"膜厚 {constant:.10g} μm"
            plotter.add_scalar_bar(title, mapper=actor.GetMapper(), n_labels=5 if constant is None else 0,
                                  render=False)
            self._legend = actor, title
        self.viewport.render()

    def pick(self, position, renderer):
        block = self._query_target
        layers = self._layers.get(block)
        if layers is None:
            return False
        hit = self._pick_readout(block, layers, position, renderer)
        if hit is None:
            self._clear_query_marker()
            return False
        self._show_query_marker(renderer, *hit)
        return True

    def _pick_readout(self, block, layers, position, renderer):
        from vtkmodules.vtkRenderingCore import vtkCellPicker, vtkPointPicker

        prop = self.viewport._pick_scene_prop(position, renderer)
        if prop is None or not prop.GetVisibility():
            return None
        if prop == layers.raw:
            picker = vtkPointPicker()
            picker.SetTolerance(.012)
            picker.PickFromListOn()
            picker.AddPickList(layers.raw)
            picker.Pick(*position, 0, renderer)
            index = picker.GetPointId()
            if 0 <= index < len(layers.raw_indices):
                reading = self.on_raw(block, int(layers.raw_indices[index]))
                return picker.GetPickPosition(), reading
            return None

        model = self.viewport._models.get(block, {}).get("actor")
        if model is None or not model.GetVisibility() or prop not in (layers.field, model):
            return None
        picker = vtkCellPicker()
        picker.SetTolerance(.0005)
        picker.PickFromListOn()
        picker.AddPickList(model)
        if not picker.Pick(*position, 0, renderer) or picker.GetCellId() < 0:
            return None
        point = picker.GetPickPosition()
        return point, self.on_face(block, picker.GetCellId(), point)

