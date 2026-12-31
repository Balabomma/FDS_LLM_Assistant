"""Hybrid search: BM25 and vectors, fused by reciprocal rank. `python -m fds_agent.retrieval "query"`."""

from __future__ import annotations

import json
from collections import Counter
import re
import sys
from dataclasses import dataclass

from . import recipes
from .config import Config, load_config
from .ingest import OWN, SPOKEN, Chunk, embedder, open_store

RRF_K = 60
CANDIDATES = 50
EXTRA = 3                       # entries of the user's own material beside the k best of the documentation
# everyday words for something that the manuals call by another name
LAY_WORDS = [(r"\b(?:fires?|flames?|it)\b[^.?]{0,30}\b(?:go(?:es)? out|went out|going out|dies?|died|dying|die down|self-extinguish\w*)\b", "extinction lower oxygen limit oxygen exhaustion in a closed compartment"),
             (r"\b(?:cop(?:y|ies|ied)|duplicat\w*|repeat\w*|clon\w+|(?:array|row|grid) of)\b.*\b(?:obstruction|object|box|block|mesh|hole|vent|rack|column|time|spac)|\b(?:equal|even|regular)\w* spac", "MULT repeated objects"),
             (r"\b(?:save|record|store|output|show|see|plot|visuali[sz]e)\b.*\b(?:plane|cross[- ]section)\b", "SLCF slice file"),
             (r"\bbehind (?:it|a wall|the wall|them)\b|\b(?:other|back|rear) ?side of (?:a|the) (?:wall|sheet|plate|panel|ceiling)|\bback(?: ?side)? of (?:a|the) wall", "BACKING void exposed insulated"),
             (r"\b(?:stop|end|terminate|halt|quit)\b[^.?]{0,40}\b(?:FDS|run|running|simulation|calculation)\b.*\b(?:when|once|if|as soon as|after)\b", "CTRL FUNCTION_TYPE KILL"),
             (r"\b(?:measure|record|monitor|output|determine)\b[^.?]{0,40}\bflow\b[^.?]{0,40}\b(?:door|doorway|opening|window|vent)", "DEVC QUANTITY VOLUME FLOW MASS FLOW"),
             (r"\b(?:start|begin|fill|initial)\w*\b.*\b(?:whole|entire|everywhere|throughout)\b", "SPEC MASS_FRACTION_0 initial INIT"),
             (r"\b(?:window|glass|glazing|pane|door|hatch|wall|partition)\b[^.?]{0,40}\b(?:break|open|shatter|fail|fall|close|disappear)\w*\b.*\b(?:when|once|if|after|as soon as)\b", "HOLE OBST DEVC_ID SETPOINT create remove obstruction"),
             (r"\b(?:without|no|turn(?:ing)? off|switch(?:ing)? off) (?:a |the |any )?(?:fire|combustion|burning)\b", "isothermal flow HRRPUA REAC no fire SIMULATION_MODE"),
             (r"\b(?:see|show|view|display|colou?r|visuali[sz]e|animate)\w*\b.*\b(?:surfaces?|walls?|facade|ceiling)\b.*|\b(?:surface|wall)\b.*\bSmokeview\b", "BNDF boundary file QUANTITY Smokeview"),
             (r"\b(?:how often|(?:too|so) (?:many|much|often)|fewer|less (?:often|frequent\w*)|more (?:often|frequent\w*)|smaller|every \w+ (?:seconds?|s))\b[^.?]*\b(?:frames?|outputs?|files?|written|writes?|writing|saved?|saving|snapshots?)\b"
              r"|\b(?:frames?|outputs?|output files?)\b[^.?]*\b(?:too|so) (?:many|much|often|large|big)\b", "controlling the frequency of output DUMP NFRAMES DT_SLCF DT_DEVC")]


SIDE = {"Smokeview User's Guide", "Smokeview Technical Reference Guide", "Smokeview Verification Guide", "FDS Configuration Management Plan"}


