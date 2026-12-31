"""A very small writer of PDF files for the tests of the floor-plan reader.

It knows only what those tests draw: straight lines, rectangles, one kind of curve, short texts in Helvetica, CAD layers
(optional content groups) and a turned page. Places are given as on the screen, in points from the top left corner of the
page with y downwards, as PyMuPDF takes them, whose few calls used here it imitates; the tests therefore need no
package that draws PDFs.
"""
from __future__ import annotations

import io


def Rect(x0, y0, x1, y1):
    return (float(x0), float(y0), float(x1), float(y1))


def _n(v: float) -> str:
    return f"{v:.3f}".rstrip("0").rstrip(".")


class _Picture:
    def __init__(self, data: bytes, dpi: int) -> None:
        self._data, self._dpi = data, dpi

    def tobytes(self, kind: str = "png") -> bytes:
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(self._data)
        out = io.BytesIO()
        doc[0].render(scale=self._dpi / 72).to_pil().convert("RGB").save(out, format="PNG", dpi=(self._dpi, self._dpi))
        return out.getvalue()


class Page:
    def __init__(self, doc: "Doc", width: float, height: float) -> None:
        self._doc, self.width, self.height, self.rotation, self._ops = doc, float(width), float(height), 0, []

    def _layer(self, oc, ops: list[str]) -> None:
        self._ops += ([f"/OC /MC{oc} BDC"] if oc is not None else []) + ops + (["EMC"] if oc is not None else [])

    def _pen(self, width: float, fill) -> tuple[list[str], str]:
        ops = [f"{_n(width)} w", "0 0 0 RG"] + ([" ".join(_n(c) for c in fill) + " rg"] if fill is not None else [])
        return ops, ("S" if fill is None else "f" if not width else "B")

    def draw_rect(self, rect, width: float = 1, fill=None, oc=None, color=None) -> None:
        x0, y0, x1, y1 = rect
        ops, paint = self._pen(width, fill)
        self._layer(oc, ops + [f"{_n(x0)} {_n(self.height - y1)} {_n(x1 - x0)} {_n(y1 - y0)} re {paint}"])

    def draw_line(self, p, q, width: float = 1, oc=None, color=None) -> None:
        ops, _ = self._pen(width, None)
        self._layer(oc, ops + [f"{_n(p[0])} {_n(self.height - p[1])} m {_n(q[0])} {_n(self.height - q[1])} l S"])

    def draw_bezier(self, p, a, b, q, width: float = 1, oc=None, color=None) -> None:
        ops, _ = self._pen(width, None)
        at = lambda v: f"{_n(v[0])} {_n(self.height - v[1])}"
        self._layer(oc, ops + [f"{at(p)} m {at(a)} {at(b)} {at(q)} c S"])

    def insert_text(self, at, text: str, fontsize: float = 11, oc=None) -> None:
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        self._layer(oc, [f"BT /F1 {_n(fontsize)} Tf {_n(at[0])} {_n(self.height - at[1])} Td ({safe}) Tj ET"])

    def set_rotation(self, degrees: int) -> None:
        self.rotation = int(degrees) % 360

    def get_pixmap(self, dpi: int = 72) -> _Picture:
        return _Picture(self._doc.tobytes(only=self), dpi)


class Doc:
    def __init__(self) -> None:
        self.pages: list[Page] = []
        self.layers: list[str] = []

    def new_page(self, width: float = 595, height: float = 842) -> Page:
        self.pages.append(Page(self, width, height))
        return self.pages[-1]

    def add_ocg(self, name: str) -> int:
        self.layers.append(name)
        return len(self.layers) - 1

    @property
    def page_count(self) -> int:
        return len(self.pages)

    def tobytes(self, only: Page | None = None) -> bytes:
        pages = [only] if only is not None else self.pages
        objects: list[bytes] = []                           # object i + 1 of the file

        def add(body: str | bytes) -> int:
            objects.append(body.encode("latin-1") if isinstance(body, str) else body)
            return len(objects)
        catalog, tree, font = add(""), add(""), add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
        groups = [add(f"<< /Type /OCG /Name ({name}) >>") for name in self.layers]
        named = " ".join(f"/MC{i} {g} 0 R" for i, g in enumerate(groups))
        kids = []
        for page in pages:
            stream = "\n".join(page._ops).encode("latin-1")
            content = add(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
            kids.append(add(f"<< /Type /Page /Parent {tree} 0 R /MediaBox [0 0 {_n(page.width)} {_n(page.height)}] /Rotate {page.rotation} "
                            f"/Contents {content} 0 R /Resources << /Font << /F1 {font} 0 R >> /Properties << {named} >> >> >>"))
        objects[tree - 1] = f"<< /Type /Pages /Count {len(kids)} /Kids [{' '.join(f'{k} 0 R' for k in kids)}] >>".encode()
        refs = " ".join(f"{g} 0 R" for g in groups)
        objects[catalog - 1] = (f"<< /Type /Catalog /Pages {tree} 0 R" + (f" /OCProperties << /OCGs [{refs}] /D << /Order [{refs}] >> >>" if groups else "") + " >>").encode()
        out, starts = bytearray(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n"), []
        for i, body in enumerate(objects, start=1):
            starts.append(len(out))
            out += str(i).encode() + b" 0 obj\n" + body + b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{s:010d} 00000 n \n".encode() for s in starts)
        out += f"trailer\n<< /Size {len(objects) + 1} /Root {catalog} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
        return bytes(out)


def open() -> Doc:
    return Doc()
