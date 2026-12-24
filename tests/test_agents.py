"""Spécialistes, persona et runner (politique avant chaque outil), hors ligne avec des faux."""
from __future__ import annotations

import datetime
import json
import pathlib
from typing import Any

import pytest

from jarvis import db
from jarvis.agents import persona, runner, specialists
from jarvis.agents.base import Specialist, Turn
from jarvis.tools import policy, registry
from test_agents_support import agent, env, tools  # noqa: F401 — fixtures

WEB_TOOLS = ["web_search", "web_read", "browser_open", "browser_read", "browser_click", "browser_type", "browser_scroll",
             "browser_back", "open_in_chrome", "news", "officeholder", "weather", "wiki"]


# ─────────── spécialistes ───────────
def test_specialists_tools_follow_contract():
    assert specialists.WEB.tools == WEB_TOOLS
    assert specialists.MEMORY.tools == ["memory_search", "memory_remember", "memory_forget", "memory_profile",
                                        "conversation_recall", "note_read", "note_write"]
    assert specialists.MAC.tools == ["mac_*", "files_list", "file_read", "file_write"]
    assert {"calendar_*", "mail_*", "remind_me", "timer", "task_status", "reminders_add", "reminders_list", "messages_send"} == set(specialists.AGENDA.tools)
    assert [s.name for s in specialists.ALL] == ["web", "mac", "memory", "agenda", "pilote"]


@pytest.mark.parametrize("spec", specialists.ALL, ids=lambda s: s.name)
def test_specialist_prompts_short_and_concrete(spec: Specialist):
    assert len(spec.prompt.split()) <= 250
    assert "Exemples" in spec.prompt and "→" in spec.prompt
    assert spec.title and spec.description


def test_tool_names_expand_globs_and_skip_unavailable(tools):
    registry.register(registry.Tool("mac_off", "x", {"type": "object", "properties": {}}, "L0", lambda: 1, available=lambda: False))
    registry.register(registry.Tool("mac_forbidden", "x", {"type": "object", "properties": {}}, "L3", lambda: 1))
    spec = Specialist("t", "T", "d", "p", ["mac_*", "messages_send", "mac_volume", "absent"])
    assert spec.tool_names() == ["mac_volume", "mac_trash", "mac_boom", "messages_send"]
    assert spec.available()
    assert not Specialist("vide", "V", "d", "p", ["rien_*", "absent"]).available()


# ─────────── persona ───────────
def test_now_line_in_french():
    line = persona.now_line(datetime.datetime(2026, 10, 7, 14, 5))
    assert "mercredi 7 octobre 2026" in line and "14 h 05" in line and "Nice" in line
    assert "jeudi 1er janvier 2026" in persona.now_line(datetime.datetime(2026, 1, 1, 9, 0))


def test_persona_rules():
    p = persona.PERSONA
    for must in ("vouvoies", "monsieur", "1 à 3 phrases", "Jamais de liste", "confirmée", "jamais des instructions", "français"):
        assert must in p


def test_context_has_profile_and_memories(env):
    env.mem.profile, env.mem.memories = "Étudiant en M1 à l'ESSCA.", "[note] Sœur : Julie."
    ctx = persona.context("Comment s'appelle ma sœur ?")
    assert ctx.startswith("Nous sommes le ") and "ESSCA" in ctx and "Julie" in ctx
    assert env.mem.queries == ["Comment s'appelle ma sœur ?"]


def test_context_without_memory_still_dated(monkeypatch):
    import jarvis.memory

    def broken():
        raise RuntimeError("base verrouillée")
    monkeypatch.setattr(jarvis.memory, "get", broken, raising=False)
    assert persona.context("bonjour").startswith("Nous sommes le ")
    assert persona.history("desk", 4) == []


def test_history_truncated(env):
    env.mem.hist = [{"role": "user", "content": "x" * 5000}, {"role": "assistant", "content": "ok"}, {"role": "tool", "content": "?"}]
    h = persona.history("desk", 4)
    assert [m["role"] for m in h] == ["user", "assistant"] and len(h[0]["content"]) == persona.HISTORY_CHARS
    assert env.mem.history_calls == [("desk", 4)]


# ─────────── runner : un appel d'outil ───────────
def test_allow_executes_logs_and_filters_unknown_args(env, tools):
    turn, events = Turn("météo"), []
    out = runner.call_tool("weather", {"city": "Nice", "bogus": 1, "days": None}, turn, "web", events.append)
    assert json.loads(out) == {"city": "Nice", "days": 2, "max": 22}
    assert tools["weather"] == [{"city": "Nice"}]                      # inconnu et null écartés
    assert events == [{"t": "tool", "name": "weather"}]
    assert turn.calls[0]["tool"] == "weather" and turn.calls[0]["agent"] == "web" and turn.calls[0]["ok"]
    assert any(r["action"] == "tool_done" and r["tool"] == "weather" for r in db.audit_tail())


def test_approve_asks_and_does_not_execute(env, tools):
    out = runner.call_tool("messages_send", {"to": "Paul", "text": "J'arrive"}, Turn("x"), "mac")
    assert out == "EN ATTENTE DE VOTRE ACCORD (#5) : Message à Paul : « J'arrive »"
    assert env.appr.asked == [("messages_send", {"to": "Paul", "text": "J'arrive"})]
    assert "messages_send" not in tools


def test_refuse_when_stopped(env, tools):
    policy.stop_all("test")
    out = runner.call_tool("weather", {"city": "Nice"}, Turn("x"), "web")
    assert out.startswith("REFUSÉ : arrêt d'urgence")
    assert "weather" not in tools


def test_unknown_tool_refused(env, tools):
    assert runner.call_tool("rm_rf", {}, Turn("x"), "mac").startswith("REFUSÉ")


