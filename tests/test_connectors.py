"""Connecteurs iCloud (faux serveur CalDAV), Google et Outlook (faux Graph/Gmail), gestion des clés depuis le HUD. Hors ligne."""
from __future__ import annotations

import base64
import datetime
import json
import time
import urllib.parse
from typing import Any
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

import pytest

from jarvis import config, secrets
from jarvis.connectors import google, icloud, manage, outlook

TZ = ZoneInfo("Europe/Paris")
HOME = "https://p42-caldav.icloud.com:443/1234/calendars/"
APP_PW = "abcd-efgh-ijkl-mnop"
USER_ICS = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VTIMEZONE\r\nTZID:Europe/Paris\r\nBEGIN:STANDARD\r\nDTSTART:19701025T030000\r\n"
            "END:STANDARD\r\nEND:VTIMEZONE\r\n"
            "BEGIN:VEVENT\r\nUID:a1\r\nDTSTART;TZID=Europe/Paris:20261013T090000\r\nDTEND;TZID=Europe/Paris:20261013T100000\r\n"
            "SUMMARY:Dentiste\\, contrôle\r\nLOCATION:12 rue de France\\, Nice\r\nBEGIN:VALARM\r\nTRIGGER:-PT15M\r\nSUMMARY:ALARME\r\n"
            "END:VALARM\r\nEND:VEVENT\r\n"
            "BEGIN:VEVENT\r\nUID:a2\r\nDTSTART:20261013T160000Z\r\nDURATION:PT1H30M\r\nSUMMARY:Cours de\r\n  gestion\r\nEND:VEVENT\r\n"
            "BEGIN:VEVENT\r\nUID:a3\r\nDTSTART;VALUE=DATE:20261013\r\nDTEND;VALUE=DATE:20261014\r\nSUMMARY:Anniversaire\r\nEND:VEVENT\r\n"
            "END:VCALENDAR\r\n")


def vevent(uid: str, summary: str, start: str, end: str) -> str:
    return (f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:{uid}\r\nDTSTART:{start}\r\nDTEND:{end}\r\nSUMMARY:{summary}\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n")


class FakeCalDAV:
    """Faux serveur iCloud avec état : découverte, REPORT, GET, PUT (If-None-Match / If-Match), DELETE."""

    CALS = {"perso": "Personnel", "work": "Travail", "muscu": "Debut muscu"}

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str | None, dict[str, str]]] = []
        self.store: dict[str, tuple[str, str]] = {}
        self.n = 0
        self.put("perso/a.ics", USER_ICS)
        self.put("work/b.ics", vevent("b1", "Réunion projet", "20261013T080000Z", "20261013T090000Z"))
        self.put("work/c.ics", vevent("c1", "Plus tard", "20261020T080000Z", "20261020T090000Z"))

    def put(self, rel: str, ics: str) -> None:
        self.n += 1
        self.store[urllib.parse.urljoin(HOME, rel)] = (ics, f'"v{self.n}"')

    def _multi(self, body: str) -> str:
        return f'<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">{body}</d:multistatus>'

    def __call__(self, method: str, url: str, body: str | None = None, headers: dict[str, str] | None = None,
                 depth: str | None = None, acct: dict[str, Any] | None = None) -> tuple[int, dict[str, str], str]:
        h = dict(headers or {})
        self.calls.append((method, url, body, h))
        if method == "PROPFIND" and url == icloud.ROOT_URL:
            return 207, {}, self._multi("<d:response><d:propstat><d:prop><d:current-user-principal><d:href>/1234/principal/</d:href>"
                                        "</d:current-user-principal></d:prop></d:propstat></d:response>")
        if method == "PROPFIND" and url.endswith("/principal/"):
            return 207, {}, self._multi(f"<d:response><d:propstat><d:prop><c:calendar-home-set><d:href>{HOME}</d:href>"
                                        "</c:calendar-home-set></d:prop></d:propstat></d:response>")
        if method == "PROPFIND" and url == HOME:
            rows = ["<d:response><d:href>/1234/calendars/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/>"
                    "</d:resourcetype></d:prop></d:propstat></d:response>"]
            comps = {**{k: "VEVENT" for k in self.CALS}, "tasks": "VTODO"}
            for k, comp in comps.items():
                rows.append(f"<d:response><d:href>/1234/calendars/{k}/</d:href><d:propstat><d:prop><d:displayname>"
                            f"{self.CALS.get(k, 'Rappels')}</d:displayname><d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
                            f'<c:supported-calendar-component-set><c:comp name="{comp}"/></c:supported-calendar-component-set>'
                            "</d:prop></d:propstat></d:response>")
            return 207, {}, self._multi("".join(rows))
        if method == "REPORT":
            return 207, {}, self._multi("".join(
                f"<d:response><d:href>{urllib.parse.urlparse(u).path}</d:href><d:propstat><d:prop><d:getetag>{e}</d:getetag>"
                f"<c:calendar-data>{escape(ics)}</c:calendar-data></d:prop></d:propstat></d:response>"
                for u, (ics, e) in self.store.items() if u.startswith(url)))
        if method == "GET":
            if url not in self.store:
                raise icloud.ICloudError("iCloud 404 : introuvable")
            ics, e = self.store[url]
            return 200, {"etag": e}, ics
        if method == "PUT":
            if h.get("If-None-Match") == "*" and url in self.store or "If-Match" in h and self.store.get(url, ("", ""))[1] != h["If-Match"]:
                raise icloud.ICloudError("iCloud 412 : précondition")
            self.n += 1
            self.store[url] = (body or "", f'"v{self.n}"')
            return 201, {}, ""
        if method == "DELETE":
            if url not in self.store or "If-Match" in h and self.store[url][1] != h["If-Match"]:
                raise icloud.ICloudError("iCloud 412 : précondition")
            del self.store[url]
            return 204, {}, ""
        raise AssertionError(f"requête inattendue {method} {url}")

    def last(self, method: str) -> tuple[str, str, str | None, dict[str, str]]:
        return [c for c in self.calls if c[0] == method][-1]


