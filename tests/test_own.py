"""Own teaching material in the index, and the check of FDS names in answers."""

import zipfile

import pytest

from fds_agent import own, versions

DECK = "A small room.\n\n&DEVC ID='T 1', XYZ=0.5,0.5,0.9, QUANTITY='TEMPERATURE' /\n&HEAD CHID='a' /\n&MESH IJK=10,10,10, XB=0,1,0,1,0,1 /\n&HVAC ID='D', TYPE_ID='DUCT', AREA=0.01 /\n&TAIL /\n"


@pytest.fixture
def material(tmp_path):
    d = tmp_path / "Session 6 - HVAC"
    d.mkdir()
    (d / "a.fds").write_text(DECK)
    (d / "film.mp4").write_bytes(b"x")
    (d / "talk.srt").write_text("1\n00:00:01,000 --> 00:00:04,000\nA leak goes through a wall of this room.\n\n2\n00:06:00,000 --> 00:06:02,000\nThe duct has a loss factor.\n")
    with zipfile.ZipFile(d / "more.zip", "w") as z:
        z.writestr("in/b.fds", DECK.replace("AREA=0.01", "AREAS=0.02"))
        z.writestr("in/c.fds", DECK.replace("0.01", "0.03"))
        z.writestr("in/run.exe", "x")
    (d / "a_devc.csv").write_text("s,C\nTime,\"T 1\"\n" + "".join(f"{t},{20 + t}\n" for t in range(11)))
    (d / "a.out").write_text(" STOP: FDS completed successfully (CHID: a)\n")
    return tmp_path


def test_all_kinds_of_material(material):
    before = sorted(p.name for p in material.rglob("*"))
    found = own.chunks([material / "Session *"], "6.11.0", log=lambda *_: None)
    assert sorted(p.name for p in material.rglob("*")) == before                       # nothing is unpacked
    text = {c.source: c for c in found}
    assert {c.licence for c in found} == {own.OWN}
    assert "A small room" in text["Session 6 - HVAC/a.fds"].text and "1 similar inputs" in text["Session 6 - HVAC/a.fds"].text
    assert "no parameter" in text["Session 6 - HVAC/more.zip/in/b.fds"].text or "AREAS" in text["Session 6 - HVAC/more.zip/in/b.fds"].text.split("\n")[0]
    r = text["Results of Session 6 - HVAC/a.fds"].text
    assert "completed, last output at 10 s" in r and "T 1 (TEMPERATURE at z=0.9 m): mean 29 C, 20 to 30" in r
    talk = text[f"Session 6 - HVAC/talk ({own.SPOKEN})"]
    assert "leak" in talk.text and "loss factor" in talk.text and talk.page_or_lines == "minutes 0 to 8" and "-->" not in talk.text


def test_slides_are_joined_and_the_copyright_page_is_left_out():
    pages = ["", "This is protected by copyright laws. Reproduction is prohibited.", "Ducts\nA duct has two nodes for its endpoints", "Fans\nA fan has a flow and a pressure limit"]
    found = own.page_chunks("Session 6", pages, "x", "slide")
    assert [c.page_or_lines for c in found] == ["slides 3-4"] and found[0].section_path == "Ducts"


def test_a_run_is_found_by_its_name(tmp_path):
    for n in ("tower_1", "tower_2", "fire"):
        (tmp_path / n).mkdir()
        (tmp_path / f"{n}.fds").write_text(DECK)
        (tmp_path / n / f"{n}.smv").write_text("")
    (tmp_path / "tower_3.fds").write_text(DECK)
    at = [tmp_path / "*.fds"]
    assert own.run_named(at, "What did my run tower_1 show?") == tmp_path.resolve() / "tower_1" / "tower_1.smv"
    # two runs, no results, an ordinary word, a path of the user's own
    assert not any(own.run_named(at, q) for q in ("compare tower_1 with tower_2", "tower_3 please", "How big is the fire?", "D:\\x\\tower_1\\tower_1.smv"))


def test_what_do_i_write_is_a_question():
    from fds_agent import agent
    assert agent.route_by_rules("What do I write to save the temperature in a plane?", False) == "doc_qa"


def test_outdated_slides_say_so():
    c = own.page_chunks("Session 6", ["Bulk Leakage\n&ZONE XB=-1.25,1.45,-1.05,1.05,0.0,2.05, LEAK_AREA(0)=0.002 /\nDefine at least one pressure zone"], "x", "slide", "6.11.0")[0]
    assert "outdated here: &ZONE has no parameter XB" in c.text.split("\n")[0]


def test_own_material_comes_beside_the_documentation():
    from fds_agent import retrieval
    from fds_agent.ingest import Chunk
    r = object.__new__(retrieval.Retriever)

    def chunk(i, licence, source="s"):
        return Chunk(f"leak {i}", source, "guide", "p", "", "n/a", licence, "x", id=str(i))
    docs = [chunk(i, "NIST") for i in range(0, 20, 2)]
    mine = [chunk(1, own.OWN, f"talk ({own.SPOKEN})"), chunk(3, own.OWN, f"talk ({own.SPOKEN})"), chunk(5, own.OWN, f"talk ({own.SPOKEN})"), chunk(7, own.OWN), chunk(19, own.OWN)]
    r.chunks = docs + mine
    r.by_id = {c.id: c for c in r.chunks}
    r.cfg = type("C", (), {"top_k": 5})()
    index = lambda part: type("B", (), {"get_scores": lambda s, q: [30.0 - int(c.id) for c in part]})()
    r.words = [("main", docs, index(docs)), ("own", mine, index(mine))]
    r.seen, r.capital, r.small = {}, {}, {}
    r.embed = type("E", (), {"get_query_embedding": lambda s, q: [0.0]})()
    r.store = type("S", (), {"client": type("Q", (), {"query": lambda s, **k: {"ids": [sorted(r.by_id, key=int)]}})()})()
    r._tables_for = lambda q: []
    # the documentation as without own material; then at most two from speech and one written; the far one is left out
    assert [h.chunk.id for h in r.search("leak")] == ["0", "2", "4", "6", "8", "1", "3", "7"]


