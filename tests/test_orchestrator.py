"""Orchestrateur hors ligne : réponse directe, délégation unique diffusée telle quelle, délégations parallèles + synthèse,
fraîcheur, erreurs de modèle, événements, mémoire, budget du prompt."""
from __future__ import annotations

import json
import threading
from typing import Any

import pytest

from jarvis import db
from jarvis.agents import orchestrator as orch, persona, specialists
from jarvis.agents.orchestrator import Orchestrator
from jarvis.tools import registry
from test_agents_support import FakeLLMError, agent, ask, env, tools  # noqa: F401 — fixtures

KEYS = {"answer", "agents", "tools", "nodes", "about_notes", "action", "ms_first", "ms_total"}


def run(text: str, o: Orchestrator | None = None) -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
    out: list[str] = []
    events: list[dict[str, Any]] = []
    res = (o or Orchestrator()).handle(text, "desk", emit=out.append, on_event=events.append)
    return res, out, events


def tool_names(call: dict[str, Any]) -> list[str]:
    return [t["function"]["name"] for t in call["tools"] or []]


def test_direct_answer_streamed_and_stored(env, tools):
    env.llm.chats = [[("text", "La photosynthèse transforme "), ("text", "la lumière en énergie chimique.")]]
    res, out, events = run("Explique-moi la photosynthèse")
    assert set(res) == KEYS
    assert out == ["La photosynthèse transforme ", "la lumière en énergie chimique."]
    assert res["answer"] == "La photosynthèse transforme la lumière en énergie chimique."
    assert res["agents"] == [] and res["tools"] == [] and res["action"] is None and events == []
    call = env.llm.chat_calls[0]
    assert call["tier"] == "fast" and call["tool_choice"] is None
    assert tool_names(call) == ["ask_web", "ask_mac", "ask_memory", "ask_agenda", "task_start"]
    assert call["messages"][-1] == {"role": "user", "content": "Explique-moi la photosynthèse"}
    assert env.mem.turns == [("desk", "Explique-moi la photosynthèse", res["answer"], {"agents": [], "tools": [], "action": None})]
    assert isinstance(res["ms_first"], int) and 0 <= res["ms_first"] <= res["ms_total"]


def test_single_delegation_streamed_directly(env, tools):
    env.mem.hist = [{"role": "user", "content": "On part à Nice demain."}, {"role": "assistant", "content": "Très bien."}]
    env.llm.chats = [[("tool_calls", [ask("ask_web", request="Météo à Nice demain")])]]
    env.llm.agents["Météo à Nice demain"] = agent(("weather", {"city": "Nice", "days": 2}),
                                                  say=("Demain à Nice, ", "22 degrés, d'après Météo-France."))
    res, out, events = run("Quel temps fera-t-il demain ?")
    assert len(env.llm.chat_calls) == 1                                   # aucune synthèse
    assert out == ["Un instant, je regarde.", " Demain à Nice, ", "22 degrés, d'après Météo-France."]
    assert res["answer"] == "Un instant, je regarde. Demain à Nice, 22 degrés, d'après Météo-France."
    assert events == [{"t": "agent", "name": "web", "title": "Recherche web"}, {"t": "tool", "name": "weather"}]
    assert res["agents"] == ["web"] and res["tools"] == ["weather"]
    call = env.llm.run_calls[0]
    assert call["messages"][1:] == env.mem.hist + [{"role": "user", "content": "Météo à Nice demain"}]
    assert env.mem.turns[0][3] == {"agents": ["web"], "tools": ["weather"], "action": None}
    assert env.mem.queries == ["Quel temps fera-t-il demain ?"]           # contexte calculé une seule fois


