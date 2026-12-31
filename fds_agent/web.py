"""The assistant inside the webapp: a page and /api/agent/* routes, for this computer only.

app.py calls `register_agent(app, _api_lock)`. The webapp's lock is taken around single tool calls,
never while the model is writing. Everything heavy is imported at the first question, so the viewer
starts as before, also without the agent's packages.
"""

from __future__ import annotations

import json
import os
import queue
import re
import secrets
import threading
import time
from collections import OrderedDict
from typing import Any, Iterator
from urllib.parse import urlsplit

from flask import Blueprint, Flask, Response, abort, jsonify, render_template, request, send_file, session, stream_with_context

LOCAL = {"127.0.0.1", "localhost", "::1"}
MAX_CHATS = 5
MAX_MESSAGE = 200_000
MAX_INPUT = 2_000_000
APPROVAL_TIMEOUT_S = 300.0
PING_S = 1.0
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


class Cancelled(Exception):
    """The browser went away or the user pressed Stop."""


class Turn:
    """One question being answered in a worker thread; its events go to the browser through a queue."""

    def __init__(self):
        self.events: queue.Queue[tuple[str, dict]] = queue.Queue()
        self.cancelled = threading.Event()
        self.approvals: dict[str, tuple[threading.Event, list[bool]]] = {}

    def emit(self, kind: str, data: dict) -> None:
        if self.cancelled.is_set():
            raise Cancelled("stopped by the user")
        self.events.put((kind, data))

    def approve(self, question: str) -> bool:
        """Show the question with two buttons and wait; no answer counts as no."""
        key, done, answer = secrets.token_urlsafe(16), threading.Event(), [False]
        self.approvals[key] = (done, answer)
        self.emit("approve", {"id": key, "question": question})
        waited = 0.0
        while not done.wait(0.25) and waited < APPROVAL_TIMEOUT_S and not self.cancelled.is_set():
            waited += 0.25
        self.approvals.pop(key, None)
        return answer[0] and not self.cancelled.is_set()


class Chat:
    """One conversation: its agent and the case last taken over from the viewer."""

    def __init__(self, agent: Any):
        self.agent = agent
        self.viewer_case = ""
        self.turn: Turn | None = None


