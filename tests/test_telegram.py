"""Bot Telegram avec une fausse API : appairage, chat privé, orchestrateur, notes vocales, boutons d'accord."""
from __future__ import annotations

from typing import Any

import pytest

from jarvis.channels import telegram


class FakeOrch:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def handle(self, text: str, channel: str = "desk", emit: Any = None, on_event: Any = None) -> dict[str, Any]:
        self.calls.append((text, channel))
        return {"answer": f"Réponse à : {text}"}


@pytest.fixture
def tg(monkeypatch: pytest.MonkeyPatch, isolated: dict[str, Any]) -> Any:
    isolated["cfg"]["telegram"] = {"token": "123456789:" + "A" * 35, "chat_id": None}
    sent: list[tuple[str, dict[str, Any]]] = []
    orch = FakeOrch()
    monkeypatch.setattr(telegram, "call", lambda method, data=None, timeout=40: sent.append((method, data or {})) or {"ok": True})
    monkeypatch.setattr(telegram, "_orch", orch)
    monkeypatch.setattr(telegram, "_pair", None)

    class T:
        pass
    t = T()
    t.sent, t.orch, t.cfg = sent, orch, isolated["cfg"]  # type: ignore[attr-defined]
    return t


def msg(chat: int, text: str = "", **extra: Any) -> dict[str, Any]:
    return {"update_id": 1, "message": {"chat": {"id": chat}, "text": text, **extra}}


def texts(t: Any) -> list[str]:
    return [d["text"] for m, d in t.sent if m == "sendMessage"]


def test_inactive_without_token(isolated: dict[str, Any]) -> None:
    assert not telegram.configured() and not telegram.start()


def test_pairing_then_private_chat(tg: Any) -> None:
    telegram.on_update(msg(7, "bonjour"))
    assert texts(tg) == ["Ce bot est privé."] and tg.orch.calls == []
    code = telegram.mint_pair_code()
    telegram.on_update(msg(7, code))
    assert texts(tg)[-1] == "Appairé." and tg.cfg["telegram"]["chat_id"] == 7
    telegram.on_update(msg(7, code))                          # code à usage unique : désormais simple message
    telegram.on_update(msg(8, code))
    assert texts(tg)[-1] == "Ce bot est privé." and telegram.paired_chat() == 7
    telegram.on_update(msg(7, "quel temps demain ?"))
    assert tg.orch.calls[-1] == ("quel temps demain ?", "telegram") and texts(tg)[-1] == "Réponse à : quel temps demain, monsieur ?"


def test_pairing_code_dies_after_five_errors(tg: Any) -> None:
    code = telegram.mint_pair_code()
    for _ in range(5):
        telegram.on_update(msg(9, "00000000"))
    telegram.on_update(msg(9, code))
    assert tg.cfg["telegram"]["chat_id"] is None


def test_voice_note_is_transcribed(tg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    tg.cfg["telegram"]["chat_id"] = 5
    monkeypatch.setattr(telegram, "transcribe", lambda fid: f"texte de {fid}")
    telegram.on_update(msg(5, voice={"file_id": "abc"}))
    assert tg.orch.calls == [("texte de abc", "telegram")]


def test_approval_buttons(tg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    tg.cfg["telegram"]["chat_id"] = 5
    decided: list[tuple[int, bool, str]] = []
    monkeypatch.setattr("jarvis.daemon.approvals.decide", lambda aid, ok, via: decided.append((aid, ok, via)) or "Validé.")
    cq = {"id": "q1", "data": "ap:12:y", "message": {"message_id": 99, "chat": {"id": 5}}}
    telegram.on_update({"update_id": 2, "callback_query": cq})
    assert decided == [(12, True, "telegram")]
    assert ("answerCallbackQuery", {"callback_query_id": "q1", "text": "Validé."}) in tg.sent
    telegram.on_update({"update_id": 3, "callback_query": {**cq, "message": {"message_id": 1, "chat": {"id": 666}}}})
    assert len(decided) == 1 and tg.sent[-1][1]["text"].startswith("Refusé")


def test_push_card_requires_pairing(tg: Any) -> None:
    from jarvis import db
    card = db.add_card("Rappel", "Appeler la CAF", "high")
    assert not telegram.push_card(card)                        # pas encore appairé : rien ne part, la carte reste à pousser
    tg.cfg["telegram"]["chat_id"] = 5
    assert telegram.push_card(card) and not telegram.push_card(card)
    assert texts(tg) == ["Rappel — Appeler la CAF"]
