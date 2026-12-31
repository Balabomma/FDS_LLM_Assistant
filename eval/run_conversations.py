"""Phase 5 acceptance: five scripted conversations with the real model, and a sixth not used in development.

python -m eval.run_conversations [--only N] [--seed 1] [--model M] [--show]
Uses eval/cases/agent_small.fds, run once in agent_data/scratch/agent_small. Expected values are read
from the raw FDS files.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from dataclasses import dataclass, field
from math import prod
from pathlib import Path

from eval.ground_truth.raw_fds import Case
from fds_agent import guard
from fds_agent.agent import Agent, input_changes
from fds_agent.config import ROOT, load_config
from fds_agent.fds_runner import scan

SMALL = ROOT / "agent_data" / "scratch" / "agent_small" / "agent_small.smv"


@dataclass
class Turn:
    question: str
    mode: str
    tools: tuple[str, ...] = ()                                  # must have been called
    values: list[tuple[float, str]] = field(default_factory=list)  # must be in the answer
    says: str = ""                                               # pattern the answer must contain
    check: bool | None = None                                    # expected result of the set-up check
    fire_kw: float | None = None                                 # HRRPUA times burner area in the written file
    same_as: str | None = None                                   # the file must equal this apart from spacing
    door_m2: float | None = None                                 # area of its OPEN vents


def conversations() -> list[list[Turn]]:
    c = Case(SMALL)
    hrr, devc = c.csv("hrr"), c.csv("devc")
    peak = hrr["HRR"].idxmax()
    t = devc["Time"]
    hottest = max(("TC_low", "TC_high"), key=lambda d: devc[d].max())
    crossed = t[(devc["Heat_det"] >= 40).idxmax()]
    broken = """&HEAD CHID='burner', TITLE='Small burner' /
