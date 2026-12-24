"""Commandes déterministes : reconnaissance, effets, faux positifs. Aucun appel modèle."""
from __future__ import annotations

import time

import pytest

from jarvis.agents import commands
from jarvis.tools import policy, registry
from test_agents_support import env, tools  # noqa: F401 — fixtures


@pytest.mark.parametrize("text", [
    "Salut, quel temps fait-il ?", "Bonjour Jarvis, qui est le maire de Nice ?", "merci de me rappeler demain à 9 h",
    "ça va être long ?", "Comment ça va la bourse aujourd'hui ?", "arrête tout de suite la musique", "stop",
    "ok", "d'accord", "oui", "valide le brouillon",
    "oublie ça", "liste mes tâches à faire", "salut ça va et sinon tu peux ouvrir Safari ?", "Bonne idée, cherche-moi un resto",
])
def test_not_a_command(env, tools, text: str):
    assert commands.handle(text, "desk") is None
    assert env.mem.remembered == env.mem.forgotten == env.mem.cleared == [] and not policy.stopped()


@pytest.mark.parametrize("text", ["Salut", "bonjour Jarvis", "Jarvis, bonsoir !", "coucou"])
def test_greetings_local(env, text: str):
    r = commands.handle(text, "desk")
    assert r is not None and r["action"] == "smalltalk" and not r["store"]
    assert r["answer"].startswith(("Bonjour", "Bonsoir"))


@pytest.mark.parametrize("text,starts", [
    ("ça va ?", ("Très bien", "Parfaitement", "Tout fonctionne")),
    ("Salut Jarvis, ça va ?", ("Très bien", "Parfaitement", "Tout fonctionne")),
    ("Comment allez-vous ?", ("Très bien", "Parfaitement", "Tout fonctionne")),
    ("Merci beaucoup Jarvis", ("Je vous en prie", "À votre service", "Avec plaisir")),
    ("merci, c'est parfait", ("Je vous en prie", "À votre service", "Avec plaisir")),
    ("Au revoir", ("À bientôt", "Bonne")),
    ("merci, bonne nuit", ("Bonne nuit",)),
])
def test_smalltalk_local_and_short(env, text: str, starts: tuple[str, ...]):
    r = commands.handle(text, "desk")
    assert r is not None and r["action"] == "smalltalk" and r["answer"].startswith(starts) and len(r["answer"]) < 60


def test_smalltalk_varies(env):
    assert len({commands.handle("merci", "desk")["answer"] for _ in range(40)}) > 1  # type: ignore[index]


def test_bare_wake_word(env):
    assert commands.handle("Jarvis ?", "desk")["answer"] == "Oui, monsieur ?"  # type: ignore[index]


@pytest.mark.parametrize("text", ["stop tout", "Jarvis, arrête tout !", "arrête toutes les tâches", "stoppe tout maintenant",
                                  "arrête tout de suite"])
def test_stop_all_then_resume(env, text: str):
    r = commands.handle(text, "telegram")
    assert r is not None and r["action"] == "stop" and policy.stopped() and "reprends tout" in r["answer"]
    r = commands.handle("Reprends tout.", "telegram")
    assert r is not None and r["action"] == "resume" and not policy.stopped()


@pytest.mark.parametrize("text,aid,ok", [
    ("valide 7", 7, True), ("Valide la 7.", 7, True), ("refuse 12", 12, False), ("refuse la demande n° 12", 12, False),
    ("approuve l'accord 3", 3, True), ("valide le numéro 9", 9, True), ("rejette 4", 4, False),
])
def test_approvals(env, text: str, aid: int, ok: bool):
    r = commands.handle(text, "desk")
    assert r is not None and r["action"] == "approval" and not r["store"]
    assert env.appr.decided == [(aid, ok, "desk")] and r["answer"].startswith(f"#{aid}")


@pytest.mark.parametrize("text,fact", [
    ("Souviens-toi que je préfère le thé vert.", "je préfère le thé vert"),
    ("Jarvis, retiens que ma sœur s'appelle Julie", "ma sœur s'appelle Julie"),
    ("N’oublie pas que Sarah arrive jeudi", "Sarah arrive jeudi"),
])
def test_remember(env, text: str, fact: str):
    r = commands.handle(text, "desk")
    assert r is not None and r["action"] == "remember" and r["store"]
    assert env.mem.remembered == [fact]


def test_forget_fact(env):
    r = commands.handle("Oublie que j'aime le café", "desk")
    assert r is not None and r["action"] == "forget" and "corbeille" in r["answer"]
    assert env.mem.forgotten == ["j'aime le café"]
    env.mem.removed = []
    assert commands.handle("oublie que je fume", "desk")["answer"].startswith("Je ne trouve rien")  # type: ignore[index]


@pytest.mark.parametrize("text", ["oublie la conversation", "Efface l'historique", "oublie ce qu'on vient de dire"])
def test_forget_conversation(env, text: str):
    r = commands.handle(text, "desk")
    assert r is not None and r["action"] == "forget_conversation" and not r["store"]
    assert env.mem.cleared == ["desk"] and env.mem.forgotten == []


@pytest.mark.parametrize("text", ["Que sais-tu de moi ?", "qu'est-ce que tu sais sur moi", "dis-moi ce que tu sais de moi"])
def test_what_i_know(env, text: str):
    r = commands.handle(text, "desk")
    assert r is not None and r["action"] == "memory" and "ESSCA" in r["answer"]


