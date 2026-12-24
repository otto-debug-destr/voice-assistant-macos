"""Faux partagés par les tests de l'orchestrateur : LLM scripté, mémoire, approbations, outils enregistrés."""
from __future__ import annotations

import sys
import threading
import types
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

import pytest

from jarvis.tools import registry


class FakeLLMError(Exception):
    def __init__(self, msg: str = "429 saturé", status: int | None = 429) -> None:
        super().__init__(msg)
        self.status = status


@dataclass
class FakeCall:
    id: str
    name: str
    arguments: dict[str, Any]


def ask(name: str, **args: Any) -> FakeCall:
    return FakeCall(id=f"c-{name}", name=name, arguments=args)


def agent(*calls: tuple[str, dict[str, Any]], say: tuple[str, ...] = ("C'est fait.",),
          before: Callable[[], None] | None = None) -> Callable[[Callable[[str, dict[str, Any]], str]], list[str]]:
    """Script d'un spécialiste : exécute les appels d'outils dans l'ordre (résultats gardés), puis « dit » say."""
    def run(execute: Callable[[str, dict[str, Any]], str]) -> list[str]:
        if before:
            before()
        run.results = [execute(n, a) for n, a in calls]  # type: ignore[attr-defined]
        return list(say)
    return run


class FakeLLM:
    def __init__(self) -> None:
        self.chats: list[Any] = []                 # scripts successifs de chat : liste d'événements ou exception
        self.agents: dict[str, Any] = {}           # demande déléguée -> script de spécialiste (ou exception)
        self.chat_calls: list[dict[str, Any]] = []
        self.run_calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None, tier: str = "fast",
             max_tokens: int = 800, tool_choice: str | None = None) -> Iterator[tuple[str, Any]]:
        self.chat_calls.append({"messages": messages, "tools": tools, "tier": tier, "tool_choice": tool_choice})
        script = self.chats.pop(0)
        if isinstance(script, Exception):
            raise script
        yield from script

    def run_tools(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], execute: Callable[[str, dict[str, Any]], str],
                  tier: str = "smart", max_steps: int = 5, max_tokens: int = 900, on_tool: Any = None,
                  force_tool: bool = False) -> Iterator[str]:
        with self._lock:
            self.run_calls.append({"messages": messages, "tools": tools, "tier": tier, "max_steps": max_steps,
                                   "force_tool": force_tool})
        script = self.agents[messages[-1]["content"]]
        if isinstance(script, Exception):
            raise script
        yield from script(execute)


@dataclass
class FakeMemory:
    hist: list[dict[str, str]] = field(default_factory=list)
    profile: str = ""
    memories: str = ""
    removed: list[str] = field(default_factory=lambda: ["L'utilisateur aime le café"])
    turns: list[tuple[Any, ...]] = field(default_factory=list)
    remembered: list[str] = field(default_factory=list)
    forgotten: list[str] = field(default_factory=list)
    cleared: list[str] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    history_calls: list[tuple[str, int | None]] = field(default_factory=list)

    def history(self, channel: str = "desk", turns: int | None = None) -> list[dict[str, str]]:
        self.history_calls.append((channel, turns))
        return list(self.hist)

    def add_turn(self, channel: str, user_text: str, answer: str, meta: dict[str, Any] | None = None) -> None:
        self.turns.append((channel, user_text, answer, meta))

    def clear_history(self, channel: str = "desk") -> None:
        self.cleared.append(channel)

    def profile_text(self) -> str:
        return self.profile

    def context_for(self, query: str, k: int = 4) -> str:
        self.queries.append(query)
        return self.memories

    def remember(self, text: str, source: str = "user") -> dict[str, Any]:
        self.remembered.append(text)
        return {"ok": True, "id": len(self.remembered), "text": text}

    def forget(self, query: str) -> dict[str, Any]:
        self.forgotten.append(query)
        return {"ok": bool(self.removed), "removed": list(self.removed)}

    def what_i_know(self) -> str:
        return "Vous êtes en master à l'ESSCA et vous vivez à Nice."


