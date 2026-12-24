"""Rappels urgents (demande du 2026-10-11 : « 0 bug, précision chirurgicale ») : heure lue sans modèle, relance toutes les
2 h sur la grille d'origine jusqu'à « c'est fait », jamais deux envois pour une même échéance, rattrapage unique après arrêt."""
from __future__ import annotations

import datetime
import threading
import time
from typing import Any

import pytest

from jarvis import db
from jarvis.daemon import notify as notify_mod, scheduler, when

PARIS = when.PARIS
NOW = datetime.datetime(2026, 10, 11, 17, 20, tzinfo=PARIS)          # dimanche 11 octobre 2026, 17 h 20


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    monkeypatch.setattr(notify_mod, "notify", lambda title, text, **kw: out.append({"title": title, "text": text, **kw}) or {})
    monkeypatch.setattr(scheduler, "_quiet_window", lambda ts: None)  # heures calmes testées à part
    return out


# ─────────── lecture de l'heure ───────────
@pytest.mark.parametrize("phrase,expected", [
    ("Rappel urgent à 18h : appeler la banque", "dimanche 11 octobre à 18 h 00"),
    ("rappelle-moi à 9h de payer le loyer", "lundi 12 octobre à 9 h 00"),          # 9 h déjà passée -> demain
    ("dans 2 heures", "dimanche 11 octobre à 19 h 20"),
    ("dans 1h30", "dimanche 11 octobre à 18 h 50"),
    ("dans une heure et demie", "dimanche 11 octobre à 18 h 50"),
    ("dans 45 minutes", "dimanche 11 octobre à 18 h 05"),
    ("ce soir à 8h", "dimanche 11 octobre à 20 h 00"),
    ("demain matin à 7h30", "lundi 12 octobre à 7 h 30"),
    ("demain soir à 9 heures", "lundi 12 octobre à 21 h 00"),
    ("après-demain à 14h", "mardi 13 octobre à 14 h 00"),
    ("lundi à 10h", "lundi 12 octobre à 10 h 00"),
    ("dimanche à 18h", "dimanche 11 octobre à 18 h 00"),                       # aujourd'hui, plus tard
    ("dimanche à 17h", "dimanche 18 octobre à 17 h 00"),                       # aujourd'hui mais passé -> dans 7 jours
    ("le 15 octobre à 9h", "jeudi 15 octobre à 9 h 00"),
    ("le 3/11 à 8h15", "mardi 3 novembre à 8 h 15"),
    ("à 9 heures et quart", "lundi 12 octobre à 9 h 15"),
    ("à 10h moins le quart", "lundi 12 octobre à 9 h 45"),
    ("à 6h du soir", "dimanche 11 octobre à 18 h 00"),
    ("à midi et demie", "lundi 12 octobre à 12 h 30"),
])
def test_time_is_read_exactly(phrase: str, expected: str) -> None:
    assert when.say(when.parse(phrase, NOW).at)[: len(expected)] == expected


@pytest.mark.parametrize("phrase", ["demain", "ce soir", "à 25h", "le 31 février à 9h", "aujourd'hui à 10h", "dans 0 minutes"])
def test_missing_or_impossible_time_is_refused_never_guessed(phrase: str) -> None:
    with pytest.raises(when.WhenError):
        when.parse(phrase, NOW)


def test_task_text_is_kept_intact() -> None:
    w = when.parse("Rappel urgent à 18h : prendre le train de 19h30", NOW)
    assert when.say(w.at).endswith("18 h 00") and "19h30" in when.strip("Rappel urgent à 18h : prendre le train de 19h30", w.spans)


# ─────────── grille de relance ───────────
def test_nag_grid_follows_original_hour() -> None:
    due = NOW.replace(hour=18, minute=0).timestamp()
    assert scheduler.next_nag(due, 7200, due + 1) == due + 7200                          # 18 h -> 20 h
    assert scheduler.next_nag(due + 7200, 7200, due + 7200 + 3) == due + 2 * 7200        # 20 h -> 22 h