def test_task_status_and_start(env, tools):
    r = commands.handle("Où en sont les tâches ?", "desk")
    assert r is not None and r["action"] == "task" and r["answer"] == "1 tâche : n° 42 en cours : Comparer les forfaits mobiles."
    r = commands.handle("Tâche : comparer les forfaits mobiles", "desk")
    assert r is not None and tools["task_start"] == [{"goal": "comparer les forfaits mobiles"}]
    assert r["answer"].startswith("Entendu, monsieur : tâche n° 42 lancée")


def test_task_tools_missing(env):
    assert "pas disponible" in commands.handle("où en sont les tâches", "desk")["answer"]  # type: ignore[index]


def test_task_start_refused_when_stopped(env, tools):
    policy.stop_all("test")
    r = commands.handle("tâche : préparer le dossier", "desk")
    assert r is not None and r["answer"].startswith("Je n'ai pas pu lancer la tâche : arrêt d'urgence") and "task_start" not in tools


@pytest.mark.parametrize("res,phrase", [
    ('{"id": 3}', "tâche n° 3 lancée"), ("7", "tâche n° 7 lancée"), ("Tâche 8 créée.", "Tâche 8 créée."),
    ("ERREUR: base verrouillée", "Je n'ai pas pu lancer la tâche : base verrouillée."),
])
def test_task_phrase(res: str, phrase: str):
    assert phrase in commands.task_phrase(res)


def test_command_failure_is_spoken(env, monkeypatch):
    import jarvis.memory

    def broken():
        raise RuntimeError("base verrouillée")
    monkeypatch.setattr(jarvis.memory, "get", broken, raising=False)
    r = commands.handle("retiens que j'ai cours lundi", "desk")
    assert r is not None and r["action"] == "error" and "base verrouillée" in r["answer"]


def test_task_status_lists_none(env):
    registry.register(registry.Tool("task_status", "x", {"type": "object", "properties": {}}, "L0", lambda: []))
    assert commands.handle("où en sont les tâches ?", "desk")["answer"] == "Aucune tâche en cours, monsieur."  # type: ignore[index]


@pytest.mark.parametrize("text,ok", [("oui", True), ("vas-y", True), ("ok fais-le", True), ("non", False), ("annule", False)])
def test_yes_no_answers_latest_pending_approval(env, text: str, ok: bool):
    env.appr.pending = 9
    r = commands.handle(text)
    assert r is not None and r["action"] == "approval" and env.appr.decided[-1][:2] == (9, ok)


@pytest.mark.parametrize("text,item", [("Note acheter de la créatine et protéine", "acheter de la créatine et protéine"),
                                       ("note dans mon cahier que je dois appeler la CAF", "je dois appeler la CAF"),
                                       ("note : acheter du pain", "acheter du pain")])
def test_note_goes_to_the_cahier_for_real(env, text: str, item: str):
    from jarvis import config
    r = commands.handle(text)
    assert r is not None and r["action"] == "note" and item in r["answer"]
    assert item[:1].upper() + item[1:] in (config.notes_dir() / "Cahier.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("text", ["quelle heure est-il ?", "Il est quelle heure", "Jarvis, quelle heure est-il à Paris ?"])
def test_time_is_read_on_the_paris_clock_never_invented(env, text: str):
    import datetime
    from zoneinfo import ZoneInfo
    r = commands.handle(text)
    now = datetime.datetime.now(ZoneInfo("Europe/Paris"))
    assert r is not None and r["action"] == "time" and f"{now.hour} h" in r["answer"]


@pytest.mark.parametrize("text", ["Cite moi ce qu'il y a écrit dans le cahier", "Mon cahier de notes dit quoi", "lis mon cahier"])
def test_cahier_is_read_without_model(env, text: str):
    commands.handle("note acheter du pain")
    r = commands.handle(text)
    assert r is not None and "Acheter du pain" in r["answer"]


def test_reminder_without_hour_keeps_a_draft_completed_by_next_message(env):
    """Telegram, 2026-10-12 : « Rappel important … » puis « A partir de 8h » -> « C'est fait. » mensonger, rien créé."""
    from jarvis.daemon import scheduler
    r = commands.handle("Rappel important prendre un rdv chez le dentiste et le dermatologue", "telegram")
    assert r is not None and "à quelle heure" in r["answer"] and scheduler.active_urgent() == []
    r = commands.handle("A partir de 8h", "telegram")
    row = scheduler.active_urgent()[0]
    assert "Rappel urgent n°" in r["answer"] and row["text"] == "Prendre un rdv chez le dentiste et le dermatologue"
    assert time.strftime("%H:%M", time.localtime(row["due"])) == "08:00"


@pytest.mark.parametrize("text", ["rappelle-moi ce que j'ai dit hier", "rappelle-moi le nom de mon dentiste"])
def test_recall_questions_are_not_reminders(env, text: str):
    assert commands.handle(text) is None


def test_plain_reminder_and_rappelle_toi(env):
    from jarvis.daemon import scheduler
    r = commands.handle("rappelle-moi dans 3 heures de sortir le linge")
    assert r is not None and r["answer"].startswith("Rappel n°") and scheduler.upcoming()[0]["urgent"] == 0
    assert commands.handle("rappelle-toi que ma sœur s'appelle Emma")["action"] == "remember"


def test_greeting_then_note_then_rename(env):
    from jarvis import config
    r = commands.handle("Salut Jarvis. Note comme idée : rappel avec la notion du « j'ai du temps »", "telegram")
    assert r is not None and r["action"] == "note"
    r = commands.handle("Non, tu la renommes. Rappel avec temps libre. Voilà.", "telegram")
    assert r is not None and "« Rappel avec temps libre »" in r["answer"]
    assert (config.notes_dir() / "Cahier.md").read_text(encoding="utf-8").strip().endswith("Rappel avec temps libre")
