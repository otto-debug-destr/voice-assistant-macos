"""Essais réels (lancer avec -m live) : le prompt de l'orchestrateur route-t-il bien sur un vrai modèle Groq gratuit ?"""
from __future__ import annotations

import os
import re
from typing import Any

import pytest
import requests

from jarvis import config, paths
from jarvis.agents import persona, specialists
from jarvis.agents.orchestrator import Orchestrator
from jarvis.tools import registry
from test_agents_support import FakeMemory, tools  # noqa: F401 — fixture

pytestmark = pytest.mark.live


@pytest.fixture
def real_cfg(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> dict[str, Any]:
    """Vraie config en lecture seule (celle du dépôt principal si la copie de travail n'en a pas)."""
    if not paths.CONFIG.exists():
        found = next((p / "config.json" for p in paths.ROOT.parents if (p / "config.json").exists()), paths.CONFIG)
        monkeypatch.setattr("jarvis.paths.CONFIG", found)
    cfg: dict[str, Any] = request.getfixturevalue("live_config")
    if not cfg["providers"]["groq"].get("api_key"):
        pytest.skip("clé Groq absente")
    return cfg


def _all_specialists_available() -> None:
    for spec in specialists.ALL:
        for name in spec.tools:
            n = name.replace("*", "events")
            if registry.get(n) is None:
                registry.register(registry.Tool(n, f"Outil {n}", {"type": "object", "properties": {}}, "L0", lambda: "ok"))


def _groq(cfg: dict[str, Any], messages: list[dict[str, Any]], tools: list[dict[str, Any]], tool_choice: str | None) -> dict[str, Any]:
    # Chaîne « fast » de la v3 (DEFAULTS) : son 1er modèle (qwen3) sait déléguer à plusieurs agents d'un coup, gpt-oss non.
    model = os.environ.get("JARVIS_LIVE_MODEL") or next(m.split(":", 1)[1] for m in config.DEFAULTS["tiers"]["fast"]
                                                        if m.startswith("groq:"))
    body: dict[str, Any] = {"model": model, "messages": messages, "tools": tools, "max_tokens": 600, "temperature": 0.2}
    if tool_choice:
        body["tool_choice"] = tool_choice
    if "gpt-oss" in model:
        body["reasoning_effort"] = "low"
    elif "qwen3" in model:
        body["reasoning_effort"] = "none"
    prov = cfg["providers"]["groq"]
    r = requests.post(prov["base_url"] + "/chat/completions", json=body, timeout=40,
                      headers={"Authorization": f"Bearer {prov['api_key']}"})
    r.raise_for_status()
    msg: dict[str, Any] = r.json()["choices"][0]["message"]
    return msg


@pytest.mark.parametrize("text,expected", [
    ("Qui est le maire de Nice ?", {"ask_web"}),
    ("Explique-moi en deux phrases ce qu'est la photosynthèse.", set()),
    ("Quel temps fera-t-il demain à Nice, et qu'est-ce que j'ai dans mon agenda demain ?", {"ask_web", "ask_agenda"}),
    ("Mets le son à vingt pour cent.", {"ask_mac"}),
])
def test_routing_on_real_model(real_cfg, tools, text: str, expected: set[str]):
    _all_specialists_available()
    o = Orchestrator()
    specs = [s for s in specialists.ALL if s.available()]
    defs = o.tools(specs)
    msgs = [{"role": "system", "content": o.prompt(specs, defs, persona.now_line())}, {"role": "user", "content": text}]
    msg = _groq(real_cfg, msgs, defs, "required" if o.fresh(text, "desk") else None)
    called = {c["function"]["name"] for c in msg.get("tool_calls") or []}
    print(text, "→", [(c["function"]["name"], c["function"]["arguments"]) for c in msg.get("tool_calls") or []] or msg.get("content"))
    assert expected <= called if expected else not called
    if not expected:
        content = msg.get("content") or ""
        assert content and not re.search(r"(^|\n)\s*([-*•]|\d+[.)]|#)\s", content) and "**" not in content


def test_end_to_end_real_llm(real_cfg, tools, monkeypatch):
    import jarvis.llm
    import jarvis.memory
    if "STUB" in (jarvis.llm.__doc__ or ""):
        pytest.skip("jarvis.llm pas encore intégré")
    monkeypatch.setattr(jarvis.memory, "get", lambda: FakeMemory(), raising=False)
    res = Orchestrator().handle("Quel temps fera-t-il demain à Nice ?", "desk")
    print(res)
    assert res["agents"] == ["web"] and res["tools"] and "22" in res["answer"]
