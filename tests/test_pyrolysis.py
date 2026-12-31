import json
import os
import re
from types import SimpleNamespace

import numpy as np
import pytest

from fds_agent import pyrolysis as P
from fds_agent.agent import Agent, route_by_rules
from fds_agent.config import ROOT, load_config
from fds_agent.system import find_fds
from fds_agent.fds_runner import FdsRunner, scan

CFG = load_config(ROOT / "config.example.toml").model_copy(update=find_fds())
needs_fds = pytest.mark.skipif(not os.path.isfile(CFG.fds_command[-1]), reason="FDS is not installed")
ONE = [{"A": 1.585e12, "E": 204.8e3, "n": 1.0, "share": 1.0}]
TWO = [{"A": 5e9, "E": 120e3, "n": 1.0, "share": 0.4}, {"A": 2e13, "E": 210e3, "n": 1.5, "share": 0.6}]


def write_tga(folder, name, reactions, rate, residue, noise=0.0, time=True):
    T = np.arange(300.0, 1050.0, 0.5)
    m = P.predict(reactions, T, rate / 60, residue) + np.random.default_rng(1).normal(0, noise, len(T))
    rows = zip((T - 300) / rate, T - 273.15, m * 5) if time else zip(T - 273.15, m * 5)
    head = "Time (min),Temperature (°C),Mass (mg)" if time else "Temp,Mass"
    (folder / name).write_text(head + "\n" + "\n".join(",".join(f"{x:.5f}" for x in r) for r in rows), encoding="utf-8")


def write_cone(folder, name, peak, ignition):
    t = np.arange(0, 400.0, 2)
    q = np.where(t > ignition, peak * np.exp(-((t - ignition - 80) / 40) ** 2), 0)
    (folder / name).write_text("time (s);HRR/A\ns;kW/m²\n" + "\n".join(f"{a:g};{b:.2f}".replace(".", ",") for a, b in zip(t, q)), encoding="utf-8")


@pytest.fixture
def tools(tmp_path):
    (tmp_path / "lab").mkdir()
    cfg = CFG.model_copy(update={"scratch_dir": tmp_path / "scratch", "plots_dir": tmp_path / "plots", "lab_data_dir": tmp_path / "lab"})
    t = P.PyrolysisTools(cfg, FdsRunner(cfg))
    t.user_text = "density 1200 kg/m3, 3 mm thick, k 0.25 W/mK, cp 1.7 kJ/kgK, ignites at 377 °C"
    t.lab = tmp_path / "lab"
    return t


def fit(tools, names, **more):
    r = tools.call("fit_tga", {"name": "PE", "files": names, "density_kg_m3": 1200, **more})
    assert r["ok"], r
    assert len(json.dumps(r, ensure_ascii=False).encode()) <= 2000
    return r


CONE = {"name": "PE", "thickness_mm": 3, "density_kg_m3": 1200, "conductivity_W_mK": 0.25, "specific_heat_kJ_kgK": 1.7,
        "ignition_temperature_C": 377}


# ── kinetics ──

def test_conversion_agrees_with_firescipy():
    from firescipy.pyrolysis.modeling import create_linear_temp_program, solve_kinetics
    program = create_linear_temp_program(300, 1000, 10.0, "K/min", 1500)
    for n in (1.0, 1.89):
        _, alpha = solve_kinetics(program["Time"], program["Temperature"], 2.007e13, 1.851e5, model_params={"n": n})
        ours = 1 - P.predict([{"A": 2.007e13, "E": 1.851e5, "n": n, "share": 1.0}], program["Temperature"], 10 / 60, 0.0)
        assert np.abs(alpha - ours).max() < 2e-3


def test_known_single_reaction_is_recovered(tools):
    for rate in (5, 10, 20):
        write_tga(tools.lab, f"a{rate}.csv", ONE, rate, 0.2, 0.002)
    r = fit(tools, ["a5.csv", "a10.csv", "a20.csv"])["result"]
    assert len(r["reactions"]) == 1 and r["rms_mass_error"] < 0.005
    assert r["heating_rates_K_min"] == [5, 10, 20] and r["residue_fraction"] == pytest.approx(0.2, abs=0.005)
    assert r["reactions"][0]["E_kJ_mol"] == pytest.approx(204.8, rel=0.04)
    assert r["E_by_KAS_kJ_mol"]["mean"] == pytest.approx(204.8, rel=0.04)
    assert r["prediction_of_unused_rate"]["rate_K_min"] == 20 and r["prediction_of_unused_rate"]["rms_mass_error"] < 0.01
    assert os.path.getsize(r["png"]) > 10_000


