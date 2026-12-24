"""Conversations (table conversations, un message par ligne) : mémoire courte, échanges passés, journal du jour."""
from __future__ import annotations

import datetime
import pathlib
import re
import time
from typing import Any

from jarvis import db
from jarvis.memory import facts, phrasing
from jarvis.memory.index import Doc, toks
from jarvis.text import fold

MAX_AGE = 12 * 3600
HISTORY_CHARS = 6000          # plafond de la mémoire courte envoyée au modèle (≈ 1 900 tokens)
ANSWER_CHARS = 900
CUT = "memory.cut:"
DAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
# La question renvoie à une conversation passée : alors seulement les anciens échanges questions-réponses et les journaux servent.
PAST = re.compile(r"\b(tu te souviens|souviens[- ]toi|rappelle[- ]toi|je t'?ai (dit|parle|raconte|demande|explique)|on (a|avait) "
                  r"(parle|dit|decide|discute|vu|prevu)|nous avons|la derniere fois|l'autre jour|qu'?est[- ]ce que j'?ai dit)\b")
NUMBERS = {"un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "sept": 7, "huit": 8, "neuf": 9, "dix": 10}

JOURNAL = (
    "Tu rédiges, en français, le journal d'une journée à partir des échanges ci-dessous entre l'utilisateur et son assistant Jarvis. "
    "N'écris que ce qui figure dans les échanges, sans rien inventer ni commenter le fonctionnement de l'assistant. "
    "Markdown sobre, format exact :\n## Sujets\n- …\n\n## Décisions\n- … (ou « aucune »)\n\n## À faire\n- … (ou « rien »)\n\n"
    "Phrases courtes, 8 lignes de contenu au plus.")


def when(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def add(channel: str, user_text: str, answer: str, meta: dict[str, Any] | None = None) -> tuple[int, float]:
    """Les deux messages d'un tour, dans une même transaction (ids consécutifs). Renvoie (id du message utilisateur, ts)."""
    now = time.time()
    with db.tx():
        uid = db.x("INSERT INTO conversations(ts,channel,role,content,meta) VALUES(?,?,?,?,?)", (now, channel, "user", user_text, "{}"))
        db.x("INSERT INTO conversations(ts,channel,role,content,meta) VALUES(?,?,?,?,?)",
             (now, channel, "assistant", answer, db.dumps(meta or {})))
    return uid, now


def cut(channel: str) -> None:
    db.kv_set(CUT + channel, repr(time.time()))


def since(channel: str) -> float:
    return max(time.time() - MAX_AGE, float(db.kv_get(CUT + channel) or 0))


def history(channel: str, turns: int) -> list[dict[str, str]]:
    rows = db.q("SELECT role, content FROM conversations WHERE channel=? AND ts>? AND role IN ('user','assistant') "
                "AND json_extract(meta,'$.forgotten') IS NULL ORDER BY ts DESC, id DESC LIMIT ?", (channel, since(channel), turns * 2))
    msgs = [{"role": str(r["role"]), "content": str(r["content"]) if r["role"] == "user" or len(r["content"]) <= ANSWER_CHARS
             else str(r["content"])[:ANSWER_CHARS].rstrip() + "…"} for r in reversed(rows)]
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    while len(msgs) > 2 and sum(len(m["content"]) for m in msgs) > HISTORY_CHARS:
        del msgs[:2]
    return msgs


def recent_ids(turns: int) -> set[int]:
    """Messages utilisateur déjà présents dans la mémoire courte d'un canal (inutile de les ressortir comme souvenirs)."""
    out: set[int] = set()
    rows = db.q("SELECT id, channel, ts FROM conversations WHERE role='user' AND ts>? ORDER BY ts DESC", (time.time() - MAX_AGE,))
    for ch in {str(r["channel"]) for r in rows}:
        start = since(ch)
        out |= {int(r["id"]) for r in [r for r in rows if r["channel"] == ch and r["ts"] > start][:turns]}
    return out


def pairs(where: str = "1", args: tuple[Any, ...] = (), limit: int = 20000) -> list[dict[str, Any]]:
    """Échanges (message utilisateur suivi de la réponse) : [{"id", "ts", "channel", "user", "assistant", "forgotten"}]."""
    rows = db.q(f"SELECT id, ts, channel, role, content, meta FROM conversations WHERE role IN ('user','assistant') AND ({where}) "
                f"ORDER BY id DESC LIMIT ?", (*args, limit))
    rows.reverse()
    return [{"id": int(a["id"]), "ts": float(a["ts"]), "channel": str(a["channel"]), "user": str(a["content"]),
             "assistant": str(b["content"]), "forgotten": bool(db.loads(b["meta"], {}).get("forgotten"))}
            for a, b in zip(rows, rows[1:]) if a["role"] == "user" and b["role"] == "assistant" and b["id"] == a["id"] + 1]


def doc(p: dict[str, Any]) -> Doc | None:
    """Souvenir d'un échange ; None pour les échanges sans contenu (politesses, commandes de mémoire, oubliés).
    status : « said » si l'utilisateur y affirmait quelque chose de durable sur lui, sinon « chat » (questions, bavardage :
    réponses souvent périmées)."""
    if p["forgotten"] or phrasing.COMMAND.match(p["user"]) or len(toks(p["user"])) < 2:
        return None
    return Doc(key=f"episode:{p['id']}", kind="episode", ref=p["id"], title="",
               text=f"Utilisateur : {p['user']}\nJarvis : {p['assistant'][:600]}", ts=p["ts"], channel=p["channel"],
               status="said" if facts.worth(p["user"]) else "chat")


def hide(ids: list[int]) -> None:
    """Retire des échanges de la mémoire (réversible : les messages restent en base, marqués « forgotten »)."""
    for uid in ids:
        for i in (uid, uid + 1):
            r = db.one("SELECT meta FROM conversations WHERE id=?", (i,))
            if r is not None:
                db.x("UPDATE conversations SET meta=? WHERE id=?", (db.dumps({**db.loads(r["meta"], {}), "forgotten": time.time()}), i))


def _midnight(d: datetime.date) -> float:
    return datetime.datetime.combine(d, datetime.time.min).timestamp()


def _day(today: datetime.date, back: int) -> tuple[datetime.date, datetime.date]:
    return today - datetime.timedelta(back), today - datetime.timedelta(back - 1)


def window(query: str, now: float | None = None) -> tuple[float | None, float | None, str]:
    """Période citée dans la question (« hier », « avant-hier », « lundi », « il y a 3 jours », « la semaine dernière »…) :
    (début, fin, question sans la période)."""
    today = datetime.date.fromtimestamp(now or time.time())
    q = fold(query)
    rules: list[tuple[str, Any]] = [
        (r"\bavant[- ]hier\b", lambda m: (today - datetime.timedelta(2), today - datetime.timedelta(1))),
        (r"\bhier\b", lambda m: (today - datetime.timedelta(1), today)),
        (r"\b(aujourd'?hui|ce matin|cet apres[- ]midi|ce soir|tout a l'heure|tantot)\b", lambda m: (today, None)),
        (r"\bla semaine derniere\b",
         lambda m: (today - datetime.timedelta(today.weekday() + 7), today - datetime.timedelta(today.weekday()))),
        (r"\bcette semaine\b", lambda m: (today - datetime.timedelta(today.weekday()), None)),
        (r"\bil y a (\d+|" + "|".join(NUMBERS) + r") jours?\b", lambda m: _day(today, int(NUMBERS.get(m[1], m[1])))),
        (r"\b(" + "|".join(DAYS) + r")( dernier)?\b",
         lambda m: _day(today, (today.weekday() - DAYS.index(m[1])) % 7 or (7 if m[2] else 0))),
    ]
    for pat, span in rules:
        m = re.search(pat, q)
        if m:
            a, b = span(m)
            return _midnight(a), (_midnight(b) if b else None), (q[: m.start()] + " " + q[m.end():]).strip()
    return None, None, query


def write_journal(notes_dir: pathlib.Path, d: datetime.date) -> pathlib.Path | None:
    """Journal d'une journée (≥ 3 échanges) dans notes/Journal/AAAA-MM-JJ.md, par UN appel modèle. Un fichier existant est
    complété, jamais écrasé."""
    ex = pairs("ts>=? AND ts<?", (_midnight(d), _midnight(d + datetime.timedelta(1))))
    if len(ex) < 3:
        return None
    from jarvis import llm
    transcript = "\n".join(f"Utilisateur : {p['user'][:300]}\nJarvis : {p['assistant'][:300]}" for p in ex)[-6000:]
    body = llm.complete([{"role": "system", "content": JOURNAL}, {"role": "user", "content": transcript}], tier="fast", max_tokens=600)
    body = re.sub(r"^#\s[^\n]*\n", "", (body or "").strip()).strip()
    if not body:
        return None
    path = notes_dir / "Journal" / f"{d.isoformat()}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        demoted = re.sub(r"^## ", "### ", body, flags=re.M)
        path.write_text(path.read_text(encoding="utf-8").rstrip() + f"\n\n## Conversations du jour\n\n{demoted}\n", encoding="utf-8")
    else:
        path.write_text(f"# Journal du {d.isoformat()}\n\n{body}\n", encoding="utf-8")
    return path
