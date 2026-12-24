"""Agenda Apple (iCloud) en CalDAV, sans dépendance : découvrir les agendas, lire, ajouter, déplacer, supprimer.

Connexion : identifiant Apple + « mot de passe pour app » (account.apple.com → Connexion et sécurité → Mots de passe pour
app), rangé au Trousseau (entrée « icloud.app_password »), jamais renvoyé au navigateur. Un événement créé par Jarvis porte
un UID « …@jarvis » : seuls ceux-là peuvent être déplacés ou supprimés."""
from __future__ import annotations

import base64
import concurrent.futures
import datetime
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from typing import Any
from zoneinfo import ZoneInfo

from jarvis import config, text

ROOT_URL = "https://caldav.icloud.com/"
NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav", "cs": "http://calendarserver.org/ns/", "ic": "http://apple.com/ns/ical/"}
APP_PW = re.compile(r"^[a-z]{4}-[a-z]{4}-[a-z]{4}-[a-z]{4}$")
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[a-z]{2,}$", re.I)
TZ = ZoneInfo("Europe/Paris")              # heures « flottantes » et journées entières : fuseau de l'utilisateur
JARVIS_UID = "@jarvis"
CACHE_S = 6 * 3600
DEFAULT_NAMES = ("personnel", "perso", "calendrier", "calendar", "domicile", "home")
NOT_MINE = "Cet événement n'a pas été créé par Jarvis : je n'y touche pas. Modifiez-le vous-même dans l'app Calendrier."
_cache: dict[str, Any] = {}
_lock = threading.Lock()


class ICloudError(Exception):
    pass


def account(acct: dict[str, Any] | None = None) -> dict[str, Any]:
    """Section « icloud » de la config, ou celle fournie (test de valeurs saisies, non enregistrées)."""
    return acct if acct is not None else dict(config.get().get("icloud") or {})


def configured(acct: dict[str, Any] | None = None) -> bool:
    a = account(acct)
    return bool(EMAIL.match(str(a.get("apple_id", "")))) and config.key_ok(a.get("app_password"))


def connected() -> bool:
    return configured()


def reset() -> None:
    with _lock:
        _cache.clear()


# ─────────── HTTP (WebDAV) ───────────
def _safe(url: str) -> str:
    u = urllib.parse.urlparse(url)
    host = u.hostname or ""
    if u.scheme != "https" or not (host == "caldav.icloud.com" or host.endswith(".icloud.com")):
        raise ICloudError(f"adresse hors iCloud refusée : {host}")
    return url


def _req(method: str, url: str, body: str | None = None, headers: dict[str, str] | None = None, depth: str | None = None,
         acct: dict[str, Any] | None = None) -> tuple[int, dict[str, str], str]:
    a = account(acct)
    auth = base64.b64encode(f"{a.get('apple_id', '')}:{a.get('app_password', '')}".encode()).decode()
    h = {"Authorization": "Basic " + auth, "User-Agent": "Jarvis/3 (CalDAV)", **(headers or {})}
    if depth is not None:
        h["Depth"] = depth
    if body is not None and "Content-Type" not in h:
        h["Content-Type"] = "application/xml; charset=utf-8"
    for _ in range(4):                 # WebDAV : redirections suivies à la main (urllib ne le fait pas pour PROPFIND)
        req = urllib.request.Request(_safe(url), body.encode() if body is not None else None, h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 307, 308) and e.headers.get("Location"):
                url = urllib.parse.urljoin(url, e.headers["Location"])
                continue
            if e.code == 401:
                raise ICloudError("iCloud refuse la connexion : vérifiez l'identifiant Apple et le mot de passe POUR APP "
                                  "(pas votre mot de passe Apple).") from None
            raise ICloudError(f"iCloud {e.code} : {e.read()[:200].decode('utf-8', 'replace')}") from None
        except urllib.error.URLError as e:
            raise ICloudError(f"iCloud injoignable : {e.reason}") from None
    raise ICloudError("iCloud : trop de redirections")


