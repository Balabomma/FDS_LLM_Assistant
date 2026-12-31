from fds_agent import ingest
from fds_agent.retrieval import fuse, tokenize

TEX = r"""\mainmatter
\chapter{Fire}\label{info:fire}
Use \ct{HRRPUA} on \ct{SURF}, see Section~\ref{info:dump}. % a comment
\begin{lstlisting}
&SURF ID='F', HRRPUA=500. / 50% load
\end{lstlisting}
\section*{Unnumbered}
\subsubsection{Deep}\label{info:deep}
Deep text here.
\chapter{Tables}
\section{\texorpdfstring{{\tt DUMP}}{DUMP} (Output Parameters)}\label{info:dump}
\begin{xltabular}{\textwidth}{|p{6cm}|X|l|}
\caption[Output (\ct{DUMP} group)]{See Chapter~\ref{info:fire}.} \label{tbl:DUMP} \\ \hline
Keyword & Type & Description \\ \hline \endfirsthead
\caption[]{Continued} \\ Keyword & Type & Description \\ \endhead
ROWS\end{xltabular}
"""


def guide(tmp_path, rows):
    f = tmp_path / "g.tex"
    f.write_text(TEX.replace("ROWS", rows), encoding="utf-8")
    return ingest.guide_chunks("Guide", f, "6.11.0")


def test_guide_numbers_references_and_listings(tmp_path):
    first = guide(tmp_path, r"\ct{DT_DEVC} & Real & Section~\ref{info:deep} \\ \hline")[0]
    assert "Use HRRPUA on SURF, see Section 2.1." in first.text
    assert "HRRPUA=500. / 50% load" in first.text and "comment" not in first.text
    assert first.section_path == "1 Fire"


def test_long_parameter_table_is_cut_between_rows_with_its_header(tmp_path):
    rows = "\n".join(rf"\ct{{P{i}(:)}} & Real & Section~\ref{{info:deep}} \\ \hline" for i in range(300))
    tables = [c for c in guide(tmp_path, rows) if c.parameters]
    assert len(tables) > 1 and all(c.group == "DUMP" for c in tables)
    assert all("Keyword | Type | Description" in c.text and len(c.text) <= ingest.MAX_CHARS for c in tables)
    assert [p for c in tables for p in c.parameters.split(",")] == [f"P{i}" for i in range(300)]
    assert "P7(:) | Real | Section 1" in tables[0].text


def test_fds_records_respect_quotes_and_line_numbers():
    recs = ingest.fds_records("comment\n&OBST ID='a/b',\n  XB=0,1 / note\n&TAIL /\n")
    assert [(g, n) for g, _, n in recs] == [("", 1), ("OBST", 2), ("TAIL", 4)]
    assert recs[1][1].endswith("/ note")


def test_examples_short_whole_long_shortened():
    short = "&HEAD CHID='a', TITLE='T' /\n" + "&RAMP ID='r', T=1, F=1 /\n" * 9 + "&TAIL /\n"
    assert ingest.example_chunks("a.fds", short, "v")[0].text.count("&RAMP ID") == 9
    long = short.replace("&TAIL", "&RAMP ID='r', T=1, F=1 /\n" * 500 + "&TAIL")
    chunks = ingest.example_chunks("a.fds", long, "v")
    assert sum(c.text.count("&RAMP ID") for c in chunks) == ingest.KEEP_RUN
    assert "506 more &RAMP records not shown" in chunks[0].text and "&TAIL" in chunks[-1].text


def test_near_duplicate_inputs_share_a_key():
    a = "&HEAD CHID='a' /\n&MESH IJK=10,10,10 /"
    assert ingest.example_key(a) == ingest.example_key(a.replace("10", "20").replace("'a'", "'b'"))
    assert ingest.example_key(a) != ingest.example_key(a + "\n&MISC /")


def test_tokenizer_keeps_fds_names_whole():
    assert tokenize("Set DT_DEVC=1. on &DUMP, SURF_ID='x'") == ["set", "dt_devc", "1", "on", "dump", "surf_id", "x"]


def test_fusion_prefers_agreement():
    assert [i for i, _ in fuse([(1, ["a", "b"]), (1, ["b", "c"])])][0] == "b"