def test_orchestrator_text_replaces_filler(env, tools):
    env.llm.chats = [[("text", "Je regarde vos rendez-vous."), ("tool_calls", [ask("ask_agenda", request="Agenda de demain")])]]
    env.llm.agents["Agenda de demain"] = agent(("calendar_events", {"day": "demain"}), say=("Un dîner à 20 h.",))
    res, out, _ = run("Qu'est-ce que j'ai demain ?")
    assert out == ["Je regarde vos rendez-vous.", " Un dîner à 20 h."]


def test_parallel_delegations_then_synthesis(env, tools):
    db.conn()       # base créée d'avance : deux 1res connexions simultanées sur un fichier neuf échouent (db.py, signalé)
    both = threading.Barrier(2, timeout=3)                                # échoue si les agents tournent l'un après l'autre
    env.llm.chats = [[("tool_calls", [ask("ask_web", request="Météo à Nice demain"), ask("ask_agenda", request="Agenda de demain")])],
                     [("text", "Il fera 22 degrés, "), ("text", "et vous dînez à 20 h.")]]
    env.llm.agents["Météo à Nice demain"] = agent(("weather", {"city": "Nice"}), say=("Grand soleil, 22 degrés.",), before=both.wait)
    env.llm.agents["Agenda de demain"] = agent(("calendar_events", {}), say=("Dîner à 20 h.",), before=both.wait)
    res, out, events = run("Quel temps demain et qu'ai-je prévu ?")
    assert len(env.llm.run_calls) == 2
    synth = env.llm.chat_calls[1]
    assert synth["tools"] is None and synth["tier"] == "fast" and synth["tool_choice"] is None
    data = synth["messages"][1]["content"]
    assert "[Recherche web]\nGrand soleil, 22 degrés." in data and "[Organisation]\nDîner à 20 h." in data and "ÉCHEC" not in data
    assert out == ["Un instant, je regarde.", " Il fera 22 degrés, ", "et vous dînez à 20 h."]
    assert res["agents"] == ["web", "agenda"] and sorted(res["tools"]) == ["calendar_events", "weather"]
    assert [e for e in events if e["t"] == "agent"] == [{"t": "agent", "name": "web", "title": "Recherche web"},
                                                       {"t": "agent", "name": "agenda", "title": "Organisation"}]


def test_parallel_agent_failure_reported_to_synthesis(env, tools):
    env.llm.chats = [[("tool_calls", [ask("ask_web", request="A"), ask("ask_agenda", request="B")])], [("text", "Synthèse.")]]
    env.llm.agents["A"] = FakeLLMError()
    env.llm.agents["B"] = agent(say=("Rien demain.",))
    res, _, _ = run("A et B ?")
    assert "[Recherche web]\nÉCHEC (FakeLLMError)" in env.llm.chat_calls[1]["messages"][1]["content"]
    assert res["answer"].endswith("Synthèse.")


def test_synthesis_failure_falls_back_to_raw_answers(env, tools):
    env.llm.chats = [[("tool_calls", [ask("ask_web", request="A"), ask("ask_agenda", request="B")])], FakeLLMError()]
    env.llm.agents["A"] = agent(say=("Il pleut.",))
    env.llm.agents["B"] = agent(say=("Rien demain.",))
    res, _, _ = run("A et B ?")
    assert res["answer"] == "Un instant, je regarde. Il pleut. Rien demain."


@pytest.mark.parametrize("text", ["Qui est le maire de Nice ?", "Quelles sont les actualités ?", "Que dit lemonde.fr ce matin ?",
                                  "Combien coûte une PS5 ?", "Quel temps fait-il ?", "Qui a gagné le match hier soir ?"])
def test_fresh_question_forces_delegation(env, tools, text: str):
    env.llm.chats = [[("text", "…")]]
    run(text)
    assert env.llm.chat_calls[0]["tool_choice"] == "required"


@pytest.mark.parametrize("text", ["Explique-moi la photosynthèse", "Écris un haïku sur la mer", "Combien font 17 fois 23 ?"])
def test_stable_question_not_forced(env, tools, text: str):
    env.llm.chats = [[("text", "…")]]
    run(text)
    assert env.llm.chat_calls[0]["tool_choice"] is None


