"""Outils d'agenda et de courrier unifiés : dates souples, fusion des comptes, événements créés par Jarvis, mails, politique."""
from __future__ import annotations

import datetime
import pathlib
from typing import Any

import pytest
from test_connectors import TZ, FakeCalDAV, paris

from jarvis import config, db, paths
from jarvis.connectors import google, icloud, outlook
from jarvis.tools import agenda, policy, registry


@pytest.fixture(autouse=True)
def tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(google.TOKENS, "legacy", None)
    monkeypatch.setattr(outlook.TOKENS, "legacy", None)
    icloud.reset()
    agenda.register()


@pytest.fixture
def cal(monkeypatch: pytest.MonkeyPatch) -> FakeCalDAV:
    config.get()["icloud"] = {"apple_id": "moi@icloud.com", "app_password": "abcd-efgh-ijkl-mnop", "calendar": ""}
    fake = FakeCalDAV()
    monkeypatch.setattr(icloud, "_req", fake)
    return fake


class FakeAccount:
    """Faux compte Google/Outlook branché à la place des fonctions du connecteur."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, mod: Any, events: list[dict[str, Any]] | None = None,
                 mails: list[dict[str, Any]] | None = None) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.evs, self.mails = events or [], mails or []
        monkeypatch.setattr(mod, "connected", lambda: True)
        for name in ("events", "add", "move", "delete", "unread", "search", "read", "draft", "send"):
            monkeypatch.setattr(mod, name, self._rec(name))

    def _rec(self, name: str) -> Any:
        def fn(*a: Any) -> Any:
            self.calls.append((name, a))
            if name == "events":
                return self.evs
            if name in ("unread", "search"):
                return self.mails
            if name == "read":
                return {**self.mails[0], "body": "Texte du mail"}
            return {"id": "new-1", "calendar": "Google"}
        return fn

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


# ─────────── dates souples ───────────
@pytest.mark.parametrize("value, expected, timed", [
    ("2026-10-13", paris(2026, 10, 13), False),
    ("2026-10-13 14:00", paris(2026, 10, 13, 14), True),
    ("2026-10-13T14:00", paris(2026, 10, 13, 14), True),
    ("2026-10-13T12:00:00Z", paris(2026, 10, 13, 14), True),
    ("2026-10-13T14:00:00+02:00", paris(2026, 10, 13, 14), True),
    ("2026-10-13 14h30", paris(2026, 10, 13, 14, 30), True),
    ("13/10/2026 à 9h", paris(2026, 10, 13, 9), True),
    ("13/10/2026", paris(2026, 10, 13), False),
])
def test_parse_when(value: str, expected: datetime.datetime, timed: bool) -> None:
    d, t = agenda.parse_when(value)
    assert d == expected and t == timed and d.tzinfo is not None


def test_parse_when_relative_and_errors() -> None:
    today = datetime.datetime.now(TZ).date()
    d, t = agenda.parse_when("demain 9h")
    assert d.date() == today + datetime.timedelta(days=1) and d.hour == 9 and t
    assert agenda.parse_when("Aujourd’hui")[0].date() == today
    assert agenda.parse_when("14h")[0].date() == today
    for bad in ("n'importe quoi", "2026-02-30", "dans 2 heures", "2026-10-13 25:00"):
        with pytest.raises(ValueError, match="date illisible"):
            agenda.parse_when(bad)


# ─────────── lecture ───────────
def test_calendar_events_merges_sorted(cal: FakeCalDAV, monkeypatch: pytest.MonkeyPatch) -> None:
    FakeAccount(monkeypatch, google, events=[{"id": "g1", "summary": "Cours Google", "start": paris(2026, 10, 13, 9, 30),
                                               "end": paris(2026, 10, 13, 11), "all_day": False, "calendar": "Google"}])
    r = agenda.calendar_events("2026-10-13")
    assert r["range"].startswith("mardi 13 octobre") and r["count"] == 5
    assert [e["summary"] for e in r["events"]] == ["Anniversaire", "Dentiste, contrôle", "Cours Google", "Réunion projet", "Cours de gestion"]
    dent = r["events"][1]
    assert dent["id"] == "icloud:perso/a.ics" and dent["provider"] == "iCloud" and dent["calendar"] == "Personnel"
    assert dent["when"] == "mardi 13 octobre, 09:00–10:00" and dent["start"] == "2026-10-13T09:00"
    assert r["events"][0]["all_day"] and r["events"][0]["end"] == "2026-10-13"
    assert r["events"][2]["id"] == "google:g1" and "created_by_jarvis" not in dent


def test_calendar_events_range_and_failures(cal: FakeCalDAV, monkeypatch: pytest.MonkeyPatch) -> None:
    assert [e["summary"] for e in agenda.calendar_events("2026-10-13 12:00", "2026-10-13 17:00")["events"]] == ["Anniversaire"]
    week = agenda.calendar_events("2026-10-13", "2026-10-20")
    assert week["count"] == 5 and "→" in week["range"]

    def boom(*a: Any) -> Any:
        raise google.GoogleError("Google 500 : panne")
    monkeypatch.setattr(google, "connected", lambda: True)
    monkeypatch.setattr(google, "events", boom)
    r = agenda.calendar_events("2026-10-13")
    assert r["count"] == 4 and r["errors"] == ["Google : Google 500 : panne"]
    with pytest.raises(ValueError):
        agenda.calendar_events("2026-10-13", "2026-10-01")
    with pytest.raises(ValueError, match="trop longue"):
        agenda.calendar_events("2026-01-01", "2026-12-31")


def test_nothing_connected() -> None:
    assert not registry.get("calendar_events").is_available() and not registry.get("mail_send").is_available()  # type: ignore[union-attr]
    with pytest.raises(RuntimeError, match="Connecteurs"):
        agenda.calendar_events("2026-10-13")


# ─────────── écriture : événements créés par Jarvis seulement ───────────
def test_add_recent_delete_cycle(cal: FakeCalDAV) -> None:
    r = agenda.calendar_add("Séance muscu", "2026-10-14 18:00", calendar="muscu")
    assert r["calendar"] == "Debut muscu" and r["provider"] == "iCloud" and r["end"] == "2026-10-14T19:00"   # fin = début + 1 h
    assert r["created_by_jarvis"] and r["id"].startswith("icloud:muscu/")
    assert db.one("SELECT summary FROM agenda_created WHERE status='active'")["summary"] == "Séance muscu"  # type: ignore[index]
    recent = agenda.calendar_recent_created()["events"]
    assert [e["id"] for e in recent] == [r["id"]] and recent[0]["when"] == "mercredi 14 octobre, 18:00–19:00"
    listed = agenda.calendar_events("2026-10-14")["events"]
    assert listed[0]["created_by_jarvis"]
    d = agenda.calendar_delete(recent[0]["id"])
    assert d["deleted"] and d["summary"] == "Séance muscu" and cal.last("DELETE")
    assert agenda.calendar_recent_created()["events"] == []


def test_add_defaults_and_all_day(cal: FakeCalDAV) -> None:
    r = agenda.calendar_add("Rendez-vous", "2026-10-15T10:00:00+02:00", location="  Nice  ")
    assert r["calendar"] == "Personnel" and r["location"] == "Nice"                                # iCloud par défaut
    v = agenda.calendar_add("Vacances", "2026-11-02", "2026-11-04", calendar="Travail")
    body = cal.last("PUT")[2] or ""
    assert v["all_day"] and v["when"] == "lundi 2 novembre → mercredi 4 novembre, toute la journée"
    assert "DTSTART;VALUE=DATE:20261102" in body and "DTEND;VALUE=DATE:20261105" in body          # fin incluse
    with pytest.raises(ValueError):
        agenda.calendar_add("", "2026-10-15 10:00")
    with pytest.raises(ValueError, match="après"):
        agenda.calendar_add("X", "2026-10-15 10:00", "2026-10-15 09:00")


def test_move_keeps_duration(cal: FakeCalDAV) -> None:
    r = agenda.calendar_add("Révision", "2026-10-14 14:00", "2026-10-14 16:30")
    m = agenda.calendar_move(r["id"], "2026-10-15 09:00")
    assert m["moved"] and m["start"] == "2026-10-15T09:00" and m["end"] == "2026-10-15T11:30" and m["summary"] == "Révision"
    assert "DTSTART:20261015T070000Z" in (cal.last("PUT")[2] or "")
    assert agenda.calendar_recent_created()["events"][0]["start"] == "2026-10-15T09:00"


def test_refuses_events_not_created_by_jarvis(cal: FakeCalDAV, monkeypatch: pytest.MonkeyPatch) -> None:
    for op in (lambda: agenda.calendar_delete("icloud:perso/a.ics"), lambda: agenda.calendar_move("icloud:perso/a.ics", "2026-10-13 11:00")):
        with pytest.raises(PermissionError, match="vous-même"):
            op()
    acct = FakeAccount(monkeypatch, google)
    with pytest.raises(PermissionError, match="vous-même"):
        agenda.calendar_delete("google:quelconque")
    assert "delete" not in acct.names()
    with pytest.raises(ValueError, match="identifiant"):
        agenda.calendar_delete("n'importe quoi")


def test_add_to_named_account(cal: FakeCalDAV, monkeypatch: pytest.MonkeyPatch) -> None:
    acct = FakeAccount(monkeypatch, google)
    r = agenda.calendar_add("Cours", "2026-10-16 08:00", calendar="Google")
    assert r["id"] == "google:new-1" and acct.names() == ["add"]
    agenda.calendar_delete(r["id"])                                              # créé par Jarvis : suppression permise
    assert acct.names() == ["add", "delete"]


# ─────────── courrier ───────────
def mails(prefix: str, *dates: datetime.datetime) -> list[dict[str, Any]]:
    return [{"id": f"{prefix}{i}", "from": "X <x@ex.fr>", "subject": f"S{prefix}{i}", "date": d, "snippet": "…"} for i, d in enumerate(dates)]


def test_mail_unified(monkeypatch: pytest.MonkeyPatch) -> None:
    g = FakeAccount(monkeypatch, google, mails=mails("g", paris(2026, 10, 7, 9)))
    o = FakeAccount(monkeypatch, outlook, mails=mails("o", paris(2026, 10, 7, 11), paris(2026, 10, 6, 8)))
    r = agenda.mail_unread(10)
    assert [m["id"] for m in r["mails"]] == ["outlook:o0", "google:g0", "outlook:o1"] and r["mails"][1]["account"] == "Gmail"
    assert r["mails"][0]["date"] == "2026-10-07 11:00"
    assert agenda.mail_read("outlook:o0")["body"] == "Texte du mail" and o.calls[-1] == ("read", ("o0",))
    d = agenda.mail_draft("a@b.fr", "Objet\nInjecté", "Corps")
    assert d["draft_id"] == "google:new-1" and g.calls[-1] == ("draft", (["a@b.fr"], "Objet Injecté", "Corps"))
    s = agenda.mail_send("a@b.fr; c@d.fr", "Bonjour", "Texte")
    assert s["sent"] and s["account"] == "Gmail" and g.calls[-1] == ("send", (["a@b.fr", "c@d.fr"], "Bonjour", "Texte"))
    with pytest.raises(ValueError, match="adresse"):
        agenda.mail_send("pas-une-adresse", "x", "y")
    with pytest.raises(ValueError):
        agenda.mail_search("   ")


def test_mail_send_policy_and_preview(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeAccount(monkeypatch, outlook)
    t = registry.get("mail_send")
    assert t is not None and t.level == "L2" and t.daily_cap and not t.reversible
    args = {"to": "prof@ecole.com", "subject": "Absence", "body": "Bonjour,\nje serai absent.\nAlexandre"}
    assert t.preview is not None
    assert t.preview(args) == "Envoyer un mail depuis Outlook\nÀ : prof@ecole.com\nObjet : Absence\n\nBonjour,\nje serai absent.\nAlexandre"
    assert policy.check("mail_send", args, {}).verdict == "approve"
    assert policy.check("calendar_delete", {"event_id": "icloud:x"}, {"read_untrusted": True}).verdict == "refuse"


def test_registry_metadata(cal: FakeCalDAV) -> None:
    levels = {n: registry.get(n) for n in registry.names("agenda")}
    assert set(levels) == {"calendar_events", "calendar_add", "calendar_move", "calendar_delete", "calendar_recent_created",
                           "mail_unread", "mail_search", "mail_read", "mail_draft", "mail_send"}
    get = lambda n: levels[n]  # noqa: E731
    assert get("calendar_events").level == "L0" and get("calendar_events").reads_untrusted  # type: ignore[union-attr]
    assert get("calendar_add").level == "L1" and not get("calendar_add").destructive  # type: ignore[union-attr]
    assert all(get(n).destructive and get(n).level == "L1" for n in ("calendar_move", "calendar_delete"))  # type: ignore[union-attr]
    assert all(get(n).reads_untrusted for n in ("mail_unread", "mail_search", "mail_read"))  # type: ignore[union-attr]
    assert get("calendar_events").is_available() and not get("mail_unread").is_available()  # type: ignore[union-attr]
    names = [f["function"]["name"] for f in registry.openai_tools(list(levels))]
    assert "calendar_add" in names and "mail_send" not in names


# ─────────── réel (lecture seule) ───────────
@pytest.fixture
def real_config(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> dict[str, Any]:
    """La vraie config.json (la copie de travail n'en a pas : on remonte jusqu'au dépôt principal)."""
    found = next((d / "config.json" for d in [paths.ROOT, *paths.ROOT.parents] if (d / "config.json").exists()), None)
    if found is None:
        pytest.skip("config.json introuvable")
    monkeypatch.setattr("jarvis.paths.CONFIG", pathlib.Path(found))
    cfg: dict[str, Any] = request.getfixturevalue("live_config")
    return cfg


@pytest.mark.live
def test_live_icloud_next_week_read_only(real_config: dict[str, Any]) -> None:
    if not icloud.configured():
        pytest.skip("iCloud non configuré")
    today = datetime.datetime.now(TZ).date()
    r = agenda.calendar_events(today.isoformat(), (today + datetime.timedelta(days=6)).isoformat())
    assert "errors" not in r and isinstance(r["events"], list)
    cals = {e["calendar"] for e in r["events"]}
    print(f"\n{r['range']} : {r['count']} événement(s) ; agendas vus : {sorted(cals)}")
    assert all(e["id"].startswith("icloud:") and e["provider"] == "iCloud" for e in r["events"])
