"""Compte Google : OAuth (code + PKCE + state), puis Gmail et Google Agenda (agenda principal) en REST direct.

Le jeton est rangé au Trousseau (entrée « google_token » ; un ancien fichier google_token.json est migré). L'envoi d'un mail
n'est exposé qu'à travers l'outil L2 `mail_send` (aperçu exact + accord de l'utilisateur)."""
from __future__ import annotations

import base64
import concurrent.futures
import datetime
import hashlib
import json
import secrets as pysecrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from typing import Any
from zoneinfo import ZoneInfo

from jarvis import config, paths, secrets

TOKENS = secrets.TokenBox("google_token", paths.ROOT / "google_token.json")
REDIRECT = "http://localhost:4700/oauth/callback"
SCOPES = ["https://www.googleapis.com/auth/calendar.events", "https://www.googleapis.com/auth/gmail.readonly",
          "https://www.googleapis.com/auth/gmail.compose"]
TOKEN_URL = "https://oauth2.googleapis.com/token"
GM = "https://gmail.googleapis.com/gmail/v1/users/me"
GC = "https://www.googleapis.com/calendar/v3/calendars/primary"
TZ = ZoneInfo("Europe/Paris")
_pending: dict[str, tuple[str, float]] = {}             # state -> (vérificateur PKCE, expiration)
_lock = threading.Lock()
_tok_lock = threading.Lock()


class GoogleError(Exception):
    pass


def _creds() -> dict[str, Any]:
    return dict(config.get().get("google") or {})


def configured() -> bool:
    g = _creds()
    return config.key_ok(g.get("client_id")) and config.key_ok(g.get("client_secret"))


def connected() -> bool:
    return configured() and TOKENS.exists()


def disconnect() -> None:
    TOKENS.clear()


# ─────────── OAuth ───────────
def auth_url() -> str:
    if not configured():
        raise GoogleError("Identifiants Google absents : Connecteurs → Google.")
    verifier, state = pysecrets.token_urlsafe(64), pysecrets.token_urlsafe(24)
    with _lock:
        _pending.clear()
        _pending[state] = (verifier, time.time() + 600)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = urllib.parse.urlencode({"client_id": _creds()["client_id"], "redirect_uri": REDIRECT, "response_type": "code",
                                "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent", "state": state,
                                "code_challenge": challenge, "code_challenge_method": "S256"})
    return "https://accounts.google.com/o/oauth2/v2/auth?" + q