def test_short_follow_up_after_web_is_forced(env, tools):
    o = Orchestrator()
    env.llm.chats = [[("tool_calls", [ask("ask_web", request="Météo à Nice demain")])], [("text", "…")], [("text", "…")]]
    env.llm.agents["Météo à Nice demain"] = agent(("weather", {"city": "Nice"}), say=("22 degrés.",))
    run("Quel temps demain à Nice ?", o)
    run("Et à Paris ?", o)
    assert env.llm.chat_calls[1]["tool_choice"] == "required"
    run("Et à Paris ?", Orchestrator())                                   # sans recherche récente : pas forcé
    assert env.llm.chat_calls[2]["tool_choice"] is None


def test_unavailable_specialists_not_offered_and_no_forcing(env):
    registry.register(registry.Tool("memory_search", "x", {"type": "object", "properties": {"query": {"type": "string"}}}, "L0",
                                    lambda query: []))
    env.llm.chats = [[("text", "Je ne peux pas consulter le web pour le moment.")]]
    run("Qui est le maire de Nice ?")
    call = env.llm.chat_calls[0]
    assert tool_names(call) == ["ask_memory"] and call["tool_choice"] is None
    assert "ask_web" not in call["messages"][0]["content"] and "task_start" not in call["messages"][0]["content"]


def test_unknown_delegation_ignored(env, tools):
    env.llm.chats = [[("tool_calls", [ask("ask_phone", request="appelle Paul")])]]
    res, _, _ = run("Appelle Paul")
    assert res["answer"] == orch.NO_ANSWER and env.llm.run_calls == []


def test_missing_request_uses_user_text(env, tools):
    env.llm.chats = [[("tool_calls", [ask("ask_memory")])]]
    env.llm.agents["Comment s'appelle ma sœur ?"] = agent(("memory_search", {"query": "sœur"}), say=("Elle s'appelle Julie.",))
    res, _, events = run("Comment s'appelle ma sœur ?")
    assert res["answer"] == "Elle s'appelle Julie."                      # l'agent Mémoire n'a pas de phrase d'attente
    assert res["nodes"] == ["n1"] and res["about_notes"] and {"t": "hint", "nodes": ["n1"]} in events


def test_empty_specialist_answer(env, tools):
    env.llm.chats = [[("tool_calls", [ask("ask_web", request="x")])]]
    env.llm.agents["x"] = agent(say=())
    assert run("Cherche x")[0]["answer"] == "Un instant, je regarde. " + orch.NO_ANSWER


def test_task_start_delegation(env, tools):
    env.llm.chats = [[("tool_calls", [ask("task_start", goal="Comparer les forfaits mobiles à moins de 15 euros")])]]
    res, _, events = run("Compare-moi les forfaits mobiles à moins de 15 euros, prends ton temps")
    assert tools["task_start"] == [{"goal": "Comparer les forfaits mobiles à moins de 15 euros"}]
    assert res["answer"].startswith("Entendu, monsieur : tâche n° 42 lancée") and res["action"] == "task"
    assert {"t": "tool", "name": "task_start"} in events


def test_approval_announced_not_executed(env, tools):
    registry.register(registry.Tool("mail_send", "x", {"type": "object", "properties": {"to": {"type": "string"}}}, "L2",
                                    lambda to: "parti", preview=lambda a: f"Mail à {a['to']}"))
    script = agent(("mail_send", {"to": "paul@exemple.fr"}), say=("Le mail attend votre accord : dites « valide 5 ».",))
    env.llm.chats = [[("tool_calls", [ask("ask_agenda", request="Écrire à Paul")])]]
    env.llm.agents["Écrire à Paul"] = script
    res, _, _ = run("Écris à Paul que j'arrive")
    assert script.results == ["EN ATTENTE DE VOTRE ACCORD (#5) : Mail à paul@exemple.fr"]
    assert env.appr.asked == [("mail_send", {"to": "paul@exemple.fr"})] and "valide 5" in res["answer"]


