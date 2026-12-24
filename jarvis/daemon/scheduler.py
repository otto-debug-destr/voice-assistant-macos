"""Rappels et minuteurs persistants (table `reminders`). Jamais déclenchés deux fois ; ceux échus pendant un arrêt
partent au redémarrage, avec la mention du retard.

Rappel URGENT : à l'heure dite, puis relance toutes les 2 h (sur la grille de l'heure d'origine : 18 h, 20 h, 22 h…) tant
que l'utilisateur n'a pas dit « c'est fait ». Une ligne par rappel, `due` = prochaine relance ; chaque relance est réservée
atomiquement (UPDATE … WHERE due = ancienne valeur) : jamais deux envois pour la même échéance. Après un arrêt, une seule
relance de rattrapage, puis la grille reprend. Les relances tombant en heures calmes partent à la fin des heures calmes
(la première alerte, à l'heure choisie par l'utilisateur, part toujours)."""
from __future__ import annotations

import datetime
import re
import threading
import time
from typing import Any

from jarvis import db
from jarvis.log import log

SCHEMA = """
CREATE TABLE IF NOT EXISTS reminders (
  id INTEGER PRIMARY KEY, created REAL NOT NULL, due REAL NOT NULL, text TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'reminder',
  channel TEXT NOT NULL DEFAULT 'desk', status TEXT NOT NULL DEFAULT 'pending', fired REAL);
CREATE INDEX IF NOT EXISTS reminders_due ON reminders(status, due);
"""
db.register_schema(SCHEMA)

LATE_S = 300
URGENT_EVERY_S = 2 * 3600
COLUMNS = (("urgent", "INTEGER NOT NULL DEFAULT 0"), ("every_s", "REAL NOT NULL DEFAULT 0"),
           ("nags", "INTEGER NOT NULL DEFAULT 0"), ("first_due", "REAL"), ("acked", "REAL"))
_started = False


def _columns() -> None:
    """Colonnes des rappels urgents, ajoutées aux bases existantes (idempotent, peu coûteux)."""
    have = {r["name"] for r in db.q("PRAGMA table_info(reminders)")}
    for col, ddl in COLUMNS:
        if col not in have:
            try:
                db.x(f"ALTER TABLE reminders ADD COLUMN {col} {ddl}")
            except Exception as e:  # noqa: BLE001 — ajoutée entre-temps par un autre fil
                if "duplicate column" not in str(e):
                    raise


def add(text: str, due: float, kind: str = "reminder", channel: str = "desk", urgent: bool = False,
        every_s: float = URGENT_EVERY_S) -> int:
    _columns()
    rid = db.x("INSERT INTO reminders(created,due,text,kind,channel,urgent,every_s,first_due) VALUES(?,?,?,?,?,?,?,?)",
               (time.time(), due, text[:500], kind, channel, int(urgent), float(every_s) if urgent else 0.0, due))
    db.audit("jarvis", "reminder_add", detail=f"n° {rid} {'URGENT ' if urgent else ''}{kind} "
                                              f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(due))} : {text[:200]}")
    return rid


def cancel(rid: int) -> bool:
    return db.x("UPDATE reminders SET status='cancelled' WHERE id=? AND status='pending'", (rid,)) == 1


def ack(rid: int) -> bool:
    """« C'est fait » : arrête définitivement les relances de ce rappel urgent (vrai s'il était actif)."""
    _columns()
    ok = db.x("UPDATE reminders SET status='done', acked=? WHERE id=? AND status='pending' AND urgent=1", (time.time(), rid)) == 1
    if ok:
        db.audit("user", "reminder_done", detail=f"n° {rid}")
    return ok


def active_urgent() -> list[dict[str, Any]]:
    """Rappels urgents non faits : ceux déjà déclenchés (relancés) d'abord, puis les plus proches."""
    _columns()
    return [dict(r) for r in db.q("SELECT * FROM reminders WHERE status='pending' AND urgent=1 ORDER BY nags DESC, fired DESC, due")]


def get(rid: int) -> dict[str, Any] | None:
    _columns()
    r = db.one("SELECT * FROM reminders WHERE id=?", (rid,))
    return dict(r) if r else None


def upcoming(limit: int = 20) -> list[dict[str, Any]]:
    _columns()
    return [dict(r) for r in db.q("SELECT id,due,text,kind,urgent,nags FROM reminders WHERE status='pending' ORDER BY due LIMIT ?",
                                  (limit,))]


