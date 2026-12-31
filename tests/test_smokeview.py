"""The curves under the 3-D view: heat release and devices, thinned."""
from __future__ import annotations

from types import SimpleNamespace as NS

import numpy as np

import smokeview


def case(n=2000):
    t = np.linspace(0.0, 100.0, n)
    devices = [NS(id="Time", data=t, unit="s", quantity_name="TIME"), NS(id="TC", data=20 + t, unit="C", quantity_name="THERMOCOUPLE"),
               NS(id="ctrl", data=None, unit="", quantity_name="TIME"), NS(id="short", data=t[:5], unit="C", quantity_name="THERMOCOUPLE")]
    return NS(hrr={"Time": t, "HRR": 5 * t, "Q_RADI": -t}, devices=devices, chid="x", path=".")


def test_history_gives_heat_release_and_devices_thinned(monkeypatch):
    monkeypatch.setattr(smokeview.fds_utils, "csv_units", lambda sim, kind: {"HRR": "kW"})
    h = smokeview.history(case(), most=100)
    assert [g["name"] for g in h["groups"]] == ["Heat release", "Devices"]
    heat, dev = h["groups"]
    assert [s["id"] for s in heat["series"]] == ["HRR", "Q_RADI"] and heat["series"][0]["unit"] == "kW"
    assert len(heat["t"]) == len(heat["series"][0]["v"]) == 100 and heat["t"][0] == 0.0
    # devices without data, or with another number of points than the time column, are left out
    assert [s["id"] for s in dev["series"]] == ["TC"] and dev["series"][0]["v"][0] == 20.0 and len(dev["t"]) == 100


def test_history_of_a_case_without_curves_is_empty(monkeypatch):
    monkeypatch.setattr(smokeview.fds_utils, "csv_units", lambda sim, kind: {})
    assert smokeview.history(NS(hrr=None, devices=[], chid="x", path=".")) == {"groups": []}


def test_burners_are_read_from_the_input_beside_the_results(tmp_path):
    (tmp_path / "room.fds").write_text(
        "&HEAD CHID='room' /\n&SURF ID='FIRE', HRRPUA=500., TAU_Q=-30. /\n&SURF ID='POOL', MLRPUA=0.02 /\n&SURF ID='WALL', COLOR='GRAY' /\n"
        "&VENT ID='Burner', XB=1,2,1,1.5,0,0, SURF_ID='FIRE' /\n&OBST XB=3,3.4,1,1.4,0,0.2, SURF_IDS='POOL','WALL','WALL' /\n"
        "&OBST XB=0,0.1,0,4,0,2, SURF_ID='WALL' /\n&VENT MB='XMAX', SURF_ID='OPEN' /\n&TAIL /\n", encoding="utf-8")
    got = smokeview.burners(NS(root_path=str(tmp_path), chid="room"))
    assert [(b["id"], b["kind"], b["surface"]) for b in got] == [("Burner", "vent", "FIRE"), ("POOL", "obst", "POOL")]
    assert got[0]["kw"] == 250.0 and got[0]["area"] == 0.5 and got[0]["ramped"] and got[0]["box"] == [1, 2, 1, 1.5, 0, 0]
    assert got[1]["hrrpua"] is None and got[1]["mlrpua"] == 0.02 and got[1]["kw"] is None       # of a block only some faces burn
    assert smokeview.burners(NS(root_path=str(tmp_path / "none"), chid="room")) == []


def test_a_slice_can_be_averaged_over_the_last_seconds(monkeypatch):
    times = np.arange(0.0, 6.0)                                           # 0, 1, ... 5 s
    data = np.stack([np.full((2, 3), float(k), np.float32) for k in range(6)])
    slc = NS(quantity=NS(name="TEMPERATURE", unit="C"), extent=NS(z_start=1.0), times=times,
                          get_coordinates=lambda: {"z": np.array([1.0])})
    monkeypatch.setattr(smokeview.fds_utils, "_resolve_slice", lambda sim, i: slc)
    monkeypatch.setattr(smokeview.fds_extra, "slice_frames", lambda s: (data, [0.0, 1.0], [0.0, 1.0, 2.0], "x", "y", None))
    monkeypatch.setattr(smokeview.fds_utils, "agl_heights", lambda *a: None)
    sim = NS()

    def value(meta, body):
        return meta["vmin"] + float(np.frombuffer(body, np.float16)[0]) * (meta["vmax"] - meta["vmin"])
    now, _ = meta, body = smokeview.slice_frame(sim, 0, 5.0)
    assert now["averaged_s"] == 0 and abs(value(meta, body) - 5.0) < 0.01
    meta, body = smokeview.slice_frame(sim, 0, 5.0, average=2.0)          # the mean of 3, 4 and 5
    assert meta["averaged_s"] == 2.0 and abs(value(meta, body) - 4.0) < 0.01
    meta, body = smokeview.slice_frame(sim, 0, 1.0, average=30.0)         # no more than there is: the mean of 0 and 1
    assert meta["averaged_s"] == 1.0 and abs(value(meta, body) - 0.5) < 0.01


def test_the_device_index_of_a_simulation_that_is_gone_is_not_given_to_a_new_one():
    import fds_utils
    class Sim:
        def __init__(self, names): self.devices = [NS(id=n) for n in names]
    old = Sim(["A"])
    assert list(fds_utils.device_index(old)) == ["A"]
    key = id(old)
    new = Sim(["B"])
    fds_utils._device_index_cache[id(new)] = fds_utils._device_index_cache[key]        # as if Python had reused the id
    fds_utils._device_index_owner[id(new)] = fds_utils._device_index_owner[key]
    assert list(fds_utils.device_index(new)) == ["B"]
