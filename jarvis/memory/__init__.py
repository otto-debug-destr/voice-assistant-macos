"""Mémoire de Jarvis (docs/CONTRACTS.md §2).

  courte       : derniers tours de chaque canal (table conversations, 12 h max, coupure possible)
  faits        : confirmés (« souviens-toi que… ») ou déduits en silence des conversations ; rendus dans Mémoire/Faits.md
  profil       : Mémoire/Profil.md, écrit à la main (préférences), + faits
  épisodique   : échanges passés, journal du jour (Journal/AAAA-MM-JJ.md)
  notes        : dossier markdown de l'utilisateur (graphe de l'orbe)
Recherche hybride : BM25 + embeddings locaux (Ollama) fusionnés par RRF, barrière stricte de pertinence. Aucun appel modèle
synchrone dans history / context_for / add_turn."""
from __future__ import annotations

import dataclasses
import datetime
import pathlib
import re
import threading
import time
from typing import Any, Callable

from jarvis import config, db, paths
from jarvis.log import log
from jarvis.memory import conversations, facts, migrate, notes, phrasing
from jarvis.memory.index import KINDS, Doc, Index, coverage, snippet, toks
from jarvis.memory.vectors import GAP_MIN, SIM_MIN, Embedder, Vectors
from jarvis.text import fold

COVERAGE_MIN = 0.34
CONTEXT_CHARS = 1500
RRF_K = 60
# Mots qui disent « souviens-toi » sans dire de quoi : retirés quand la question porte sur le passé.
RECALL_STOP = {"parle", "parl", "dit", "demande", "demand", "raconte", "racont", "discute", "discut", "mentionne", "evoque",
               "conversation", "echange", "echang", "souvien", "souviens", "rappelle", "rappel", "propos", "sujet", "donn",
               "donne", "decide", "decid", "prevu", "vu"}
PROFILE_SEED = """# Profil

Préférences de fonctionnement de Jarvis (modifiables à la main ; ajoutées à chaque question : gardez-les courtes) :
- Langue : français. Jarvis vouvoie l'utilisateur et l'appelle « monsieur » avec parcimonie.
- Ton : neutre, factuel, direct ; aucune flatterie ; contredire poliment quand c'est justifié.
- Format : la réponse d'abord, phrases courtes ; une seule prochaine action à la fin quand il y en a une.

## Préférences apprises

<!-- Les faits sur l'utilisateur sont tenus par Jarvis dans Faits.md. -->
"""


@dataclasses.dataclass
class Hit:
    doc: Doc
    score: float
    sim: float
    cov: float


def _notes_dir(cfg: dict[str, Any]) -> pathlib.Path:
    d = pathlib.Path(cfg.get("notes_dir") or "./notes").expanduser()
    return d if d.is_absolute() else paths.ROOT / d


