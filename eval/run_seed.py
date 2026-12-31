"""Phase 2 acceptance: recall@5 on eval/seed.jsonl and exact parameter look-ups.

Run from the repository root: python -m eval.run_seed
"""

import json
import sys
from pathlib import Path

from fds_agent.config import load_config
from fds_agent.retrieval import Retriever

NAMES = {"HRRPUA": "SURF", "DT_DEVC": "DUMP"}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    r = Retriever(load_config())
    seeds = [json.loads(x) for x in (Path(__file__).parent / "seed.jsonl").read_text(encoding="utf-8").splitlines()]
    found, reciprocal = 0, 0.0
    for s in seeds:
        unknown = [g for g in s["gold"] if not any(g in c.section_path for c in r.chunks)]
        hits = r.search(s["question"], k=10)
        rank = next((i for i, h in enumerate(hits, 1) if any(g in h.chunk.section_path for g in s["gold"])), None)
        found += rank is not None and rank <= 5
        reciprocal += 1 / rank if rank else 0
        print(f"rank {rank or '-':>2}  {s['question']}" + (f"  [gold not in index: {unknown}]" if unknown else ""))
        if not rank or rank > 5:
            for h in hits[:5]:
                print(f"          got: {h.citation}")
    ok = found / len(seeds) >= 0.8
    print(f"recall@5 = {found / len(seeds):.2f}, MRR@10 = {reciprocal / len(seeds):.2f}")
    for name, group in NAMES.items():
        for query in (name, f"What does {name} do?"):
            rank = next((i for i, h in enumerate(r.search(query, k=5), 1)
                         if h.chunk.group == group and name in h.chunk.parameters.split(",")), None)
            ok &= rank is not None
            print(f"{query!r}: {group} table at rank {rank or '-'}")
    print("PASS" if ok else "FAIL")
    return int(not ok)


if __name__ == "__main__":
    raise SystemExit(main())