class Service:
    """All conversations. One question is answered at a time: there is one GPU."""

    def __init__(self, api_lock: Any, make_agent: Any = None):
        self.api_lock = api_lock
        self.busy = threading.Lock()
        self.chats: OrderedDict[str, Chat] = OrderedDict()
        self.make_agent = make_agent or self._make_agent
        self._retriever: Any = None
        self._cfg: Any = None
        self.checking = threading.Lock()
        self._jobs: Any = None
        self.choice = "auto"            # auto, powerful or small: the user's choice of model on the assistant page

    @property
    def cfg(self) -> Any:
        if self._cfg is None:
            from .config import load_config
            self._cfg = load_config()
        return self._cfg

    def chosen(self) -> Any:
        """The settings with the user's choice of model applied. auto: the program picks what fits this computer."""
        cfg = self.cfg
        if self.choice == "small":      # the small model as the model to use, with the context that suits it
            return cfg.model_copy(update={"chat_model": cfg.light_model or cfg.fallback_model, "num_ctx": min(cfg.num_ctx, cfg.light_num_ctx)})
        if self.choice == "powerful":   # the large model even where it is slow: on the GPU and, for what does not fit, the CPU
            return cfg.model_copy(update={"prefer": "quality"})
        return cfg

    def _make_agent(self) -> Any:
        from .agent import Agent
        from .tools import Tools
        return Agent(self.chosen(), tools=Tools(self.cfg, self.api_lock), retriever=self._retriever)

    def models(self) -> dict:
        """The models to choose from, whether Ollama has them, and what the program would run now."""
        import ollama
        from . import hardware
        from .config import OLLAMA_HOST
        cfg, small = self.cfg, self.cfg.light_model or self.cfg.fallback_model
        out = {"choice": self.choice, "running": "", "options": [
            {"key": "auto", "label": "Automatic", "model": "", "note": "the best model that fits this computer"},
            {"key": "powerful", "label": "Powerful", "model": cfg.chat_model, "note": "most accurate; needs about 27 GB of memory, GPU and main memory together"},
            {"key": "small", "label": "Small", "model": small, "note": "for a GPU of 8 GB or no GPU; quicker to load, about one answer in eight is wrong"}]}
        try:
            client = ollama.Client(OLLAMA_HOST, trust_env=False, timeout=20)
            sizes = hardware._sizes(client)
            for o in out["options"][1:]:
                o["installed"], o["size_gb"] = o["model"] in sizes, round(sizes.get(o["model"], 0) / 2**30, 1)
            plan = hardware.plan(self.chosen(), client)
            out["running"] = f"{plan['model']} ({plan['where']})" if plan["model"] else "no language model"
        except Exception as e:           # Ollama is not running: the choice is kept for when it is
            out["running"] = f"Ollama does not answer ({type(e).__name__})"
        return out

    def without_model(self) -> str:
        """Why this turn is answered by the program alone, as a sentence; '' if a language model answers it."""
        if self.make_agent != self._make_agent:          # an agent given from outside answers by itself
            return ""
        if getattr(self.cfg, "compute", "auto") == "none":
            return "config.toml says compute = 'none'."
        try:
            import ollama
            from . import hardware
            from .config import OLLAMA_HOST
            client = ollama.Client(OLLAMA_HOST, trust_env=False, timeout=20)
            client.list()                   # raises if Ollama is not running
            p = hardware.plan(self.cfg, client)
            return p["notice"] if p["kind"] == "none" else ""
        except ImportError:
            return "The package ollama is not installed."
        except Exception as e:
            if "Connect" in type(e).__name__:
                return "Ollama is not running on this computer; start it for answers in the assistant's own words."
            return ""

    def words_only(self) -> Any:
        """The search index for an answer without a model: the one in use, else one that searches by words alone."""
        if self._retriever is None:
            from .retrieval import Retriever
            self._retriever = Retriever(self.cfg)
        return self._retriever

    def check(self, text: str, approved: bool, case: str = "") -> dict:
        """Let FDS read an input from the editor. A large one is started only after the user agreed."""
        from .fds_runner import FdsRunner
        from .library import companions
        asked: list[str] = []

        def approve(question: str) -> bool:
            asked.append(question)
            return approved

        fds, name = FdsRunner(self.cfg, approve), f"editor_{time.time_ns()}"
        fds.companions = companions(self.cfg, case, text)
        out = fds.call("write_fds", {"name": name, "text": text})
        if out["ok"]:
            out = fds.call("run_fds_check", {"name": name})
        if asked and not approved:
            return {"approve": re.sub(r"\beditor_\d+\.fds\b", "this input", asked[0])}
        if not out["ok"]:
            return {"passed": False, "messages": [out["error"].removeprefix("ToolError: ")]}
        r = out["result"]
        seen = [re.sub(r" *\(CHID: editor_\d+\)", "", m) for m in r["messages"]]
        seen = [m for m in seen if not re.match(r"\s*(MPI Process|Reading FDS input file)", m)]
        return {"passed": r["passed"], "messages": seen or ([] if r["passed"] else r["last_output_lines"]),
                "hints": [r["vent_not_attached"]] if "vent_not_attached" in r else r.get("vents_that_are_not_flat", []),
                "cells": r["total_cells"], "seconds": r["elapsed_s"], "fds_version": out["fds_version"], "warnings": out["warnings"][:-1]}

    @property
    def jobs(self) -> Any:
        from .jobs import Jobs
        if self._jobs is None:
            self._jobs = Jobs(self.cfg)
        return self._jobs

    def run(self, text: str, approved: bool, case: str, processes: int | None = None) -> dict:
        """Start a full run, or return the question that the user must agree to first."""
        from .library import companions
        from .tools import ToolError
        asked: list[str] = []

        def approve(question: str) -> bool:
            asked.append(question)
            return approved

        try:
            return {"run": self.jobs.start(text, approve, companions(self.cfg, case, text), processes)}
        except ToolError:
            if asked and not approved:
                return {"approve": asked[0]}
            raise

    def chat(self, key: str) -> Chat:
        if key not in self.chats:
            self.chats[key] = Chat(self.make_agent())
            while len(self.chats) > MAX_CHATS:
                self.chats.popitem(last=False)
        self.chats.move_to_end(key)
        return self.chats[key]

    def start(self, key: str, message: str, case: str) -> Turn | None:
        """Begin answering in a thread; None when another question is being answered."""
        if not self.busy.acquire(blocking=False):
            return None
        turn = Turn()
        try:
            threading.Thread(target=self._work, args=(turn, key, message, case), daemon=True).start()
        except BaseException:
            self.busy.release()
            raise
        return turn

    def _work(self, turn: Turn, key: str, message: str, case: str) -> None:
        chat = None
        try:
            if why := self.without_model():
                from . import basic
                from .model import checks
                began = time.monotonic()
                text = basic.answer(self.cfg, message, why, self.words_only, lambda script: self.check(script, False),      # the pasted text alone: the case of the viewer is another input
                                    lambda script: checks(script, self.cfg.fds_doc_version))
                turn.events.put(("answer", {"text": text, "plots": [], "seconds": time.monotonic() - began, "model": basic.LABEL,
                                            "notice": "", "case": case or "", "verified": True}))
                return
            chat = self.chat(key)
            chat.turn = turn
            agent = chat.agent
            if case and case != chat.viewer_case:
                r = agent.analysis.call("set_case", {"path": case})
                if not r["ok"]:
                    raise RuntimeError(f"The case loaded in the viewer cannot be used: {r['error']}")
                chat.viewer_case = case
            agent.fds.approve = turn.approve
            answer = agent.ask(message, turn.emit)
            self._retriever = self._retriever or agent.docs.loaded
            plots = [re.split(r"[\\/]", c["output"]["result"]["png"])[-1] for c in answer.calls
                     if c["output"]["ok"] and "png" in (c["output"].get("result") or {})]
            turn.events.put(("answer", {"text": answer.text, "plots": plots, "seconds": answer.seconds, "model": agent.model,
                                        "notice": agent.notice, "case": agent.analysis.path or "",
                                        "verified": not answer.problems}))
        except Cancelled:
            turn.events.put(("error", {"error": "Stopped."}))
        except Exception as e:
            turn.events.put(("error", {"error": explain(e)}))
        finally:
            if chat:
                chat.turn = None
            self.busy.release()
            turn.events.put(("end", {}))