def _quiet_window(ts: float) -> float | None:
    """Si `ts` tombe en heures calmes (rules.yaml), l'heure de fin de ces heures calmes ; sinon None."""
    from jarvis.daemon import notify
    from jarvis.tools import policy
    q = policy.rules().get("quiet_hours") or {}
    try:
        start, end = notify.hm(q["start"]), notify.hm(q["end"])
    except (KeyError, TypeError, ValueError):
        return None
    t = datetime.datetime.fromtimestamp(ts)
    if not notify.is_quiet(t.strftime("%H:%M"), start, end):
        return None
    eh, em = (int(x) for x in end.split(":"))
    out = t.replace(hour=eh, minute=em, second=0, microsecond=0)
    if out <= t:
        out += datetime.timedelta(days=1)
    return out.timestamp()


def next_nag(due: float, every_s: float, now: float) -> float:
    """Prochaine relance : grille de l'heure d'origine (due + k × every), créneaux manqués sautés (une seule relance de
    rattrapage), décalée à la fin des heures calmes si besoin."""
    every_s = every_s if every_s and every_s >= 60 else URGENT_EVERY_S
    nxt = due + every_s
    if nxt <= now:
        nxt += every_s * (int((now - nxt) // every_s) + 1)
    quiet_end = _quiet_window(nxt)
    return quiet_end if quiet_end is not None else nxt


def parse_when(at: str, now: datetime.datetime | None = None) -> float:
    """Date ISO (« 2026-10-07T18:30 », fuseau facultatif) ou heure seule (« 18:30 » : aujourd'hui, sinon demain) -> horodatage."""
    now = now or datetime.datetime.now()
    s = at.strip()
    m = re.fullmatch(r"(\d{1,2})[:h](\d{2})?", s)
    if m:
        d = now.replace(hour=int(m.group(1)), minute=int(m.group(2) or 0), second=0, microsecond=0)
        return (d if d > now else d + datetime.timedelta(days=1)).timestamp()
    try:
        d = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"date illisible « {at} » : format attendu 2026-10-07T18:30") from None
    return d.timestamp()


def fire_due(now: float | None = None) -> int:
    """Déclenche les rappels échus. La réservation est atomique : un seul déclenchement par échéance."""
    now = time.time() if now is None else now
    _columns()
    n = 0
    for r in db.q("SELECT * FROM reminders WHERE status='pending' AND due<=? ORDER BY due", (now,)):
        rd = dict(r)
        if rd.get("urgent"):
            nxt = next_nag(float(rd["due"]), float(rd.get("every_s") or 0), now)
            if db.x("UPDATE reminders SET due=?, nags=nags+1, fired=? WHERE id=? AND status='pending' AND due=?",
                    (nxt, now, rd["id"], rd["due"])) != 1:
                continue
            _fire_urgent(rd, now, nxt)
        else:
            if db.x("UPDATE reminders SET status='fired', fired=? WHERE id=? AND status='pending'", (now, rd["id"])) != 1:
                continue
            _fire(rd, now - float(rd["due"]))
        n += 1
    return n


def _fire_urgent(r: dict[str, Any], now: float, nxt: float) -> None:
    from jarvis.daemon.notify import notify
    k = int(r.get("nags") or 0)                      # relances déjà faites AVANT celle-ci
    text = r["text"] or "Rappel urgent."
    if k:
        text += f" (relance n° {k})"
    elif now - float(r["due"]) > LATE_S:
        text += f" (prévu à {time.strftime('%H:%M', time.localtime(r['due']))} ; Jarvis était arrêté)"
    text += f"\nProchaine relance à {time.strftime('%H:%M', time.localtime(nxt))} si ce n'est pas fait. Répondez « c'est fait »."
    notify("Rappel urgent", text, priority="high", source="scheduler", actions=[{"done_reminder": int(r["id"])}])


def _fire(r: dict[str, Any], late: float) -> None:
    from jarvis.daemon.notify import notify
    timer = r["kind"] == "timer"
    text = r["text"] or ("Le minuteur est terminé." if timer else "Rappel.")
    if timer and r["text"]:
        text = f"Minuteur terminé : {r['text']}"
    if late > LATE_S:
        text += f" (prévu à {time.strftime('%H:%M', time.localtime(r['due']))} ; Jarvis était arrêté)"
    notify("Minuteur" if timer else "Rappel", text, priority="high", source="scheduler")


def start() -> None:
    global _started
    if _started:
        return
    _started = True

    def loop() -> None:
        while True:
            try:
                fire_due()
            except Exception as e:  # noqa: BLE001 — la boucle ne doit jamais mourir
                log("rappels", type(e).__name__, str(e)[:120])
            time.sleep(2)
    threading.Thread(target=loop, daemon=True, name="jarvis-scheduler").start()
