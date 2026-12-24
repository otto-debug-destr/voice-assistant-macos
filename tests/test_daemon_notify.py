"""Notifications (heures calmes, Telegram une seule fois, osascript sans injection) et approbations de conversation."""
from __future__ import annotations

from typing import Any

import pytest

from jarvis import db
from jarvis.daemon import approvals, notify
from jarvis.tools import registry


@pytest.fixture
def pushed(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    monkeypatch.setattr(notify, "_background", lambda fn, *a: fn(*a))
    monkeypatch.setattr("jarvis.channels.telegram.push_card", lambda card: out.append(card) or True)
    return out


def test_quiet_hours(pushed: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notify, "quiet_now", lambda: False)
    c = notify.notify("Tâche terminée", "Rapport")
    assert not c["silent"] and [p["id"] for p in pushed] == [c["id"]]
    monkeypatch.setattr(notify, "quiet_now", lambda: True)
    c2 = notify.notify("Tâche terminée", "La nuit")
    assert c2["silent"] and len(pushed) == 1                  # la nuit : affichée, muette, pas de Telegram
    c3 = notify.notify("Rappel", "Urgent", priority="high")
    assert not c3["silent"] and pushed[-1]["id"] == c3["id"]
    notify.notify("Info", "muette", silent=True)
    assert len(pushed) == 2


def test_is_quiet_and_hm() -> None:
    assert notify.is_quiet("23:00", "22:30", "07:30") and notify.is_quiet("03:00", "22:30", "07:30")
    assert not notify.is_quiet("12:00", "22:30", "07:30") and notify.is_quiet("13:00", "12:00", "14:00")
    assert notify.hm(1350) == "22:30" and notify.hm("7:30") == "07:30"


def test_quiet_now_reads_rules(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "rules.yaml").write_text("quiet_hours: {start: 22:30, end: \"7:30\"}\n", encoding="utf-8")   # 22:30 sans guillemets
    monkeypatch.setattr(notify.time, "strftime", lambda fmt: "23:15")
    assert notify.quiet_now()
    monkeypatch.setattr(notify.time, "strftime", lambda fmt: "12:00")
    assert not notify.quiet_now()


def test_telegram_push_once_with_buttons(monkeypatch: pytest.MonkeyPatch, isolated: dict[str, Any]) -> None:
    from jarvis.channels import telegram
    isolated["cfg"]["telegram"] = {"token": "123456789:" + "A" * 35, "chat_id": 42}
    sent: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(telegram, "call", lambda method, data=None, timeout=40: sent.append((method, data or {})) or {"ok": True})
    card = db.add_card("Accord nécessaire", "n° 3 : Mail à x", "high", actions=[{"approval": 3}])
    assert telegram.push_card(card) and not telegram.push_card(card)
    assert len(sent) == 1 and sent[0][1]["chat_id"] == 42
    kb = sent[0][1]["reply_markup"]["inline_keyboard"][0]
    assert [b["callback_data"] for b in kb] == ["ap:3:y", "ap:3:n"]


def test_mac_notification_passes_text_as_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.delenv("JARVIS_TEST")
    monkeypatch.setattr(notify.subprocess, "Popen", lambda args, **kw: calls.append(args))
    evil = 'x" & do shell script "rm -rf ~" & "'
    notify.mac_notify("Titre", evil)
    assert calls[0][:-2] == notify.OSA and calls[0][-2:] == [evil, "Titre"]
    assert all(evil not in part for part in notify.OSA)


def _send_tool(sent: list[str]) -> None:
    registry.register(registry.Tool("envoyer", "envoie", {"type": "object", "properties": {"to": {"type": "string"}}}, "L2",
                                    lambda to: sent.append(to) or "envoyé", preview=lambda a: f"Mail à {a['to']}"))


def test_conversation_approval_runs_exactly_once(pushed: list[Any]) -> None:
    sent: list[str] = []
    _send_tool(sent)
    aid = approvals.ask("envoyer", {"to": "a@b.fr"})
    card = db.cards_since(0)[-1]
    assert card["title"] == "Accord nécessaire" and card["silent"] and card["actions"] == [{"approval": aid}] and "Mail à a@b.fr" in card["text"]
    assert "C'est fait" in approvals.decide(aid, True, "hud")
    assert "déjà traitée" in approvals.decide(aid, True, "telegram")
    assert "déjà été exécutée" in approvals.execute(aid)
    assert sent == ["a@b.fr"]
    assert db.one("SELECT COUNT(*) n FROM audit WHERE action='tool_done' AND tool='envoyer'")["n"] == 1


def test_rejected_or_failing_approval(pushed: list[Any]) -> None:
    sent: list[str] = []
    _send_tool(sent)
    aid = approvals.ask("envoyer", {"to": "a@b.fr"})
    assert "annulée" in approvals.decide(aid, False, "hud") and sent == []
    registry.register(registry.Tool("casse", "en panne", {"type": "object", "properties": {}}, "L2",
                                    lambda: (_ for _ in ()).throw(OSError("réseau")), preview=lambda a: "action"))
    aid2 = approvals.ask("casse", {})
    assert "a échoué" in approvals.decide(aid2, True, "hud")
    assert "déjà été exécutée" in approvals.execute(aid2)     # jamais rejouée après un échec
