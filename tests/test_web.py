import json
import threading
import time
from types import SimpleNamespace as NS

import pytest
from flask import Flask

from fds_agent import web
from fds_agent.config import ROOT

LOCAL = {"Origin": "http://localhost"}


class Agent:
    """Stands in for the real agent; `script` runs in place of the model."""

    def __init__(self, script, lock):
        self.script, self.model, self.notice = script, "m", ""
        self.fds, self.docs, self.cases = NS(approve=None), NS(loaded=None), []
        self.analysis = NS(path=None, call=self._call)

    def _call(self, name, args):
        self.cases.append(args["path"])
        ok = "bad" not in args["path"]
        self.analysis.path = args["path"] if ok else None
        return {"ok": ok, "error": "no such case"}

    def ask(self, message, on_event):
        text = self.script(self, message, on_event)
        return NS(text=text, seconds=1.0, problems=[], calls=[
            {"name": "make_plot", "output": {"ok": True, "result": {"png": r"C:\plots\a.png"}}}] if text == "plot" else [])


@pytest.fixture
def site(tmp_path):
    def build(script):
        app = Flask("t", template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
        app.secret_key = "t"
        lock = threading.RLock()
        s = web.Service(lock, lambda: Agent(script, lock))
        s._cfg = NS(plots_dir=tmp_path)
        web.register_agent(app, lock, s)
        c = app.test_client()
        with c.session_transaction() as x:
            x["agent_id"] = "me"
        return c, s, lock
    return build


def events(response):
    return [(p.split("\n")[0][7:], json.loads(p.split("\n", 1)[1][6:])) for p in response.get_data(as_text=True).split("\n\n")
            if p.startswith("event")]


def chat(c, message="hi", **kw):
    return c.post("/api/agent/chat", json={"message": message, "chat": "1", **kw}, headers=LOCAL)


def test_an_answer_is_streamed(site):
    def script(agent, message, on_event):
        on_event("tool", {"id": "t1", "name": "x", "arguments": {}})
        return "plot"
    c, s, _ = site(script)
    r = chat(c, path=r"C:\a.smv")
    got = events(r)
    assert r.mimetype == "text/event-stream" and [k for k, _ in got] == ["tool", "answer", "end"]
    assert got[1][1]["plots"] == ["a.png"] and got[1][1]["case"] == r"C:\a.smv" and not s.busy.locked()


def test_the_viewers_case_is_taken_over_once(site):
    c, s, _ = site(lambda *a: "ok")
    for path in ("A", "A", "", "B"):
        chat(c, path=path).get_data()
    assert next(iter(s.chats.values())).agent.cases == ["A", "B"]
    assert "cannot be used: no such case" in events(chat(c, path="bad"))[0][1]["error"]


@pytest.mark.parametrize("headers,remote,status", [
    ({"Origin": "http://localhost"}, "127.0.0.1", 200), ({}, "127.0.0.1", 200),
    ({"Origin": "https://evil.example"}, "127.0.0.1", 403), ({"Origin": "null"}, "127.0.0.1", 403),
    ({"Origin": "http://localhost:8000"}, "127.0.0.1", 403), ({"Origin": "https://localhost"}, "127.0.0.1", 403),
    ({"Host": "evil.example"}, "127.0.0.1", 403), ({"Host": "localhost.evil.example"}, "127.0.0.1", 403),
    ({"Sec-Fetch-Site": "cross-site"}, "127.0.0.1", 403), ({"Origin": "http://localhost"}, "192.168.1.5", 403)])
def test_only_this_computer_and_this_site(site, headers, remote, status):
    c, *_ = site(lambda *a: "ok")
    for url in ("/api/agent/chat", "/api/agent/approve"):
        r = c.post(url, json={"message": "x"}, headers=headers, environ_base={"REMOTE_ADDR": remote})
        r.get_data()
        assert r.status_code == (404 if status == 200 and "approve" in url else status)
    if status == 403 and ("Host" in headers or remote != "127.0.0.1"):
        assert c.get("/agent", headers=headers, environ_base={"REMOTE_ADDR": remote}).status_code == 403


def test_forms_and_odd_bodies_are_rejected(site):
    c, *_ = site(lambda *a: "ok")
    assert c.post("/api/agent/chat", data={"message": "x"}, headers=LOCAL).status_code == 415
    for body in ({}, {"message": " "}, {"message": 3}, ["x"], {"message": "x" * (web.MAX_MESSAGE + 1)}):
        assert c.post("/api/agent/chat", json=body, headers=LOCAL).status_code == 400
    with c.session_transaction() as x:
        x.clear()
    assert "reload" in chat(c).get_json()["error"]


@pytest.mark.parametrize("yes", [True, False, "true"])
def test_approval_by_button(site, yes):
    c, s, _ = site(lambda agent, m, e: f"approved: {agent.fds.approve('Big check')}")
    r = chat(c)
    stream = iter(r.response)
    first = next(x for x in stream if "event: approve" in (x if isinstance(x, str) else x.decode()))
    first = first if isinstance(first, str) else first.decode()
    key = json.loads(first.split("data: ")[1])["id"]
    other = c.post("/api/agent/approve", json={"chat": "2", "id": key, "yes": True}, headers=LOCAL)
    assert other.status_code == 404
    assert c.post("/api/agent/approve", json={"chat": "1", "id": key, "yes": yes}, headers=LOCAL).status_code == 200
    rest = "".join(x if isinstance(x, str) else x.decode() for x in stream)
    assert f"approved: {yes is True}" in rest


def test_one_question_at_a_time_and_stop(site):
    go, stopped = threading.Event(), []

    def script(agent, message, on_event):
        go.wait(5)
        try:
            on_event("tool", {})
        except web.Cancelled:
            stopped.append(True)
            raise
        return "ok"
    c, s, lock = site(script)
    r = chat(c)
    assert chat(c).status_code == 409
    free = []
    t = threading.Thread(target=lambda: free.append(lock.acquire(blocking=False)))
    t.start()
    t.join()
    assert free == [True]                     # the viewer's lock is free while the model works
    turn = next(iter(s.chats.values())).turn
    r.response.close() if hasattr(r.response, "close") else None
    turn.cancelled.set()
    go.set()
    end = time.monotonic() + 5
    while s.busy.locked() and time.monotonic() < end:
        time.sleep(0.01)
    assert stopped and not s.busy.locked()


def test_an_unanswered_approval_counts_as_no(monkeypatch):
    monkeypatch.setattr(web, "APPROVAL_TIMEOUT_S", 0.3)
    assert web.Turn().approve("?") is False


def test_failures_say_what_to_do(site):
    def script(*a):
        raise ImportError("x", name="chromadb")
    c, s, _ = site(script)
    assert "pip install -r requirements-agent.txt" in events(chat(c))[0][1]["error"] and not s.busy.locked()
    assert "Start the Ollama app" in web.explain(ConnectionError())


def test_old_conversations_are_dropped(site):
    c, s, _ = site(lambda *a: "ok")
    for i in range(web.MAX_CHATS + 2):
        c.post("/api/agent/chat", json={"message": "x", "chat": str(i)}, headers=LOCAL).get_data()
    assert len(s.chats) == web.MAX_CHATS and "me:0" not in s.chats


def test_plots_come_only_from_the_plots_folder(site, tmp_path):
    c, *_ = site(lambda *a: "ok")
    (tmp_path / "a(1)-b.png").write_bytes(b"\x89PNG")
    (tmp_path / "secret.txt").write_text("x")
    (tmp_path.parent / "out.png").write_bytes(b"\x89PNG")
    r = c.get("/api/agent/plots/a(1)-b.png")
    assert r.status_code == 200 and r.mimetype == "image/png"
    r.close()
    for name in ("secret.txt", "../out.png", "..%2Fout.png", "..%5Cout.png", "C:%5Cx.png", "none.png", "%2e%2e%2fout.png"):
        assert c.get(f"/api/agent/plots/{name}").status_code == 404


def test_page_and_files_use_nothing_external(site):
    import re
    page = (ROOT / "templates" / "agent_chat.html").read_text(encoding="utf-8")
    ours = page + "".join((ROOT / "static" / p).read_text(encoding="utf-8") for p in ("js/agent_chat.js", "css/agent_chat.css"))
    assert not re.search(r"https?://|//cdn|innerHTML|insertAdjacentHTML|document\.write|eval\(", ours)
    for f in re.findall(r'(?:href|src)="/(static/[^"]+)"', page):
        assert (ROOT / f).is_file()


def test_registering_does_not_load_the_agent():
    import subprocess
    import sys
    code = ("import sys, flask; from fds_agent.web import register_agent; a = flask.Flask('x'); register_agent(a, None);"
            "print(sorted(m for m in ('chromadb', 'ollama', 'llama_index', 'fds_utils') if m in sys.modules))")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT).stdout.strip() == "[]"