def _xml(t: str) -> ET.Element:
    try:
        return ET.fromstring(t)
    except ET.ParseError as e:
        raise ICloudError(f"réponse iCloud illisible : {e}") from None


def _href(el: ET.Element | None) -> str:
    h = el.find("d:href", NS) if el is not None else None
    return (h.text or "").strip() if h is not None else ""


# ─────────── découverte : principal → dossier des agendas → agendas ───────────
def discover(acct: dict[str, Any] | None = None, force: bool = False) -> dict[str, Any]:
    key = str(account(acct).get("apple_id", ""))
    with _lock:
        if not force and _cache.get("key") == key and time.time() - _cache.get("at", 0) < CACHE_S:
            return dict(_cache)
    pf = '<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>'
    _, _, t = _req("PROPFIND", ROOT_URL, pf, depth="0", acct=acct)
    princ = _href(_xml(t).find(".//d:current-user-principal", NS))
    if not princ:
        raise ICloudError("principal iCloud introuvable")
    hs = ('<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop>'
          '<c:calendar-home-set/></d:prop></d:propfind>')
    _, _, t = _req("PROPFIND", urllib.parse.urljoin(ROOT_URL, princ), hs, depth="0", acct=acct)
    home = _href(_xml(t).find(".//c:calendar-home-set", NS))
    if not home:
        raise ICloudError("dossier des agendas introuvable")
    home = urllib.parse.urljoin(ROOT_URL, home)
    ls = ('<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><d:displayname/>'
          '<d:resourcetype/><c:supported-calendar-component-set/></d:prop></d:propfind>')
    _, _, t = _req("PROPFIND", home, ls, depth="1", acct=acct)
    cals = []
    for resp in _xml(t).findall("d:response", NS):
        rt = resp.find(".//d:resourcetype", NS)
        if rt is None or rt.find("c:calendar", NS) is None:
            continue
        comps = [c.get("name") for c in resp.findall(".//c:supported-calendar-component-set/c:comp", NS)]
        if comps and "VEVENT" not in comps:
            continue                                               # listes de rappels : pas des agendas
        name = (resp.findtext(".//d:displayname", default="", namespaces=NS) or "").strip()
        cals.append({"name": name or "(sans nom)", "url": urllib.parse.urljoin(home, _href(resp))})
    if not cals:
        raise ICloudError("aucun agenda trouvé sur ce compte iCloud")
    with _lock:
        _cache.clear()
        _cache.update(key=key, at=time.time(), home=home, calendars=cals)
        return dict(_cache)


def find_calendar(name: str = "") -> dict[str, Any]:
    """Agenda par nom, avec tolérance (« muscu » → « Debut muscu », « perso » → « Personnel ») ; sans nom : celui de la
    config, sinon « Personnel »/« Calendrier », sinon le premier."""
    cals: list[dict[str, Any]] = discover()["calendars"]
    want = text.fold(name or str(account().get("calendar") or "")).strip()
    folded = [(text.fold(c["name"]), c) for c in cals]
    if not want:
        return next((dict(c) for n, c in folded if n in DEFAULT_NAMES), dict(cals[0]))
    tests = (lambda n: n == want, lambda n: n.startswith(want) or want.startswith(n), lambda n: want in n or n in want,
             lambda n: bool(set(text.tokens(n)) & set(text.tokens(want))))
    for ok in tests:
        hit = next((c for n, c in folded if ok(n)), None)
        if hit is not None:
            return dict(hit)
    raise ICloudError(f"agenda « {name} » introuvable ; agendas iCloud : {', '.join(c['name'] for c in cals)}")


def _rel(url: str) -> str:
    """Identifiant court : chemin de l'événement relatif au dossier des agendas."""
    home = urllib.parse.urlparse(str(discover()["home"])).path
    path = urllib.parse.urlparse(url).path
    return path[len(home):] if path.startswith(home) else path


def _own(event_id: str) -> str:
    home = str(discover()["home"])
    url = urllib.parse.urljoin(home, event_id)
    if not url.startswith(home) or ".." in event_id or "%2e" in event_id.lower():
        raise ICloudError("événement hors de votre agenda iCloud")
    return url


