"""Registre d'outils de Jarvis, au format MCP (name, description, inputSchema) + métadonnées d'autonomie.

Chaque capacité s'enregistre ici avec son NIVEAU (vérifié dans le code par policy.py avant CHAQUE appel) :
  L0 lire · L1 local réversible · L2 externe engageant (approbation d'un tap) · L3 interdit (jamais exécuté).
Un module ajoute ses outils avec `register(Tool(...))` ou le décorateur `@tool(...)`. Aucun outil L3 n'est exécutable."""
from __future__ import annotations

import dataclasses
import threading
from typing import Any, Callable

LEVELS = ("L0", "L1", "L2", "L3")


@dataclasses.dataclass
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    level: str                                    # L0 | L1 | L2 | L3
    fn: Callable[..., Any]                        # fn(**args) -> objet JSON-sérialisable
    reversible: bool = True
    cost: str = "gratuit"                         # estimation lisible : « gratuit », « 1 appel modèle », « quota Graph »…
    reads_untrusted: bool = False                 # lit du contenu externe (mail, web, fichier) -> marque le tour
    destructive: bool = False                     # déplace/écrase/supprime : interdit après lecture non fiable
    group: str = "général"
    preview: Callable[[dict[str, Any]], str] | None = None   # L2 : aperçu EXACT de ce qui part (montré avant approbation)
    available: Callable[[], bool] | None = None   # l'outil n'est proposé au modèle que si available() est vrai
    daily_cap: int | None = None                  # plafond d'exécutions réussies par jour (ex. envois de mails)

    def __post_init__(self) -> None:
        if self.level not in LEVELS:
            raise ValueError(f"niveau inconnu {self.level!r} pour {self.name}")
        if self.level == "L2" and self.preview is None:
            raise ValueError(f"{self.name} est L2 : un aperçu exact (preview) est obligatoire")

    def is_available(self) -> bool:
        try:
            return self.available() if self.available else True
        except Exception:
            return False

    def mcp(self) -> dict[str, Any]:
        """Descripteur au format MCP (tools/list)."""
        return {"name": self.name, "description": self.description, "inputSchema": self.input_schema,
                "annotations": {"level": self.level, "readOnlyHint": self.level == "L0", "destructiveHint": self.destructive,
                                "reversible": self.reversible, "cost": self.cost}}

    def legacy(self) -> dict[str, Any]:
        """Format interne (name, description, input_schema)."""
        return {"name": self.name, "description": f"[{self.level}] {self.description}", "input_schema": self.input_schema}


_tools: dict[str, Tool] = {}
_lock = threading.Lock()


def register(t: Tool) -> Tool:
    with _lock:
        _tools[t.name] = t
    return t


def tool(name: str, description: str, level: str, schema: dict[str, Any] | None = None, **meta: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Décorateur : @tool("notes_search", "Cherche dans les notes", "L0", {"query": {"type": "string"}}, required=["query"])"""
    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        required = meta.pop("required", list((schema or {}).keys()))
        register(Tool(name=name, description=description, level=level, fn=fn,
                      input_schema={"type": "object", "properties": schema or {}, "required": required}, **meta))
        return fn
    return deco


def get(name: str) -> Tool | None:
    return _tools.get(name)


def all_tools(max_level: str = "L2", available_only: bool = True) -> list[Tool]:
    """Outils proposables au modèle : jamais L3 ; seulement ceux dont le connecteur est prêt."""
    cap = LEVELS.index(max_level)
    return [t for t in _tools.values() if LEVELS.index(t.level) <= min(cap, 2) and (not available_only or t.is_available())]


def unregister(name: str) -> None:
    with _lock:
        _tools.pop(name, None)


def clear() -> None:
    """Tests uniquement."""
    with _lock:
        _tools.clear()


def openai_tools(names: list[str]) -> list[dict[str, Any]]:
    """Schémas « function » (format OpenAI) des outils nommés, disponibles et jamais L3. Les noms inconnus sont ignorés."""
    out = []
    for n in names:
        t = _tools.get(n)
        if t is None or t.level == "L3" or not t.is_available():
            continue
        out.append({"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.input_schema}})
    return out


def names(group: str | None = None) -> list[str]:
    return [t.name for t in _tools.values() if group is None or t.group == group]
