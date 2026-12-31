# Evaluation of the FDS assistant

- Commit: a5ac948 plus uncommitted changes; agent and question sets: `016376d3f200`
- `num_ctx` 32768, temperature 0.2, seed 1, one run per question
- FDS documentation 6.11.0; embeddings `nomic-embed-text`
- Retrieval, the same for all models: recall@5 0.86, MRR@10 0.73 on 50 questions (not in the first five: d02, d08, d21, d31, d34, d40, d44)

| Measure | `qwen3-coder:30b` | `llama3.1:8b` |
|---|---|---|
| Documentation answers correct | 50/50 (100%) | 33/50 (66%) |
| Documentation answers that cite an excerpt | 50/50 (100%) | 47/50 (94%) |
| Result answers correct | 30/30 (100%) | 15/30 (50%) |
| Numeric accuracy (values within tolerance) | 30/30 (100%) | 14/30 (47%) |
| Tool selection accuracy | 30/30 (100%) | 16/30 (53%) |
| Answers with values that cite a tool call | 25/25 (100%) | 11/25 (44%) |
| Valid arguments (all tool calls) | 159/159 (100%) | 267/273 (98%) |
| Tool calls without any error | 152/159 (96%) | 235/273 (86%) |
| Input files correct (accepted by FDS and as specified) | 20/20 (100%) | 6/20 (30%) |
| Input files accepted by FDS | 20/20 (100%) | 7/20 (35%) |
| Mean failed checks before the first pass | 0.20 | 1.56 |
| Answers with an unsupported number, first draft | 6/100 (6%) | 3/100 (3%) |
| Answers with an unsupported number, final (labelled) | 0/100 (0%) | 0/100 (0%) |
| Wrong answers without any warning | 0/100 (0%) | 25/100 (25%) |
| Latency p50 / p95, docs (s) | 2.3 / 5.0 | 3.1 / 8.9 |
| Latency p50 / p95, analysis (s) | 0.8 / 1.5 | 0.6 / 1.0 |
| Latency p50 / p95, generation (s) | 12.9 / 19.1 | 13.7 / 28.9 |

## How it is measured

- Documentation: every key fact of the reference answer must be in the answer (patterns in `docs.jsonl`, checked against the guide).
- Results: values computed from the raw FDS files by `ground_truth/`, tolerance 1% or 0.05 absolute, whichever is larger. Questions the results cannot answer need an answer that says so.
- Tool selection: every tool the question needs was called successfully.
- Input files: accepted by an FDS set-up check, and the fire, openings, duration and named records match the specification.
- Unsupported number: the program's own check found it in no tool result or excerpt. Final ones are labelled in the answer.
- Wrong without warning: failed the rubric and carried no label that would alert the user.
- An accepted input file is not evidence of physical validity.

## Failures

### `qwen3-coder:30b`

- docs: none
- analysis: none
- generation: none

### `llama3.1:8b`

- docs: d06, d07, d09, d11, d12, d19, d21, d23, d24, d28, d30, d34, d35, d38, d39, d40, d49
- analysis: a01, a03, a04, a05, a07, a08, a10, a11, a13, a17, a18, a21, a22, a25, a28
- generation: g02, g03, g04, g05, g06, g07, g08, g10, g11, g12, g14, g15, g17, g19

## Later measurements (30 December 2026)

The table above is the first set of 100 questions with an earlier state of the code. All 313 questions of the sets in `eval/`, on the
code and index of 30 December 2026 (FDS guides, Configuration Management Plan and Smokeview guides):

| Run | Guides (167) | Results (30) | Input files (116) | All (313) | Mean time per answer |
|---|---|---|---|---|---|
| `qwen3-coder:30b`, seed 1 | 166 | 30 | 116 | 312 | 7.3 s |
| `qwen3-coder:30b`, seed 2 | 166 | 30 | 116 | 312 | 7.0 s |
| `qwen3:8b`, as an 8 GB GPU runs it | 153 | 27 | 102 | 282 | 15.5 s |

Further sets: 24 new requests for input files (`files5_generation.jsonl`): 23 and 23 for `qwen3-coder:30b`, 20 for `qwen3:8b`.
8 questions about Smokeview (`smv_docs.jsonl`): 7 and 6. The questions were also used to improve the assistant, so the figures are optimistic.

