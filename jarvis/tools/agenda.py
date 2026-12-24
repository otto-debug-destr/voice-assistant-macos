"""Agenda et courrier unifiés sur les comptes connectés (iCloud, Google, Outlook) — groupe d'outils « agenda ».

Identifiants composites « fournisseur:id » (« icloud:… », « google:… », « outlook:… »), heures de Paris. Jarvis ne déplace ni
ne supprime que les événements qu'il a créés (table agenda_created ; UID « …@jarvis » vérifié côté iCloud). Envoi de mail : L2."""
from __future__ import annotations

import concurrent.futures
import datetime
import functools
import re
import sqlite3
import time
from typing import Any, Callable, TypeVar
from zoneinfo import ZoneInfo

from jarvis import db, text
from jarvis.connectors import google, icloud, outlook
from jarvis.tools.registry import Tool, register as add_tool

T = TypeVar("T")
TZ = ZoneInfo("Europe/Paris")
CAL: dict[str, Any] = {"icloud": icloud, "google": google, "outlook": outlook}     # ordre = préférence (iCloud d'abord)
MAIL: dict[str, Any] = {"google": google, "outlook": outlook}
LABEL = {"icloud": "iCloud", "google": "Google", "outlook": "Outlook"}
MAIL_LABEL = {"google": "Gmail", "outlook": "Outlook"}
ALIASES = {"icloud": ("icloud", "apple", "agenda apple"), "google": ("google", "gmail", "google agenda"),
           "outlook": ("outlook", "microsoft", "office", "hotmail")}
JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
MOIS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre")
WORDS = {"aujourd'hui": 0, "aujourdhui": 0, "apres-demain": 2, "apres demain": 2, "demain": 1, "hier": -1}
EMAIL = re.compile(r"^[^@\s,;<>]{1,64}@[^@\s,;<>]{1,190}\.[a-z]{2,}$", re.I)
HOUR, DAY = datetime.timedelta(hours=1), datetime.timedelta(days=1)
MAX_DAYS, MAX_EVENTS = 92, 60
NO_CAL = "Aucun agenda connecté : Menu → Connecteurs (iCloud, Google ou Outlook)."
NO_MAIL = "Aucune messagerie connectée : Menu → Connecteurs (Google ou Outlook)."
NOT_MINE = "Cet événement n'a pas été créé par Jarvis : je n'y touche pas. Modifiez-le vous-même dans votre agenda."

db.register_schema("""
CREATE TABLE IF NOT EXISTS agenda_created (
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, provider TEXT NOT NULL, event_id TEXT NOT NULL, calendar TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL, start_at TEXT NOT NULL, end_at TEXT NOT NULL, all_day INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'active', UNIQUE(provider, event_id));
""")


# ─────────── dates ───────────
def _bad_date(raw: str) -> ValueError:
    return ValueError(f"date illisible : « {raw} » (attendu AAAA-MM-JJ ou AAAA-MM-JJ HH:MM)")


def parse_when(value: str) -> tuple[datetime.datetime, bool]:
    """Date souple → (date/heure à Paris, heure précisée ?). Accepte « 2026-10-13 », « 2026-10-13 14:00 », l'ISO avec ou
    sans fuseau, « 13/10/2026 14h30 », « demain 9h », « 14h »."""
    raw = str(value or "").strip()
    try:
        d = datetime.datetime.fromisoformat(raw)
        return (d.astimezone(TZ) if d.tzinfo else d.replace(tzinfo=TZ)), len(raw) > 10
    except ValueError:
        pass
    s = text.fold(raw.replace("’", "'"))
    today = datetime.datetime.now(TZ).date()
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})|(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?", s)
    word = next((w for w in WORDS if s.startswith(w)), None)
    try:
        if m and m.group(1):
            day, rest = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))), s[m.end():]
        elif m:
            y = m.group(6) or str(today.year)
            day, rest = datetime.date(int(y) + (2000 if len(y) == 2 else 0), int(m.group(5)), int(m.group(4))), s[m.end():]
        elif word:
            day, rest = today + datetime.timedelta(days=WORDS[word]), s[len(word):]
        elif re.fullmatch(r"(?:a\s+)?\d{1,2}\s*(?:h|:)\s*(?:\d{2})?", s):
            day, rest = today, s
        else:
            raise _bad_date(raw)
        t = re.search(r"(\d{1,2})\s*(?:h|:)\s*(\d{2})?", rest)
        if not t:
            return datetime.datetime.combine(day, datetime.time(), tzinfo=TZ), False
        return datetime.datetime.combine(day, datetime.time(int(t.group(1)), int(t.group(2) or 0)), tzinfo=TZ), True
    except ValueError:
        raise _bad_date(raw) from None