def test_numbers_that_were_only_heard():
    from fds_agent.agent import DocTools
    hit = lambda source, text: type("H", (), {"chunk": type("C", (), {"source": source, "text": text})()})()
    d = object.__new__(DocTools)
    d.hits = [hit("guide", "ratios of more than 4:1, 20 m/s"), hit(f"talk ({own.SPOKEN})", "the limit is 15 to 1, about 20 m/s and 0.3 m")]
    d.hits.append(hit("another guide", "page 15"))
    assert d.only_heard("The limit is 15 to 1 at 20 m/s [doc:1] [doc:2].") == ["15"]
    assert d.only_heard("The limit is 4:1 [doc:1].") == [] and d.only_heard("It is 16 [doc:2].") == []


def test_an_unreadable_file_does_not_stop_the_others(material):
    (material / "Session 6 - HVAC" / "bad.zip").write_bytes(b"no archive")
    said = []
    assert own.chunks([material / "Session 6 - HVAC"], "6.11.0", log=said.append) and "bad.zip" in said[0]


@pytest.mark.parametrize("text, expected", [
    ("Write `&SURF ID='P', TEMP=TRUE /`", "&SURF has no parameter TEMP"),
    ("&SURF ID='P', PBY=1. /", "it belongs to"),
    ("&PLAN ID='P' /", "&PLAN is not a namelist group"),
    ("Use the **TEMPERATURE** namelist group", "TEMPERATURE is not a namelist group"),
    ("Set `SLICE_PLANE` to true", "FDS has no parameter SLICE_PLANE"),
    ("&SLCF PBY=1., QUANTITY='TEMPERTURE' /", "similar: TEMPERATURE"),
    ("&SLCF PBY=1., FACE_CENTERED=T /", "it was read up to 6.7.9"),
])
def test_invented_names_are_found(text, expected):
    q = frozenset({"TEMPERATURE", "VELOCITY"})
    assert expected in " ".join(versions.record_faults(text, "6.11.0", q))


@pytest.mark.parametrize("text", [
    "`&SLCF PBY=1.5, QUANTITY='TEMPERATURE' /` and &SURF ID='A/B', RAMP_Q='MY_RAMP' / with `MY_RAMP`",
    "&HVAC TYPE_ID='DUCT', ID='D', NODE_ID='A','B', AREA=0.01, LOSS=2.,2. /", "&GEOM ID='G', SURF_ID='S', VERTS(1:3)=0,0,0 /",
    "The **SLCF** namelist group, the `T_END` parameter and &nbsp; A & B", "&SURF ID='X', ... /"])
def test_right_names_pass(text):
    assert versions.record_faults(text, "6.11.0", frozenset({"TEMPERATURE"})) == []


def test_a_name_from_the_question_or_an_excerpt_was_not_invented():
    assert versions.record_faults("`MY_THING` is not a parameter", "6.11.0", given="What is MY_THING?") == []


def test_hvac_and_geom_are_known_in_every_release_that_documents_them():
    script = "&HVAC TYPE_ID='LEAK', ID='L', VENT_ID='A', VENT2_ID='B', AREA=0.01 /\n"
    assert all(versions.check(script, v) == [] for v in versions.table()["versions"])
    assert versions.check("&GEOM ID='G', SURF_ID='S' /", "6.11.0") == []


def test_own_material_leads_only_if_it_names_fds_input():
    from fds_agent import retrieval
    from fds_agent.ingest import Chunk
    for text, leads in (("Set MASS_FRACTION_0 on SPEC", True), ("Press the Surface button of the other program", False)):
        r = object.__new__(retrieval.Retriever)
        docs = [Chunk("guide text", "s", "guide", "p", "", "n/a", "NIST", "x", id=str(i)) for i in (2, 4, 6)]
        mine = [Chunk(text, "slides", "notes", "p", "", "n/a", own.OWN, "x", id="1")]      # nearer to the question than all of the guide
        r.chunks = docs + mine
        r.by_id = {c.id: c for c in r.chunks}
        r.cfg = type("C", (), {"top_k": 3})()
        index = lambda part: type("B", (), {"get_scores": lambda s, q: [30.0 - int(c.id) for c in part]})()
        r.words = [("main", docs, index(docs)), ("own", mine, index(mine))]
        r.seen, r.capital, r.small, r.tables = {}, {}, {}, {"MASS_FRACTION_0": ["2"]}
        r.embed = type("E", (), {"get_query_embedding": lambda s, q: [0.0]})()
        r.store = type("S", (), {"client": type("Q", (), {"query": lambda s, **k: {"ids": [sorted(r.by_id, key=int)]}})()})()
        r._tables_for = lambda q: []
        assert [h.chunk.id for h in r.search("helium")] == (["1", "2", "4", "6"] if leads else ["2", "4", "6", "1"])