The same sets after the rules of 30 December for changes made by chat (property values, layers, pyrolysis of a pasted
input, objects placed as the request says), with the code frozen during the run:

| Run | Guides (167) | Results (30) | Input files (116) | All (313) | Mean time per answer |
|---|---|---|---|---|---|
| `qwen3-coder:30b`, seed 1 | 165 | 30 | 116 | 311 | 7.4 s |
| `qwen3-coder:30b`, seed 2 | 166 | 30 | 116 | 312 | 6.9 s |
| `qwen3:8b`, as an 8 GB GPU runs it | 151 | 27 | 104 | 282 | 15.4 s |

24 new requests for input files: 23 and 23 for `qwen3-coder:30b`, 21 for `qwen3:8b`. 8 questions about Smokeview: 7 and 6.
One miss of seed 2 (a room that "starts at 30 C" lost its ambient temperature) came from a rule of that day; the rule was
widened afterwards and the request passed on both models when run again alone. Differences of one or two questions
between runs are within what the same code gives from run to run.

The same sets after the rules of 30 December for drafts of the light model (a missing fan built from the request, one
fire where several burners were written, objects without volume, a material that no surface uses, openings in the floor
that were not asked for, the wind over a whole end), with the code frozen during the run:

| Run | Guides (167) | Results (30) | Input files (116) | All (313) | Mean time per answer |
|---|---|---|---|---|---|
| `qwen3-coder:30b`, seed 1 | 165 | 30 | 116 | 311 | 8.0 s |
| `qwen3-coder:30b`, seed 2 | 166 | 30 | 116 | 312 | 6.7 s |
| `qwen3:8b`, as an 8 GB GPU runs it | 154 | 27 | 102 | 283 | 14.0 s |

24 new requests for input files: 23 and 24 for `qwen3-coder:30b`, 22 for `qwen3:8b`. 8 questions about Smokeview: 7 and 6.
The two requests the rules were written for (an extract grille in a bathroom, a 3 MW fire in an atrium) pass on the
light model. Misses in this run that come from the rules of that day, not from the models: a tunnel with air blown in
at one end (one of the 24 on both models, and one of the 313 on the light model), where two rules undid each other's
change to the open end until the rounds ran out. The light model's 283 against 282 before is within what the same code
gives from run to run; 27 of its 30 misses are the same questions as in the run before.

The same sets on the code as it is published (final run, 30 to 31 December 2026), after the rules for what the run above
showed (a flow through a named wall or grille, an end that the air comes in through, the default of a parameter written
out from its table row) and for follow-up requests (one more thing added to the file of the conversation, a thing written
to begin at its own height, the gas of a decomposing material), with the code frozen during the run:

| Run | Guides (167) | Results (30) | Input files (116) | All (313) | Mean time per answer |
|---|---|---|---|---|---|
| `qwen3-coder:30b`, seed 1 | 167 | 30 | 116 | 313 | 7.9 s |
| `qwen3-coder:30b`, seed 2 | 166 | 30 | 116 | 312 | 6.7 s |
| `qwen3:8b`, as an 8 GB GPU runs it | 155 | 27 | 106 | 288 | 13.5 s |

24 new requests for input files: 24 and 23 for `qwen3-coder:30b`, 23 for `qwen3:8b`. 8 questions about Smokeview: 8 and 7.
The misses of the powerful model on seed 2 are one question about the guides (the answer did not name the fuel) and one
of the 24 requests (a layer thickness of 0.1 m was not on a surface); both passed on seed 1. The light model's 288 is
above the 279 to 284 of the five runs before. Four more of its input files pass than in the run before, and the rules
above were written for requests of that kind, so part of the gain is real; but the same questions were used to write
those rules, and one or two questions move between runs of the same code, so the figure is optimistic for requests the
assistant has not seen. 23 of its 25 misses are the same questions as in the run before.

After that run one rule was added, found by installing the repository afresh: a fire given only by its power is not
written over the whole floor (a burner of 1 m x 1 m in the middle is assumed and shown). The 140 requests for input
files were run again with it: 140 for `qwen3-coder:30b`; 127 for `qwen3:8b`, against 129 in the run above. The rule did
not take part in any of the light model's misses; three requests changed from pass to miss and two the other way, which is
what the same code gives from run to run. The guides and results questions were not run again, as the rule cannot touch them.