def _midnight(d: datetime.date) -> datetime.datetime:
    return datetime.datetime.combine(d, datetime.time(), tzinfo=TZ)


def _range(start_date: str, end_date: str) -> tuple[datetime.datetime, datetime.datetime]:
    a, _ = parse_when(start_date)
    if end_date:
        b, timed = parse_when(end_date)
        if not timed:
            b = _midnight(b.date() + DAY)                         # date de fin incluse
    else:
        b = _midnight(a.date() + DAY)
    if b <= a:
        raise ValueError("la fin de la période doit être après son début")
    if b - a > datetime.timedelta(days=MAX_DAYS):
        raise ValueError(f"période trop longue ({MAX_DAYS} jours au plus)")
    return a, b


def _end(a: datetime.datetime, timed: bool, end_iso: str, default: datetime.timedelta) -> datetime.datetime:
    b = a + default
    if end_iso:
        e, e_timed = parse_when(end_iso)
        if not timed:
            b = _midnight(e.date() + DAY)                         # journée entière : date de fin incluse
        elif e_timed:
            b = e
    if b <= a:
        raise ValueError("la fin doit être après le début")
    return b


def _day(d: datetime.date) -> str:
    s = f"{JOURS[d.weekday()]} {d.day} {MOIS[d.month - 1]}"
    return s if d.year == datetime.datetime.now(TZ).year else f"{s} {d.year}"


def _when(s: datetime.datetime, e: datetime.datetime, all_day: bool) -> str:
    s, e = s.astimezone(TZ), e.astimezone(TZ)
    if all_day:
        last = max(s.date(), (e - DAY).date())
        return _day(s.date()) + ("" if last == s.date() else f" → {_day(last)}") + ", toute la journée"
    if s.date() == e.date():
        return f"{_day(s.date())}, {s:%H:%M}–{e:%H:%M}"
    return f"{_day(s.date())} {s:%H:%M} → {_day(e.date())} {e:%H:%M}"


def _iso(d: datetime.datetime, all_day: bool, end: bool = False) -> str:
    d = d.astimezone(TZ)
    if all_day:
        return ((d - DAY) if end else d).date().isoformat()     # journée entière : dernier jour inclus
    return d.strftime("%Y-%m-%dT%H:%M")


def _span(a: datetime.datetime, b: datetime.datetime) -> str:
    if a.time() == b.time() == datetime.time():
        last = (b - DAY).date()
        return _day(a.date()) + ("" if last == a.date() else f" → {_day(last)}")
    return f"{_day(a.date())} {a:%H:%M} → {_day(b.date())} {b:%H:%M}"


# ─────────── comptes ───────────
def _connected(mods: dict[str, Any]) -> list[str]:
    return [p for p, m in mods.items() if m.connected()]


def _gather(calls: dict[str, Callable[[], T]]) -> tuple[dict[str, T], list[str]]:
    """Un appel par compte, en parallèle ; un compte en panne n'empêche pas les autres (tous en panne : exception)."""
    ok: dict[str, T] = {}
    errors: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(calls))) as ex:
        futures = {p: ex.submit(fn) for p, fn in calls.items()}
        for p, fu in futures.items():
            try:
                ok[p] = fu.result()
            except Exception as e:  # noqa: BLE001 — l'erreur d'un compte est rapportée, pas propagée
                errors.append(f"{LABEL[p]} : {e}")
    if errors and not ok:
        raise RuntimeError(" ; ".join(errors))
    return ok, errors


def _split(ident: str, mods: dict[str, Any]) -> tuple[str, str]:
    raw = str(ident or "").strip()
    prov, sep, local = raw.partition(":")
    if sep and prov.lower() in mods and local:
        prov = prov.lower()
    else:
        conn = _connected(mods)
        if len(conn) != 1 or not raw:
            raise ValueError("identifiant invalide : utilisez l'« id » renvoyé par l'outil (ex. « icloud:… »)")
        prov, local = conn[0], raw
    if not mods[prov].connected():
        raise RuntimeError(f"{LABEL[prov]} n'est pas connecté.")
    return prov, local


