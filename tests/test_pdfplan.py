"""Floor plans from PDFs and pictures."""
import pytest

import pdfmake as pymupdf         # the tests' own small writer of PDF files, with the few calls of PyMuPDF that they use
from fds_agent.pdfplan import read_plan
from fds_agent.tools import ToolError

MM = 72 / 25.4                    # points in a millimetre of paper


def sheet(doc, partition_m, scale=100, label=True):
    """A 6 m x 5 m room at the given scale: walls 0.2 m thick as pairs of heavy lines, one partition, thin dimension lines."""
    page = doc.new_page(width=297 * MM, height=210 * MM)
    k = 1000 / scale * MM         # points in a metre of building
    x0, y0 = 40 * MM, 40 * MM
    box = lambda a, b, c, d: page.draw_rect(pymupdf.Rect(x0 + a * k, y0 + b * k, x0 + c * k, y0 + d * k), width=1.2)
    box(0, 0, 6, 0.2); box(0, 4.8, 6, 5); box(0, 0.2, 0.2, 4.8); box(5.8, 0.2, 6, 4.8)
    page.draw_line((x0 + partition_m * k, y0 + 0.2 * k), (x0 + partition_m * k, y0 + 4.8 * k), width=1.2)
    page.draw_line((x0, y0 - 8 * MM), (x0 + 6 * k, y0 - 8 * MM), width=0.2)          # a dimension line
    page.draw_line((x0 + 1 * k, y0 + 1 * k), (x0 + 2 * k, y0 + 2 * k), width=1.2)     # a sloped line
    if label:
        page.insert_text((x0, 200 * MM), f"Ground floor plan  1:{scale}")
    return page


def test_a_drawn_pdf_gives_its_walls_at_the_scale_written_on_it():
    doc = pymupdf.open()
    sheet(doc, 3.0)
    d = read_plan(doc.tobytes())
    assert d["scale_found"] and d["scale"] == 100 and not d["traced"] and len(d["layers"]) == 1
    m = d["metres_per_unit"]
    rects = [[round(v * m, 2) for v in (r[1] - r[0], r[3] - r[2])] for r in d["layers"][0]["rects"]]
    assert sorted(rects) == [[0.2, 4.6], [0.2, 4.6], [6.0, 0.2], [6.0, 0.2]]
    lines = d["layers"][0]["lines"]
    assert len(lines) == 1 and round(abs(lines[0][3] - lines[0][1]) * m, 2) == 4.6
    assert any("thin lines" in n for n in d["notes"]) and any("sloped" in n for n in d["notes"])


def test_every_page_is_a_storey():
    doc = pymupdf.open()
    for at in (3.0, 2.0, 4.0):
        sheet(doc, at)
    d = read_plan(doc.tobytes())
    assert [l["name"] for l in d["layers"]] == ["Floor 1", "Floor 2", "Floor 3"] and all(len(l["rects"]) == 4 for l in d["layers"])


def test_a_plan_without_a_scale_is_made_ten_metres_across_and_says_so():
    doc = pymupdf.open()
    sheet(doc, 3.0, label=False)
    d = read_plan(doc.tobytes())
    assert not d["scale_found"] and any("no scale" in n for n in d["notes"])
    assert round((d["bounds"][1] - d["bounds"][0]) * d["metres_per_unit"], 1) == 10.0


def test_a_scan_is_traced():
    doc = pymupdf.open()
    page = doc.new_page(width=297 * MM, height=210 * MM)
    k, x0, y0 = 10 * MM, 40 * MM, 40 * MM
    for a, b, c, e in ((0, 0, 6, 0.2), (0, 4.8, 6, 5), (0, 0.2, 0.2, 4.8), (5.8, 0.2, 6, 4.8)):
        page.draw_rect(pymupdf.Rect(x0 + a * k, y0 + b * k, x0 + c * k, y0 + e * k), fill=(0, 0, 0), width=0)
    png = page.get_pixmap(dpi=100).tobytes("png")
    d = read_plan(png)
    assert d["traced"] and not d["scale_found"] and len(d["layers"]) == 1
    sizes = sorted(sorted([r[1] - r[0], r[3] - r[2]]) for r in d["layers"][0]["rects"])
    assert len(sizes) == 4 and all(s[1] / s[0] > 15 for s in sizes)          # four long thin walls
    assert any("picture" in n for n in d["notes"])


