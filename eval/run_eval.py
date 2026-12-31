"""Phase 7 evaluation: 50 documentation questions, 20 input files, 30 result questions.

python -m eval.run_eval --cases D:\\cases            both models, then the report
python -m eval.run_eval --set docs --model llama3.1:8b
python -m eval.run_eval --report                     only rebuild eval/results.md

Records go to agent_data/eval/<version>/<model>/<set>.jsonl; an interrupted run continues where it stopped.
Cases of the analysis set are looked for as CHID/CHID.smv in agent_data/scratch and in --cases.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

from eval import grading
from eval.ground_truth.raw_fds import Case
from fds_agent.agent import Agent
from fds_agent.config import ROOT, load_config

HERE = Path(__file__).parent
SETS = ("docs", "analysis", "generation")
SEED = 1
UNSUPPORTED = "not in any tool result or excerpt"


def items(name: str) -> list[dict]:
    """The questions of a set, with your own from `{name}_local.jsonl` (not in Git) if there is such a file."""
    files = [f for f in (HERE / f"{name}.jsonl", HERE / f"{name}_local.jsonl") if f.is_file()]
    return [json.loads(x) for f in files for x in f.read_text(encoding="utf-8").splitlines()]


def version() -> str:
    """Hash of the agent, its tools and the questions: records of another version are not mixed in."""
    files = [*sorted((ROOT / "fds_agent").glob("*.py")), ROOT / "fds_utils.py", ROOT / "fds_extra.py"]
    # Only what the model sees: a corrected rubric regrades the stored answers
    asked = [[i["id"], i.get("case"), i.get("question") or i["specification"]] for s in SETS for i in items(s)]
    h = hashlib.sha256(json.dumps(asked).encode())
    for f in files:
        if f.name != "web.py":
            h.update(f.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:12]


def records_file(cfg, model: str, name: str) -> Path:
    return cfg.log_dir.parent / "eval" / version() / model.replace(":", "_") / f"{name}.jsonl"


def load(path: Path) -> dict[str, dict]:
    if not path.is_file():
        return {}
    return {r["id"]: r for r in map(json.loads, path.read_text(encoding="utf-8").splitlines())}


def find_case(cfg, chid: str, cases: Path | None) -> Path | None:
    for base in (cfg.scratch_dir, cases):
        if base and (f := base / chid / f"{chid}.smv").is_file():
            return f
    return None


def run_set(cfg, model: str, name: str, cases: Path | None, only: list[str] | None = None) -> None:
    path = records_file(cfg, model, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    done = load(path)
    retriever = None
    for item in items(name):
        if item["id"] in done or only and item["id"] not in only:
            continue
        smv = None
        if name == "analysis" and not (smv := find_case(cfg, item["case"], cases)):
            print(f"{item['id']} skipped: case {item['case']} not found; give its parent folder with --cases")
            continue
        # Private files per question: a name used before would be refused as existing
        own = cfg.model_copy(update={"scratch_dir": path.parent / "files" / f"{item['id']}_{time.time_ns()}",
                                     "plots_dir": path.parent / "plots"}) if name != "docs" else cfg
        agent = Agent(own, model=model, seed=SEED, retriever=retriever)
        if agent.notice:
            raise SystemExit(agent.notice)
        if smv:
            r = agent.analysis.call("set_case", {"path": str(smv)})
            if not r["ok"]:
                raise SystemExit(r["error"])
        try:
            answer = agent.ask(item.get("question") or item["specification"])
            text, error, calls = answer.text, None, answer.calls
        except (ConnectionError, OSError) as e:
            raise SystemExit(f"stopped at {item['id']}: {e}")
        except Exception as e:
            answer, text, error, calls = None, "", f"{type(e).__name__}: {e}", []
        retriever = agent.docs.loaded or retriever
        trace = json.loads(agent.trace_file.read_text(encoding="utf-8").splitlines()[-1])
        checked = Path(answer.checked_file) if answer and answer.checked_file else None
        rec = {"id": item["id"], "answer": text, "error": error, "seconds": trace["duration_s"], "mode": trace.get("mode"),
               "calls": [{"name": c["name"], "arguments": c["arguments"], "ok": c["output"]["ok"],
                          "error": c["output"].get("error"), "passed": (c["output"].get("result") or {}).get("passed")} for c in calls],
               "problems": answer.problems if answer else [], "first_problems": (trace.get("rejected") or [{}])[0].get("problems", []),
               "input": checked.read_text(encoding="utf-8") if checked and checked.is_file() else None,
               "passed": answer.check_passed if answer else None}
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        bad = grade(name, item, rec, cfg, cases)["problems"]
        print(f"{'FAIL' if bad else 'ok  '} {model} {item['id']} {rec['seconds']:.0f} s {'; '.join(bad)[:200]}", flush=True)


def grade(name: str, item: dict, rec: dict, cfg, cases: Path | None) -> dict:
    found = expected = 0
    if rec["error"]:
        bad = [rec["error"]]
    elif name == "docs":
        bad = grading.grade_docs(item, rec["answer"])
    elif name == "generation":
        bad = grading.grade_input(item, rec["input"], rec["passed"])
    else:
        plots = sum(c["name"] == "make_plot" and c["ok"] for c in rec["calls"])
        bad, found, expected = grading.grade_analysis(item, rec["answer"], Case(find_case(cfg, item["case"], cases)), plots)
    return {"problems": bad, "found": found, "expected": expected,
            "warned": any(w in rec["answer"] for w in grading.WARNINGS)}


def retrieval(cfg) -> tuple[float, float, list[str]]:
    """recall@5 and MRR@10 of the documentation questions, without a chat model."""
    from fds_agent.retrieval import Retriever
    r, ranks, missed = Retriever(cfg), [], []
    for q in items("docs"):
        gold = [q["source"]["section"], *q["also"]]
        rank = next((i for i, h in enumerate(r.search(q["question"], k=10), 1)
                     if h.chunk.source == q["source"]["document"] and any(g in h.chunk.section_path for g in gold)), None)
        ranks.append(rank)
        if not rank or rank > 5:
            missed.append(q["id"])
    return sum(bool(k and k <= 5) for k in ranks) / len(ranks), sum(1 / k for k in ranks if k) / len(ranks), missed


def share(n: int, of: int) -> str:
    return f"{n}/{of} ({n / of:.0%})" if of else "none"


def latency(seconds: list[float]) -> str:
    if len(seconds) < 2:
        return "none"
    q = statistics.quantiles(seconds, n=20, method="inclusive")
    return f"{statistics.median(seconds):.1f} / {q[18]:.1f}"


def metrics(cfg, model: str, cases: Path | None) -> tuple[dict[str, str], dict[str, list[str]]]:
    row, failed, silent = {}, {}, {}
    data = {}
    for name in SETS:
        done = load(records_file(cfg, model, name))
        data[name] = [(i, done[i["id"]], grade(name, i, done[i["id"]], cfg, cases)) for i in items(name) if i["id"] in done
                      and (name != "analysis" or find_case(cfg, i["case"], cases))]
        failed[name] = [f"{i['id']}: {'; '.join(g['problems'])}" for i, _, g in data[name] if g["problems"]]
        silent[name] = sum(bool(g["problems"]) and not g["warned"] for _, _, g in data[name])
    docs, ana, gen = (data[s] for s in SETS)
    every = [x for s in SETS for x in data[s]]
    calls = [c for _, r, _ in every for c in r["calls"]]

    def right_tools(i, r):
        used = {c["name"] for c in r["calls"] if c["ok"]}
        return all(set(t.split("|")) & used for t in i["tools"])

    def flagged(key):
        return sum(any(UNSUPPORTED in p for p in r[key]) for _, r, _ in every)

    checks = [[c["passed"] for c in r["calls"] if c["name"] == "run_fds_check" and c["ok"]] for _, r, _ in gen]
    fixes = [c.index(True) for c in checks if True in c]
    values = [i for i, _, _ in ana if i["truth"]]
    ids = {i["id"] for i in values}
    row["Documentation answers correct"] = share(sum(not g["problems"] for *_, g in docs), len(docs))
    row["Documentation answers that cite an excerpt"] = share(sum("[doc:" in r["answer"] for _, r, _ in docs), len(docs))
    row["Result answers correct"] = share(sum(not g["problems"] for *_, g in ana), len(ana))
    row["Numeric accuracy (values within tolerance)"] = share(sum(g["found"] for *_, g in ana), sum(g["expected"] for *_, g in ana))
    row["Tool selection accuracy"] = share(sum(right_tools(i, r) for i, r, _ in ana), len(ana))
    row["Answers with values that cite a tool call"] = share(sum("[tool:t" in r["answer"] for i, r, _ in ana if i["id"] in ids), len(values))
    row["Valid arguments (all tool calls)"] = share(sum(not (c["error"] or "").startswith("invalid arguments") for c in calls), len(calls))
    row["Tool calls without any error"] = share(sum(c["ok"] for c in calls), len(calls))
    row["Input files correct (accepted by FDS and as specified)"] = share(sum(not g["problems"] for *_, g in gen), len(gen))
    row["Input files accepted by FDS"] = share(sum(bool(r["passed"]) for _, r, _ in gen), len(gen))
    row["Mean failed checks before the first pass"] = f"{statistics.mean(fixes):.2f}" if fixes else "none"
    row["Answers with an unsupported number, first draft"] = share(flagged("first_problems"), len(every))
    row["Answers with an unsupported number, final (labelled)"] = share(flagged("problems"), len(every))
    row["Wrong answers without any warning"] = share(sum(silent.values()), len(every))
    for name in SETS:
        row[f"Latency p50 / p95, {name} (s)"] = latency([r["seconds"] for _, r, _ in data[name]])
    return row, failed


def git_state() -> str:
    def git(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = git("status", "--porcelain", "--", "fds_agent", "eval", "app.py", "fds_utils.py", "fds_extra.py")
    return git("rev-parse", "--short", "HEAD") + (" plus uncommitted changes" if dirty else "")


def report(cfg, models: list[str], cases: Path | None) -> str:
    recall, mrr, missed = retrieval(cfg)
    results = {m: metrics(cfg, m, cases) for m in models}
    names = list(next(iter(results.values()))[0])
    out = ["# Evaluation of the FDS assistant", "",
           f"- Commit: {git_state()}; agent and question sets: `{version()}`",
           f"- `num_ctx` {cfg.num_ctx}, temperature {cfg.temperature}, seed {SEED}, one run per question",
           f"- FDS documentation {cfg.fds_doc_version}; embeddings `{cfg.embed_model}`",
           f"- Retrieval, the same for all models: recall@5 {recall:.2f}, MRR@10 {mrr:.2f} on 50 questions"
           + (f" (not in the first five: {', '.join(missed)})" if missed else ""), "",
           "| Measure | " + " | ".join(f"`{m}`" for m in models) + " |", "|---|" + "---|" * len(models)]
    out += [f"| {n} | " + " | ".join(results[m][0][n] for m in models) + " |" for n in names]
    out += ["", "## How it is measured", "",
            "- Documentation: every key fact of the reference answer must be in the answer (patterns in `docs.jsonl`, checked against the guide).",
            f"- Results: values computed from the raw FDS files by `ground_truth/`, tolerance {grading.REL_TOL:.0%} or {grading.ABS_TOL} absolute, "
            "whichever is larger. Questions the results cannot answer need an answer that says so.",
            "- Tool selection: every tool the question needs was called successfully.",
            "- Input files: accepted by an FDS set-up check, and the fire, openings, duration and named records match the specification.",
            "- Unsupported number: the program's own check found it in no tool result or excerpt. Final ones are labelled in the answer.",
            "- Wrong without warning: failed the rubric and carried no label that would alert the user.",
            "- An accepted input file is not evidence of physical validity.", "", "## Failures", ""]
    for m in models:
        out.append(f"### `{m}`\n")
        for name in SETS:
            ids = [f.split(":")[0] for f in results[m][1][name]]
            out.append(f"- {name}: {', '.join(ids) or 'none'}")
        out.append("")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--set", choices=SETS, action="append")
    ap.add_argument("--model", action="append")
    ap.add_argument("--only", nargs="*", help="ids of questions")
    ap.add_argument("--cases", type=Path, help="folder that holds the case folders")
    ap.add_argument("--report", action="store_true", help="run nothing")
    ap.add_argument("--why", action="store_true", help="also print what each failure lacks")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    cfg = load_config()
    models = a.model or [cfg.chat_model, cfg.fallback_model]
    if not a.report:
        for m in models:
            for s in a.set or SETS:
                run_set(cfg, m, s, a.cases, a.only)
    if a.report or not (a.set or a.only or a.model):
        text = report(cfg, models, a.cases)
        (HERE / "results.md").write_text(text, encoding="utf-8", newline="\n")
        print(text)
    if a.why:
        for m in models:
            for s, bad in metrics(cfg, m, a.cases)[1].items():
                print("\n".join(f"{m} {s} {b}" for b in bad))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