# ─────────── agenda ───────────
def _event(prov: str, ev: dict[str, Any], mine: bool) -> dict[str, Any]:
    out = {"id": f"{prov}:{ev['id']}", "provider": LABEL[prov], "calendar": ev.get("calendar") or LABEL[prov],
           "summary": ev["summary"], "when": _when(ev["start"], ev["end"], ev["all_day"]),
           "start": _iso(ev["start"], ev["all_day"]), "end": _iso(ev["end"], ev["all_day"], end=True)}
    if ev["all_day"]:
        out["all_day"] = True
    if ev.get("location"):
        out["location"] = ev["location"]
    if mine:
        out["created_by_jarvis"] = True
    return out


def calendar_events(start_date: str, end_date: str = "") -> dict[str, Any]:
    a, b = _range(start_date, end_date)
    provs = _connected(CAL)
    if not provs:
        raise RuntimeError(NO_CAL)
    found, errors = _gather({p: functools.partial(CAL[p].events, a, b) for p in provs})
    mine = {(r["provider"], r["event_id"]) for r in db.q("SELECT provider, event_id FROM agenda_created WHERE status='active'")}
    rows = sorted(((ev["start"], p, ev) for p, evs in found.items() for ev in evs), key=lambda r: r[0])
    out: dict[str, Any] = {"range": _span(a, b), "count": len(rows),
                           "events": [_event(p, ev, bool(ev.get("jarvis")) or (p, ev["id"]) in mine) for _, p, ev in rows[:MAX_EVENTS]]}
    if not rows:
        out["note"] = "Aucun événement sur cette période."
    if len(rows) > MAX_EVENTS:
        out["truncated"] = True
    if errors:
        out["errors"] = errors
    return out


def _target(calendar: str) -> tuple[str, str]:
    """(fournisseur, nom d'agenda) : un nom de compte (« google », « outlook »…) choisit ce compte ; sinon iCloud s'il est
    connecté (nom d'agenda tolérant), sinon le premier compte connecté."""
    provs = _connected(CAL)
    if not provs:
        raise RuntimeError(NO_CAL)
    want = text.fold(calendar).strip()
    for p in provs:
        if want in ALIASES[p]:
            return p, ""
    return provs[0], calendar


def calendar_add(summary: str, start_iso: str, end_iso: str = "", location: str = "", calendar: str = "") -> dict[str, Any]:
    title = " ".join(str(summary or "").split())[:250]
    if not title:
        raise ValueError("titre de l'événement manquant")
    a, timed = parse_when(start_iso)
    b = _end(a, timed, end_iso, HOUR if timed else DAY)
    loc = " ".join(str(location or "").split())[:250]
    prov, cal = _target(calendar)
    r = icloud.add(title, a, b, loc, cal, not timed) if prov == "icloud" else CAL[prov].add(title, a, b, loc, not timed)
    db.x("INSERT INTO agenda_created(ts,provider,event_id,calendar,summary,start_at,end_at,all_day) VALUES(?,?,?,?,?,?,?,?)",
         (time.time(), prov, r["id"], r["calendar"], title, a.isoformat(), b.isoformat(), int(not timed)))
    ev = {"id": r["id"], "summary": title, "start": a, "end": b, "all_day": not timed, "location": loc, "calendar": r["calendar"]}
    return {**_event(prov, ev, True), "note": "Créé par Jarvis : annulable avec calendar_delete."}


def _owned(event_id: str) -> tuple[str, str, sqlite3.Row | None]:
    prov, local = _split(event_id, CAL)
    row = db.one("SELECT * FROM agenda_created WHERE provider=? AND event_id=? AND status='active'", (prov, local))
    if row is None and prov != "icloud":                          # iCloud : le connecteur vérifie l'UID « @jarvis » lui-même
        raise PermissionError(NOT_MINE)
    return prov, local, row


def calendar_move(event_id: str, start_iso: str, end_iso: str = "") -> dict[str, Any]:
    prov, local, row = _owned(event_id)
    a, timed = parse_when(start_iso)
    dur = HOUR if timed else DAY
    if row is not None and bool(row["all_day"]) != timed:
        dur = datetime.datetime.fromisoformat(row["end_at"]) - datetime.datetime.fromisoformat(row["start_at"])
    b = _end(a, timed, end_iso, dur)
    r = CAL[prov].move(local, a, b, not timed)
    if row is not None:
        db.x("UPDATE agenda_created SET start_at=?, end_at=?, all_day=? WHERE id=?", (a.isoformat(), b.isoformat(), int(not timed), row["id"]))
    ev = {"id": local, "summary": row["summary"] if row is not None else r.get("summary", ""), "start": a, "end": b,
          "all_day": not timed, "calendar": row["calendar"] if row is not None else ""}
    return {**_event(prov, ev, True), "moved": True}


