"""Proactivité (faux outils, faux modèle) et diagnostic `doctor` (réseau simulé ; un test réel Groq /models)."""
from __future__ import annotations

import datetime
import json
from typing import Any

import pytest

from jarvis import db
from jarvis.daemon import doctor, proactive
from jarvis.tools import registry

EMPTY = {"type": "object", "properties": {}}


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    st: dict[str, Any] = {"notes": [], "prompts": []}

    def complete(messages: list[dict[str, Any]], tier: str = "fast", max_tokens: int = 800, json_mode: bool = False) -> str:
        st["prompts"].append(messages[-1]["content"])
        if "Tu tries des mails" in messages[0]["content"]:
            return '{"urgent": [{"i": 1, "why": "échéance ce soir"}]}'
        return "Bonjour monsieur, beau temps et un rendez-vous à 10 h."
    monkeypatch.setattr("jarvis.llm.complete", complete)
    monkeypatch.setattr("jarvis.daemon.notify.notify", lambda title, text, **kw: st["notes"].append((title, text, kw)) or {})
    monkeypatch.setattr("jarvis.daemon.notify.quiet_now", lambda: False)
    return st


def _event_in(minutes: int) -> dict[str, Any]:
    start = datetime.datetime.now() + datetime.timedelta(minutes=minutes)
    return {"id": "e1", "summary": "Oral ESSCA", "start": start.isoformat(timespec="minutes"), "location": "Campus Nice"}


def test_meeting_reminder_once(env: Any) -> None:
    registry.register(registry.Tool("calendar_events", "agenda", EMPTY, "L0", lambda **_: {"events": [_event_in(20), _event_in(90)]}))
    now = datetime.datetime.now()
    assert proactive.meetings(now, 30) == 1 and proactive.meetings(now, 30) == 0
    title, text, kw = env["notes"][0]
    assert title == "Rendez-vous" and "Oral ESSCA" in text and "Campus Nice" in text and kw["priority"] == "high"


def test_unavailable_tool_is_ignored(env: Any) -> None:
    registry.register(registry.Tool("calendar_events", "agenda", EMPTY, "L0", lambda **_: [_event_in(5)], available=lambda: False))
    assert proactive.meetings(datetime.datetime.now(), 30) == 0 and proactive.call("inconnu") is None


def test_urgent_mail_dedup_and_quiet_hours(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    mails = [{"id": "m1", "from": "promo@shop.fr", "subject": "Soldes"}, {"id": "m2", "from": "prof@ecole.edu", "subject": "Rendu ce soir"}]
    registry.register(registry.Tool("mail_unread", "mails", EMPTY, "L0", lambda: mails, reads_untrusted=True))
    assert proactive.urgent_mail() == 1 and "Rendu ce soir" in env["notes"][0][1]
    assert proactive.urgent_mail() == 0                       # mails déjà vus : aucun appel modèle de plus
    mails.append({"id": "m3", "from": "x@y.fr", "subject": "Hors sujet"})
    mails.append({"id": "m4", "from": "prof@ecole.edu", "subject": "Encore"})
    monkeypatch.setattr("jarvis.daemon.notify.quiet_now", lambda: True)
    assert proactive.urgent_mail() == 0                       # la nuit : seulement les expéditeurs de urgent_senders


def test_briefing_uses_available_sources(env: Any) -> None:
    registry.register(registry.Tool("weather", "météo", {"type": "object", "properties": {"days": {"type": "integer"}}}, "L0",
                                    lambda days=2: "Nice : 22 °C, ensoleillé"))
    text = proactive.run_briefing(datetime.datetime(2026, 10, 8, 8, 0))
    assert text.startswith("Bonjour monsieur") and env["notes"][-1][0] == "Briefing"
    assert "MÉTÉO : Nice : 22 °C" in env["prompts"][-1] and "AGENDA" not in env["prompts"][-1]


def test_tick_runs_morning_briefing_once(env: Any) -> None:
    now = datetime.datetime.now().replace(hour=8, minute=5)
    proactive.tick(now)
    proactive.tick(now)
    assert [n[0] for n in env["notes"]].count("Briefing") == 1


def test_nightly_retro_writes_journal(env: Any, isolated: dict[str, Any]) -> None:
    db.audit("planner", "tool_error", tool="web_search", detail="délai dépassé")
    day = datetime.date.today()
    report = proactive.retro(day)
    path = isolated["notes"] / "Journal" / f"{day.isoformat()}-retro.md"
    assert path.read_text(encoding="utf-8") == report and "web_search" in report and "## Propositions" in report


# ─────────── doctor ───────────
def test_doctor_groq_and_ollama(monkeypatch: pytest.MonkeyPatch, isolated: dict[str, Any]) -> None:
    cfg = isolated["cfg"]

    def fake(url: str, headers: dict[str, str] | None = None, timeout: float = 10) -> Any:
        if url.endswith("/models"):
            assert headers and headers["Authorization"] == "Bearer test-groq-key"
            return {"data": [{"id": "openai/gpt-oss-120b"}, {"id": "openai/gpt-oss-20b"}]}
        if url.endswith("/api/tags"):
            return {"models": [{"name": "qwen3:8b"}]}
        raise AssertionError(url)
    monkeypatch.setattr(doctor, "get_json", fake)
    g = doctor.check_groq(cfg)
    assert g.status == doctor.OK and "qwen/qwen3.8-27b" in g.detail
    assert doctor.check_openrouter(cfg).status == doctor.NA
    oll, emb = doctor.check_ollama(cfg)
    assert oll.status == doctor.OK and emb.status == doctor.FAIL and "ollama pull bge-m3" in emb.detail
    cfg["providers"]["groq"]["api_key"] = ""
    assert doctor.check_groq(cfg).status == doctor.NA


def test_doctor_tools_render_and_save(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("jarvis.tools.load_all", lambda: ["jarvis.daemon.tools"])
    from jarvis.daemon import tools
    tools.register()
    checks = doctor.check_tools()
    assert any(c.name == "tasks" and c.status == doctor.OK for c in checks)
    assert any(c.name == "web" and c.status == doctor.FAIL for c in checks)
    out = doctor.render(checks)
    assert "OUTILS" in out and "RÉEL ÉCHEC" in out and "contrôles" in out
    doctor.save(checks)
    live = json.loads(db.kv_get("doctor") or "{}")
    assert live["Outils · tasks"]["status"] == doctor.OK


def test_doctor_run_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **k: Any) -> Any:
        raise OSError("réseau coupé")
    monkeypatch.setattr(doctor, "get_json", boom)
    monkeypatch.setattr("jarvis.tools.load_all", lambda: [])
    checks = doctor.run()
    assert checks and all(c.status in (doctor.OK, doctor.FAIL, doctor.NA) for c in checks)
    assert next(c for c in checks if c.name == "Groq").status == doctor.FAIL


@pytest.mark.live
def test_live_groq_models(live_config: dict[str, Any]) -> None:
    c = doctor.check_groq(live_config)
    assert c.status == doctor.OK, c.detail