def test_two_reactions_are_found_and_reported(tools):
    for rate in (5, 10, 20):
        write_tga(tools.lab, f"b{rate}.csv", TWO, rate, 0.1, 0.001)
    out = fit(tools, ["b5.csv", "b10.csv", "b20.csv"])
    found = out["result"]["reactions"]
    assert [r["share"] for r in found] == pytest.approx([0.4, 0.6], abs=0.03)
    assert [r["E_kJ_mol"] for r in found] == pytest.approx([120, 210], rel=0.06)
    assert any("more than one reaction" in w for w in out["warnings"])


def test_the_file_reproduces_the_curve_with_the_rate_law_of_fds(tools):
    """Integrates d(rho)/dt = -A rho**N_S exp(-E/RT), as in wall.f90 of FDS 6.11, with the numbers in the file."""
    for rate in (10, 20):
        write_tga(tools.lab, f"c{rate}.csv", TWO, rate, 0.1)
    fit(tools, ["c10.csv", "c20.csv"], reactions=2)
    text = tools.fds._file("PE").read_text()
    shares = [float(x) for x in re.search(r"MASS_FRACTION\(1,1:2\)=([\d.,]+)", text)[1].strip(",").split(",")]
    T = np.linspace(300, 1050, 40_000)
    dt, mass = (T[1] - T[0]) / (10 / 60), np.full(len(T), 0.1)
    for body, w in zip((r.body for r in scan(text) if r.group == "MATL" and "N_REACTIONS" in r.body), shares):
        density, A, E, n = (float(re.search(rf"\b{k}=([-+.\dE]+)", body)[1]) for k in ("DENSITY", "A", "E", "N_S"))
        rho = density * w
        for i, k in enumerate(A * np.exp(-E / 8.314462618 / T)):
            rho = max(rho - dt * k * rho ** n, 0.0)
            mass[i] += 0.9 * rho / density
    assert np.abs(mass - P.predict(TWO, T, 10 / 60, 0.1)).max() < 0.02


def test_A_is_scaled_with_the_component_density():
    assert P.fds_A(1e10, 1.0, 0.5, 500) == 1e10
    assert P.fds_A(1e10, 2.0, 0.5, 500) == pytest.approx(1e10 / 250)


def test_one_rate_is_flagged(tools):
    write_tga(tools.lab, "a.csv", ONE, 10, 0.0)
    out = fit(tools, ["a.csv"])
    assert "E_by_KAS_kJ_mol" not in out["result"] and any("one heating rate only" in w for w in out["warnings"])


def test_heating_rate_must_be_known_and_consistent(tools):
    write_tga(tools.lab, "bare.csv", ONE, 10, 0.0, time=False)
    write_tga(tools.lab, "timed.csv", ONE, 10, 0.0)
    base = {"name": "PE", "density_kg_m3": 1200}
    assert "ask the user" in tools.call("fit_tga", base | {"files": ["bare.csv"]})["error"]
    assert "was not given" in tools.call("fit_tga", base | {"files": ["bare.csv"], "heating_rates_K_min": [10]})["error"]
    tools.user_text += " at 10 K/min, and 20 K/min"
    assert tools.call("fit_tga", base | {"files": ["bare.csv"], "heating_rates_K_min": [10]})["ok"]
    assert "time column gives" in tools.call("fit_tga", base | {"files": ["timed.csv"], "heating_rates_K_min": [20]})["error"]


# ── cone ──

