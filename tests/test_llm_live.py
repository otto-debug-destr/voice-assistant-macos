"""Cerveau (jarvis.llm) contre la vraie API Groq : lancer avec `-m live` (3 à 4 requêtes)."""
from __future__ import annotations

from typing import Any

import pytest

from jarvis import llm, paths
from jarvis.llm import client, router


@pytest.fixture
def fresh(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    if not paths.CONFIG.exists() and paths.ROOT.parent.parent.name == ".assistant":
        # lancé depuis une copie de travail : la vraie config est dans le dépôt principal
        monkeypatch.setattr(paths, "CONFIG", paths.ROOT.parents[2] / "config.json")
    router.reset()
    client.close_all()
    cfg: dict[str, Any] = request.getfixturevalue("live_config")
    return cfg


@pytest.mark.live
def test_live_chat(fresh: dict[str, Any]) -> None:
    out = "".join(v for k, v in llm.chat([{"role": "user", "content": "Réponds seulement : bonjour."}], max_tokens=60)
                  if k == "text")
    assert out.strip() and "<think>" not in out
    used = [m for m, s in llm.status()["models"].items() if s["calls"]]
    print("modèles :", used, "|", out)
    assert any(s["limits_from"] == "en-têtes" for s in llm.status()["models"].values() if s["calls"])


@pytest.mark.live
def test_live_run_tools(fresh: dict[str, Any]) -> None:
    done: list[tuple[str, dict[str, Any]]] = []

    def execute(name: str, args: dict[str, Any]) -> str:
        done.append((name, args))
        return "Nice : 21 °C, grand soleil, vent faible."

    tools = [{"type": "function", "function": {
        "name": "weather", "description": "Météo actuelle d'une ville.",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]
    msgs = [{"role": "system", "content": "Tu es Jarvis. Pour la météo, appelle toujours l'outil weather. Réponds en une phrase."},
            {"role": "user", "content": "Quel temps fait-il à Nice ?"}]
    out = "".join(llm.run_tools(msgs, tools, execute, max_steps=3))
    print("outils :", done, "|", out)
    assert len(done) == 1 and done[0][0] == "weather" and "21" in out
