"""Types communs de l'orchestrateur : un spécialiste (prompt + outils) et le contexte d'un tour de conversation."""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Specialist:
    name: str                 # "web", "mac", "memory", "agenda"
    title: str                # affiché dans le HUD : "Recherche web"
    description: str          # pour l'orchestrateur : quand lui déléguer
    prompt: str               # consignes propres
    tools: list[str]          # noms d'outils du registre (motifs « mac_* » admis)
    tier: str = "smart"
    max_steps: int = 5
    filler: str = ""          # phrase d'attente éventuelle (« Un instant, je regarde. »)

    def tool_names(self) -> list[str]:
        """Outils réellement proposables : motifs développés, outils absents, indisponibles ou L3 écartés."""
        from jarvis.tools import registry
        out: list[str] = []
        for pat in self.tools:
            for n in fnmatch.filter(registry.names(), pat) if any(c in pat for c in "*?[") else [pat]:
                t = registry.get(n)
                if t is not None and t.level != "L3" and t.is_available() and n not in out:
                    out.append(n)
        return out

    def available(self) -> bool:
        return bool(self.tool_names())


@dataclass
class Turn:
    """Contexte d'un tour de conversation, partagé par l'orchestrateur et ses spécialistes."""
    text: str
    channel: str = "desk"
    read_untrusted: bool = False
    calls: list[dict[str, Any]] = field(default_factory=list)      # {"tool", "agent", "ms", "ok"}
    agents: list[str] = field(default_factory=list)
    context: str = ""         # contexte compact (date, profil, souvenirs), calculé une seule fois par tour