def calendar_delete(event_id: str) -> dict[str, Any]:
    prov, local, row = _owned(event_id)
    r = CAL[prov].delete(local)
    if row is not None:
        db.x("UPDATE agenda_created SET status='deleted' WHERE id=?", (row["id"],))
    return {"deleted": True, "id": f"{prov}:{local}", "summary": row["summary"] if row is not None else r.get("summary", "")}


def calendar_recent_created() -> dict[str, Any]:
    evs = []
    for r in db.q("SELECT * FROM agenda_created WHERE status='active' ORDER BY id DESC LIMIT 5"):
        ev = {"id": r["event_id"], "summary": r["summary"], "start": datetime.datetime.fromisoformat(r["start_at"]),
              "end": datetime.datetime.fromisoformat(r["end_at"]), "all_day": bool(r["all_day"]), "calendar": r["calendar"]}
        evs.append({**_event(r["provider"], ev, False), "created": datetime.datetime.fromtimestamp(r["ts"], TZ).strftime("%Y-%m-%d %H:%M")})
    return {"events": evs} if evs else {"events": [], "note": "Aucun événement créé par Jarvis."}


# ─────────── courrier ───────────
def _mail(prov: str, m: dict[str, Any]) -> dict[str, Any]:
    d = m.get("date")
    out = {"id": f"{prov}:{m['id']}", "account": MAIL_LABEL[prov], "from": m.get("from", ""), "subject": m.get("subject", ""),
           "date": d.astimezone(TZ).strftime("%Y-%m-%d %H:%M") if d else ""}
    out.update({k: m[k] for k in ("to", "snippet", "body") if m.get(k)})
    return out


def _mail_list(fetch: Callable[[Any], list[dict[str, Any]]], n: int) -> dict[str, Any]:
    provs = _connected(MAIL)
    if not provs:
        raise RuntimeError(NO_MAIL)
    found, errors = _gather({p: functools.partial(fetch, MAIL[p]) for p in provs})
    old = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    items = sorted(((m.get("date") or old, p, m) for p, ms in found.items() for m in ms), key=lambda r: r[0], reverse=True)
    out: dict[str, Any] = {"count": len(items), "mails": [_mail(p, m) for _, p, m in items[:n]]}
    if errors:
        out["errors"] = errors
    return out


def mail_unread(max: int = 10) -> dict[str, Any]:  # noqa: A002 — nom imposé par le contrat
    n = min(int(max or 10), 20) if int(max or 10) > 0 else 10
    return _mail_list(lambda mod: list(mod.unread(n)), n)


def mail_search(query: str) -> dict[str, Any]:
    q = " ".join(str(query or "").split())
    if not q:
        raise ValueError("recherche vide")
    return _mail_list(lambda mod: list(mod.search(q, 10)), 10)


def mail_read(id: str) -> dict[str, Any]:  # noqa: A002 — nom imposé par le contrat
    prov, local = _split(id, MAIL)
    return _mail(prov, MAIL[prov].read(local))


def _recipients(to: str) -> list[str]:
    addrs = [a.strip() for a in re.split(r"[,;]", str(to or "")) if a.strip()]
    bad = [a for a in addrs if not EMAIL.match(a)]
    if not addrs or bad or len(addrs) > 10:
        raise ValueError(f"adresse e-mail invalide : {', '.join(bad) or str(to or '(vide)')}")
    return addrs


def _subject(s: Any) -> str:
    return " ".join(str(s or "").split())[:250]


def _sender() -> str:
    """Compte d'envoi : Gmail s'il est connecté, sinon Outlook."""
    provs = _connected(MAIL)
    if not provs:
        raise RuntimeError(NO_MAIL)
    return provs[0]


def mail_draft(to: str, subject: str, body: str) -> dict[str, Any]:
    prov = _sender()
    r = MAIL[prov].draft(_recipients(to), _subject(subject), str(body or ""))
    return {"draft_id": f"{prov}:{r['id']}", "account": MAIL_LABEL[prov], "note": "Brouillon créé, non envoyé."}