@pytest.fixture(autouse=True)
def no_legacy_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    """Jamais de migration d'un vrai fichier *_token.json pendant les tests."""
    monkeypatch.setattr(google.TOKENS, "legacy", None)
    monkeypatch.setattr(outlook.TOKENS, "legacy", None)
    icloud.reset()


@pytest.fixture
def caldav(monkeypatch: pytest.MonkeyPatch) -> FakeCalDAV:
    config.get()["icloud"] = {"apple_id": "moi@icloud.com", "app_password": APP_PW, "calendar": ""}
    fake = FakeCalDAV()
    monkeypatch.setattr(icloud, "_req", fake)
    return fake


def paris(y: int, mo: int, d: int, h: int = 0, mi: int = 0) -> datetime.datetime:
    return datetime.datetime(y, mo, d, h, mi, tzinfo=TZ)


# ─────────── iCloud ───────────
def test_icloud_discovery_skips_reminders(caldav: FakeCalDAV) -> None:
    d = icloud.discover()
    assert d["home"] == HOME
    assert [c["name"] for c in d["calendars"]] == ["Personnel", "Travail", "Debut muscu"]
    assert icloud.connected()


def test_icloud_parse_ics() -> None:
    by = {e["uid"]: e for e in icloud.parse_events(USER_ICS, "perso/a.ics")}
    assert set(by) == {"a1", "a2", "a3"}
    assert by["a1"]["start"] == paris(2026, 10, 13, 9) and by["a1"]["summary"] == "Dentiste, contrôle"
    assert by["a1"]["location"] == "12 rue de France, Nice"                     # échappements, alarme imbriquée ignorée
    assert by["a2"]["summary"] == "Cours de gestion" and by["a2"]["end"] - by["a2"]["start"] == datetime.timedelta(minutes=90)
    assert by["a2"]["start"].astimezone(TZ).hour == 18                           # 16:00 UTC = 18:00 à Paris
    assert by["a3"]["all_day"] and by["a3"]["start"] == paris(2026, 10, 13)
    assert not by["a1"]["jarvis"]


def test_icloud_events_range_and_query(caldav: FakeCalDAV) -> None:
    evs = icloud.events(paris(2026, 10, 13), paris(2026, 10, 14))
    assert [e["summary"] for e in evs] == ["Anniversaire", "Dentiste, contrôle", "Réunion projet", "Cours de gestion"]
    assert {e["calendar"] for e in evs} == {"Personnel", "Travail"}
    assert evs[1]["id"] == "perso/a.ics"                                         # identifiant court, relatif au dossier
    q = caldav.last("REPORT")[2] or ""
    assert "time-range" in q and "expand" in q and "20261012T220000Z" in q


def test_icloud_calendar_tolerant(caldav: FakeCalDAV) -> None:
    assert icloud.find_calendar("")["name"] == "Personnel"
    assert icloud.find_calendar("muscu")["name"] == "Debut muscu"
    assert icloud.find_calendar("TRAVAIL")["name"] == "Travail"
    assert icloud.find_calendar("perso")["name"] == "Personnel"
    with pytest.raises(icloud.ICloudError, match="Travail"):
        icloud.find_calendar("vacances")


