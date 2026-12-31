"""Pages of a PDF or of a picture, for the reader of floor plans: what is drawn, what is written, and the page as a picture.

PDFs are read with pypdfium2 (PDFium; Apache-2.0 or BSD-3-Clause) and pictures with Pillow. Where pypdfium2 is not
installed but PyMuPDF is, PyMuPDF reads both. Either way a page has the same few members, with x to the right and y
downwards from the top left corner of the page as it is seen, in points of 1/72 inch:

    width, height   the size of the page
    drawings()      the paths drawn: dicts with ``layer`` (the name of the CAD layer, or ""), ``width`` of the pen,
                    ``fill`` and ``color`` (red, green, blue from 0 to 1, or None where the path is not filled or not
                    stroked), ``rect`` (the box around the path) and ``items``: ("l", p, q) for a straight line,
                    ("re", rect) for a rectangle along the axes and ("c", p, a, b, q) for a curve
    words()         (x0, y0, x1, y1, text) of each word
    text()          all the text of the page
    grey(zoom)      the page as a grey picture, a numpy array of zoom pixels to the point
    png(w, h)       the page as a PNG of that many pixels
"""
from __future__ import annotations

import ctypes
import io
import math
from typing import Any, NamedTuple

from .tools import ToolError


class Point(NamedTuple):
    x: float
    y: float


class Rect(NamedTuple):
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def tl(self) -> Point:
        return Point(self.x0, self.y0)

    @property
    def tr(self) -> Point:
        return Point(self.x1, self.y0)

    @property
    def bl(self) -> Point:
        return Point(self.x0, self.y1)

    @property
    def br(self) -> Point:
        return Point(self.x1, self.y1)


IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
MAX_DEPTH = 8           # of drawings inside drawings (blocks of a CAD file)


def _times(inner: tuple, outer: tuple) -> tuple:
    """The matrix that applies ``inner`` first and ``outer`` after it."""
    a, b, c, d, e, f = inner
    A, B, C, D, E, F = outer
    return (a * A + b * C, a * B + b * D, c * A + d * C, c * B + d * D, e * A + f * C + E, e * B + f * D + F)


