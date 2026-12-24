"""Rappels et minuteurs : déclenchés une seule fois (même en concurrence), rattrapage après arrêt, outils du groupe « tasks »."""
from __future__ import annotations

import datetime
import threading
import time
from typing import Any

import pytest

from jarvis.daemon import scheduler, tools
from jarvis.tools import policy, registry


@pytest.fixture
def notes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, dict[str, Any]]]:
    out: list[tuple[str, str, dict[str, Any]]] = []
    monkeypatch.setattr("jarvis.daemon.notify.notify", lambda title, text, **kw: out.append((title, text, kw)) or {})
    return out


def test_reminder_fires_exactly_once(notes: list[Any]) -> None:
    scheduler.add("Appeler la CAF", time.time() - 1)
    scheduler.add("Plus tard", time.time() + 3600)
    assert scheduler.fire_due() == 1 and scheduler.fire_due() == 0
    assert notes == [("Rappel", "Appeler la CAF", {"priority": "high", "source": "scheduler"})]
    assert [r["text"] for r in scheduler.upcoming()] == ["Plus tard"]


def test_concurrent_ticks_fire_once(notes: list[Any]) -> None:
    for i in range(5):
        scheduler.add(f"r{i}", time.time() - 1)
    threads = [threading.Thread(target=scheduler.fire_due) for _ in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert sorted(n[1] for n in notes) == [f"r{i}" for i in range(5)]


def test_catch_up_after_downtime_mentions_delay(notes: list[Any]) -> None:
    scheduler.add("Réviser le partiel", time.time() - 3 * 3600)
    scheduler.fire_due()
    assert "Jarvis était arrêté" in notes[0][1]


def test_cancel_and_timer(notes: list[Any]) -> None:
    rid = scheduler.add("annulé", time.time() - 1)
    assert scheduler.cancel(rid) and not scheduler.cancel(rid)
    assert scheduler.fire_due() == 0
    tools.timer(0.0001, "pâtes")
    time.sleep(0.05)
    scheduler.fire_due()
    assert notes == [("Minuteur", "Minuteur terminé : pâtes", {"priority": "high", "source": "scheduler"})]


def test_parse_when() -> None:
    now = datetime.datetime(2026, 10, 8, 20, 0)
    assert scheduler.parse_when("21:15", now) == datetime.datetime(2026, 10, 8, 21, 15).timestamp()
    assert scheduler.parse_when("7h", now) == datetime.datetime(2026, 10, 9, 7, 0).timestamp()
    assert scheduler.parse_when("2026-10-09T08:30", now) == datetime.datetime(2026, 10, 9, 8, 30).timestamp()
    assert scheduler.parse_when("2026-10-09T08:30:00Z") == datetime.datetime(2026, 10, 9, 8, 30, tzinfo=datetime.timezone.utc).timestamp()
    with pytest.raises(ValueError):
        scheduler.parse_when("demain matin")


def test_task_tools_registered_and_working(notes: list[Any]) -> None:
    tools.register()
    assert {t for t in registry.names("tasks")} == {"remind_me", "timer", "task_start", "task_status", "task_cancel"}
    assert registry.get("task_status").level == "L0"  # type: ignore[union-attr]
    future = (datetime.datetime.now() + datetime.timedelta(hours=2)).isoformat(timespec="minutes")
    assert "programmé" in tools.remind_me("Sortir le linge", future)
    with pytest.raises(ValueError):
        tools.remind_me("trop tard", "2020-01-01T10:00")
    assert "lancée" in tools.task_start("Range mes notes de cours")
    st = tools.task_status()
    assert st["en_cours"][0]["but"] == "Range mes notes de cours" and st["rappels"][0]["texte"] == "Sortir le linge"
    tid = st["en_cours"][0]["id"]
    assert "annulée" in tools.task_cancel(tid)
    with pytest.raises(ValueError):
        tools.task_cancel(tid)
    policy.stop_all("test")
    assert "arrêt d'urgence" in tools.task_start("autre chose")