class FakeApprovals:
    def __init__(self) -> None:
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self.decided: list[tuple[int, bool, str]] = []
        self.pending: int | None = None                  # dernière demande en attente (pour « oui » / « non »)

    def latest(self) -> int | None:
        return self.pending

    def ask(self, tool: str, args: dict[str, Any], task_id: int | None = None) -> int:
        self.asked.append((tool, args))
        return 5

    def decide(self, aid: int, approve: bool, via: str) -> str:
        self.decided.append((aid, approve, via))
        return f"#{aid} {'validée' if approve else 'refusée'}, monsieur."


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> types.SimpleNamespace:
    """Remplace jarvis.llm, jarvis.memory et jarvis.daemon.approvals (écrits par d'autres équipes) par des faux."""
    import jarvis.daemon
    import jarvis.llm
    import jarvis.memory
    llm, mem, appr = FakeLLM(), FakeMemory(), FakeApprovals()
    monkeypatch.setattr(jarvis.llm, "chat", llm.chat, raising=False)
    monkeypatch.setattr(jarvis.llm, "run_tools", llm.run_tools, raising=False)
    monkeypatch.setattr(jarvis.llm, "LLMError", FakeLLMError, raising=False)
    monkeypatch.setattr(jarvis.memory, "get", lambda: mem, raising=False)
    mod = types.ModuleType("jarvis.daemon.approvals")
    mod.ask = appr.ask  # type: ignore[attr-defined]
    mod.decide = appr.decide  # type: ignore[attr-defined]
    mod.latest = appr.latest  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "jarvis.daemon.approvals", mod)
    monkeypatch.setattr(jarvis.daemon, "approvals", mod, raising=False)
    return types.SimpleNamespace(llm=llm, mem=mem, appr=appr)


def _schema(**props: str) -> dict[str, Any]:
    return {"type": "object", "properties": {k: {"type": v} for k, v in props.items()}, "required": list(props)}


@pytest.fixture
def tools() -> dict[str, list[dict[str, Any]]]:
    """Faux outils (un par usage testé). Renvoie le journal des exécutions réelles : {nom: [args, …]}."""
    ran: dict[str, list[dict[str, Any]]] = {}

    def add(name: str, level: str, schema: dict[str, Any], result: Any = "ok", **meta: Any) -> None:
        def fn(**a: Any) -> Any:
            ran.setdefault(name, []).append(a)
            if isinstance(result, Exception):
                raise result
            return result(**a) if callable(result) else result
        registry.register(registry.Tool(name, f"Outil {name}", schema, level, fn, **meta))

    add("web_search", "L0", _schema(query="string"), {"results": [{"title": "Le Monde", "text": "…"}]}, reads_untrusted=True)
    add("weather", "L0", {"type": "object", "properties": {"city": {"type": "string"}, "days": {"type": "integer"}}},
        lambda city="", days=2: {"city": city, "days": days, "max": 22})
    add("officeholder", "L0", _schema(role="string", place="string"), {"name": "Éric Ciotti"})
    add("mac_volume", "L1", _schema(level="integer"), "Volume à 30 %.")
    add("mac_trash", "L1", _schema(path="string"), "Mis à la corbeille.", destructive=True)
    add("mac_boom", "L0", _schema(), RuntimeError("panne réseau"))
    add("messages_send", "L2", _schema(to="string", text="string"), "envoyé",
        preview=lambda a: f"Message à {a['to']} : « {a['text']} »")
    add("memory_search", "L0", _schema(query="string"),
        [{"id": "n1", "kind": "note", "title": "Sœur"}, {"id": "f2", "kind": "fact", "title": "Café"}])
    add("calendar_events", "L0", {"type": "object", "properties": {"day": {"type": "string"}}}, [{"title": "Dîner", "start": "20:00"}])
    add("task_start", "L1", _schema(goal="string"), {"id": 42})
    add("task_status", "L0", _schema(), [{"id": 42, "status": "running", "goal": "Comparer les forfaits mobiles"}])
    return ran