def test_a_missing_index_is_explained_as_steps():
    from fds_agent.retrieval import NoIndex
    from fds_agent.web import explain
    said = explain(NoIndex("the search index is not built yet"))
    assert "-m fds_agent.ingest" in said and "NoIndex" not in said and "RuntimeError" not in said


def test_the_setting_none_answers_without_a_model():
    import threading
    from fds_agent.config import load_config
    from fds_agent.web import Service
    s = Service(threading.Lock())
    s._cfg = load_config().model_copy(update={"compute": "none"})
    assert "compute = 'none'" in s.without_model()


def test_the_choice_of_model_changes_the_settings_an_agent_gets():
    import threading
    from fds_agent.config import load_config
    from fds_agent.web import Service
    s = Service(threading.Lock())
    s._cfg = load_config(ROOT / "config.example.toml")
    assert s.chosen().chat_model == s.cfg.chat_model
    s.choice = "small"
    assert s.chosen().chat_model == s.cfg.fallback_model and s.chosen().num_ctx <= s.cfg.light_num_ctx
    s.choice = "powerful"
    assert s.chosen().chat_model == s.cfg.chat_model and s.chosen().prefer == "quality"


def test_the_model_can_be_chosen_on_the_page(site):
    c, s, _ = site([])
    assert c.post("/api/agent/models", json={"choice": "tiny"}).status_code == 400 and s.choice == "auto"