def test_what_is_not_a_plan_is_refused():
    with pytest.raises(ToolError):
        read_plan(b"not a drawing at all")
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "A page of text only.")
    with pytest.raises(ToolError):
        read_plan(doc.tobytes())


def solid_plan(doc):
    """A 6 m x 5 m room at 1:100 with solid walls, a door in the lower wall, a window with glass lines in the right wall and a name."""
    page = doc.new_page(width=297 * MM, height=210 * MM)
    k, x0, y0 = 10 * MM, 40 * MM, 40 * MM
    for a, b, c, e in ((0, 4.8, 2, 5), (2.9, 4.8, 6, 5), (0, 0, 6, 0.2), (0, 0.2, 0.2, 4.8), (5.8, 0.2, 6, 2), (5.8, 3.5, 6, 4.8)):
        page.draw_rect(pymupdf.Rect(x0 + a * k, y0 + b * k, x0 + c * k, y0 + e * k), fill=(0, 0, 0), width=0)
    for x in (5.8, 5.9, 6.0):
        page.draw_line((x0 + x * k, y0 + 2 * k), (x0 + x * k, y0 + 3.5 * k), width=0.3)
    page.insert_text((x0 + 2.5 * k, y0 + 2.5 * k), "Living room", fontsize=6)
    page.insert_text((x0, 200 * MM), "Plan 1:100", fontsize=6)
    return page


@pytest.mark.parametrize("scan", [False, True])
def test_gaps_in_walls_are_doors_and_those_with_glass_lines_windows(scan):
    doc = pymupdf.open()
    page = solid_plan(doc)
    d = read_plan(page.get_pixmap(dpi=250).tobytes("png") if scan else doc.tobytes())
    by = {l["name"]: l for l in d["layers"]}
    assert set(by) == {"Plan", "Plan door", "Plan window"} and d["traced"] == scan
    assert len(by["Plan door"]["rects"]) == 1 and len(by["Plan window"]["rects"]) == 1 and len(by["Plan"]["rects"]) == 4
    if not scan:
        m = d["metres_per_unit"]
        door, glass = by["Plan door"]["rects"][0], by["Plan window"]["rects"][0]
        assert round((door[1] - door[0]) * m, 2) == 0.9 and round((glass[3] - glass[2]) * m, 2) == 1.5
        assert [x["text"] for x in by["Plan"]["labels"]] == ["Living room"]


def test_layers_of_the_cad_drawing_say_what_is_a_wall():
    """Walls on a layer named as walls are kept; heavier lines on other layers (a title block) and furniture are not."""
    doc = pymupdf.open()
    page = doc.new_page(width=297 * MM, height=210 * MM)
    wall, other = doc.add_ocg("A-WALL"), doc.add_ocg("TITLE")
    k, x0, y0 = 10 * MM, 40 * MM, 40 * MM
    for a, b, c, e in ((0, 0, 6, 0.2), (0, 4.8, 6, 5), (0, 0.2, 0.2, 4.8), (5.8, 0.2, 6, 4.8)):
        page.draw_rect(pymupdf.Rect(x0 + a * k, y0 + b * k, x0 + c * k, y0 + e * k), width=0.5, oc=wall)
    page.draw_rect(pymupdf.Rect(230 * MM, 20 * MM, 285 * MM, 190 * MM), width=2, oc=other)
    page.insert_text((x0, 200 * MM), "Plan 1:100", fontsize=6)
    d = read_plan(doc.tobytes())
    m = d["metres_per_unit"]
    assert any("layer A-WALL" in n for n in d["notes"]) and len(d["layers"][0]["rects"]) == 4
    assert round((d["bounds"][1] - d["bounds"][0]) * m, 1) == 6.0


