"""Outlines of a DXF drawing and boxes of an IFC model."""
from pathlib import Path

import pytest

from fds_agent import drawing
from fds_agent.tools import ToolError

DATA = Path(__file__).parent / "data"


def test_a_dxf_plan_gives_rectangles_and_lines_by_layer():
    d = drawing.read("Plan.DXF", (DATA / "plan.dxf").read_text())
    assert (d["kind"], d["unit"], d["metres_per_unit"]) == ("2d", "mm", 0.001) and d["bounds"] == [0, 4000, 0, 3800]
    layers = {x["name"]: x for x in d["layers"]}
    assert layers["WALLS"]["rects"] == [[0, 4000, 0, 200], [0, 200, 200, 3000]]            # an L cut into two rectangles
    assert layers["DOOR"]["rects"] == [[1000, 1900, 0, 200]] and layers["DOOR"]["lines"] == []      # four single lines that close
    assert layers["PARTITION"]["lines"] == [[2000, 200, 2000, 3000]] and layers["PARTITION"]["sloped_lines"] == 1
    assert any("sloped" in n for n in d["notes"]) and any("circles" in n for n in d["notes"])


def test_a_dxf_without_a_unit_says_so():
    text = (DATA / "plan.dxf").read_text().replace("$INSUNITS\n70\n4", "$INSUNITS\n70\n0")
    d = drawing.read_dxf(text)
    assert d["metres_per_unit"] is None and any("does not state its unit" in n for n in d["notes"])


@pytest.mark.parametrize("name,text,word", [
    ("a.dxf", "AutoCAD Binary DXF\r\n\x1a\x00", "binary"),
    ("a.dxf", "0\nSECTION\n2\nHEADER\n0\nENDSEC\n0\nEOF\n", "no ENTITIES"),
    ("a.dxf", "hello\nworld\n", "not a DXF group code"),
    ("a.dwg", "x", "export the drawing as DXF"),
    ("a.pdf", "x", "only .dxf drawings and .ifc models"),
])
def test_what_cannot_be_read_is_refused_in_words(name, text, word):
    with pytest.raises(ToolError, match=word):
        drawing.read(name, text)


def test_an_ifc_model_gives_boxes_by_class():
    pytest.importorskip("ifcopenshell")
    m = drawing.read("room.ifc", (DATA / "room.ifc").read_text(), 0.1)
    layers = {x["name"]: x for x in m["layers"]}
    assert layers["IfcOpeningElement"]["use"] == "hole" and layers["IfcOpeningElement"]["items"][0]["boxes"] == [[1.0, 1.9, 0.0, 0.2, 0.0, 2.0]]
    walls = {i["name"]: i for i in layers["IfcWall"]["items"]}
    assert layers["IfcWall"]["use"] == "obstruction" and walls["Wall A"]["boxes"] == [[0.0, 4.0, 0.0, 0.2, 0.0, 2.4]]      # the opening is not cut out
    assert walls["Wall A"]["material"] == "Concrete"
    turned = walls["Turned wall"]["boxes"]         # at 45 degrees: covered by boxes on the grid
    volume = sum((b[1] - b[0]) * (b[3] - b[2]) * (b[5] - b[4]) for b in turned)
    assert len(turned) > 4 and abs(volume - 0.96) < 0.15 and all(abs(b[4]) < 1e-9 and abs(b[5] - 2.4) < 1e-9 for b in turned)
    assert any("grid" in n for n in m["notes"])


def test_text_that_is_not_ifc_is_refused():
    pytest.importorskip("ifcopenshell")
    with pytest.raises(ToolError):
        drawing.read("a.ifc", "this is not a model")


def test_a_layered_ifc_material_gives_its_name_and_layers():
    from fds_agent.drawing import _material

    class Thing:
        def __init__(self, kind, **kw):
            self.kind = kind
            self.__dict__.update(kw)

        def is_a(self, name=None):
            return self.kind if name is None else self.kind == name

    concrete = Thing("IfcMaterial", Name="Concrete")
    wall = Thing("IfcMaterialLayerSet", LayerSetName="Floor 12 in", MaterialLayers=[Thing("IfcMaterialLayer", Material=concrete, LayerThickness=12.0)])
    assert _material(Thing("IfcMaterialLayerSetUsage", ForLayerSet=wall), 0.0254) == ("Floor 12 in", [{"material": "Concrete", "thickness_m": 0.3048}])
    assert _material(Thing("IfcMaterialList", Materials=[Thing("IfcMaterial", Name="Glass"), Thing("IfcMaterial", Name="Aluminium")]), 1.0) == ("Glass + Aluminium", [])
    assert _material(concrete, 1.0) == ("Concrete", []) and _material(None, 1.0) == ("", [])


def test_drawings_of_several_floors_are_read_whole():
    """The floor-plan page splits these into storeys; here: every plan arrives, on its layers."""
    from pathlib import Path
    from fds_agent.drawing import read
    data = Path(__file__).parent / "data"
    sheet = read("floors_sheet.dxf", (data / "floors_sheet.dxf").read_text(), 0.1)
    assert sheet["bounds"][:2] == [0.0, 26000.0] and sum(len(l["rects"]) for l in sheet["layers"]) == 15
    layers = read("floors_layers.dxf", (data / "floors_layers.dxf").read_text(), 0.1)
    assert {l["name"].split("-")[0] for l in layers["layers"]} == {"GF", "L1", "L2"}
