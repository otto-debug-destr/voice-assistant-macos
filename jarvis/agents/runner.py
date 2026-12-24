"""Exécution d'un spécialiste : boucle d'outils du modèle, chaque appel passant par la politique d'autonomie."""
from __future__ import annotations

import json
import re
import time
from typing import Any, Callable

from jarvis.agents import persona
from jarvis.agents.base import Specialist, Turn
from jarvis.text import fold

MAX_RESULT = 5000             # caractères d'un résultat d'outil renvoyés au modèle (budget de tokens)
RULES = """N'affirme JAMAIS qu'une chose est faite si aucun de tes outils ne l'a faite : dis exactement ce que les outils ont fait, et ce que tu n'as pas pu faire.
Résultat « EN ATTENTE DE VOTRE ACCORD (#n) » : l'action n'est PAS faite ; dis en une phrase ce qui sera fait et qu'il peut répondre « oui » ou « non ». Résultat « REFUSÉ » ou « ERREUR » : dis simplement que ça n'a pas marché et pourquoi."""

# Demande de rappel ou de minuteur dans ce que l'utilisateur a dit (texte replié, sans accents).
ASKED_REMINDER = re.compile(r"\b(rappel\w*|rappelle\w*|souviens|oublie|previens|previens-moi|alerte|reveil\w*|minuteur|chrono\w*|"
                            r"timer|compte a rebours|dans \d+ ?(min|minutes?|h|heures?)|a \d{1,2} ?(h|heures?)|programme)\b")

Emit = Callable[[str], None]
OnEvent = Callable[[dict[str, Any]], None]


def clean_args(schema: dict[str, Any], args: Any) -> dict[str, Any]:
    """Garde les arguments connus du schéma (valeurs nulles écartées : le défaut de l'outil s'applique)."""
    if not isinstance(args, dict):
        return {}
    props = schema.get("properties")
    return {k: v for k, v in args.items() if v is not None and (props is None or k in props)}


def _note_ids(out: Any) -> list[Any]:
    return [r["id"] for r in out if isinstance(r, dict) and r.get("kind") == "note" and "id" in r][:3] \
        if isinstance(out, list) else []


def call_tool(name: str, args: Any, turn: Turn, agent: str, on_event: OnEvent | None = None) -> str:
    """Un appel d'outil : policy.check d'abord ; allow → exécuté et journalisé ; approve → mis en attente de l'accord ;
    refuse → raison. Renvoie toujours une chaîne pour le modèle."""
    from jarvis import db
    from jarvis.tools import policy, registry
    t = registry.get(name)
    if t is None:
        return f"REFUSÉ : outil inconnu ({name})"
    a = clean_args(t.input_schema, args)
    if name in ("remind_me", "timer") and not ASKED_REMINDER.search(fold(turn.text)):
        # HUD, 2026-10-13 : « Right away sir » (une vidéo) est devenu un rappel. Sans demande explicite, aucun rappel.
        turn.calls.append({"tool": name, "agent": agent, "ms": 0, "ok": False})
        return "REFUSÉ : l'utilisateur n'a demandé ni rappel ni minuteur ; ne programme rien."
    d = policy.check(name, a, {"read_untrusted": turn.read_untrusted, "task_id": None})
    if d.verdict != "allow":
        turn.calls.append({"tool": name, "agent": agent, "ms": 0, "ok": False})
        if d.verdict == "refuse":
            return f"REFUSÉ : {d.reason}"
        try:
            from jarvis.daemon import approvals
            aid = approvals.ask(name, a)
        except Exception as e:  # noqa: BLE001
            return f"ERREUR: demande d'accord impossible ({e})"
        return f"EN ATTENTE DE VOTRE ACCORD (#{aid}) : {t.preview(a) if t.preview else name}"
    if on_event:
        on_event({"t": "tool", "name": name})
    t0 = time.monotonic()
    out: Any = None
    try:
        out = t.fn(**a)
        txt, ok = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str), True
    except Exception as e:  # noqa: BLE001 — l'erreur devient un résultat lisible par le modèle
        txt, ok = f"ERREUR: {e or type(e).__name__}", False
    if t.reads_untrusted:
        turn.read_untrusted = True
    turn.calls.append({"tool": name, "agent": agent, "ms": int((time.monotonic() - t0) * 1000), "ok": ok})
    db.audit("talk", "tool_done" if ok else "tool_error", tool=name, level=t.level, decision="allow", detail=txt[:300])
    if ok and on_event and name == "memory_search" and (ids := _note_ids(out)):
        on_event({"t": "hint", "nodes": ids})
    return txt[:MAX_RESULT]


def run_specialist(spec: Specialist, request: str, turn: Turn, emit: Emit | None = None,
                   on_event: OnEvent | None = None) -> str:
    """Boucle d'outils du spécialiste (ses outils seulement). Diffuse sa réponse via emit et la renvoie."""
    from jarvis import llm
    from jarvis.tools import registry
    names = spec.tool_names()
    if not names:
        return f"L'agent {spec.title} n'a aucun outil disponible pour le moment."
    allowed = set(names)

    def execute(name: str, args: dict[str, Any]) -> str:
        if name not in allowed:
            return f"REFUSÉ : l'outil {name} n'est pas disponible pour cet agent."
        return call_tool(name, args, turn, spec.name, on_event)

    ctx = turn.context or persona.context(turn.text)
    msgs = [{"role": "system", "content": persona.system(f"{spec.prompt}\n{RULES}", ctx)},
            *persona.history(turn.channel, 4), {"role": "user", "content": request}]
    parts: list[str] = []
    for chunk in llm.run_tools(msgs, tools=registry.openai_tools(names), execute=execute, tier=spec.tier,
                               max_steps=spec.max_steps, force_tool=True):
        parts.append(chunk)
        if emit:
            emit(chunk)
    return "".join(parts).strip()