def layered(doc, text=()):
    """A 6 m x 4 m room at 1:100 as a CAD program writes it, with layers: walls on three sides and half of the fourth,
    a door at the end of that half with its swing, and the east side as one line of glass."""
    page = doc.new_page(width=297 * MM, height=210 * MM)
    k = 10 * MM
    x0, y0 = 40 * MM, 40 * MM
    wall, door, glass = (doc.add_ocg(n) for n in ("A-WALL", "A-DOOR", "A-GLAZING"))

    def box(a, b, c, d):
        page.draw_rect(pymupdf.Rect(x0 + a * k, y0 + b * k, x0 + c * k, y0 + d * k), width=0.5, oc=wall)
    box(0, 0, 6, 0.2); box(0, 0.2, 0.2, 3.8); box(0, 3.8, 5.0, 4.0)        # the last wall stops 1 m before the corner
    page.draw_line((x0 + 5.0 * k, y0 + 4.0 * k), (x0 + 6.0 * k, y0 + 4.0 * k), width=0.2, oc=door)
    page.draw_bezier((x0 + 5.0 * k, y0 + 3.0 * k), (x0 + 5.55 * k, y0 + 3.0 * k), (x0 + 6.0 * k, y0 + 3.45 * k), (x0 + 6.0 * k, y0 + 4.0 * k), width=0.2, oc=door)
    page.draw_line((x0 + 6.0 * k, y0 + 0.0 * k), (x0 + 6.0 * k, y0 + 4.0 * k), width=0.2, oc=glass)
    for words, a, b in text:
        page.insert_text((x0 + a * k, y0 + b * k), words, fontsize=8)
    page.insert_text((x0, 200 * MM), "Plan 1:100")
    return page


def test_a_door_at_the_end_of_a_wall_and_a_side_of_glass_are_read_from_their_layers():
    doc = pymupdf.open()
    layered(doc)
    d = read_plan(doc.tobytes())
    m = d["metres_per_unit"]
    by = {l["name"]: l for l in d["layers"]}
    door = by["Plan door"]["rects"]
    assert len(door) == 1 and round((door[0][1] - door[0][0]) * m, 2) == 1.0 and round((door[0][3] - door[0][2]) * m, 2) == 0.2
    window = by["Plan window"]["rects"]
    assert len(window) == 1 and round((window[0][3] - window[0][2]) * m, 1) == 3.6      # between the two walls that it meets
    # the wall beside the door is drawn on over it, and the side of glass is a wall too
    long = sorted(round(max(r[1] - r[0], r[3] - r[2]) * m, 1) for r in by["Plan"]["rects"])
    assert long == [3.6, 3.6, 6.0, 6.0]
    assert any("layer of the doors" in n for n in d["notes"]) and any("glass alone" in n for n in d["notes"])


def test_a_name_in_two_lines_is_one_and_two_names_in_one_line_are_two():
    doc = pymupdf.open()
    layered(doc, [("PRAYER", 1.0, 1.5), ("ROOM", 1.08, 1.82), ("HALL", 3.5, 1.5)])
    names = sorted(l["text"] for l in read_plan(doc.tobytes())["layers"][0]["labels"])
    assert names == ["HALL", "PRAYER ROOM"]


def scan(doc):
    """The drawn sheet as a picture, as a scanner gives it."""
    page = sheet(doc, 3.0)
    return page.get_pixmap(dpi=150).tobytes("png")


def test_room_names_on_a_scan_come_from_the_function_given_and_nothing_else_does():
    doc = pymupdf.open()
    png = scan(doc)
    plain = read_plan(png)
    asked = []

    def names(picture, w, h):
        asked.append((picture[:4], w % 28, h % 28))
        return [("Kitchen", 0.3, 0.4), ("Hall", 0.2, 0.3), ("Legend", 0.9, 0.9)]      # the last one stands outside the walls
    d = read_plan(png, names)
    assert asked == [(b"\x89PNG", 0, 0)]
    assert sorted(l["text"] for l in d["layers"][0]["labels"]) == ["Hall", "Kitchen"]
    assert d["layers"][0]["rects"] == plain["layers"][0]["rects"] and len(d["layers"]) == len(plain["layers"])
    assert any("vision model" in n and "check them" in n for n in d["notes"])


def test_a_scan_is_read_without_names_when_the_vision_model_fails():
    doc = pymupdf.open()

    def names(picture, w, h):
        raise TimeoutError("no answer")
    d = read_plan(scan(doc), names)
    assert d["layers"][0]["rects"] and d["layers"][0]["labels"] == [] and any("gave no room names" in n for n in d["notes"])