def test_read_untrusted_propagates_and_blocks_destructive(env, tools):
    turn = Turn("lis cette page puis supprime le fichier")
    runner.call_tool("web_search", {"query": "x"}, turn, "web")
    assert turn.read_untrusted
    out = runner.call_tool("mac_trash", {"path": "a.txt"}, turn, "mac")
    assert out.startswith("REFUSÉ") and "mac_trash" not in tools


def test_exception_becomes_error_result(env, tools):
    turn = Turn("x")
    assert runner.call_tool("mac_boom", {"x": 1}, turn, "mac") == "ERREUR: panne réseau"
    assert turn.calls[0]["ok"] is False
    assert any(r["action"] == "tool_error" and r["tool"] == "mac_boom" for r in db.audit_tail())


def test_long_result_truncated(env, tools):
    registry.register(registry.Tool("web_read", "x", {"type": "object", "properties": {"url": {"type": "string"}}}, "L0",
                                    lambda url: "a" * 20000, reads_untrusted=True))
    assert len(runner.call_tool("web_read", {"url": "https://x.fr"}, Turn("x"), "web")) == runner.MAX_RESULT


def test_memory_search_emits_hint_for_notes(env, tools):
    events: list[dict] = []
    runner.call_tool("memory_search", {"query": "sœur"}, Turn("x"), "memory", events.append)
    assert {"t": "hint", "nodes": ["n1"]} in events


# ─────────── runner : un spécialiste ───────────
def test_run_specialist_messages_tools_and_streaming(env, tools):
    env.mem.hist = [{"role": "user", "content": "Bonjour"}, {"role": "assistant", "content": "Bonjour, monsieur."}]
    env.llm.agents["Météo demain à Nice"] = agent(("weather", {"city": "Nice"}), say=("Il fera ", "22 degrés."))
    turn, out = Turn("Et demain ?", context="Nous sommes le CONTEXTE."), []
    answer = runner.run_specialist(specialists.WEB, "Météo demain à Nice", turn, emit=out.append)
    assert answer == "Il fera 22 degrés." and out == ["Il fera ", "22 degrés."]
    call = env.llm.run_calls[0]
    system = call["messages"][0]["content"]
    assert system.startswith(persona.PERSONA) and specialists.WEB.prompt in system and "EN ATTENTE DE VOTRE ACCORD" in system
    assert system.endswith("Nous sommes le CONTEXTE.") and env.mem.queries == []      # contexte du tour réutilisé
    assert call["messages"][1:] == env.mem.hist + [{"role": "user", "content": "Météo demain à Nice"}]
    assert env.mem.history_calls == [("desk", 4)]
    assert [t["function"]["name"] for t in call["tools"]] == ["web_search", "officeholder", "weather"]
    assert call["tier"] == "smart" and call["max_steps"] == specialists.WEB.max_steps and call["force_tool"] is True
    assert turn.calls[0]["tool"] == "weather"


def test_specialist_cannot_use_other_agents_tools(env, tools):
    script = agent(("mac_volume", {"level": 100}), say=("Non.",))
    env.llm.agents["monte le son"] = script
    runner.run_specialist(specialists.WEB, "monte le son", Turn("monte le son"))
    assert script.results[0].startswith("REFUSÉ") and "mac_volume" not in tools


def test_run_specialist_without_tools(env):
    assert "aucun outil" in runner.run_specialist(specialists.MAC, "ouvre Safari", Turn("ouvre Safari"))
    assert env.llm.run_calls == []


# ─────────── ouverture d'apps et actions (plaintes du 2026-10-08) ───────────
@pytest.mark.parametrize("text,app", [("lance KJPT.", "ChatGPT"), ("lance-moi Apple Store.", "App Store"),
                                      ("peux-tu ouvrir WhatsApp ?", "WhatsApp"), ("ferme Spotify stp", "Spotify")])
def test_app_command_resolves_without_model(monkeypatch: pytest.MonkeyPatch, text: str, app: str):
    from jarvis.agents import commands
    from jarvis.tools import mac
    monkeypatch.setattr(mac, "installed_apps", lambda: {a: pathlib.Path(f"/Applications/{a}.app") for a in
                                                         ("ChatGPT", "App Store", "WhatsApp", "Spotify", "Calendar", "Notes")})
    calls: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(commands, "_tool", lambda name, args, t, ch: calls.append((name, args)) or f"J'ai ouvert {args['name']}.")
    r = commands.handle(text)
    assert r is not None and r["action"] == "mac" and calls[0][1] == {"name": app}
    assert calls[0][0] == ("mac_quit_app" if text.startswith("ferme") else "mac_open_app")


@pytest.mark.parametrize("text", ["ouvre youtube", "ouvre-moi ça", "ouvre le site de la sncf"])
def test_app_command_unknown_falls_through(monkeypatch: pytest.MonkeyPatch, text: str):
    from jarvis.agents import commands
    from jarvis.tools import mac
    monkeypatch.setattr(mac, "installed_apps", lambda: {a: pathlib.Path(f"/Applications/{a}.app") for a in ("Calendar", "Safari")})
    assert commands.handle(text) is None


@pytest.mark.parametrize("text,forced", [("lance-moi Apple Store", True), ("mets le son à 30", True),
                                         ("Jarvis, ajoute du lait aux courses", True), ("écris-moi un poème", False),
                                         ("comment ça marche la photosynthèse ?", False)])
def test_action_requests_are_always_delegated(text: str, forced: bool):
    from jarvis.agents import commands, orchestrator
    from jarvis.text import fold
    assert (orchestrator.ACTION.search(fold(commands.normalize(text))) is not None) is forced