def explain(e: Exception) -> str:
    """What the user can do about a failure."""
    if isinstance(e, ImportError):
        return f"The assistant's packages are not installed ({e.name}). Run: pip install -r requirements-agent.txt"
    if isinstance(e, ConnectionError) or type(e).__name__ == "ConnectError":
        return "Ollama does not answer at 127.0.0.1:11434. Start the Ollama app and try again."
    if type(e).__name__ == "NoIndex":
        from .config import load_config, sources_missing
        python = ".\\venv\\Scripts\\python.exe" if os.name == "nt" else "venv/bin/python"
        first = sources_missing(load_config())
        return ("The search index is not built yet, so the assistant has nothing to look up. In a terminal in the app's folder:\n"
                + (f"1. {first}\n2. " if first else "") + f"{python} -m fds_agent.ingest\n"
                "It reads the FDS manuals and example inputs and takes some minutes. Then send your question again. "
                "The Model workspace, the input editor and the result viewers work without the index.")
    return f"{type(e).__name__}: {e}"


def stream(turn: Turn) -> Iterator[str]:
    """Server-Sent Events. The ping lets the server notice that the browser has gone."""
    try:
        while True:
            try:
                kind, data = turn.events.get(timeout=PING_S)
            except queue.Empty:
                yield ": ping\n\n"
                continue
            yield f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"
            if kind == "end":
                return
    finally:
        turn.cancelled.set()