class Memory:
    def __init__(self, embed: Embedder | None = None) -> None:
        self._lock = threading.RLock()
        self._threads: list[threading.Thread] = []
        self._embed = embed
        self.index = Index()
        self.nodes: list[dict[str, Any]] = []
        self.links: list[dict[str, int]] = []
        self._sig: tuple[tuple[str, int, int], ...] | None = None
        self.reload()

    # ─────────── configuration, fichiers ───────────
    @property
    def mcfg(self) -> dict[str, Any]:
        return dict(self.cfg.get("memory") or {})

    def _on(self) -> bool:
        return bool(self.mcfg.get("enabled", True))

    @property
    def profile_path(self) -> pathlib.Path:
        return self.notes_dir / "Mémoire" / "Profil.md"

    @property
    def facts_path(self) -> pathlib.Path:
        return self.notes_dir / "Mémoire" / "Faits.md"

    def reload(self) -> None:
        """Relit la config, migre la v2 (une fois), reconstruit tous les index."""
        with self._lock:
            self.cfg = config.get()
            self.notes_dir = _notes_dir(self.cfg)
            m = self.mcfg
            base = str((self.cfg.get("providers") or {}).get("ollama", {}).get("base_url") or "http://localhost:11434")
            self.vectors = Vectors(str(m.get("embed_model") or "bge-m3"), re.sub(r"/v1/?$", "", base), self._embed)
            migrate.run(self.notes_dir)
            if not self.profile_path.exists():
                self.profile_path.parent.mkdir(parents=True, exist_ok=True)
                self.profile_path.write_text(PROFILE_SEED, encoding="utf-8")
            facts.render(self.facts_path)
            self._rescan()
            self._index_facts()
            self.index.replace("episode", [d for d in map(conversations.doc, conversations.pairs()) if d])
        self._sync()

    def _rescan(self) -> None:
        extras = list(self.mcfg.get("extra_notes_dirs") or [])
        sig = notes.signature(self.notes_dir, extras)
        nodes, links = notes.scan(self.notes_dir, extras)
        docs = []
        for n in nodes:
            body = notes.searchable(n)
            if body is not None:
                docs.append(Doc(key=f"note:{n['id']}", kind="note", ref=int(n["id"]), title=n["label"], text=body,
                                ts=notes.date_of(n), path=n["path"]))
        with self._lock:
            self.nodes, self.links, self._sig = nodes, links, sig
            self.index.replace("note", docs)

    def _refresh_notes(self) -> None:
        """Notes ajoutées ou modifiées à la main (Obsidian…) : relues si le dossier a changé."""
        if notes.signature(self.notes_dir, list(self.mcfg.get("extra_notes_dirs") or [])) != self._sig:
            self._rescan()
            self._sync()

    def _index_facts(self) -> None:
        docs = [Doc(key=f"fact:{r['id']}", kind="fact", ref=int(r["id"]), title="", text=str(r["text"]), ts=float(r["ts"]),
                    path="Mémoire/Faits.md", status=str(r["status"])) for r in facts.active()]
        with self._lock:
            self.index.replace("fact", docs)

    def _facts_changed(self) -> None:
        if facts.render(self.facts_path):
            self._rescan()
        self._index_facts()
        self._sync()

    # ─────────── travaux de fond ───────────
    def _bg(self, fn: Callable[..., Any], *args: Any) -> None:
        t = threading.Thread(target=fn, args=args, daemon=True, name="memoire")
        with self._lock:
            self._threads = [x for x in self._threads if x.is_alive()] + [t]
        t.start()

    def wait(self, timeout: float = 10.0) -> None:
        """Attend la fin des travaux de fond (capture, encodage) : tests et arrêt propre."""
        end = time.time() + timeout
        while True:
            with self._lock:
                alive = [t for t in self._threads if t.is_alive()]
            if not alive or time.time() > end:
                return
            alive[0].join(max(end - time.time(), 0.01))

    def _sync(self) -> None:
        if self.mcfg.get("hybrid", True) and self.vectors.available():
            with self._lock:
                docs = list(self.index.docs())
            self._bg(self.vectors.sync, docs)

    # ─────────── mémoire courte ───────────
    def history(self, channel: str = "desk", turns: int | None = None) -> list[dict[str, str]]:
        return conversations.history(channel, int(turns or self.mcfg.get("history_turns") or 12))

    def add_turn(self, channel: str, user_text: str, answer: str, meta: dict[str, Any] | None = None) -> None:
        if not (user_text or "").strip():
            return
        uid, ts = conversations.add(channel, user_text, answer or "", meta)
        d = conversations.doc({"id": uid, "ts": ts, "channel": channel, "user": user_text, "assistant": answer or "", "forgotten": False})
        if d:
            with self._lock:
                self.index.add("episode", [d])
            self._sync()
        if self._on() and self.mcfg.get("auto_capture", True) and facts.worth(user_text):
            self._bg(self._capture, user_text)

    def _capture(self, user_text: str) -> None:
        if facts.capture(user_text):
            self._facts_changed()

    def clear_history(self, channel: str = "desk") -> None:
        conversations.cut(channel)

    # ─────────── profil, faits ───────────
    def _profile_parts(self) -> tuple[str, set[int]]:
        """(texte du profil, ids des faits qui y figurent)."""
        if not self._on():
            return "", set()
        try:
            raw = self.profile_path.read_text(encoding="utf-8")
        except OSError:
            raw = ""
        raw = re.sub(r"<!--.*?-->", "", raw, flags=re.S)
        raw = re.sub(r"^# Profil\s*", "", raw.strip())
        raw = re.sub(r"^##[^\n]*\n(?=\s*(##|\Z))", "", raw.strip() + "\n", flags=re.M)     # titres de section vides
        limit = int(self.mcfg.get("profile_max_chars") or 1500)
        out = raw.strip()[:limit]
        rows = facts.active()
        used: set[int] = set()
        if rows:
            head = "\n\nFaits connus sur l'utilisateur :"
            if len(out) + len(head) < limit:
                out += head
                for r in rows:
                    line = f"\n- {r['text']}" + (" (déduit)" if r["status"] == "auto" else "")
                    if len(out) + len(line) > limit:
                        break
                    out += line
                    used.add(int(r["id"]))
        return out.strip(), used

    def profile_text(self) -> str:
        return self._profile_parts()[0]

    def remember(self, text: str, source: str = "user") -> dict[str, Any]:
        r = facts.add(text, "confirmed", source)
        if r["id"]:
            self._facts_changed()
        return {"ok": bool(r["id"]), "id": r["id"], "text": r["text"]}

    def forget(self, query: str) -> dict[str, Any]:
        """Faits -> « forgotten » ; notes de captures -> notes/.corbeille ; échanges où l'utilisateur l'affirmait -> masqués.
        Tout reste récupérable."""
        q = phrasing.FORGET.sub("", phrasing.clean(query), count=1)
        qt = set(toks(phrasing.to_third(q)))
        if not qt:
            return {"ok": False, "removed": []}
        removed: list[str] = []
        with self._lock:
            fdocs = list(self.index.docs(["fact"]))
            caps = [n for n in self.nodes if n["path"].startswith("captures/")]
            eps = [d for d in self.index.docs(["episode"]) if facts.worth(d.text.split("\nJarvis : ")[0][len("Utilisateur : "):])]
        hit = [d for d in fdocs if coverage(qt, d) >= 0.6]
        if hit:
            facts.forget([d.ref for d in hit])
            removed += [f"fait : {d.text}" for d in hit]
        moved = False
        for n in caps:
            if len(qt & set(toks(n["label"] + " " + n["_text"]))) / len(qt) >= 0.6 and notes.to_trash(self.notes_dir, n["path"]):
                removed.append(f"note : {n['path']}")
                moved = True
        said = [d for d in eps if coverage(qt, d) >= 0.6]
        if said:
            conversations.hide([d.ref for d in said])
            removed += [f"échange du {conversations.when(d.ts)}" for d in said]
            with self._lock:
                self.index.replace("episode", [d for d in map(conversations.doc, conversations.pairs()) if d])
        if hit:
            self._facts_changed()
        if moved:
            self._rescan()
        return {"ok": bool(removed), "removed": removed}

    def what_i_know(self) -> str:
        """Résumé court, lisible à voix haute."""
        rows = facts.active()
        conf = [phrasing.to_vous(str(r["text"])) for r in rows if r["status"] == "confirmed"]
        auto = [phrasing.to_vous(str(r["text"])) for r in rows if r["status"] == "auto"]
        n_ep = len(self.index.seg["episode"].docs)
        if not rows:
            return ("Je n'ai encore retenu aucun fait sur vous, en dehors des préférences de votre profil. "
                    "Dites « souviens-toi que… » pour m'apprendre quelque chose.")
        out = []
        if conf:
            out.append("Je sais " + phrasing.que(conf[:5]) + ".")
        if auto:
            out.append("J'ai aussi compris " + phrasing.que(auto[-2:]) + ", sans confirmation de votre part.")
        out.append(f"En tout : {len(conf)} fait(s) confirmé(s), {len(auto)} déduit(s) et {n_ep} échange(s) en mémoire. "
                   "Dites « oublie que… » pour en retirer un.")
        return " ".join(out)

    # ─────────── recherche ───────────
    def _rank(self, query: str, kinds: tuple[str, ...] = KINDS, k: int = 5, pred: Callable[[Doc], bool] | None = None,
              qt: set[str] | None = None, min_terms: int = 2) -> list[Hit]:
        """BM25 + embeddings (RRF), puis barrière : couverture des mots (pondérée par leur rareté) ≥ 0,34, OU proximité de sens
        nette (cos ≥ SIM_MIN, nettement au-dessus de la moyenne, question d'au moins `min_terms` mots-clés : un mot seul,
        « quelle heure est-il », rapproche trop facilement)."""
        qt = set(toks(query)) if qt is None else qt
        with self._lock:
            bm = self.index.bm25(qt, kinds, pred, limit=30)
            pool = {d.key: d for d in self.index.docs(kinds) if pred is None or pred(d)}
            weights = self.index.weights(qt)
        every = self.vectors.sims(query) if self.mcfg.get("hybrid", True) and query.strip() else {}
        mu = sum(every.values()) / len(every) if len(every) >= 10 else 0.0
        sims = {key: s for key, s in every.items() if key in pool}
        fused: dict[str, float] = {}
        for pos, (_, d) in enumerate(bm):
            fused[d.key] = 1 / (RRF_K + pos + 1)
        for pos, key in enumerate([key for key, s in sorted(sims.items(), key=lambda x: -x[1]) if s >= SIM_MIN * 0.8][:30]):
            fused[key] = fused.get(key, 0.0) + 1 / (RRF_K + pos + 1)
        hits = []
        for key, score in fused.items():
            d = pool[key]
            cov, sim = coverage(qt, d, weights), sims.get(key, 0.0)
            if cov >= COVERAGE_MIN or (sim >= SIM_MIN and sim - mu >= GAP_MIN and len(qt) >= min_terms):
                hits.append(Hit(d, score + 0.004 * cov, sim, cov))
        hits.sort(key=lambda h: -h.score)
        return hits[:k]

    def search(self, query: str, k: int = 5) -> list[dict[str, Any]]:
        qt = set(toks(query))
        return [{"id": h.doc.ref if h.doc.kind == "note" else h.doc.key, "title": self._title(h.doc),
                 "text": snippet(h.doc.text, qt, 700) if h.doc.kind == "note" else h.doc.text[:700], "kind": h.doc.kind,
                 "score": round(h.score * 100, 2), "path": h.doc.path, "date": self._date(h.doc)}
                for h in self._rank(query, k=k)]

    def _title(self, d: Doc) -> str:
        if d.kind == "episode":
            return f"Échange du {self._date(d)}"
        return d.title or ("Fait déduit" if d.status == "auto" else "Fait")

    @staticmethod
    def _date(d: Doc) -> str:
        return conversations.when(d.ts) if d.kind == "episode" else datetime.date.fromtimestamp(d.ts).isoformat()

    def context_for(self, query: str, k: int = 4) -> str:
        """Souvenirs pertinents, compacts (≤ 1 500 caractères), avec leur nature et leur date ; "" si rien n'est pertinent.
        Ni les faits déjà dans le profil, ni les échanges déjà dans la mémoire courte. Les anciens échanges (questions-réponses
        souvent périmées : météo, actualité… ; bavardage) et les journaux ne servent que si la question renvoie au passé
        (« hier », « tu te souviens »…), limités à la période citée ; seuls ceux où l'utilisateur affirmait quelque chose de
        durable sur lui servent toujours."""
        if not self._on() or not (query or "").strip():
            return ""
        in_profile = self._profile_parts()[1]
        recent = conversations.recent_ids(int(self.mcfg.get("history_turns") or 12))
        start, end, rest = conversations.window(query)
        past = start is not None or bool(conversations.PAST.search(fold(query)))

        def dated(d: Doc) -> bool:
            return d.kind == "episode" or d.path.startswith("Journal/")

        def inside(d: Doc) -> bool:
            return start is None or (d.ts >= start and (end is None or d.ts < end))

        def allowed(d: Doc) -> bool:
            if d.kind == "fact":
                return d.ref not in in_profile
            if d.kind == "episode" and d.ref in recent:
                return False
            if dated(d) and (d.kind == "note" or d.status != "said") and not past:
                return False
            return not dated(d) or inside(d)

        qt = set(toks(rest)) - (RECALL_STOP if past else set())
        hits = self._rank(rest, k=k, pred=allowed, qt=qt)
        if start is not None:                         # « hier » : le journal du jour cité, même sans mot commun
            with self._lock:
                days = [d for d in self.index.docs(["note"]) if d.path.startswith("Journal/") and inside(d)]
            seen = {h.doc.key for h in hits}
            hits += [Hit(d, 0.0, 0.0, 0.0) for d in days[-2:] if d.key not in seen][: max(k - len(hits), 0)]
        if not hits:
            return ""
        head = "Souvenirs (à n'utiliser que s'ils répondent à la question) :"
        budget = (CONTEXT_CHARS - len(head)) // len(hits) - 30
        lines = []
        for h in hits:
            d = h.doc
            if d.kind == "note":
                lines.append(f"- [note · {self._date(d)}] {d.title} : {snippet(d.text, qt, budget - len(d.title))}")
            elif d.kind == "fact":
                nature = "fait déduit" if d.status == "auto" else "fait"
                lines.append(f"- [{nature} · retenu le {self._date(d)}] {d.text[:budget]}")
            else:
                lines.append(f"- [échange · {self._date(d)}] {snippet(d.text, qt, budget)}")
        return (head + "\n" + "\n".join(lines))[:CONTEXT_CHARS]

    def recall_conversations(self, query: str, k: int = 5, days: int | None = None) -> list[dict[str, Any]]:
        """Échanges passés sur un sujet (« qu'est-ce que je t'ai dit hier sur… ») : période citée dans la question et/ou
        `days` derniers jours ; sans sujet, les derniers échanges de la période. Ordre chronologique."""
        start, end, rest = conversations.window(query)
        if days:
            start = max(start or 0.0, time.time() - days * 86400)
        qt = set(toks(rest)) - RECALL_STOP

        def inside(d: Doc) -> bool:
            return (start is None or d.ts >= start) and (end is None or d.ts < end)

        if qt:
            found = [h.doc for h in self._rank(rest, ("episode",), k, inside, qt, min_terms=1)]
        else:
            with self._lock:
                found = [d for d in self.index.docs(["episode"]) if inside(d)][-k:]
        ids = [d.ref for d in found] + [d.ref + 1 for d in found]
        rows = {p["id"]: p for p in conversations.pairs("id IN (" + ",".join("?" * len(ids)) + ")", tuple(ids))} if found else {}
        return [{"ts": rows[d.ref]["ts"], "user": rows[d.ref]["user"], "assistant": rows[d.ref]["assistant"]}
                for d in sorted(found, key=lambda d: d.ts) if d.ref in rows]

    # ─────────── notes ───────────
    def read_note(self, ref: str) -> dict[str, Any]:
        """Note entière par id du graphe, titre (sans accents ni casse) ou chemin relatif."""
        r = fold(ref.strip()).removesuffix(".md")
        with self._lock:
            nodes = list(self.nodes)
        exact = [n for n in nodes if str(n["id"]) == r or fold(n["label"]) == r or fold(n["path"]).removesuffix(".md") == r]
        part = [n for n in nodes if r and r in fold(n["label"])]
        n = exact[0] if exact else part[0] if len(part) == 1 else None
        if n is None:
            raise LookupError(f"note introuvable : {ref}")
        return {"id": n["id"], "title": n["label"], "path": n["path"], "text": n["_text"][:8000]}

    def write_note(self, title: str, text: str) -> dict[str, Any]:
        """Nouvelle note dans notes/captures (jamais d'écrasement)."""
        if not (text or "").strip():
            raise ValueError("note vide")
        p = notes.write_capture(self.notes_dir, title or " ".join(text.split()[:8]), text)
        self._rescan()
        self._sync()
        rel = p.relative_to(self.notes_dir).as_posix()
        return {"ok": True, "path": rel, "id": next((n["id"] for n in self.nodes if n["path"] == rel), None)}

    def graph(self) -> dict[str, Any]:
        self._refresh_notes()
        with self._lock:
            return {"nodes": [{k: v for k, v in n.items() if not k.startswith("_")} for n in self.nodes], "links": list(self.links)}

    # ─────────── périodique ───────────
    def tick(self) -> None:
        """Toutes les 10 min : notes modifiées à la main, journal des jours passés (une fois par jour), encodage de fond."""
        self._refresh_notes()
        today = datetime.date.today()
        if self._on() and db.kv_get("memory.journal_run") != today.isoformat():
            db.kv_set("memory.journal_run", today.isoformat())
            for back in (3, 2, 1):
                d = today - datetime.timedelta(back)
                if db.kv_get(f"memory.journal:{d}"):
                    continue
                try:
                    p = conversations.write_journal(self.notes_dir, d)
                except Exception as e:  # noqa: BLE001 — quota ou réseau : réessayé demain
                    log("mémoire : journal du", d, "reporté :", f"{type(e).__name__}: {str(e)[:100]}")
                    continue
                db.kv_set(f"memory.journal:{d}", "1" if p else "vide")
                if p:
                    self._rescan()
        self._sync()


_instance: Memory | None = None
_ilock = threading.Lock()


def get() -> Memory:
    global _instance
    with _ilock:
        if _instance is None:
            _instance = Memory()
        return _instance