def test_cone_curve_becomes_a_ramp_that_keeps_the_heat(tools):
    write_cone(tools.lab, "x_35kW.csv", 300, 60)
    write_cone(tools.lab, "x_50kW.csv", 450, 30)
    r = tools.call("cone_to_spyro", CONE | {"files": ["x_50kW.csv", "x_35kW.csv"], "heat_fluxes_kW_m2": [50, 35]})
    assert r["ok"], r
    rows = r["result"]["curves"]["rows"]
    assert [x[0] for x in rows] == [35, 50] and [x[2] for x in rows] == pytest.approx([300, 450], rel=0.01)
    text = tools.fds._file("PE").read_text()
    for flux, row in zip((35, 50), rows):
        pts = np.array([[float(x.split("=")[1]) for x in ln.rstrip(" /").split(", ")[1:]] for ln in text.splitlines() if ln.startswith(f"&RAMP ID='PE_{flux}'")])
        assert pts[0, 0] == 0 and np.all(np.diff(pts[:, 0]) > 0) and len(pts) < 45
        assert np.trapezoid(pts[:, 1], pts[:, 0]) / 1e3 == pytest.approx(row[3], rel=0.01)


def test_the_surface_for_the_users_model_keeps_convection(tools):
    write_cone(tools.lab, "x_35kW.csv", 300, 60)
    assert tools.call("cone_to_spyro", CONE | {"files": ["x_35kW.csv"], "heat_fluxes_kW_m2": [35]})["ok"]
    surf = next(r.body for r in scan(tools.fds._file("PE").read_text()) if r.group == "SURF" and "ID='PE'" in r.body)
    assert "HEAT_TRANSFER_COEFFICIENT" not in surf and "EXTERNAL_FLUX" not in surf and "IGNITION_TEMPERATURE=377" in surf


def test_properties_the_user_did_not_give_are_refused(tools):
    write_cone(tools.lab, "x_35kW.csv", 300, 60)
    call = CONE | {"files": ["x_35kW.csv"], "heat_fluxes_kW_m2": [35]}
    assert "conductivity_W_mK=0.4 was not given" in tools.call("cone_to_spyro", call | {"conductivity_W_mK": 0.4})["error"]
    write_cone(tools.lab, "y.csv", 300, 60)
    assert "heat flux of each file" in tools.call("cone_to_spyro", CONE | {"files": ["y.csv"]})["error"]


def test_heat_flux_is_read_from_the_file_name(tools):
    write_cone(tools.lab, "x_35kW.csv", 300, 60)
    assert tools.call("cone_to_spyro", CONE | {"files": ["x_35kW.csv"]})["result"]["curves"]["rows"][0][0] == 35


# ── files ──

@pytest.mark.parametrize("name", ["../secret.csv", r"..\secret.csv", r"C:\Windows\win.ini", r"\\srv\x.csv", "missing.csv", "a.exe"])
def test_only_data_files_of_the_folder_are_read(tools, name):
    (tools.lab.parent / "secret.csv").write_text("a,b\n1,2\n")
    (tools.lab / "a.exe").write_text("x")
    r = tools.call("fit_tga", {"name": "PE", "files": [name], "density_kg_m3": 1200})
    assert not r["ok"] and ("not a data file" in r["error"] or "network" in r["error"])


def test_units_and_layouts(tools):
    f = tools.lab / "k.txt"
    f.write_text("#comment\nTime/min;Temp./K;Mass/%\n" + "\n".join(f"{i};{300 + i},5;{100 - i},0" for i in range(30)), encoding="latin-1")
    t = P.read_table(f)
    assert t.data["time"][1] == 60 and t.data["temp"][0] == pytest.approx(27.35) and t.data["mass"][-1] == 71


def test_units_above_the_names_and_short_names(tools):
    rows = "\n".join(f"{i},{i * 2}" for i in range(30))
    (tools.lab / "u.csv").write_text(" (s),(kW/m²)\nTime,HRR \n" + rows, encoding="latin-1")
    assert P.read_table(tools.lab / "u.csv").data["hrr"][3] == 6
    rows = "\n".join(f"{i}\t{100 + i}\t{i * 60}\t{1 - i / 100}\t{101 + i}" for i in range(30))
    (tools.lab / "v.txt").write_text("index\tts\tt\tweight\ttr\n[#]\t[°C]\t[s]\t[mg]\t[°C]\n" + rows, encoding="latin-1")
    t = P.read_table(tools.lab / "v.txt")
    assert t.data["temp"][0] == 100 and t.data["time"][1] == 60 and t.data["mass"][1] == 0.99 and not t.notes