def test_llm_error_gives_clean_phrase(env, tools):
    env.llm.chats = [FakeLLMError("429 Too Many Requests")]
    res, out, _ = run("Explique-moi la relativité")
    assert res["answer"] == orch.SATURATED and out == [orch.SATURATED] and res["action"] == "error"
    assert env.mem.turns == []                                            # un échec n'encombre pas l'historique


def test_llm_error_in_specialist_after_filler(env, tools):
    env.llm.chats = [[("tool_calls", [ask("ask_web", request="x")])]]
    env.llm.agents["x"] = FakeLLMError()
    res, _, _ = run("Cherche x")
    assert res["answer"] == "Un instant, je regarde. " + orch.INTERRUPTED


def test_commands_skip_model(env, tools):
    res, out, _ = run("Jarvis, stop tout")
    assert res["action"] == "stop" and out == [res["answer"]] and env.llm.chat_calls == [] and env.mem.turns == []
    res, _, _ = run("Souviens-toi que je préfère le thé")
    assert res["action"] == "remember" and env.mem.turns[0][1] == "Souviens-toi que je préfère le thé"
    res, _, _ = run("merci")
    assert res["action"] == "smalltalk" and len(env.mem.turns) == 1 and env.llm.chat_calls == []


def test_empty_text(env):
    res, out, _ = run("   ")
    assert res["answer"] == "" and out == [] and set(res) == KEYS


def test_orchestrator_prompt_and_schemas_under_budget(env, tools):
    for spec in specialists.ALL:                                          # tous les spécialistes disponibles
        for name in spec.tools:
            n = name.replace("*", "events")
            if registry.get(n) is None:
                registry.register(registry.Tool(n, "x", {"type": "object", "properties": {}}, "L0", lambda: "ok"))
    env.llm.chats = [[("text", "…")]]
    run("Bonjour, explique-moi la photosynthèse")
    call = env.llm.chat_calls[0]
    system = call["messages"][0]["content"]
    size = len(system) + len(json.dumps(call["tools"], ensure_ascii=False))
    assert len(call["tools"]) == 6 and system.startswith(persona.PERSONA)
    assert size < 4000, size                                              # ≈ 1 000 tokens avec 5 agents + tâches


def test_empty_promise_is_rerouted_to_an_agent(env, tools):
    """« Je vais consulter le cahier » sans délégation (Telegram, 2026-10-11) : relance avec délégation obligatoire."""
    env.llm.chats = [[("text", "Je vais consulter le cahier pour vous, monsieur.")],
                     [("tool_calls", [ask("ask_memory", request="Contenu du cahier")])]]
    env.llm.agents["Contenu du cahier"] = agent(("note_read", {"name": "Cahier"}), say=("Pain, lait.",))
    res, out, _ = run("Qu'y a-t-il dans mes notes ?")
    assert env.llm.chat_calls[1]["tool_choice"] == "required" and res["agents"] == ["memory"]


def test_fake_confirmation_is_rerouted_and_removed(env, tools):
    """« C'est fait. » sans aucune action (Telegram, 2026-10-12) : relance avec délégation, la phrase fausse disparaît."""
    env.llm.chats = [[("text", "C'est fait.")], [("tool_calls", [ask("ask_agenda", request="Rappel à 8 h")])]]
    env.llm.agents["Rappel à 8 h"] = agent(("remind_me", {"text": "dentiste", "at_iso": "2030-01-01T08:00"}),
                                         say=("Rappel programmé pour 8 h.",))
    res = Orchestrator().handle("à 8h", "telegram")
    assert env.llm.chat_calls[1]["tool_choice"] == "required" and "C'est fait" not in res["answer"]
    assert res["agents"] == ["agenda"]