def test_icloud_add_move_delete_own_event(caldav: FakeCalDAV) -> None:
    r = icloud.add("Dîner, chez Paul", paris(2026, 10, 14, 20), paris(2026, 10, 14, 22), "Nice", "travail")
    _, url, body, h = caldav.last("PUT")
    assert r["calendar"] == "Travail" and r["id"].startswith("work/") and r["id"].endswith("-jarvis.ics")
    assert h.get("If-None-Match") == "*" and "DTSTART:20261014T180000Z" in (body or "") and "SUMMARY:Dîner\\, chez Paul" in (body or "")
    assert "@jarvis" in (body or "")
    icloud.move(r["id"], paris(2026, 10, 15, 9), paris(2026, 10, 15, 10))
    _, _, body, h = caldav.last("PUT")
    assert "DTSTART:20261015T070000Z" in (body or "") and "DTEND:20261015T080000Z" in (body or "") and h.get("If-Match")
    assert "20261014T180000Z" not in (body or "")
    assert icloud.delete(r["id"])["summary"] == "Dîner, chez Paul"
    assert url not in caldav.store


def test_icloud_all_day_event(caldav: FakeCalDAV) -> None:
    icloud.add("Vacances", paris(2026, 11, 2), paris(2026, 11, 4), all_day=True)
    body = caldav.last("PUT")[2] or ""
    assert "DTSTART;VALUE=DATE:20261102" in body and "DTEND;VALUE=DATE:20261104" in body


def test_icloud_refuses_user_events(caldav: FakeCalDAV) -> None:
    for op in (lambda: icloud.delete("perso/a.ics"), lambda: icloud.move("perso/a.ics", paris(2026, 10, 13, 11), paris(2026, 10, 13, 12))):
        with pytest.raises(PermissionError, match="vous-même"):
            op()
    assert not [c for c in caldav.calls if c[0] in ("PUT", "DELETE")]


@pytest.mark.parametrize("bad", ["https://evil.example.com/x.ics", "/9999/calendars/home/a.ics", "../../x", "perso/%2E%2E/x.ics"])
def test_icloud_refuses_foreign_ids(caldav: FakeCalDAV, bad: str) -> None:
    with pytest.raises(icloud.ICloudError):
        icloud.delete(bad)


def test_icloud_safe_host() -> None:
    with pytest.raises(icloud.ICloudError):
        icloud._safe("https://attaque.example/caldav")
    assert icloud._safe("https://p42-caldav.icloud.com/x")


# ─────────── Google / Outlook (faux Gmail / Graph) ───────────
def connect_google() -> None:
    config.get()["google"] = {"client_id": "123.apps.googleusercontent.com", "client_secret": "secret-google-xyz"}
    google.TOKENS.save({"refresh_token": "r", "access_token": "a", "expires_at": time.time() + 3600})


def connect_outlook() -> None:
    config.get()["outlook"] = {"client_id": "12345678-abcd-1234-abcd-1234567890ab"}
    outlook.TOKENS.save({"refresh_token": "r", "access_token": "a", "expires_at": time.time() + 3600})


def test_google_connected_needs_token() -> None:
    config.get()["google"] = {"client_id": "123.apps.googleusercontent.com", "client_secret": "secret-google-xyz"}
    assert google.configured() and not google.connected()
    connect_google()
    assert google.connected()
    assert "code_challenge=" in google.auth_url() and "state=" in google.auth_url()