# ─────────── iCalendar ───────────
def _unfold(ics: str) -> list[str]:
    out: list[str] = []
    for line in ics.replace("\r\n", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        elif line:
            out.append(line)
    return out


def _unescape(v: str) -> str:
    return v.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def _escape(v: str) -> str:
    return v.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _dt(value: str, params: dict[str, str]) -> tuple[datetime.datetime, bool]:
    """(date/heure avec fuseau, journée entière ?)"""
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
        return datetime.datetime.strptime(value[:8], "%Y%m%d").replace(tzinfo=TZ), True
    if value.endswith("Z"):
        return datetime.datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc), False
    tz: datetime.tzinfo = TZ
    if params.get("TZID"):
        try:
            tz = ZoneInfo(params["TZID"].strip('"'))
        except (KeyError, ValueError):                             # fuseau inconnu (ex. noms Windows) : celui de l'utilisateur
            pass
    return datetime.datetime.strptime(value[:15], "%Y%m%dT%H%M%S").replace(tzinfo=tz), False


_DURATION = re.compile(r"^P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def _duration(v: str, all_day: bool) -> datetime.timedelta:
    m = _DURATION.match(v)
    if not m or not any(m.groups()):
        return datetime.timedelta(days=1) if all_day else datetime.timedelta(hours=1)
    w, d, h, mi, s = (int(x or 0) for x in m.groups())
    return datetime.timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)


def parse_events(ics: str, event_id: str = "") -> list[dict[str, Any]]:
    """Événements d'un objet iCalendar : {id, uid, summary, start, end (datetime avec fuseau), all_day, location,
    recurring, jarvis}. Les alarmes imbriquées sont ignorées."""
    evs: list[dict[str, Any]] = []
    cur: dict[str, tuple[str, dict[str, str]]] | None = None
    depth = 0
    for line in _unfold(ics):
        if line == "BEGIN:VEVENT":
            cur, depth = {}, 1
            continue
        if cur is None:
            continue
        if line.startswith("BEGIN:"):
            depth += 1
            continue
        if line == "END:VEVENT":
            if "DTSTART" in cur:
                s, all_day = _dt(*cur["DTSTART"])
                e = _dt(*cur["DTEND"])[0] if "DTEND" in cur else s + _duration((cur.get("DURATION") or ("", {}))[0], all_day)
                uid = (cur.get("UID") or ("", {}))[0]
                evs.append({"id": event_id, "uid": uid, "summary": _unescape((cur.get("SUMMARY") or ("(sans titre)", {}))[0]),
                            "start": s, "end": e, "all_day": all_day, "location": _unescape((cur.get("LOCATION") or ("", {}))[0]),
                            "recurring": "RRULE" in cur or "RECURRENCE-ID" in cur, "jarvis": uid.endswith(JARVIS_UID)})
            cur = None
            continue
        if line.startswith("END:"):
            depth -= 1
            continue
        if depth != 1 or ":" not in line:
            continue
        head, value = line.split(":", 1)
        name, *ps = head.split(";")
        cur.setdefault(name.upper(), (value, dict(p.split("=", 1) for p in ps if "=" in p)))
    return evs


def _utc(d: datetime.datetime) -> str:
    return d.astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _when_lines(start: datetime.datetime, end: datetime.datetime, all_day: bool) -> list[str]:
    if all_day:
        return [f"DTSTART;VALUE=DATE:{start.astimezone(TZ):%Y%m%d}", f"DTEND;VALUE=DATE:{end.astimezone(TZ):%Y%m%d}"]
    return [f"DTSTART:{_utc(start)}", f"DTEND:{_utc(end)}"]


def make_ics(uid: str, summary: str, start: datetime.datetime, end: datetime.datetime, location: str = "",
             all_day: bool = False) -> str:
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Jarvis//FR", "BEGIN:VEVENT", f"UID:{uid}",
             f"DTSTAMP:{_utc(datetime.datetime.now(datetime.timezone.utc))}", *_when_lines(start, end, all_day),
             f"SUMMARY:{_escape(summary[:250])}"]
    if location:
        lines.append(f"LOCATION:{_escape(location[:250])}")
    return "\r\n".join(lines + ["END:VEVENT", "END:VCALENDAR", ""])


