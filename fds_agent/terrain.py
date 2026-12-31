"""The terrain of an input with a &GEOM read from a .bingeom file, for drawing."""
from __future__ import annotations

import struct
from functools import cache
from pathlib import Path

import numpy as np

from .tools import ToolError


@cache
def terrain(path: Path) -> dict:
    """Points, triangles and surface numbers of a .bingeom file (Fortran records)."""
    blob, i, rec = path.read_bytes(), 0, []
    while i + 4 <= len(blob):
        n = struct.unpack_from("<i", blob, i)[0]
        if n < 0 or i + 8 + n > len(blob):
            raise ToolError(f"{path.name} is damaged")
        rec.append(blob[i + 4:i + 4 + n])
        i += 8 + n
    if len(rec) < 5:
        raise ToolError(f"{path.name} is not a terrain file")
    return {"verts": np.frombuffer(rec[2], "<f8").reshape(-1, 3), "faces": np.frombuffer(rec[3], "<i4").reshape(-1, 3), "surf": np.frombuffer(rec[4], "<i4")}


def sketch(path: Path, n: int = 90) -> dict:
    """The terrain on a coarse grid for drawing: points, triangles and the surface number of each triangle."""
    t = terrain(path)
    v, f, s = t["verts"], t["faces"], t["surf"]
    if len(f) <= 2 * n * n:
        return {"verts": v.round(4).ravel().tolist(), "faces": (f - 1).ravel().tolist(), "surf": s.tolist()}
    c = v[f - 1].mean(axis=1)
    flat = np.abs(np.cross(v[f[:, 1] - 1] - v[f[:, 0] - 1], v[f[:, 2] - 1] - v[f[:, 0] - 1])[:, 2]) > 1e-9       # not the vertical sides
    c, s = c[flat], s[flat]
    (x0, y0), (x1, y1) = v[:, :2].min(0), v[:, :2].max(0)
    top = c[:, 2] > v[:, 2].min() + 1e-6 if v[:, 2].max() - v[:, 2].min() > 1e-6 else np.ones(len(c), bool)
    if top.any():
        c, s = c[top], s[top]
    gx = np.clip(((c[:, 0] - x0) / max(x1 - x0, 1e-9) * n).astype(int), 0, n - 1)
    gy = np.clip(((c[:, 1] - y0) / max(y1 - y0, 1e-9) * n).astype(int), 0, n - 1)
    cell = gx * n + gy
    count = np.bincount(cell, minlength=n * n)
    z = np.bincount(cell, c[:, 2], minlength=n * n) / np.maximum(count, 1)
    z[count == 0] = c[:, 2].mean()
    first = np.full(n * n, s[0])
    first[cell[::-1]] = s[::-1]
    z = z.reshape(n, n)
    pad = np.pad(z, 1, mode="edge")
    corner = (pad[:-1, :-1] + pad[1:, :-1] + pad[:-1, 1:] + pad[1:, 1:]) / 4
    xs, ys = np.linspace(x0, x1, n + 1), np.linspace(y0, y1, n + 1)
    verts = np.stack([np.repeat(xs, n + 1), np.tile(ys, n + 1), corner.ravel()], 1)
    i, j = np.divmod(np.arange(n * n), n)
    a, b, d, e = i * (n + 1) + j, (i + 1) * (n + 1) + j, (i + 1) * (n + 1) + j + 1, i * (n + 1) + j + 1
    faces = np.stack([a, b, d, a, d, e], 1).reshape(-1, 3)
    return {"verts": verts.round(2).ravel().tolist(), "faces": faces.ravel().tolist(), "surf": np.repeat(first, 2).tolist()}