class _PdfiumPage:
    def __init__(self, page: Any, raw: Any) -> None:
        self._page, self._raw = page, raw
        self.width, self.height = (float(v) for v in page.get_size())
        left, bottom, right, top = page.get_bbox()
        turn = page.get_rotation() % 360
        w, h = right - left, top - bottom                   # of the page before it is turned

        def seen(x: float, y: float) -> Point:
            """A place of the PDF's own space as it lies on the turned page, y downwards."""
            x, y = x - left, top - y
            if turn == 90:
                return Point(h - y, x)
            if turn == 180:
                return Point(w - x, h - y)
            if turn == 270:
                return Point(y, w - x)
            return Point(x, y)
        self._seen = seen

    # --- what is drawn ---------------------------------------------------------------------------------------------
    def _layer(self, obj: Any, outer: str) -> str:
        raw, name = self._raw, outer
        buf, n = ctypes.create_string_buffer(1024), ctypes.c_ulong()
        wide = ctypes.cast(buf, ctypes.POINTER(raw.FPDF_WCHAR))
        for i in range(raw.FPDFPageObj_CountMarks(obj)):
            mark = raw.FPDFPageObj_GetMark(obj, i)
            if not raw.FPDFPageObjMark_GetName(mark, wide, 1024, ctypes.byref(n)) or buf.raw[:max(n.value - 2, 0)].decode("utf-16-le", "replace") != "OC":
                continue
            if raw.FPDFPageObjMark_GetParamStringValue(mark, b"Name", wide, 1024, ctypes.byref(n)):
                name = buf.raw[:max(n.value - 2, 0)].decode("utf-16-le", "replace")
        return name

    def _path(self, obj: Any, matrix: tuple, layer: str) -> dict | None:
        raw = self._raw
        a, b, c, d, e, f = matrix
        at = lambda x, y: self._seen(a * x + c * y + e, b * x + d * y + f)
        mode, stroke = ctypes.c_int(), ctypes.c_int()
        raw.FPDFPath_GetDrawMode(obj, ctypes.byref(mode), ctypes.byref(stroke))
        r, g, bl, al = (ctypes.c_uint() for _ in range(4))

        def colour(get: Any) -> tuple | None:
            return (r.value / 255, g.value / 255, bl.value / 255) if get(obj, ctypes.byref(r), ctypes.byref(g), ctypes.byref(bl), ctypes.byref(al)) else (0.0, 0.0, 0.0)
        fill = colour(raw.FPDFPageObj_GetFillColor) if mode.value != raw.FPDF_FILLMODE_NONE else None
        pen = colour(raw.FPDFPageObj_GetStrokeColor) if stroke.value else None
        if fill is None and pen is None:
            return None                                     # a path that only clips
        width = ctypes.c_float()
        raw.FPDFPageObj_GetStrokeWidth(obj, ctypes.byref(width))
        x, y = ctypes.c_float(), ctypes.c_float()
        parts: list[list[Point]] = []                       # each run of the pen, and whether it comes back to its start
        closed: list[bool] = []
        kinds: list[list[int]] = []
        for i in range(raw.FPDFPath_CountSegments(obj)):
            seg = raw.FPDFPath_GetPathSegment(obj, i)
            raw.FPDFPathSegment_GetPoint(seg, ctypes.byref(x), ctypes.byref(y))
            kind = raw.FPDFPathSegment_GetType(seg)
            if kind == raw.FPDF_SEGMENT_MOVETO or not parts:
                parts.append([])
                closed.append(False)
                kinds.append([])
            parts[-1].append(at(x.value, y.value))
            kinds[-1].append(kind)
            closed[-1] = closed[-1] or bool(raw.FPDFPathSegment_GetClose(seg))
        items: list[tuple] = []
        xs: list[float] = []
        ys: list[float] = []
        for pts, shut, kind in zip(parts, closed, kinds):
            straight = all(k != raw.FPDF_SEGMENT_BEZIERTO for k in kind)
            corners = pts[:-1] if len(pts) == 5 and math.dist(pts[0], pts[4]) < 1e-3 else pts
            if straight and len(corners) == 4 and (shut or len(pts) == 5 or fill is not None) and all(
                    abs(p.x - q.x) < 1e-3 or abs(p.y - q.y) < 1e-3 for p, q in zip(corners, corners[1:] + corners[:1])):
                box = Rect(min(p.x for p in corners), min(p.y for p in corners), max(p.x for p in corners), max(p.y for p in corners))
                if box.width > 1e-3 and box.height > 1e-3:
                    items.append(("re", box))
                    xs += [box.x0, box.x1]
                    ys += [box.y0, box.y1]
                    continue
            i = 1
            while i < len(pts):
                if kind[i] == raw.FPDF_SEGMENT_BEZIERTO and i + 2 < len(pts):
                    p, q1, q2, q = pts[i - 1], pts[i], pts[i + 1], pts[i + 2]
                    items.append(("c", p, q1, q2, q))
                    for k in range(17):                     # the box of the curve itself, not of its handles
                        t = k / 16
                        m = [(1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3]
                        xs.append(sum(w * v.x for w, v in zip(m, (p, q1, q2, q))))
                        ys.append(sum(w * v.y for w, v in zip(m, (p, q1, q2, q))))
                    i += 3
                else:
                    items.append(("l", pts[i - 1], pts[i]))
                    xs += [pts[i - 1].x, pts[i].x]
                    ys += [pts[i - 1].y, pts[i].y]
                    i += 1
            if shut and len(pts) > 2 and math.dist(pts[0], pts[-1]) > 1e-3:
                items.append(("l", pts[-1], pts[0]))
        if not items:
            return None
        return {"layer": layer, "width": width.value * math.sqrt(abs(a * d - b * c)), "fill": fill, "color": pen, "items": items,
                "rect": Rect(min(xs), min(ys), max(xs), max(ys)) if xs else Rect(0, 0, 0, 0)}

    def drawings(self) -> list[dict]:
        raw, out = self._raw, []

        def walk(count: int, get: Any, matrix: tuple, layer: str, depth: int) -> None:
            for i in range(count):
                obj = get(i)
                kind = raw.FPDFPageObj_GetType(obj)
                if kind not in (raw.FPDF_PAGEOBJ_PATH, raw.FPDF_PAGEOBJ_FORM):
                    continue
                m = raw.FS_MATRIX()
                own = (m.a, m.b, m.c, m.d, m.e, m.f) if raw.FPDFPageObj_GetMatrix(obj, ctypes.byref(m)) else IDENTITY
                full, name = _times(own, matrix), self._layer(obj, layer)
                if kind == raw.FPDF_PAGEOBJ_PATH:
                    if (d := self._path(obj, full, name)) is not None:
                        out.append(d)
                elif depth < MAX_DEPTH:
                    walk(raw.FPDFFormObj_CountObjects(obj), lambda k, o=obj: raw.FPDFFormObj_GetObject(o, k), full, name, depth + 1)
        page = self._page.raw
        walk(raw.FPDFPage_CountObjects(page), lambda k: raw.FPDFPage_GetObject(page, k), IDENTITY, "", 0)
        return out

    # --- what is written -------------------------------------------------------------------------------------------
    def text(self) -> str:
        tp = self._page.get_textpage()
        try:
            return tp.get_text_bounded()
        finally:
            tp.close()

    def words(self) -> list[tuple]:
        tp = self._page.get_textpage()
        try:
            n = tp.count_chars()
            chars = tp.get_text_range(0, n) if n else ""
            out, word, box, last = [], "", None, (0.0, 0.0, 0.0, 0.0)
            for i, ch in enumerate(chars[:n]):
                if ch.isspace() or ch in "\ufffe\x00":
                    if word:
                        out.append((*box, word))
                    word, box = "", None
                    continue
                l, b, r, t = tp.get_charbox(i, loose=True)      # the height of the line, not of the letter
                p, q = self._seen(l, b), self._seen(r, t)
                one = (min(p.x, q.x), min(p.y, q.y), max(p.x, q.x), max(p.y, q.y))
                if word:                                    # letters that follow in the file but stand apart on the sheet are two words
                    gap = max(max(one[0], last[0]) - min(one[2], last[2]), max(one[1], last[1]) - min(one[3], last[3]))
                    if gap > 0.5 * max(last[2] - last[0], last[3] - last[1]):
                        out.append((*box, word))
                        word, box = "", None
                last = one
                box = one if box is None else (min(box[0], one[0]), min(box[1], one[1]), max(box[2], one[2]), max(box[3], one[3]))
                word += ch
            if word:
                out.append((*box, word))
            return out
        finally:
            tp.close()

    # --- the page as a picture -------------------------------------------------------------------------------------
    def grey(self, zoom: float) -> Any:
        import numpy as np
        return np.asarray(self._page.render(scale=zoom, grayscale=True).to_pil().convert("L"))

    def png(self, w: int, h: int) -> tuple[bytes, int, int]:
        im = self._page.render(scale=max(w / self.width, h / self.height)).to_pil().convert("RGB").resize((w, h))
        return _png(im), w, h


class _PicturePage:
    """A picture as a page: nothing is drawn or written in it, it can only be looked at."""

    def __init__(self, im: Any) -> None:
        dpi = im.info.get("dpi") or (96, 96)
        try:
            dx, dy = (float(v) if float(v) > 1 else 96.0 for v in dpi[:2])
        except (TypeError, ValueError):
            dx = dy = 96.0
        self._im = im.convert("RGB")
        self.width, self.height = im.width * 72 / dx, im.height * 72 / dy

    def drawings(self) -> list[dict]:
        return []

    def words(self) -> list[tuple]:
        return []

    def text(self) -> str:
        return ""

    def grey(self, zoom: float) -> Any:
        import numpy as np
        size = (max(1, round(self.width * zoom)), max(1, round(self.height * zoom)))
        return np.asarray(self._im.convert("L").resize(size))

    def png(self, w: int, h: int) -> tuple[bytes, int, int]:
        return _png(self._im.resize((w, h))), w, h


class _MuPage:
    """A page read by PyMuPDF, where pypdfium2 is not installed."""

    def __init__(self, page: Any, mu: Any) -> None:
        page.remove_rotation()
        self._page, self._mu = page, mu
        self.width, self.height = page.rect.width, page.rect.height

    def drawings(self) -> list[dict]:
        out = []
        for d in self._page.get_drawings():
            items = [("re", it[1] if it[0] == "re" else it[1].rect) if it[0] in ("re", "qu") else it for it in d["items"]]
            out.append({"layer": d.get("layer") or "", "width": float(d.get("width") or 0), "fill": d.get("fill"), "color": d.get("color"),
                        "items": items, "rect": d["rect"]})
        return out

    def words(self) -> list[tuple]:
        return [tuple(w[:5]) for w in self._page.get_text("words")]

    def text(self) -> str:
        return self._page.get_text() or ""

    def grey(self, zoom: float) -> Any:
        import numpy as np
        pix = self._page.get_pixmap(matrix=self._mu.Matrix(zoom, zoom), colorspace=self._mu.csGRAY, alpha=False)
        return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)

    def png(self, w: int, h: int) -> tuple[bytes, int, int]:
        pix = self._page.get_pixmap(matrix=self._mu.Matrix(w / self.width, h / self.height), alpha=False)
        return pix.tobytes("png"), pix.width, pix.height