def test_lecture_uses_published_pages_and_stays_inside_the_book(tmp_path):
    import json
    book = tmp_path / "book"
    (book / "c").mkdir(parents=True)
    (tmp_path / "secret.fds").write_text("SECRET")
    (book / "c" / "in.fds").write_text("&HEAD CHID='x' /")
    (book / "_toc.yml").write_text("root: c/a\nparts:\n- chapters:\n  - file: c/b\n#  - file: c/old\n")
    (book / "c" / "old.md").write_text("# Old\nretired page")
    (book / "c" / "a.md").write_text(
        "# Title\nIntro {cite}`x` text\n\n```{literalinclude} ./in.fds\n:lines: 1\n```\n\n"
        "```{literalinclude} ../../secret.fds\n```\n\n## Part\nBody text")
    (book / "c" / "b.ipynb").write_text(json.dumps({"cells": [
        {"cell_type": "markdown", "source": ["# Notebook"]},
        {"cell_type": "code", "source": ["# not a heading\n", "x = 1"], "outputs": [{"text": "OUTPUT"}]}]}))
    chunks = ingest.lecture_chunks(tmp_path, "6.7.5")
    text = "\n".join(c.text for c in chunks)
    assert [c.section_path for c in chunks] == ["Title", "Title > Part", "Notebook"]
    assert "&HEAD CHID='x' /" in text and "# not a heading\nx = 1" in text
    assert not any(w in text for w in ("SECRET", "OUTPUT", "retired", "cite"))
    assert chunks[0].licence == "CC BY-SA 4.0" and chunks[2].page_or_lines.endswith("c/b.html")


# ── recipes from the verification and validation inputs ──

def test_a_recipe_holds_the_records_that_belong_together():
    from fds_agent import recipes
    rec = [("HEAD", "&HEAD CHID='x' /"), ("MESH", "&MESH IJK=5,5,5, XB=0,1,0,1,0,1 /"), ("DEVC", "&DEVC ID='T', QUANTITY='TEMPERATURE', XYZ=0,0,0 /"),
           ("PROP", "&PROP ID='SD',\n QUANTITY='CHAMBER OBSCURATION' / note"), ("DEVC", "&DEVC ID='D', PROP_ID='SD', XYZ=1,1,1 /")]
    out = recipes.cut(rec, r"&PROP\b.*'CHAMBER OBSCURATION'")
    assert [r.split()[0] for r in out] == ["&MESH", "&PROP", "&DEVC"] and "PROP_ID='SD'" in out[2]
    assert recipes.cut(rec, r"&HVAC") == []
    same = [("SURF", "&SURF ID='WALL', MATL_ID='WALL' /"), ("MATL", "&MATL ID='WALL', DENSITY=1. /")]
    assert len(recipes.cut(same, r"&SURF")) == 2


def test_recipes_leave_out_settings_that_switch_physics_off():
    from fds_agent import recipes
    pattern = r"&SURF\b.*\bRAMP_Q\s*="
    assert recipes.cut([("SURF", "&SURF ID='F', HRRPUA=1., RAMP_Q='r', HEAT_TRANSFER_COEFFICIENT=0./")], pattern) == []
    assert recipes.cut([("SURF", "&SURF ID='F', HRRPUA=1., RAMP_Q='r', EMISSIVITY=0.9 /")], pattern)


def test_requests_in_plain_words_name_features():
    from fds_agent import recipes
    got = recipes.needed("a room with a smoke alarm and an extraction fan of 0.5 m3/s")
    assert got[0].startswith("Smoke detector") and any(t.startswith("Fan") for t in got)
    assert recipes.needed("a 3 m x 3 m room with a closed door, three windows and conductivity 1.6 W/m/K") == []


def test_guides_describe_examples_and_numbers_alone_are_dropped():
    guide = ingest.Chunk("FDS Verification Guide | Smoke\nIntro. The case smoke_detector tests a box of soot. More.", "FDS Verification Guide", "guide", "10 X > 10.13 Smoke", "", "v", "", "")
    about = ingest.described([guide], {"smoke_detector": "V/smoke_detector.fds", "tests": "V/tests.fds"})
    assert about == {"V/smoke_detector.fds": "10.13 Smoke | The case smoke_detector tests a box of soot."}
    text = "&GEOM ID='g', VERTS=" + ",\n".join(f"{i}.0, {i}.5, 1.0" for i in range(600)) + " /\n&TAIL /"
    chunks = ingest.example_chunks("a.fds", text, "v", about="a cone")
    assert chunks and all("&" in c.text.split("\n", 1)[1] for c in chunks) and "a cone" in chunks[0].text


def test_a_name_that_only_the_own_material_knows():
    from collections import Counter
    from types import SimpleNamespace as NS
    from fds_agent.retrieval import Retriever
    r = NS(seen={True: {"pyrosim": 0.26, "think": 0.3, "mesh": 0.4, "park": 0.02}, False: {"pyrosim": 0.0003, "mesh": 0.3}},
           capital=Counter(pyrosim=200, think=3, park=1), small=Counter(think=400, park=30))
    assert Retriever.own_names(r, "I think PyroSim splits the mesh of a car park") == ["pyrosim"]
    assert Retriever.own_names(NS(seen={}, capital=Counter(), small=Counter()), "PyroSim") == []


def test_the_form_without_s_is_searched_beside_the_word():
    from fds_agent.retrieval import base_forms
    assert base_forms("which key turns the labels of this axis").split()[-2:] == ["turn", "label"]
