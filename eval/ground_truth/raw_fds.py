"""Ground truth read straight from FDS output files with numpy and pandas.

Shares no code with the webapp or fdsreader. Uniform, node-based output only.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd


def records(path: Path):
    """Payloads of a Fortran sequential unformatted file; a partly written last record is dropped."""
    raw = path.read_bytes()
    i = 0
    while i + 4 <= len(raw):
        n = int(np.frombuffer(raw, "<i4", 1, i)[0])
        if i + 8 + n > len(raw):
            return
        yield raw[i + 4:i + 4 + n]
        i += 8 + n


class Case:
    def __init__(self, smv: str | Path):
        self.smv = Path(smv)
        self.dir, self.chid = self.smv.parent, self.smv.stem
        self.lines = self.smv.read_text(errors="replace").splitlines()
        self.nodes: list[tuple[np.ndarray, ...]] = []
        for i, ln in enumerate(self.lines):
            if ln.startswith("GRID"):
                ijk = [int(x) for x in self.lines[i + 1].split()[:3]]
            elif ln.startswith("PDIM"):
                xb = [float(x) for x in self.lines[i + 1].split()[:6]]
                self.nodes.append(tuple(np.linspace(xb[2 * a], xb[2 * a + 1], ijk[a] + 1) for a in range(3)))

    def csv(self, kind: str) -> pd.DataFrame:
        return pd.read_csv(self.dir / f"{self.chid}_{kind}.csv", header=1)

    def cells(self) -> int:
        return sum(int(np.prod([len(c) - 1 for c in m])) for m in self.nodes)

    @staticmethod
    def stats(t: np.ndarray, v: np.ndarray) -> dict:
        area = sum((t[i + 1] - t[i]) * (v[i] + v[i + 1]) / 2 for i in range(len(t) - 1))
        return {"min": v.min(), "max": v.max(), "time_of_max_s": t[list(v).index(v.max())],
                "mean": area / (t[-1] - t[0]), "final": v[-1]}

    def slice_values(self, quantity: str, axis: int, position: float) -> tuple[np.ndarray, dict]:
        """(times, {(a, b): values over time}) merged over meshes; shared nodes are averaged."""
        parts, times = defaultdict(list), None
        for i, ln in enumerate(self.lines):
            m = re.match(r"SLCF\s+(\d+).*&((?:\s+\d+){6})", ln)
            if not m or self.lines[i + 2].strip() != quantity:
                continue
            mesh, b = self.nodes[int(m[1]) - 1], [int(x) for x in m[2].split()]
            if b[2 * axis] != b[2 * axis + 1] or abs(mesh[axis][b[2 * axis]] - position) > 1e-4:
                continue
            rec = list(records(self.dir / self.lines[i + 1].strip()))[4:]
            n = len(rec) // 2
            t = np.array([np.frombuffer(rec[2 * k], "<f4")[0] for k in range(n)])
            shape = [b[2 * a + 1] - b[2 * a] + 1 for a in range(3)]
            data = np.stack([np.frombuffer(rec[2 * k + 1], "<f4").reshape(shape, order="F") for k in range(n)]).astype(float)
            data = data.squeeze(axis + 1)
            p, q = (a for a in range(3) if a != axis)
            times = t if times is None or len(t) < len(times) else times
            for j in range(data.shape[1]):
                for k in range(data.shape[2]):
                    parts[round(mesh[p][b[2 * p] + j], 4), round(mesh[q][b[2 * q] + k], 4)].append(data[:, j, k])
        return times, {c: np.mean([x[:len(times)] for x in v], axis=0) for c, v in parts.items()}

    def face_values(self, quantity: str, box: list[float], ior: int) -> tuple[np.ndarray, dict]:
        """As slice_values, for the boundary patches with normal `ior` lying on the outer face of `box`."""
        axis = abs(ior) - 1
        plane = box[2 * axis + (ior > 0)]
        p, q = (a for a in range(3) if a != axis)
        parts, times = defaultdict(list), None
        for i, ln in enumerate(self.lines):
            m = re.match(r"BNDF\s+(\d+)", ln)
            if not m or self.lines[i + 2].strip() != quantity:
                continue
            mesh = self.nodes[int(m[1]) - 1]
            rec = list(records(self.dir / self.lines[i + 1].strip()))
            n_patch = int(np.frombuffer(rec[3], "<i4")[0])
            heads = [np.frombuffer(r, "<i4") for r in rec[4:4 + n_patch]]
            body = rec[4 + n_patch:]
            n = len(body) // (n_patch + 1)
            t = np.array([np.frombuffer(body[k * (n_patch + 1)], "<f4")[0] for k in range(n)])
            for s, h in enumerate(heads):
                lo, hi = [mesh[a][h[2 * a]] for a in range(3)], [mesh[a][h[2 * a + 1]] for a in range(3)]
                inside = all(lo[a] >= box[2 * a] - 1e-4 and hi[a] <= box[2 * a + 1] + 1e-4 for a in (p, q))
                if h[6] != ior or not inside or abs(lo[axis] - plane) > 1e-4:
                    continue
                times = t if times is None or len(t) < len(times) else times
                shape = (h[2 * p + 1] - h[2 * p] + 1, h[2 * q + 1] - h[2 * q] + 1)
                data = np.stack([np.frombuffer(body[k * (n_patch + 1) + 1 + s], "<f4").reshape(shape, order="F")
                                 for k in range(n)]).astype(float)
                for j in range(shape[0]):
                    for k in range(shape[1]):
                        parts[round(mesh[p][h[2 * p] + j], 4), round(mesh[q][h[2 * q] + k], 4)].append(data[:, j, k])
        return times, {c: np.mean([x[:len(times)] for x in v], axis=0) for c, v in parts.items()}

    def first_activation(self, device: str) -> float | None:
        for i, ln in enumerate(self.lines):
            if ln.startswith("DEVICE_ACT") and ln.split(None, 1)[1].strip() == device:
                _, t, state = self.lines[i + 1].split()[:3]
                if int(state) == 1 and float(t) > 0:
                    return float(t)
        return None