def _host(value: str) -> str:
    return (urlsplit(f"//{value}").hostname or "") if value else ""


def refuse_strangers() -> Any:
    """Only this computer, and only pages of this webapp, may use the assistant.

    The Host check stops DNS rebinding, the Origin check other web sites; JSON cannot be posted
    across sites without the browser asking first.
    """
    if request.remote_addr not in LOCAL or _host(request.host) not in LOCAL:
        return jsonify({"error": "The assistant is available on this computer only."}), 403
    if request.method == "POST":
        origin = request.headers.get("Origin")
        if (origin is not None and origin != request.host_url.rstrip("/")) or \
                request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            return jsonify({"error": "Requests from other pages are not accepted."}), 403
        if not request.is_json:
            return jsonify({"error": "Send JSON."}), 415
    return None


def with_meshes(g: dict, t: str, cfg: Any, case: str) -> dict:
    """Add what the meshes tell about each other, and the terrain of an input with a &GEOM file."""
    from .diagnose import mesh_report
    from .library import companions
    from .tools import ToolError
    try:
        r = mesh_report(t)
        g["problems"] += r["faults"]
        g["notes"] += [n[0].upper() + n[1:] for n in r["notes"][:8]]
        terrain = {p.name: p for p in companions(cfg, case, t) if p.suffix == ".bingeom"}
        for o in g["objects"]:
            if o.get("file") and o["file"] not in terrain:
                o.pop("palette")
                g["notes"].append(f"line {o['line']}: {o['file']} is not at hand, so this GEOM is not drawn; open the case from Cases")
            elif o.get("file"):
                from .terrain import sketch
                s, look = sketch(terrain[o["file"]]), o.pop("palette")
                o |= {"verts": s["verts"], "faces": s["faces"], "face_colours": [look[k - 1] if 0 < k <= len(look) else [150, 150, 150] for k in s["surf"]]}
    except ToolError as e:
        g["notes"].append(str(e))
    return g