def tokenize(text: str) -> list[str]:
    """Lower-case words; FDS names such as DT_DEVC and SURF_ID stay whole."""
    return re.findall(r"[a-z0-9]+(?:_[a-z0-9]+)*", text.lower())


def base_forms(query: str) -> str:
    """The query with the form without -s of its words beside them: a list of commands says "set the time", a question "sets"."""
    return query + "".join(f" {w[:-1]}" for w in dict.fromkeys(tokenize(query)) if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")) and "_" not in w)


def fuse(rankings: list[tuple[float, list[str]]]) -> list[tuple[str, float]]:
    """Weighted reciprocal rank fusion of ranked id lists, best first."""
    score: dict[str, float] = {}
    for weight, ids in rankings:
        for rank, i in enumerate(ids, 1):
            score[i] = score.get(i, 0.0) + weight / (RRF_K + rank)
    return sorted(score.items(), key=lambda kv: -kv[1])


@dataclass
class Hit:
    chunk: Chunk
    score: float

    @property
    def citation(self) -> str:
        c = self.chunk
        version = "" if c.fds_version == "n/a" else f" (FDS {c.fds_version})"
        where = c.section_path if c.section_path != c.source else ""
        return ", ".join(p for p in (c.source + version, where, c.page_or_lines) if p)


class NoIndex(RuntimeError):
    """The search index has not been built on this computer."""


class Retriever:
    def __init__(self, cfg: Config):
        from rank_bm25 import BM25Okapi
        self.cfg = cfg
        if not (cfg.index_dir / "chunks.jsonl").is_file():
            raise NoIndex(f"the search index is not built yet ({cfg.index_dir}): run python -m fds_agent.ingest, see README.md, Setting up the language model, steps 2 to 4")
        with (cfg.index_dir / "chunks.jsonl").open(encoding="utf-8") as fh:
            self.chunks = [Chunk(**json.loads(line)) for line in fh]
        self.by_id = {c.id: c for c in self.chunks}
        # own material has its own word statistics, so that it does not change the order of the documentation
        self.words, self.seen = [], {}
        # the guides beside FDS itself (Smokeview, the management plan) have theirs for the same reason
        for kind, part in (("main", [c for c in self.chunks if c.licence != OWN and c.source not in SIDE]), ("own", [c for c in self.chunks if c.licence == OWN]),
                           ("side", [c for c in self.chunks if c.source in SIDE])):
            if part:
                tokens = [tokenize(c.text) for c in part]
                self.words.append((kind, part, BM25Okapi(tokens)))
                # in how large a share of the chunks each word stands, to see which words only the own material knows
                if kind != "side":
                    self.seen[kind == "own"] = {w: n / len(part) for w, n in Counter(w for t in tokens for w in set(t)).items()}
        # how a word is written inside the sentences of the own material: a name has a capital there, an ordinary word has not
        self.capital, self.small = Counter(), Counter()
        for c in self.chunks:
            for w in re.findall(r"(?<![.?!]\s)(?<!^)\b[A-Za-z][A-Za-z0-9]+", c.text.split("\n", 1)[-1]) if c.licence == OWN else ():
                (self.small if w.islower() else self.capital)[w.lower()] += 1
        self.tables: dict[str, list[str]] = {}
        for c in self.chunks:
            for p in c.parameters.split(",") if c.parameters else ():
                self.tables.setdefault(p.strip(), []).append(c.id)
        # the search by meaning needs the embedding model in Ollama; without it the search goes by words and parameter tables alone
        self.vectors = cfg.compute != "none"
        if self.vectors:
            self.embed = embedder(cfg)
            self.store = open_store(cfg)
            stored = self.store.client.count()
            if stored == 0:             # built with --no-embed
                self.vectors = False
            elif stored != len(self.by_id):
                raise RuntimeError(f"index has {stored} vectors for {len(self.by_id)} chunks: run python -m fds_agent.ingest")

    def _near(self, query: str, where: dict | None, n: int = 3 * CANDIDATES) -> list[str]:
        """Chunk ids by meaning, nearest first; none without the embedding model."""
        if not getattr(self, "vectors", True):
            return []
        try:
            return self.store.client.query(query_embeddings=[self.embed.get_query_embedding(query)], n_results=n, where=where, include=[])["ids"][0]
        except Exception as e:
            if "Connect" not in type(e).__name__:       # Ollama is not running: words alone, for this and the next searches
                raise
            self.vectors = False
            return []

    def _tables_for(self, query: str) -> list[str]:
        """Parameter tables defining an upper-case FDS name used in the query.

        A group named in the query decides between tables that share a name, such as ID.
        """
        words = re.findall(r"[A-Z][A-Z0-9_]+", query)
        ids = [i for w in words for i in self.tables.get(w, ())]
        named = [i for i in ids if self.by_id[i].group in words]
        return list(dict.fromkeys(named or ids))[:3]

    def own_names(self, query: str) -> list[str]:
        """Names in the query that the own material uses and the documentation hardly knows."""
        ours, theirs = self.seen.get(True, {}), self.seen.get(False, {})
        return [w for w in dict.fromkeys(tokenize(query)) if len(w) > 3 and ours.get(w, 0) >= 0.005 and theirs.get(w, 0) < 0.002 and ours[w] >= 10 * theirs.get(w, 0)
                and self.capital[w] > 2 and self.capital[w] >= 4 * self.small[w]]

    def _lay_words(self, query: str) -> str:
        """The query with the FDS name of what it describes in everyday words that the manuals do not use."""
        return query + "".join(f" {name}" for words, name in LAY_WORDS if re.search(words, query, re.I) and not re.search(rf"\b{name.split()[0]}\b", query))

    def search(self, query: str, k: int | None = None, doc_types: set[str] | None = None) -> list[Hit]:
        """The k best chunks, optionally limited to some of guide, example, code, notes."""
        query, k = self._lay_words(query), k or self.cfg.top_k
        where = {"doc_type": {"$in": sorted(doc_types)}} if doc_types else None
        near = self._near(query, where)
        tables = [i for i in self._tables_for(query) if doc_types is None or "guide" in doc_types]
        # The guides of Smokeview and the plan of how FDS is developed stand beside the documentation of FDS itself: they
        # must not push a passage about FDS input out of the answer or change its order, so they are ranked apart
        side = [i for i in near if self.by_id[i].source in SIDE]
        docs = fuse([(1.0, self._by_words(query, False, doc_types)), (1.0, [i for i in near if self.by_id[i].licence != OWN and i not in side][:CANDIDATES]),
                     (2.0, [i for i in tables if self.by_id[i].source not in SIDE])])[:k]
        # They are shown, and then first, only for a question about the use of Smokeview itself: when most of the ten
        # passages nearest in meaning are theirs. A question that merely names Smokeview ("fewer Smokeview frames") is about
        # FDS input, and their pages would lead the answer away from it. Without the search by meaning its name decides.
        theirs = sum(i in side for i in near[:10]) >= 5 if near else bool({"smokeview", "smokezip", "smokediff"} & set(tokenize(query)))
        beside = fuse([(1.0, self._by_words(base_forms(query), "side", doc_types)), (1.0, side[:CANDIDATES])])[:2 * EXTRA] if theirs and doc_types is None else []
        # own slides and cases are given in addition, when their meaning is as near to the question as that of the documentation found
        worst = max((near.index(i) for i, _ in docs if i in near), default=-1)
        mine = fuse([(1.0, self._by_words(query, True, doc_types)), (1.0, [i for i in near if self.by_id[i].licence == OWN][:CANDIDATES])])
        ours, talks = [], 0
        # a name that the own material uses and the documentation hardly knows, such as that of a program around FDS:
        # only the own material can answer, so its best entries with that name come whether or not their meaning is near
        names = self.own_names(query)
        for i, s in mine if names else ():
            if len(ours) < 2 * EXTRA and all(n in tokenize(self.by_id[i].text) for n in names):
                ours.append((i, s))
        if ours:
            return [Hit(self.by_id[i], s) for i, s in beside + ours + [d for d in docs if d not in ours]]
        for i, s in mine:
            talk = SPOKEN in self.by_id[i].source
            if len(ours) == EXTRA or i not in near or near.index(i) > max(worst, EXTRA) or (talk and talks == EXTRA - 1):
                continue                # one place is left for what is written: slides and inputs are more exact than speech
            ours.append((i, s))
            talks += talk
        # Those that are nearer to the question than all of the documentation come first, where the model reads them best,
        # if they speak of FDS input: a slide or a case does, by naming a parameter. A passage that names none, such as a
        # page of the manual of another program, only sounds near and must not stand before the guide.
        lead = min((near.index(i) for i, _ in docs if i in near), default=len(near))
        first = [x for x in ours if near.index(x[0]) < lead and self._names_input(self.by_id[x[0]].text)]
        return [Hit(self.by_id[i], s) for i, s in beside + first + docs + [x for x in ours if x not in first]]

    def _names_input(self, text: str) -> bool:
        """Whether the text writes an input parameter of FDS as the guide's tables do, in capitals."""
        return any(w in self.tables for w in set(re.findall(r"\b[A-Z][A-Z0-9_]{4,}\b", text)))

    def search_own(self, query: str, k: int = 6) -> list[Hit]:
        """The k best chunks of the own material alone, for a question that asks for it."""
        query = self._lay_words(query)
        near = self._near(query, None, min(500, len(self.chunks)))
        near = [i for i in near if self.by_id[i].licence == OWN][:CANDIDATES]
        return [Hit(self.by_id[i], s) for i, s in fuse([(1.0, self._by_words(query, True, None)), (1.0, near)])[:k]]

    def _by_words(self, query: str, own: bool, doc_types: set[str] | None) -> list[str]:
        """The best CANDIDATES of the documentation or of the own material by BM25."""
        import numpy as np
        for kind, part, index in self.words:
            if kind == (own if isinstance(own, str) else "own" if own else "main"):
                ok = [doc_types is None or c.doc_type in doc_types for c in part]
                scores = np.where(ok, index.get_scores(tokenize(query)), 0.0)
                return [part[i].id for i in np.argsort(-scores)[:CANDIDATES] if scores[i] > 0]
        return []

    def own_results(self, run: str, question: str, n: int = 3) -> list[Hit]:
        """The device results of one own simulation: the first part and those that fit the question best."""
        at = [c for c in self.chunks if c.licence == OWN and re.fullmatch(rf"Results of (?:.*/)?{re.escape(run)}\.fds", c.source, re.I)]
        rank = {}
        for kind, part, index in self.words if len(at) > n else ():
            if kind == "own":
                rank = {c.id: s for c, s in zip(part, index.get_scores(tokenize(question)))}
        best = {c.id for c in sorted(at[1:], key=lambda c: -rank.get(c.id, 0.0))[:n - 1]}
        # with them the start of the input, whose comments say what the names and signs mean
        deck = [c for c in self.chunks if c.licence == OWN and c.doc_type == "example" and re.fullmatch(rf"(?:.*/)?{re.escape(run)}\.fds", c.source, re.I)]
        deck = sorted(deck, key=lambda c: -c.text.count("&DEVC") - c.text.count("&HVAC"))[:1]
        return [Hit(c, 1.0) for c in at[:1] + [c for c in at[1:] if c.id in best] + deck]

    def recipes(self, request: str, n: int = 3) -> list[Hit]:
        """One recipe for each feature that the request names, features named first."""
        titles = recipes.needed(request)
        first = {}
        for c in self.chunks:
            if c.doc_type == "recipe" and c.section_path in titles:
                first.setdefault(c.section_path, c)
        return [Hit(first[t], 0.0) for t in titles if t in first][:n]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    for h in Retriever(load_config()).search(" ".join(sys.argv[1:])):
        print(f"[{h.score:.4f}] {h.citation}\n{h.chunk.text[:400]}\n")


if __name__ == "__main__":
    main()
