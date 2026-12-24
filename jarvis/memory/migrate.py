"""Migration unique depuis la v2 : state.json (historique + journal des échanges) -> conversations ; section « Faits durables »
de Profil.md -> faits confirmés (elle vit désormais dans Faits.md). Idempotente, sans perte : state.json n'est jamais modifié,
Profil.md est sauvegardé (Profil.md.bak-v2) avant d'être réécrit."""
from __future__ import annotations

import datetime
import json
import pathlib
import re
import shutil
from typing import Any

from jarvis import db, paths
from jarvis.log import log
from jarvis.memory import facts

FLAG = "memory.migrated_v2"
SECTION = "## Faits durables"
FACT_LINE = re.compile(r"^-\s+(?P<text>.+?)\s*(?:\(retenu le (?P<date>\d{4}-\d{2}-\d{2})\))?\s*$")


def run(notes_dir: pathlib.Path, state_path: pathlib.Path | None = None) -> dict[str, Any] | None:
    """Renvoie le bilan, ou None si la migration a déjà eu lieu."""
    if db.kv_get(FLAG):
        return None
    sp = state_path or paths.ROOT / "state.json"
    state: dict[str, Any] = {}
    if sp.exists():
        try:
            state = json.loads(sp.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log("mémoire : state.json illisible, migration des conversations ignorée :", e)
    out = {"conversations": _conversations(state), "facts": _facts(notes_dir / "Mémoire" / "Profil.md")}
    for d in state.get("journaled") or []:
        db.kv_set(f"memory.journal:{d}", "v2")
    db.kv_set(FLAG, db.dumps(out))
    if any(out.values()):
        log(f"mémoire : migration v2 — {out['conversations']} échange(s), {out['facts']} fait(s)")
    return out


def _conversations(state: dict[str, Any]) -> int:
    turns: list[list[Any]] = [[float(e["ts"]), str(e.get("q", "")), str(e.get("a", ""))]
                              for e in state.get("exchange_log") or [] if isinstance(e, dict) and e.get("ts") and e.get("q")]
    hist = [m for m in state.get("history") or [] if isinstance(m, dict)]
    hts = float(state.get("history_ts") or 0)
    pairs = [(u["content"], a["content"]) for u, a in zip(hist, hist[1:]) if u.get("role") == "user" and a.get("role") == "assistant"]
    for j, (u, a) in enumerate(pairs):
        same = [t for t in turns if t[1] == u[:400] and t[0] <= hts + 60]
        if same:
            same[-1][1], same[-1][2] = u, a           # le journal v2 tronquait : on garde le texte complet de l'historique
        elif hts:
            turns.append([hts - (len(pairs) - j), u, a])
    n = 0
    with db.tx():
        for ts, u, a in sorted(turns):
            if db.one("SELECT 1 FROM conversations WHERE role='user' AND ts=? AND content=?", (ts, u)):
                continue
            db.x("INSERT INTO conversations(ts,channel,role,content,meta) VALUES(?,?,?,?,?)", (ts, "desk", "user", u, '{"source":"v2"}'))
            db.x("INSERT INTO conversations(ts,channel,role,content,meta) VALUES(?,?,?,?,?)",
                 (ts + 0.001, "desk", "assistant", a, '{"source":"v2"}'))
            n += 1
    return n


def _facts(profile: pathlib.Path) -> int:
    if not profile.exists():
        return 0
    text = profile.read_text(encoding="utf-8")
    m = re.search(rf"^{re.escape(SECTION)}[ \t]*\n(?P<body>.*?)(?=^## |\Z)", text, re.M | re.S)
    if not m:
        return 0
    n = 0
    for line in m["body"].splitlines():
        f = FACT_LINE.match(line.strip())
        known = [str(r["text"]) for r in db.q("SELECT text FROM facts")]     # même oublié ou corrigé : jamais réimporté
        if f and not any(facts.similar(k, facts.normalize(f["text"])) for k in known):
            ts = datetime.datetime.fromisoformat(f["date"] + "T12:00").timestamp() if f["date"] else profile.stat().st_mtime
            n += facts.add(f["text"], "confirmed", "v2", ts=ts)["new"]
    backup = profile.with_name(profile.name + ".bak-v2")
    if not backup.exists():
        shutil.copy2(profile, backup)
    rest = (text[: m.start()].rstrip() + "\n\n" + text[m.end():].lstrip()).strip() + "\n"
    tmp = profile.with_suffix(".tmp")
    tmp.write_text(rest, encoding="utf-8")
    tmp.replace(profile)
    return n