def test_after_downtime_one_catch_up_then_grid_resumes(sent: list[dict[str, Any]]) -> None:
    due = NOW.replace(hour=18, minute=0).timestamp()
    late_now = due + 5 * 3600 + 600                                                      # Jarvis arrêté jusqu'à 23 h 10
    assert scheduler.next_nag(due, 7200, late_now) == due + 6 * 3600                     # prochaine : minuit (grille), pas une rafale


def test_quiet_hours_push_nag_to_their_end(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis.tools import policy
    monkeypatch.setattr(policy, "rules", lambda: {"quiet_hours": {"start": "22:30", "end": "07:30"}})
    due = datetime.datetime(2026, 10, 11, 22, 0).timestamp()                             # relance prévue à minuit
    nxt = datetime.datetime.fromtimestamp(scheduler.next_nag(due, 7200, due + 1))
    assert (nxt.day, nxt.hour, nxt.minute) == (12, 7, 30)


# ─────────── déclenchements ───────────
def _urgent(due: float, text: str = "Appeler la banque") -> int:
    return scheduler.add(text, due, urgent=True)


def test_fires_at_time_then_every_two_hours_until_done(sent: list[dict[str, Any]]) -> None:
    t0 = time.time() + 60
    rid = _urgent(t0)
    assert scheduler.fire_due(t0 - 1) == 0 and not sent                                  # pas avant l'heure
    assert scheduler.fire_due(t0 + 1) == 1 and sent[-1]["priority"] == "high"
    assert sent[-1]["actions"] == [{"done_reminder": rid}] and "relance" not in sent[-1]["text"].split("\n")[0]
    assert scheduler.fire_due(t0 + 2) == 0                                               # jamais deux fois la même échéance
    assert scheduler.fire_due(t0 + 7200 + 1) == 1 and "(relance n° 1)" in sent[-1]["text"]
    assert scheduler.fire_due(t0 + 2 * 7200 + 1) == 1 and "(relance n° 2)" in sent[-1]["text"]
    assert scheduler.ack(rid) and not scheduler.ack(rid)
    assert scheduler.fire_due(t0 + 10 * 7200) == 0 and len(sent) == 3                    # fait : plus rien, jamais


def test_concurrent_loops_send_once(sent: list[dict[str, Any]]) -> None:
    t0 = time.time() - 1
    _urgent(t0)
    db.conn()
    threads = [threading.Thread(target=scheduler.fire_due, args=(t0 + 5,)) for _ in range(6)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert len(sent) == 1


def test_ack_before_time_means_it_never_fires(sent: list[dict[str, Any]]) -> None:
    t0 = time.time() + 600
    rid = _urgent(t0)
    assert scheduler.ack(rid) and scheduler.fire_due(t0 + 1) == 0 and not sent


def test_plain_reminders_unchanged(sent: list[dict[str, Any]]) -> None:
    t0 = time.time() - 1
    scheduler.add("Sortir le linge", t0)
    assert scheduler.fire_due(t0 + 1) == 1 and scheduler.fire_due(t0 + 7201) == 0 and sent[0]["title"] == "Rappel"


def test_old_database_gets_new_columns() -> None:
    db.x("DROP TABLE reminders")
    db.x("CREATE TABLE reminders (id INTEGER PRIMARY KEY, created REAL NOT NULL, due REAL NOT NULL, text TEXT NOT NULL, "
         "kind TEXT NOT NULL DEFAULT 'reminder', channel TEXT NOT NULL DEFAULT 'desk', status TEXT NOT NULL DEFAULT 'pending', fired REAL)")
    rid = scheduler.add("x", time.time() + 99, urgent=True)
    assert scheduler.get(rid)["urgent"] == 1


# ─────────── commandes (« rappel urgent … », « c'est fait ») ───────────
def test_voice_command_creates_urgent_reminder(sent: list[dict[str, Any]]) -> None:
    from jarvis.agents import commands
    before = time.time()
    r = commands.handle("Jarvis, rappelle-moi dans 2 heures d'appeler la banque, c'est urgent")
    assert r is not None and "Rappel urgent n°" in r["answer"] and "« Appeler la banque »" in r["answer"]
    row = scheduler.active_urgent()[0]
    assert row["text"] == "Appeler la banque" and abs(float(row["due"]) - (before + 7200)) < 61


def test_urgent_without_hour_asks_and_creates_nothing() -> None:
    from jarvis.agents import commands
    r = commands.handle("rappel urgent : payer le loyer")
    assert r is not None and "à quelle heure" in r["answer"] and scheduler.active_urgent() == []


def test_cest_fait_acks_the_single_fired_one(sent: list[dict[str, Any]]) -> None:
    from jarvis.agents import commands
    t0 = time.time() - 1
    a, b = _urgent(t0, "Appeler la banque"), _urgent(time.time() + 9999, "Payer le loyer")
    scheduler.fire_due(t0 + 1)
    r = commands.handle("C'est fait !")
    assert r is not None and "Appeler la banque" in r["answer"] and scheduler.get(a)["status"] == "done"
    assert scheduler.get(b)["status"] == "pending"


def test_cest_fait_never_guesses_between_several(sent: list[dict[str, Any]]) -> None:
    from jarvis.agents import commands
    t0 = time.time() - 1
    a, b = _urgent(t0, "Appeler la banque"), _urgent(t0, "Payer le loyer")
    scheduler.fire_due(t0 + 1)
    r = commands.handle("c'est fait")
    assert r is not None and "Lequel" in r["answer"] and scheduler.get(a)["status"] == scheduler.get(b)["status"] == "pending"
    assert "plus de relance" in commands.handle(f"c'est fait {b}")["answer"] and scheduler.get(b)["status"] == "done"
    assert "plus de relance" in commands.handle("c'est fait pour la banque")["answer"] and scheduler.get(a)["status"] == "done"


def test_list_and_cancel(sent: list[dict[str, Any]]) -> None:
    from jarvis.agents import commands
    rid = _urgent(time.time() + 3600, "Payer le loyer")
    assert "URGENT : Payer le loyer" in commands.handle("mes rappels")["answer"]
    assert "annulé" in commands.handle(f"annule le rappel {rid}")["answer"] and scheduler.get(rid)["status"] == "cancelled"


# ─────────── Telegram : bouton « C'est fait » ───────────
def test_telegram_button_marks_done(monkeypatch: pytest.MonkeyPatch, sent: list[dict[str, Any]]) -> None:
    from jarvis.channels import telegram
    rid = _urgent(time.time() - 1)
    calls: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(telegram, "paired_chat", lambda: 42)
    monkeypatch.setattr(telegram, "configured", lambda: True)
    monkeypatch.setattr(telegram, "call", lambda m, d=None, timeout=40: calls.append((m, d or {})) or {"ok": True})
    card = db.add_card("Rappel urgent", "Appeler la banque", "high", "scheduler", False, [{"done_reminder": rid}])
    assert telegram.push_card(card)
    kb = next(d for m, d in calls if m == "sendMessage")["reply_markup"]["inline_keyboard"]
    assert kb == [[{"text": "✅ C'est fait", "callback_data": f"rm:{rid}:done"}]]
    telegram.on_callback({"id": "q", "data": f"rm:{rid}:done", "message": {"chat": {"id": 42}, "message_id": 7}})
    assert scheduler.get(rid)["status"] == "done"
    telegram.on_callback({"id": "q", "data": f"rm:{rid}:done", "message": {"chat": {"id": 99}, "message_id": 7}})  # inconnu : rien


def test_llm_tool_can_create_urgent(sent: list[dict[str, Any]]) -> None:
    from jarvis.daemon import tools
    at = (datetime.datetime.now() + datetime.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")
    assert "URGENT" in tools.remind_me("Rendre le dossier", at, urgent=True)
    assert scheduler.active_urgent()[0]["text"] == "Rendre le dossier"


@pytest.mark.parametrize("said,task", [("Rappel urgent demain à 9h : test de Jarvis", "Test de Jarvis"),
                                       ("Jarvis, rappel urgent demain à 9h : appeler maman, Jarvis", "Appeler maman")])
def test_jarvis_inside_the_task_is_kept(sent: list[dict[str, Any]], said: str, task: str) -> None:
    from jarvis.agents import commands
    assert f"« {task} »" in commands.handle(said)["answer"]