def mail_send(to: str, subject: str, body: str) -> dict[str, Any]:
    prov = _sender()
    rcpt = _recipients(to)
    MAIL[prov].send(rcpt, _subject(subject), str(body or ""))
    return {"sent": True, "account": MAIL_LABEL[prov], "to": ", ".join(rcpt), "subject": _subject(subject)}


def send_preview(a: dict[str, Any]) -> str:
    """Aperçu EXACT de ce qui partira (compte, destinataires, objet, corps)."""
    try:
        acct = MAIL_LABEL[_sender()]
    except RuntimeError:
        acct = "(aucun compte connecté)"
    try:
        to = ", ".join(_recipients(a.get("to", "")))
    except ValueError:
        to = str(a.get("to", ""))
    return f"Envoyer un mail depuis {acct}\nÀ : {to}\nObjet : {_subject(a.get('subject'))}\n\n{str(a.get('body') or '')}"


# ─────────── enregistrement ───────────
def _obj(required: list[str], **props: str) -> dict[str, Any]:
    return {"type": "object", "required": required,
            "properties": {k: ({"type": "integer"} if d == "int" else {"type": "string", "description": d} if d else {"type": "string"})
                           for k, d in props.items()}}


def register() -> None:
    def cal_ok() -> bool:
        return bool(_connected(CAL))

    def mail_ok() -> bool:
        return bool(_connected(MAIL))

    date = "AAAA-MM-JJ ou AAAA-MM-JJ HH:MM (heure de Paris)"
    common: dict[str, Any] = {"group": "agenda", "cost": "gratuit"}
    for t in (
        Tool("calendar_events", "Événements de tous les agendas connectés sur une période (sans fin : la journée de début).",
             _obj(["start_date"], start_date=date, end_date="fin incluse, facultative"), "L0", calendar_events,
             reads_untrusted=True, available=cal_ok, **common),
        Tool("calendar_add", "Ajoute un événement. Fin par défaut : début + 1 h ; date sans heure : journée entière. "
             "Agenda facultatif (ex. « Travail ») ; iCloud par défaut.",
             _obj(["summary", "start_iso"], summary="", start_iso=date, end_iso=date, location="", calendar=""), "L1", calendar_add,
             available=cal_ok, **common),
        Tool("calendar_move", "Déplace un événement CRÉÉ PAR JARVIS (id de calendar_recent_created ou calendar_events) ; "
             "sans fin, la durée est conservée.", _obj(["event_id", "start_iso"], event_id="", start_iso=date, end_iso=date), "L1",
             calendar_move, destructive=True, available=cal_ok, **common),
        Tool("calendar_delete", "Supprime un événement CRÉÉ PAR JARVIS (annuler son propre ajout) ; refusé pour les autres.",
             _obj(["event_id"], event_id=""), "L1", calendar_delete, destructive=True, available=cal_ok, **common),
        Tool("calendar_recent_created", "Derniers événements créés par Jarvis (pour « supprime celui que tu viens de créer »).",
             _obj([]), "L0", calendar_recent_created, available=cal_ok, **common),
        Tool("mail_unread", "Mails non lus (Gmail / Outlook connectés), les plus récents d'abord.", _obj([], max="int"), "L0",
             mail_unread, reads_untrusted=True, available=mail_ok, **common),
        Tool("mail_search", "Cherche des mails (mots-clés ; syntaxe Gmail acceptée).", _obj(["query"], query=""), "L0", mail_search,
             reads_untrusted=True, available=mail_ok, **common),
        Tool("mail_read", "Lit un mail (id renvoyé par mail_unread ou mail_search).", _obj(["id"], id=""), "L0", mail_read,
             reads_untrusted=True, available=mail_ok, **common),
        Tool("mail_draft", "Crée un brouillon (n'envoie rien).", _obj(["to", "subject", "body"], to="adresse(s) e-mail", subject="",
             body=""), "L1", mail_draft, available=mail_ok, **common),
        Tool("mail_send", "ENVOIE un mail, après votre accord explicite (aperçu exact).",
             _obj(["to", "subject", "body"], to="adresse(s) e-mail", subject="", body=""), "L2", mail_send, reversible=False,
             preview=send_preview, daily_cap=20, available=mail_ok, **common),
    ):
        add_tool(t)