def test_the_answer_of_a_vision_model_is_checked_before_it_is_used():
    import json
    from fds_agent.vision import room_names

    class Client:
        def __init__(self, text):
            self.text = text

        def chat(self, **kw):
            assert kw["images"] if "images" in kw else kw["messages"][0]["images"] and kw["keep_alive"] == 0
            return {"message": {"content": self.text}}
    rooms = [{"name": "Kitchen", "bbox_2d": [100, 100, 300, 140]}, {"name": "Kitchen", "bbox_2d": [100, 100, 300, 140]},
             {"name": "<script>", "bbox_2d": [0, 0, 10, 10]}, {"name": "Hall", "bbox_2d": [5000, 0, 6000, 10]}, {"name": "Store", "bbox_2d": "here"}]
    got = room_names(b"png", 1000, 500, "m", Client(json.dumps({"rooms": rooms})))
    assert got == [("Kitchen", 0.2, 0.24)]
    assert room_names(b"png", 1000, 500, "m", Client("not json")) == []


def test_both_readers_of_pdf_give_the_same_plan_also_on_a_turned_page():
    pytest.importorskip("pymupdf")          # the reader of second choice, compared where it is installed
    from fds_agent import pdfplan, pdfread
    doc = pymupdf.open()
    page = doc.new_page(width=297 * MM, height=210 * MM)
    wall, door = doc.add_ocg("A-WALL"), doc.add_ocg("A-DOOR")
    k, x0, y0 = MM * 10, 30 * MM, 30 * MM
    for a, b, c, e in ((0, 0, 8, 0.2), (0, 5.8, 8, 6), (0, 0, 0.2, 6), (7.8, 0, 8, 6), (4, 0, 4.2, 4)):
        page.draw_rect(pymupdf.Rect(x0 + a * k, y0 + b * k, x0 + c * k, y0 + e * k), width=0.5, oc=wall)
    page.draw_line((x0 + 4 * k, y0 + 4 * k), (x0 + 4 * k, y0 + 5 * k), width=0.3, oc=door)
    page.insert_text((x0 + 1 * k, y0 + 3 * k), "KITCHEN", fontsize=9)
    page.insert_text((x0 + 5 * k, y0 + 3 * k), "STORE", fontsize=9)
    page.insert_text((x0, y0 + 7 * k), "Scale 1:100", fontsize=9)
    for turn in (0, 90):
        page.set_rotation(turn)
        data, got = doc.tobytes(), {}
        for use in ("mupdf", "pdfium"):
            pages, count = pdfread.open_pages(data, 5, use)
            assert count == 1 and abs(pages[0].width - (297 if turn == 0 else 210) * MM) < 0.01
            got[use] = pages[0]

        def flat(p):                # a rectangle may come as itself or as its four sides: the sides are compared
            out = set()
            for d in p.drawings():
                for it in d["items"]:
                    r = it[1]
                    ends = [(r.tl, r.tr), (r.tr, r.br), (r.br, r.bl), (r.bl, r.tl)] if it[0] == "re" else [(it[1], it[2])]
                    out |= {(d["layer"], *sorted((round(a.x), round(a.y)) for a in e)) for e in ends}
            return sorted(out)
        assert flat(got["mupdf"]) == flat(got["pdfium"]) and len(flat(got["pdfium"])) == 21
        mu, pd = (sorted(p.words(), key=lambda w: w[4]) for p in (got["mupdf"], got["pdfium"]))
        assert [w[4] for w in mu] == [w[4] for w in pd] == ["1:100", "KITCHEN", "STORE", "Scale"]
        assert all(abs(a - b) < 2.5 for m, q in zip(mu, pd) for a, b in zip(m[:4], q[:4])) and "Scale 1:100" in got["pdfium"].text()
        assert got["pdfium"].grey(2).shape == got["mupdf"].grey(2).shape
    plan = pdfplan.read_plan(doc.tobytes())
    assert plan["scale_found"] and sorted(n["text"] for n in plan["layers"][0]["labels"]) == ["KITCHEN", "STORE"]


def test_a_file_that_is_no_pdf_and_no_picture_is_refused_and_a_picture_is_read_without_a_pdf_library_for_it():
    import io
    from PIL import Image
    from fds_agent import pdfread
    from fds_agent.tools import ToolError
    with pytest.raises(ToolError):
        pdfread.open_pages(b"not a drawing at all", 5)
    out = io.BytesIO()
    Image.new("L", (400, 200), 255).save(out, format="PNG", dpi=(96, 96))
    pages, count = pdfread.open_pages(out.getvalue(), 5)
    assert count == 1 and abs(pages[0].width - 300) < 0.5 and pages[0].drawings() == [] and pages[0].grey(1).shape == (150, 300)
    assert pages[0].png(56, 28)[1:] == (56, 28)
