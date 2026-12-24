"""Compte Outlook / Microsoft 365 : OAuth (code + PKCE + state, client public sans secret), puis Microsoft Graph en REST direct.

Le jeton est rangé au Trousseau (entrée « outlook_token » ; un ancien fichier outlook_token.json est migré). L'envoi d'un
mail n'est exposé qu'à travers l'outil L2 `mail_send` (aperçu exact + accord de l'utilisateur)."""
from __future__ import annotations

import base64
import datetime
import hashlib
import json
import re
import secrets as pysecrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any
from zoneinfo import ZoneInfo

from jarvis import config, paths, secrets

TOKENS = secrets.TokenBox("outlook_token", paths.ROOT / "outlook_token.json")
REDIRECT = "http://localhost:4700/oauth/ms_callback"
SCOPES = ["offline_access", "User.Read", "Mail.Read", "Mail.ReadWrite", "Mail.Send", "Calendars.ReadWrite"]
AUTH = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
TOKEN_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
GRAPH = "https://graph.microsoft.com/v1.0"
GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
TZ_NAME = "Europe/Paris"
TZ = ZoneInfo(TZ_NAME)
SEL = "id,subject,from,receivedDateTime,bodyPreview,isRead"
_pending: dict[str, tuple[str, float]] = {}
_lock = threading.Lock()
_tok_lock = threading.Lock()


class OutlookError(Exception):
    pass


def _client_id() -> str:
    return str((config.get().get("outlook") or {}).get("client_id", ""))


def configured() -> bool:
    cid = _client_id()
    return config.key_ok(cid) and bool(GUID.match(cid))


def connected() -> bool:
    return configured() and TOKENS.exists()


def disconnect() -> None:
    TOKENS.clear()


# ─────────── OAuth ───────────
def auth_url() -> str:
    if not configured():
        raise OutlookError("Identifiant d'application Microsoft absent ou invalide : Connecteurs → Outlook.")
    verifier, state = pysecrets.token_urlsafe(64), pysecrets.token_urlsafe(24)
    with _lock:
        _pending.clear()
        _pending[state] = (verifier, time.time() + 600)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = urllib.parse.urlencode({"client_id": _client_id(), "response_type": "code", "redirect_uri": REDIRECT,
                                "response_mode": "query", "scope": " ".join(SCOPES), "state": state,
                                "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account"})
    return AUTH + "?" + q