def _png(im: Any) -> bytes:
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


def open_pages(data: bytes, most: int, use: str | None = None) -> tuple[list, int]:
    """The first ``most`` pages of a PDF or a picture, and how many pages the file has.

    Args:
        data: The content of the file.
        most: The number of pages to read at most.
        use: 'pdfium' or 'mupdf' to name the reader; None takes pypdfium2 where it is installed, else PyMuPDF.
    """
    data = bytes(data)
    try:
        if use == "mupdf":
            raise ImportError
        import pypdfium2 as pdfium
        import pypdfium2.raw as raw
    except ImportError:
        if use == "pdfium":
            raise ToolError("pypdfium2 is not installed, so PDFs cannot be read") from None
        try:
            import pymupdf
        except ImportError as e:
            raise ToolError("pypdfium2 is not installed, so PDFs and pictures cannot be read: pip install pypdfium2") from e
        try:
            doc = pymupdf.open(stream=data)
        except Exception as e:
            raise ToolError("this is not a PDF or a picture that can be read") from e
        if doc.needs_pass:
            raise ToolError("the PDF is locked with a password")
        return [_MuPage(p, pymupdf) for p in list(doc)[:most]], doc.page_count
    if data.lstrip()[:5] == b"%PDF-":
        try:
            doc = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as e:
            if "password" in str(e).lower():
                raise ToolError("the PDF is locked with a password") from e
            raise ToolError("this is not a PDF or a picture that can be read") from e
        return [_PdfiumPage(doc[i], raw) for i in range(min(len(doc), most))], len(doc)
    try:
        from PIL import Image, ImageOps
        im = Image.open(io.BytesIO(data))
        count = getattr(im, "n_frames", 1)
        pages = []
        for i in range(min(count, most)):
            im.seek(i)
            pages.append(_PicturePage(ImageOps.exif_transpose(im.copy())))
    except ImportError as e:                                # pragma: no cover - Pillow comes with the webapp
        raise ToolError("Pillow is not installed, so pictures cannot be read") from e
    except Exception as e:
        raise ToolError("this is not a PDF or a picture that can be read") from e
    return pages, count