def test_listing(tools):
    write_tga(tools.lab, "a.csv", ONE, 10, 0.0)
    write_cone(tools.lab, "x_35kW.csv", 300, 60)
    (tools.lab / "notes.txt").write_text("nothing here")
    files = tools.call("list_lab_files")["result"]["files"]
    assert [(f["file"], f.get("kind")) for f in files] == [("a.csv", "TGA"), ("notes.txt", None), ("x_35kW.csv", "cone")]


# ── FDS and routing ──

@needs_fds
def test_fds_accepts_both_inputs(tools):
    """Set-up check only (T_END=0)."""
    for rate in (5, 10, 20):
        write_tga(tools.lab, f"b{rate}.csv", TWO, rate, 0.1, 0.001)
    fit(tools, ["b5.csv", "b10.csv", "b20.csv"])
    r = tools.fds.call("run_fds_check", {"name": "PE"})
    assert r["result"]["passed"], r
    write_cone(tools.lab, "x_35kW.csv", 300, 60)
    write_cone(tools.lab, "x_50kW.csv", 450, 30)
    write_cone(tools.lab, "x_75kW.csv", 600, 15)
    r = tools.call("cone_to_spyro", CONE | {"name": "PE2", "files": ["x_35kW.csv", "x_50kW.csv", "x_75kW.csv"], "heat_fluxes_kW_m2": [35, 50, 75]})
    assert r["ok"], r
    r = tools.fds.call("run_fds_check", {"name": "PE2"})
    assert r["result"]["passed"], r


@pytest.mark.parametrize("text,mode", [
    ("Fit the kinetics to my TGA data, density 1200 kg/m3", "pyrolysis"), ("fit pe_5K.csv and pe_10K.csv", "pyrolysis"),
    ("Make a SPyro surface from my cone calorimeter curves", "pyrolysis"), ("which lab files do I have?", "pyrolysis"),
    ("How does the SPyro model scale the burning rate?", None), ("What does REFERENCE_HEAT_FLUX mean?", "doc_qa")])
def test_routing(text, mode):
    assert route_by_rules(text, False) == mode


class Script:
    """Stands in for Ollama: plays back replies."""

    def __init__(self, *replies):
        self.replies = list(replies)

    def show(self, model):
        return SimpleNamespace(capabilities=[])

    def chat(self, **kw):
        text, *calls = self.replies.pop(0)
        self.offered = [t["function"]["name"] for t in kw.get("tools") or []]
        return SimpleNamespace(prompt_eval_count=1, eval_count=1, done_reason="stop", message=SimpleNamespace(
            content=text, tool_calls=[SimpleNamespace(function=SimpleNamespace(name=n, arguments=a)) for n, a in calls]))


def agent(tools, *replies):
    return Agent(tools.cfg.model_copy(update={"log_dir": tools.lab.parent / "logs"}), client=Script(*replies), retriever=SimpleNamespace(tables={}))


def test_a_density_made_up_by_the_model_ends_in_a_question(tools):
    write_tga(tools.lab, "a.csv", ONE, 10, 0.0)
    call = ("fit_tga", {"name": "PE", "files": ["a.csv"], "density_kg_m3": 1190})
    a = agent(tools, ("", call), ("",))
    r = a.ask("Fit the kinetics of a.csv")
    assert len(r.calls) == 1 and "only you can give" in r.text and "density_kg_m3=1190" in r.text
    assert a.client.offered == [] and r.checked_file is None


@needs_fds
def test_the_program_shows_the_fitted_values_and_checks_the_file(tools):
    write_tga(tools.lab, "a.csv", ONE, 10, 0.0)
    a = agent(tools, ("", ("fit_tga", {"name": "PE", "files": ["a.csv"], "density_kg_m3": 1190})), ("Use more heating rates.",))
    r = a.ask("Fit the kinetics of a.csv, density 1190 kg/m3")
    assert [c["name"] for c in r.calls] == ["fit_tga", "run_fds_check"] and r.check_passed and not r.problems
    fitted = r.calls[0]["output"]["result"]["reactions"][0]
    assert f"| {fitted['A_in_file']} |" in r.text and "one heating rate only" in r.text and "&MATL ID='PE'" in r.text
    assert "run_fds_check" not in a.client.offered