def _post_form(url: str, data: dict[str, str]) -> dict[str, Any]:
    req = urllib.request.Request(url, urllib.parse.urlencode(data).encode(), {"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            out: dict[str, Any] = json.load(r)
            return out
    except urllib.error.HTTPError as e:
        raise OutlookError(f"OAuth Microsoft {e.code} : {e.read()[:220].decode('utf-8', 'replace')}") from None
    except urllib.error.URLError as e:
        raise OutlookError(f"Microsoft injoignable : {e.reason}") from None


def handle_callback(params: dict[str, list[str]]) -> None:
    """Vérifie le state, échange le code (PKCE) et range le jeton au Trousseau (jamais dans le navigateur)."""
    if (params.get("error") or [""])[0]:
        raise OutlookError("Connexion refusée : " + ((params.get("error_description") or params.get("error") or [""])[0])[:160])
    with _lock:
        item = _pending.pop((params.get("state") or [""])[0], None)
    if not item or item[1] < time.time():
        raise OutlookError("state invalide ou expiré : recommencez la connexion.")
    tok = _post_form(TOKEN_URL, {"client_id": _client_id(), "grant_type": "authorization_code", "code": (params.get("code") or [""])[0],
                                 "redirect_uri": REDIRECT, "code_verifier": item[0], "scope": " ".join(SCOPES)})
    if "refresh_token" not in tok:
        raise OutlookError("pas de refresh_token reçu (vérifiez que « offline_access » est autorisé pour l'application).")
    TOKENS.save({"refresh_token": tok["refresh_token"], "access_token": tok.get("access_token"),
                 "expires_at": time.time() + tok.get("expires_in", 3000) - 60})


def _access_token() -> str:
    with _tok_lock:
        t = TOKENS.load()
        if not t:
            raise OutlookError("Outlook non connecté : Connecteurs → Outlook → Connecter.")
        if t.get("access_token") and t.get("expires_at", 0) > time.time():
            return str(t["access_token"])
        r = _post_form(TOKEN_URL, {"client_id": _client_id(), "grant_type": "refresh_token", "refresh_token": t["refresh_token"],
                                   "scope": " ".join(SCOPES)})
        t.update(access_token=r["access_token"], expires_at=time.time() + r.get("expires_in", 3000) - 60)
        if r.get("refresh_token"):
            t["refresh_token"] = r["refresh_token"]               # Microsoft renouvelle le refresh token : on garde le dernier
        TOKENS.save(t)
        return str(t["access_token"])


def _api(method: str, path: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
    h = {"Authorization": "Bearer " + _access_token(), "Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(GRAPH + path, json.dumps(body).encode() if body is not None else None, h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            out: dict[str, Any] = json.loads(raw) if raw else {}
            return out
    except urllib.error.HTTPError as e:
        raise OutlookError(f"Graph {e.code} : {e.read()[:220].decode('utf-8', 'replace')}") from None
    except urllib.error.URLError as e:
        raise OutlookError(f"Microsoft injoignable : {e.reason}") from None


def whoami() -> str:
    m = _api("GET", "/me?$select=displayName,mail,userPrincipalName")
    return str(m.get("mail") or m.get("userPrincipalName") or m.get("displayName", "?"))


# ─────────── courrier ───────────
def _q(s: str) -> str:
    return urllib.parse.quote(s, safe="")


def _from(m: dict[str, Any]) -> str:
    f = (m.get("from") or {}).get("emailAddress") or {}
    return f"{f.get('name', '')} <{f.get('address', '')}>"


def _date(v: Any) -> datetime.datetime | None:
    return datetime.datetime.fromisoformat(str(v).replace("Z", "+00:00")) if v else None


def _summ(m: dict[str, Any]) -> dict[str, Any]:
    return {"id": m["id"], "from": _from(m), "subject": m.get("subject", ""), "date": _date(m.get("receivedDateTime")),
            "snippet": (m.get("bodyPreview") or "")[:200]}


def unread(max_results: int = 10) -> list[dict[str, Any]]:
    r = _api("GET", f"/me/mailFolders/inbox/messages?$top=40&$orderby={_q('receivedDateTime desc')}&$select={SEL}")
    return [_summ(m) for m in r.get("value", []) if not m.get("isRead", True)][: max(1, min(int(max_results), 20))]


def search(query: str, max_results: int = 10) -> list[dict[str, Any]]:
    q = _q('"' + query.replace('"', "") + '"')
    r = _api("GET", f"/me/messages?$search={q}&$top={max(1, min(int(max_results), 20))}&$select={SEL}")
    return [_summ(m) for m in r.get("value", [])]


def read(message_id: str) -> dict[str, Any]:
    m = _api("GET", f"/me/messages/{_q(message_id)}?$select=subject,from,toRecipients,receivedDateTime,body",
             headers={"Prefer": 'outlook.body-content-type="text"'})
    to = ", ".join(str((r.get("emailAddress") or {}).get("address", "")) for r in m.get("toRecipients") or [])
    return {"id": message_id, "from": _from(m), "to": to, "subject": m.get("subject", ""), "date": _date(m.get("receivedDateTime")),
            "body": str((m.get("body") or {}).get("content", ""))[:4000]}


def _message(to: list[str], subject: str, body: str) -> dict[str, Any]:
    return {"subject": subject, "body": {"contentType": "Text", "content": body},
            "toRecipients": [{"emailAddress": {"address": a}} for a in to]}


def draft(to: list[str], subject: str, body: str) -> dict[str, Any]:
    d = _api("POST", "/me/messages", _message(to, subject, body))
    return {"id": str(d.get("id", ""))}


def send(to: list[str], subject: str, body: str) -> dict[str, Any]:
    """ENVOI réel : appelé uniquement par l'outil L2 mail_send, après accord."""
    _api("POST", "/me/sendMail", {"message": _message(to, subject, body), "saveToSentItems": True})
    return {"id": ""}


# ─────────── agenda ───────────
def _slot(d: datetime.datetime, all_day: bool) -> dict[str, str]:
    local = d.astimezone(TZ).replace(tzinfo=None)
    if all_day:
        local = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return {"dateTime": local.isoformat(timespec="seconds"), "timeZone": TZ_NAME}


def _local(v: dict[str, Any]) -> datetime.datetime:
    return datetime.datetime.fromisoformat(str(v["dateTime"])[:19]).replace(tzinfo=TZ)


def events(start: datetime.datetime, end: datetime.datetime) -> list[dict[str, Any]]:
    utc = "%Y-%m-%dT%H:%M:%SZ"
    a, b = start.astimezone(datetime.timezone.utc).strftime(utc), end.astimezone(datetime.timezone.utc).strftime(utc)
    r = _api("GET", f"/me/calendarView?startDateTime={a}&endDateTime={b}&$select=id,subject,start,end,location,isAllDay,isCancelled"
                    f"&$orderby=start/dateTime&$top=100", headers={"Prefer": f'outlook.timezone="{TZ_NAME}"'})
    return [{"id": x["id"], "summary": x.get("subject") or "(sans titre)", "start": _local(x["start"]), "end": _local(x["end"]),
             "all_day": bool(x.get("isAllDay")), "location": (x.get("location") or {}).get("displayName", ""), "calendar": "Outlook"}
            for x in r.get("value", []) if not x.get("isCancelled")]


def add(summary: str, start: datetime.datetime, end: datetime.datetime, location: str = "", all_day: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {"subject": summary, "start": _slot(start, all_day), "end": _slot(end, all_day), "isAllDay": all_day}
    if location:
        body["location"] = {"displayName": location}
    e = _api("POST", "/me/events", body)
    return {"id": str(e.get("id", "")), "calendar": "Outlook"}


def move(event_id: str, start: datetime.datetime, end: datetime.datetime, all_day: bool = False) -> dict[str, Any]:
    _api("PATCH", f"/me/events/{_q(event_id)}", {"start": _slot(start, all_day), "end": _slot(end, all_day), "isAllDay": all_day})
    return {"id": event_id}


def delete(event_id: str) -> dict[str, Any]:
    _api("DELETE", f"/me/events/{_q(event_id)}")
    return {"id": event_id}