def make_blueprint(service: Service) -> Blueprint:
    bp = Blueprint("agent", __name__)
    bp.before_request(refuse_strangers)

    def body() -> dict:
        d = request.get_json(silent=True)
        return d if isinstance(d, dict) else {}

    def text(d: dict, name: str) -> str:
        return d[name].strip() if isinstance(d.get(name), str) else ""

    def key(d: dict) -> str:
        """The conversation of this browser session; the page sends its own part."""
        return f"{session.get('agent_id', '')}:{text(d, 'chat')[:64]}"

    def local_page(template: str) -> Response:
        r = Response(render_template(template))
        r.headers["Content-Security-Policy"] = CSP
        r.headers["Referrer-Policy"] = "no-referrer"
        return r

    @bp.get("/agent")
    def page():
        session.setdefault("agent_id", secrets.token_urlsafe(16))
        return local_page("agent_chat.html")

    @bp.get("/editor")
    def editor():
        return local_page("editor.html")

    @bp.get("/floorplan")
    def floorplan():
        return local_page("floorplan.html")

    @bp.get("/model")
    def model_page():
        session.setdefault("agent_id", secrets.token_urlsafe(16))      # the page has the assistant in it
        return local_page("model.html")

    @bp.post("/api/agent/model/checks")
    def model_checks():
        from .model import checks
        t = input_text()
        if t is None:
            return jsonify({"error": "The input is missing or too long."}), 400
        return jsonify({"findings": checks(t, service.cfg.fds_doc_version)})

    @bp.post("/api/agent/model/overview")
    def model_overview():
        """How the meshes meet and what every surface is made of, for the Mesh and Layers tabs."""
        from .diagnose import mesh_report
        from .layers import report
        from .tools import ToolError
        t = input_text()
        if t is None:
            return jsonify({"error": "The input is missing or too long."}), 400
        try:
            mesh = mesh_report(t)
        except (ToolError, ValueError) as e:
            mesh = {"meshes": 0, "error": str(e)}
        return jsonify({"mesh": mesh, "layers": report(t)})

    @bp.post("/api/agent/model/plan")
    def model_plan():
        from .model import plan
        t = input_text()
        if t is None:
            return jsonify({"error": "The input is missing or too long."}), 400
        return answer(lambda: plan(t, service.jobs))

    @bp.post("/api/agent/model/drawing")
    def model_drawing():
        """Outlines of a DXF drawing or boxes of an IFC model, from the text of the file that the browser read."""
        from .drawing import MAX_TEXT, read
        b = body()
        name, content = text(b, "name"), b.get("content")
        if not isinstance(content, str) or not content.strip() or len(content) > MAX_TEXT:
            return jsonify({"error": "The drawing is missing or too large."}), 400
        try:
            cell = float(b.get("cell") or 0.1)
        except (TypeError, ValueError):
            return jsonify({"error": "The cell size must be a number."}), 400
        return answer(lambda: read(name, content, cell))

    @bp.post("/api/agent/model/floorplan")
    def model_floor_plan():
        """Walls, doors and windows of a floor plan in a PDF, a scan or a photograph, which the browser sends as base64."""
        import base64
        import binascii
        from .pdfplan import MAX_BYTES, read_plan
        content = body().get("content")
        if not isinstance(content, str) or not content.strip() or len(content) > MAX_BYTES * 4 // 3 + 8:
            return jsonify({"error": "The plan is missing or too large."}), 400
        try:
            data = base64.b64decode(content, validate=True)
        except (binascii.Error, ValueError):
            return jsonify({"error": "The plan could not be read: it is not base64."}), 400
        names = None
        if model := service.cfg.vision_model:             # optional: the room names on a scan
            from .vision import room_names
            names = lambda png, w, h: room_names(png, w, h, model)
        return answer(lambda: read_plan(data, names))

    @bp.post("/api/agent/model/scenarios")
    def model_scenarios():
        """Copies of the input with the named parameters changed, and what the checks say about each."""
        from .model import checks
        from .scenarios import build
        t = input_text()
        if t is None:
            return jsonify({"error": "The input is missing or too long."}), 400
        wanted = body().get("scenarios")
        if not isinstance(wanted, list) or not all(isinstance(s, dict) for s in wanted):
            return jsonify({"error": "The scenarios are missing."}), 400

        def made() -> dict:
            out = build(t, wanted)
            before = {f["text"] for f in checks(t, service.cfg.fds_doc_version) if f["severity"] == "error"}
            for s in out["scenarios"]:
                if "text" in s:         # only what the change itself brought
                    s["errors"] = [f for f in checks(s["text"], service.cfg.fds_doc_version) if f["severity"] == "error" and f["text"] not in before][:5]
            return out
        return answer(made)

    def input_text() -> str | None:
        t = body().get("text")
        return t if isinstance(t, str) and len(t) <= MAX_INPUT else None

    @bp.post("/api/agent/geometry")
    def geometry():
        from .geometry import geometry as read
        from .tools import ToolError
        t = input_text()
        if t is None:
            return jsonify({"error": "The input is missing or too long."}), 400
        try:
            return jsonify(with_meshes(read(t), t, service.cfg, text(body(), "case")))
        except ToolError as e:
            return jsonify({"error": str(e)}), 422

    @bp.post("/api/agent/check")
    def check():
        from .tools import ToolError
        t = input_text()
        if not t or not t.strip():
            return jsonify({"error": "The input is empty or too long."}), 400
        if not service.checking.acquire(blocking=False):
            return jsonify({"error": "Another check is still running."}), 409
        try:
            return jsonify(service.check(t, body().get("approved") is True, text(body(), "case")))
        except ToolError as e:
            return jsonify({"error": str(e)}), 422
        finally:
            service.checking.release()

    def answer(work: Any) -> Any:
        from .tools import ToolError
        try:
            return jsonify(work())
        except ToolError as e:
            return jsonify({"error": str(e)}), 422

    @bp.get("/runs")
    def runs_page():
        return local_page("runs.html")

    @bp.get("/api/agent/cases")
    def cases():
        from .library import search
        return answer(lambda: search(service.cfg, request.args.get("q", "")[:200], request.args.get("group", "")[:20]))

    @bp.post("/api/agent/case")
    def case():
        from .library import read
        return answer(lambda: read(service.cfg, text(body(), "id")))

    @bp.get("/api/agent/runs")
    def runs():
        return answer(lambda: {"runs": service.jobs.list(), "outside": service.jobs.outside()})

    @bp.post("/api/agent/runs")
    def run():
        t = input_text()
        if not t or not t.strip():
            return jsonify({"error": "The input is empty or too long."}), 400
        if not service.checking.acquire(blocking=False):
            return jsonify({"error": "FDS is still checking an input."}), 409
        try:
            n = body().get("processes")
            return answer(lambda: service.run(t, body().get("approved") is True, text(body(), "case"), n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else None))
        finally:
            service.checking.release()

    @bp.post("/api/agent/runs/compare")
    def compare():
        names = body().get("names")
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            return jsonify({"error": "The runs are missing."}), 400
        return answer(lambda: service.jobs.curves(names, text(body(), "column") or "HRR"))

    @bp.post("/api/agent/runs/stop")
    def stop():
        return answer(lambda: {"run": service.jobs.stop(text(body(), "name"))})

    @bp.post("/api/agent/diagnose")
    def diagnosis():
        """Report on a run started here (`name`) or on any run on this computer (`path`)."""
        from .diagnose import report
        d = body()

        def work() -> dict:
            path = service.jobs.status(text(d, "name"))["folder"] if text(d, "name") else text(d, "path").strip("\"' ")
            if not path or path.startswith(("\\\\", "//")):
                raise ToolError("give the folder, .smv, .out or .fds file of a run on this computer")
            return report(path, service.cfg.fds_source_dir) | {"script": None}
        from .tools import ToolError
        return answer(work)

    @bp.get("/api/agent/models")
    def models():
        return jsonify(service.models())

    @bp.post("/api/agent/models")
    def choose_model():
        choice = text(body(), "choice")
        if choice not in ("auto", "powerful", "small"):
            return jsonify({"error": "Choose auto, powerful or small."}), 400
        if not service.busy.acquire(blocking=False):
            return jsonify({"error": "Another question is still being answered."}), 409
        try:
            service.choice = choice
            service.chats.clear()       # the next question of every conversation gets an agent with this model
        finally:
            service.busy.release()
        return jsonify(service.models())

    @bp.post("/api/agent/chat")
    def chat():
        d = body()
        message = text(d, "message")
        if not session.get("agent_id"):
            return jsonify({"error": "The webapp was restarted: reload this page."}), 409
        if not message or len(message) > MAX_MESSAGE:
            return jsonify({"error": "Write a question." if not message else "The message is too long."}), 400
        turn = service.start(key(d), message, text(d, "path") or session.get("sim_path") or "")
        if turn is None:
            return jsonify({"error": "Another question is still being answered."}), 409
        return Response(stream_with_context(stream(turn)), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @bp.post("/api/agent/approve")
    def approve():
        d = body()
        c = service.chats.get(key(d))
        waiting = c.turn.approvals.get(text(d, "id")) if c and c.turn else None
        if not waiting:
            return jsonify({"error": "This question is no longer open."}), 404
        waiting[1][0] = d.get("yes") is True
        waiting[0].set()
        return jsonify({"ok": True})

    @bp.get("/api/agent/plots/<name>")
    def plot(name: str):
        base = service.cfg.plots_dir.resolve()
        path = base / name
        if not re.fullmatch(r"[\w.()\-]+\.png", name) or path.is_symlink() or not path.resolve().is_relative_to(base) \
                or not path.is_file():
            abort(404)
        return send_file(path, mimetype="image/png")

    return bp


def register_agent(app: Flask, api_lock: Any, service: Service | None = None) -> None:
    """Add the assistant to the webapp.

    Args:
        app: The webapp.
        api_lock: The lock that makes its API requests run one at a time.
        service: Replaced in tests.
    """
    app.register_blueprint(make_blueprint(service or Service(api_lock)))