def _post_form(url: str, data: dict[str, str]) -> dict[str, Any]:
    req = urllib.request.Request(url, urllib.parse.urlencode(data).encode(), {"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            out: dict[str, Any] = json.load(r)
            return out
    except urllib.error.HTTPError as e:
        raise GoogleError(f"OAuth Google {e.code} : {e.read()[:200].decode('utf-8', 'replace')}") from None
    except urllib.error.URLError as e:
        raise GoogleError(f"Google injoignable : {e.reason}") from None


def handle_callback(params: dict[str, list[str]]) -> None:
    """Vérifie le state, échange le code (PKCE) et range le jeton au Trousseau (jamais dans le navigateur)."""
    with _lock:
        item = _pending.pop((params.get("state") or [""])[0], None)
    if not item or item[1] < time.time():
        raise GoogleError("state invalide ou expiré : recommencez la connexion.")
    g = _creds()
    tok = _post_form(TOKEN_URL, {"code": (params.get("code") or [""])[0], "client_id": g["client_id"],
                                 "client_secret": g["client_secret"], "redirect_uri": REDIRECT,
                                 "grant_type": "authorization_code", "code_verifier": item[0]})
    if "refresh_token" not in tok:
        raise GoogleError("pas de refresh_token reçu : révoquez l'accès dans votre compte Google puis reconnectez.")
    TOKENS.save({"refresh_token": tok["refresh_token"], "access_token": tok.get("access_token"),
                 "expires_at": time.time() + tok.get("expires_in", 3000) - 60})


def _access_token() -> str:
    with _tok_lock:
        t = TOKENS.load()
        if not t:
            raise GoogleError("Google non connecté : Connecteurs → Google → Connecter.")
        if t.get("access_token") and t.get("expires_at", 0) > time.time():
            return str(t["access_token"])
        g = _creds()
        r = _post_form(TOKEN_URL, {"client_id": g["client_id"], "client_secret": g["client_secret"],
                                   "refresh_token": t["refresh_token"], "grant_type": "refresh_token"})
        t.update(access_token=r["access_token"], expires_at=time.time() + r.get("expires_in", 3000) - 60)
        TOKENS.save(t)
        return str(t["access_token"])


def _api(method: str, url: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None,
                                 {"Authorization": "Bearer " + _access_token(), "Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            out: dict[str, Any] = json.loads(raw) if raw else {}
            return out
    except urllib.error.HTTPError as e:
        raise GoogleError(f"Google {e.code} : {e.read()[:200].decode('utf-8', 'replace')}") from None
    except urllib.error.URLError as e:
        raise GoogleError(f"Google injoignable : {e.reason}") from None


def whoami() -> str:
    return str(_api("GET", f"{GM}/profile").get("emailAddress", "?"))


# ─────────── Gmail ───────────
def _hdr(msg: dict[str, Any], name: str) -> str:
    for h in (msg.get("payload") or {}).get("headers", []):
        if h.get("name", "").lower() == name.lower():
            return str(h.get("value", ""))
    return ""


def _date(msg: dict[str, Any]) -> datetime.datetime | None:
    ms = msg.get("internalDate")
    return datetime.datetime.fromtimestamp(int(ms) / 1000, datetime.timezone.utc) if ms else None


def _summary(mid: str) -> dict[str, Any]:
    m = _api("GET", f"{GM}/messages/{urllib.parse.quote(mid, safe='')}?format=metadata&metadataHeaders=From&metadataHeaders=Subject")
    return {"id": mid, "from": _hdr(m, "From"), "subject": _hdr(m, "Subject"), "date": _date(m), "snippet": m.get("snippet", "")}


def search(query: str, max_results: int = 10) -> list[dict[str, Any]]:
    """Mails correspondant à une recherche (syntaxe Gmail) : {id, from, subject, date, snippet}."""
    r = _api("GET", f"{GM}/messages?" + urllib.parse.urlencode({"q": query, "maxResults": max(1, min(int(max_results), 20))}))
    ids = [m["id"] for m in r.get("messages", [])]
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        return list(ex.map(_summary, ids))


def unread(max_results: int = 10) -> list[dict[str, Any]]:
    return search("is:unread category:primary", max_results)


def _body(p: dict[str, Any]) -> str:
    if str(p.get("mimeType", "")).startswith("text/plain") and (p.get("body") or {}).get("data"):
        return base64.urlsafe_b64decode(p["body"]["data"] + "==").decode("utf-8", "replace")
    for sp in p.get("parts") or []:
        b = _body(sp)
        if b:
            return b
    return ""


def read(message_id: str) -> dict[str, Any]:
    m = _api("GET", f"{GM}/messages/{urllib.parse.quote(message_id, safe='')}?format=full")
    return {"id": message_id, "from": _hdr(m, "From"), "to": _hdr(m, "To"), "subject": _hdr(m, "Subject"), "date": _date(m),
            "body": _body(m.get("payload") or {})[:4000]}


def _raw(to: list[str], subject: str, body: str) -> str:
    msg = EmailMessage()
    msg["To"], msg["Subject"] = ", ".join(to), subject
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


def draft(to: list[str], subject: str, body: str) -> dict[str, Any]:
    d = _api("POST", f"{GM}/drafts", {"message": {"raw": _raw(to, subject, body)}})
    return {"id": str(d.get("id", ""))}


def send(to: list[str], subject: str, body: str) -> dict[str, Any]:
    """ENVOI réel : appelé uniquement par l'outil L2 mail_send, après accord."""
    m = _api("POST", f"{GM}/messages/send", {"raw": _raw(to, subject, body)})
    return {"id": str(m.get("id", ""))}


# ─────────── Google Agenda ───────────
def _when(x: dict[str, Any]) -> tuple[datetime.datetime, bool]:
    if x.get("dateTime"):
        return datetime.datetime.fromisoformat(str(x["dateTime"]).replace("Z", "+00:00")), False
    return datetime.datetime.fromisoformat(str(x["date"])).replace(tzinfo=TZ), True


def _slot(d: datetime.datetime, all_day: bool) -> dict[str, str]:
    return {"date": d.astimezone(TZ).date().isoformat()} if all_day else {"dateTime": d.isoformat(), "timeZone": "Europe/Paris"}


def events(start: datetime.datetime, end: datetime.datetime) -> list[dict[str, Any]]:
    q = urllib.parse.urlencode({"timeMin": start.isoformat(), "timeMax": end.isoformat(), "singleEvents": "true",
                                "orderBy": "startTime", "maxResults": 100})
    out = []
    for e in _api("GET", f"{GC}/events?{q}").get("items", []):
        if e.get("status") == "cancelled" or "start" not in e:
            continue
        s, all_day = _when(e["start"])
        out.append({"id": e["id"], "summary": e.get("summary", "(sans titre)"), "start": s, "end": _when(e["end"])[0],
                    "all_day": all_day, "location": e.get("location", ""), "calendar": "Google"})
    return out


def add(summary: str, start: datetime.datetime, end: datetime.datetime, location: str = "", all_day: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {"summary": summary, "start": _slot(start, all_day), "end": _slot(end, all_day)}
    if location:
        body["location"] = location
    e = _api("POST", f"{GC}/events", body)
    return {"id": str(e.get("id", "")), "calendar": "Google"}


def move(event_id: str, start: datetime.datetime, end: datetime.datetime, all_day: bool = False) -> dict[str, Any]:
    _api("PATCH", f"{GC}/events/{urllib.parse.quote(event_id, safe='')}", {"start": _slot(start, all_day), "end": _slot(end, all_day)})
    return {"id": event_id}


def delete(event_id: str) -> dict[str, Any]:
    _api("DELETE", f"{GC}/events/{urllib.parse.quote(event_id, safe='')}")
    return {"id": event_id}