def test_google_calendar_and_mail(monkeypatch: pytest.MonkeyPatch) -> None:
    connect_google()
    calls: list[tuple[str, str, Any]] = []

    def api(method: str, url: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        calls.append((method, url, body))
        if "/events?" in url:
            return {"items": [{"id": "g1", "summary": "Cours", "start": {"dateTime": "2026-10-13T10:00:00+02:00"},
                               "end": {"dateTime": "2026-10-13T12:00:00+02:00"}},
                              {"id": "g2", "summary": "Férié", "start": {"date": "2026-10-13"}, "end": {"date": "2026-10-14"}},
                              {"id": "g3", "status": "cancelled"}]}
        if url.endswith("/events"):
            return {"id": "new1"}
        if "/messages?" in url:
            return {"messages": [{"id": "m1"}]}
        if "/messages/m1?format=metadata" in url:
            return {"snippet": "Bonjour", "internalDate": "1791878400000",
                    "payload": {"headers": [{"name": "From", "value": "Prof <p@ecole.com>"}, {"name": "Subject", "value": "Examen"}]}}
        return {"id": "s1"}
    monkeypatch.setattr(google, "_api", api)
    evs = google.events(paris(2026, 10, 13), paris(2026, 10, 14))
    assert [e["id"] for e in evs] == ["g1", "g2"] and evs[1]["all_day"] and evs[0]["start"] == paris(2026, 10, 13, 10)
    google.add("Révision", paris(2026, 10, 15), paris(2026, 10, 16), all_day=True)
    assert calls[-1][2]["start"] == {"date": "2026-10-15"}
    mails = google.unread(5)
    assert mails[0]["subject"] == "Examen" and mails[0]["date"].year == 2026
    google.send(["a@b.fr"], "Objet", "Corps")
    raw = calls[-1][2]["raw"]
    msg = base64.urlsafe_b64decode(raw).decode()
    assert calls[-1][1].endswith("/messages/send") and "To: a@b.fr" in msg and "Subject: Objet" in msg


def test_outlook_calendar_and_mail(monkeypatch: pytest.MonkeyPatch) -> None:
    connect_outlook()
    calls: list[tuple[str, str, Any, Any]] = []

    def api(method: str, path: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
        calls.append((method, path, body, headers))
        if path.startswith("/me/calendarView"):
            return {"value": [{"id": "o1", "subject": "TD", "start": {"dateTime": "2026-10-13T14:00:00.0000000"},
                               "end": {"dateTime": "2026-10-13T15:00:00.0000000"}, "location": {"displayName": "Salle 3"}}]}
        if "mailFolders/inbox" in path:
            return {"value": [{"id": "x1", "isRead": True}, {"id": "x2", "isRead": False, "subject": "Stage",
                                                              "receivedDateTime": "2026-10-07T08:00:00Z", "from": {"emailAddress": {"name": "RH", "address": "rh@ex.fr"}}}]}
        return {}
    monkeypatch.setattr(outlook, "_api", api)
    ev = outlook.events(paris(2026, 10, 13), paris(2026, 10, 14))[0]
    assert ev["start"] == paris(2026, 10, 13, 14) and ev["location"] == "Salle 3"
    assert 'outlook.timezone="Europe/Paris"' in calls[-1][3]["Prefer"] and "startDateTime=2026-10-12T22:00:00Z" in calls[-1][1]
    assert [m["id"] for m in outlook.unread(10)] == ["x2"]
    outlook.send(["a@b.fr", "c@d.fr"], "Objet", "Corps")
    assert calls[-1][1] == "/me/sendMail" and len(calls[-1][2]["message"]["toRecipients"]) == 2
    config.get()["outlook"]["client_id"] = "pas-un-guid"
    assert not outlook.configured() and not outlook.connected()


# ─────────── gestion depuis le HUD ───────────
def fill_secrets() -> list[str]:
    cfg = config.get()
    cfg["providers"]["openrouter"]["api_key"] = "sk-or-secret-1234567"
    cfg["tts"]["elevenlabs"]["api_key"] = "eleven-secret-998877"
    cfg["telegram"] = {"token": "123456789:AAEabcdefghijklmnopqrstuv_wxyz", "chat_id": 42}
    cfg["icloud"] = {"apple_id": "moi@icloud.com", "app_password": APP_PW, "calendar": "Travail"}
    connect_google()
    return ["test-groq-key", "sk-or-secret-1234567", "eleven-secret-998877", "AAEabcdefghijklmnopqrstuv", APP_PW,
            "secret-google-xyz", "moi@icloud.com"]


def test_status_shape_without_secrets() -> None:
    hidden = fill_secrets()
    st = manage.status()
    assert list(st) == ["brain", "voice", "google", "outlook", "icloud", "telegram"]
    dump = json.dumps(st, ensure_ascii=False)
    assert not [s for s in hidden if s in dump]
    assert st["brain"]["model"] == "AUTO" and st["brain"]["provider"] == "groq" and st["brain"]["configured"]
    assert [p["id"] for p in st["brain"]["providers"]] == ["groq", "openrouter", "ollama"]
    assert st["icloud"]["apple_id"] == "mo•••@icloud.com" and st["icloud"]["mask"] == "••••mnop"
    assert st["google"]["connected"] and st["telegram"]["paired"] and not st["outlook"]["configured"]
    assert "legacy" not in dump.lower() and "phone" not in st


def test_save_icloud_validates_and_keeps_secret_off_disk() -> None:
    for bad in ("MonMotDePasse123", "abcd-efgh-ijkl"):
        with pytest.raises(manage.ConnError):
            manage.save("icloud", {"apple_id": "moi@icloud.com", "app_password": bad})
    with pytest.raises(manage.ConnError):
        manage.save("icloud", {"apple_id": "pas-une-adresse"})
    st = manage.save("icloud", {"apple_id": "moi@icloud.com", "app_password": "ABCD EFGH-IJKL-MNOP", "calendar": "Travail"})
    assert config.get()["icloud"]["app_password"] == APP_PW and st["icloud"]["configured"]
    disk = secrets.disk_form(config.get())
    assert disk["icloud"]["app_password"] == "keychain:icloud.app_password"     # même entrée du Trousseau qu'en v2
    assert secrets.backend().get("icloud.app_password") == APP_PW
    manage.save("icloud", {"app_password": ""})                                  # champ vide : on conserve
    assert config.get()["icloud"]["app_password"] == APP_PW


def test_save_brain_and_voice() -> None:
    manage.save("brain", {"provider": "openrouter", "api_key": "sk-or-nouvelle-cle", "model": "un-modele"})
    cfg = config.get()
    assert cfg["providers"]["openrouter"]["api_key"] == "sk-or-nouvelle-cle" and "model" not in cfg
    tiers = json.dumps(cfg["tiers"])
    assert "un-modele" not in tiers
    with pytest.raises(manage.ConnError):
        manage.save("brain", {"provider": "legacy", "api_key": "sk-test-xxxxxxxx"})
    manage.save("brain", {"provider": "ollama", "api_key": "ignoree"})
    assert cfg["providers"]["ollama"]["api_key"] == "ollama"
    with pytest.raises(manage.ConnError):
        manage.save("voice", {"provider": "elevenlabs"})                        # pas de clé : refusé, rien ne change
    assert cfg["tts"]["provider"] == "edge"
    manage.save("voice", {"provider": "elevenlabs", "api_key": "eleven-key-123456", "voice_id": "AUTRE"})
    assert cfg["tts"]["provider"] == "elevenlabs" and cfg["tts"]["elevenlabs"]["voice_id"] == "onwK4e9ZLuTAKqWW03F9"
    assert cfg["tts"]["voice"] == "fr-FR-RemyMultilingualNeural"
    with pytest.raises(manage.ConnError):
        manage.save("phone", {})


def test_save_other_connectors_and_clear() -> None:
    with pytest.raises(manage.ConnError):
        manage.save("outlook", {"client_id": "abc"})
    with pytest.raises(manage.ConnError):
        manage.save("google", {"client_id": "abc123456"})
    manage.save("telegram", {"token": "123456789:AAEabcdefghijklmnopqrstuv_wxyz"})
    assert config.get()["telegram"]["chat_id"] is None
    connect_google()
    st = manage.clear("google")
    assert not st["google"]["configured"] and not google.TOKENS.exists()
    manage.save("icloud", {"apple_id": "moi@icloud.com", "app_password": APP_PW})
    assert not manage.clear("icloud")["icloud"]["configured"]
    with pytest.raises(manage.ConnError):
        manage.clear("brain")


def test_test_brain_lists_models_and_hides_key(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, str]]] = []

    def get(url: str, headers: dict[str, str]) -> dict[str, Any]:
        seen.append((url, headers))
        return {"data": [{"id": "openai/gpt-oss-120b"}, {"id": "whisper-large-v3"}, {"id": "qwen/qwen3.8-27b"}]}
    monkeypatch.setattr(manage, "_get", get)
    r = manage.test("brain", {"provider": "groq"})
    assert r["ok"] and r["models"] == ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"]
    assert seen[0][0] == "https://api.groq.com/openai/v1/models"                 # route gratuite : liste des modèles

    def leak(url: str, headers: dict[str, str]) -> dict[str, Any]:
        raise manage.ConnError("HTTP 401 : clé gsk-saisie-123456 refusée")
    monkeypatch.setattr(manage, "_get", leak)
    r = manage.test("brain", {"provider": "groq", "api_key": "gsk-saisie-123456"})
    assert not r["ok"] and "gsk-saisie-123456" not in r["detail"] and "••••" in r["detail"]
    assert config.get()["providers"]["groq"]["api_key"] == "test-groq-key"       # un test n'enregistre rien


def test_test_icloud_uses_typed_values_without_saving(caldav: FakeCalDAV) -> None:
    config.get()["icloud"] = {"apple_id": "", "app_password": "", "calendar": ""}
    r = manage.test("icloud", {"apple_id": "moi@icloud.com", "app_password": APP_PW})
    assert r["ok"] and "3 agenda(s)" in r["detail"] and "Debut muscu" in r["detail"]
    assert config.get()["icloud"]["apple_id"] == ""
    assert not manage.test("icloud", {})["ok"]
    assert manage.test("outlook", {"client_id": "pas-un-guid"})["ok"] is False