# ─────────── opérations ───────────
def events(start: datetime.datetime, end: datetime.datetime) -> list[dict[str, Any]]:
    """Événements de tous les agendas iCloud qui chevauchent [start, end[, récurrences développées par le serveur."""
    cals: list[dict[str, Any]] = discover()["calendars"]
    a, b = _utc(start), _utc(end)
    query = (f'<?xml version="1.0"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop>'
             f'<d:getetag/><c:calendar-data><c:expand start="{a}" end="{b}"/></c:calendar-data></d:prop><c:filter>'
             f'<c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT"><c:time-range start="{a}" end="{b}"/>'
             f'</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>')

    def one(cal: dict[str, Any]) -> list[dict[str, Any]]:
        _, _, t = _req("REPORT", cal["url"], query, depth="1")
        out = []
        for resp in _xml(t).findall("d:response", NS):
            data = resp.findtext(".//c:calendar-data", default="", namespaces=NS) or ""
            for ev in parse_events(data, _rel(urllib.parse.urljoin(cal["url"], _href(resp)))):
                ev["calendar"] = cal["name"]
                out.append(ev)
        return out

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(cals))) as ex:
        found = [e for chunk in ex.map(one, cals) for e in chunk]
    return sorted((e for e in found if e["start"] < end and e["end"] > start), key=lambda e: e["start"])


def add(summary: str, start: datetime.datetime, end: datetime.datetime, location: str = "", calendar: str = "",
        all_day: bool = False) -> dict[str, Any]:
    cal = find_calendar(calendar)
    uid = f"{uuid.uuid4()}{JARVIS_UID}"
    url = cal["url"].rstrip("/") + "/" + uid.replace("@", "-") + ".ics"
    _req("PUT", url, make_ics(uid, summary, start, end, location, all_day),
         {"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"})
    return {"id": _rel(url), "calendar": cal["name"]}


def _fetch_mine(event_id: str) -> tuple[str, str, list[str]]:
    """(url, etag, lignes) d'un événement créé par Jarvis ; PermissionError sinon."""
    url = _own(event_id)
    _, h, ics = _req("GET", url)
    lines = _unfold(ics)
    uid = next((ln.split(":", 1)[1] for ln in lines if ln.startswith("UID:")), "")
    if not uid.endswith(JARVIS_UID):
        raise PermissionError(NOT_MINE)
    return url, h.get("etag", ""), lines


def move(event_id: str, start: datetime.datetime, end: datetime.datetime, all_day: bool = False) -> dict[str, Any]:
    url, etag, lines = _fetch_mine(event_id)
    out, in_ev, seen = [], False, 0
    for line in lines:
        if line == "BEGIN:VEVENT":
            seen += 1
            in_ev = seen == 1
        elif line == "END:VEVENT":
            in_ev = False
        if in_ev and re.match(r"^(DTSTART|DTEND|DURATION)[;:]", line):
            if line.startswith("DTSTART"):
                out += _when_lines(start, end, all_day)
            continue
        out.append(line)
    _req("PUT", url, "\r\n".join(out) + "\r\n", {"Content-Type": "text/calendar; charset=utf-8", **({"If-Match": etag} if etag else {})})
    return {"id": event_id, "summary": _summary(lines)}


def _summary(lines: list[str]) -> str:
    return next((_unescape(ln.split(":", 1)[1]) for ln in lines if ln.startswith("SUMMARY")), "")


def delete(event_id: str) -> dict[str, Any]:
    url, etag, lines = _fetch_mine(event_id)
    _req("DELETE", url, headers={"If-Match": etag} if etag else None)
    return {"id": event_id, "summary": _summary(lines)}


def whoami(acct: dict[str, Any] | None = None) -> str:
    d = discover(acct, force=True)
    return f"{len(d['calendars'])} agenda(s) : " + ", ".join(c["name"] for c in d["calendars"])