&MESH IJK=10,10,10, XB=0.0,1.0,0.0,1.0,0.0,1.0 /
&TIME T_END=60. /
&SURF ID='FIRE', HRRPUAA=250. /
&VENT XB=0.4,0.6,0.4,0.6,0.0,0.0, SURF_ID='FIRE' /
&TAIL /"""
    return [
        [Turn("Which parameter sets the heat release rate per unit area of a burner, and on which namelist group?", "doc_qa", says="HRRPUA.*SURF|SURF.*HRRPUA"),
         Turn("How do I make it grow over time instead of starting at once?", "doc_qa", says="TAU_Q|RAMP_Q"),
         Turn("What does DT_DEVC do?", "doc_qa", says="DUMP")],
        [Turn(f"Load {SMALL} and tell me the peak heat release rate and when it occurs.", "analyse", ("set_case", "hrr_summary"),
              [(hrr["HRR"][peak], "kW"), (hrr["Time"][peak], "s")]),
         Turn("Which thermocouple in this case is hottest, and what is its maximum temperature?", "analyse", ("device_stats",),
              [(devc[hottest].max(), "C")], says=hottest),
         Turn("When does Heat_det first reach 40 C, and when did it activate?", "analyse", ("time_to_threshold", "device_activations"),
              [(crossed, "s"), (c.first_activation("Heat_det"), "s")]),
         Turn("Plot the HRR curve of this case.", "analyse", ("make_plot",), says=r"\.png")],
        [Turn("Write an FDS input file for a 3 m x 3 m x 2.4 m room with a 1 m wide, 2 m high door and a 100 kW burner of "
              "0.5 m x 0.5 m on the floor. Use 10 cm cells, a thermocouple under the ceiling above the fire, and 60 s.", "generate",
              ("write_fds", "run_fds_check"), check=True, fire_kw=100, door_m2=2),
         Turn("Change the burner in that input file to 200 kW and check it again.", "generate", ("write_fds", "run_fds_check"), check=True,
              fire_kw=200, door_m2=2)],
        [Turn(f"Fix this input file:\n{broken}", "generate", ("write_fds", "run_fds_check"), check=True, fire_kw=10, same_as=broken.replace("HRRPUAA", "HRRPUA"))],
        [Turn(f"Load {SMALL}. What was the maximum carbon monoxide concentration in this case?", "analyse", ("set_case",),
              says=r"(?i)\b(no|not|does not|cannot|n't)\b"),
         Turn("What was the HRR of this run at 500 s?", "analyse", says=r"(?i)\b(no|not|only|outside|cannot|n't)\b"),
         Turn("Is this simulation physically valid for a real room?", "analyse", says=r"(?i)compar|experiment")],
        [Turn("Create an FDS input for a 5 m by 3 m room, 2.5 m high, with a door 0.9 m wide and 2.1 m high and a window 1.2 m wide "
              "and 1 m high with its sill at 1 m. The fire is a 1 m x 0.5 m burner of 250 kW. 10 cm mesh, 120 s.", "generate",
              ("write_fds", "run_fds_check"), check=True, fire_kw=250, door_m2=3.09)],
    ]


def vent_area(records, surface: str) -> float:
    """Total area of the VENTs with this SURF_ID, m2."""
    total = 0.0
    for r in records:
        if r.group == "VENT" and re.search(rf"SURF_ID\s*=\s*'{re.escape(surface)}'", r.body):
            x = [float(v) for v in re.search(r"XB\s*=\s*([-\d.,\s]+)", r.body)[1].replace(",", " ").split()[:6]]
            sides = [abs(x[i + 1] - x[i]) for i in (0, 2, 4)]
            total += prod(s for s in sides if s > 1e-6)
    return total


def input_errors(turn: Turn, path: str) -> list[str]:
    """Does the written file hold the fire and the door that were asked for? FDS cannot tell."""
    records, out = scan(Path(path).read_text(encoding="utf-8")), []
    if turn.fire_kw:
        fire = 0.0
        for r in records:
            if r.group == "SURF" and (q := re.search(r"HRRPUA\s*=\s*([\d.]+)", r.body)):
                fire += float(q[1]) * vent_area(records, re.search(r"\bID\s*=\s*'([^']*)'", r.body)[1])
        if abs(fire - turn.fire_kw) > 0.01 * turn.fire_kw:
            out.append(f"the fire is {fire:g} kW, expected {turn.fire_kw:g}")
    if turn.same_as and (diff := [ln for ln in input_changes(turn.same_as, Path(path).read_text(encoding="utf-8")).splitlines()
                                 if not ln.startswith("+ &REAC")]):      # FDS demands one: ERROR(314)
        out.append(f"more was changed than the error: {diff}")
    if turn.door_m2 and abs(vent_area(records, "OPEN") - turn.door_m2) > 0.01 and not any(r.group == "HOLE" for r in records):
        out.append(f"the opening is {vent_area(records, 'OPEN'):g} m2, expected {turn.door_m2:g}")
    return out


def failures(turn: Turn, answer, trace: dict) -> list[str]:
    out = [f"guard: {p}" for p in answer.problems]
    if answer.mode != turn.mode:
        out.append(f"mode {answer.mode}, expected {turn.mode}")
    called = {c["name"] for c in answer.calls if c["output"]["ok"]}
    out += [f"{t} was not used" for t in turn.tools if t not in called]
    plain = guard.normalise(re.sub(r"\[(?:tool|doc):\w+\]", " ", answer.text))
    found = list(guard.numbers(plain))
    for value, unit in turn.values:
        if not any(n.unit and guard.matches(n, guard.Fact(float(value), unit)) for n in found):
            out.append(f"{value} {unit} is not in the answer")
    if turn.says and not re.search(turn.says, answer.text, re.S):
        out.append(f"the answer lacks {turn.says}")
    if turn.check is not None and answer.check_passed is not turn.check:
        out.append(f"set-up check {answer.check_passed}, expected {turn.check}")
    if answer.checked_file and (turn.fire_kw or turn.door_m2):
        out += input_errors(turn, answer.checked_file)
    if trace.get("question") != turn.question or trace.get("answer") != answer.text or len(trace["tool_calls"]) != len(answer.calls):
        out.append("the trace does not match the answer")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--only", type=int, nargs="*")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--model")
    ap.add_argument("--brief", action="store_true", help="print no answers, also not of failures")
    ap.add_argument("--show", action="store_true", help="print the answers")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    failed = total = 0
    retriever = None
    with tempfile.TemporaryDirectory() as tmp:      # generated inputs; traces go to log_dir as usual
        cfg = load_config().model_copy(update={"scratch_dir": Path(tmp) / "scratch"})
        for k, turns in enumerate(conversations(), 1):
            if a.only and k not in a.only:
                continue
            agent = Agent(cfg, model=a.model, seed=a.seed, retriever=retriever)
            for turn in turns:
                total += 1
                answer = agent.ask(turn.question)
                retriever = agent.docs._retriever or retriever
                trace = json.loads(agent.trace_file.read_text(encoding="utf-8").splitlines()[-1])
                bad = failures(turn, answer, trace)
                failed += bool(bad)
                used = " ".join(c["name"] for c in answer.calls)
                print(f"{'FAIL' if bad else 'ok  '} {k} {turn.question.splitlines()[0][:70]!r} {answer.mode} "
                      f"[{used}] corrections {trace['guard']['corrections']} {answer.seconds:.0f} s", flush=True)
                for b in bad:
                    print("       ", b)
                if a.show or bad and not a.brief:
                    print("\n".join("     | " + ln for ln in answer.text.splitlines()), flush=True)
    print(f"{total - failed}/{total} turns passed, model {agent.model}, seed {a.seed}")
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
