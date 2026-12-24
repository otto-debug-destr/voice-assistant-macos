"""Outils de la mémoire (groupe « memory ») : souvenirs, faits, profil, conversations passées, notes."""
from __future__ import annotations

import time
from typing import Any

from jarvis import memory
from jarvis.tools.registry import Tool, register as reg

G = "memory"


def _obj(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required if required is not None else list(props)}


def memory_search(query: str) -> list[dict[str, Any]] | str:
    found = memory.get().search(query, 5)
    return [{k: r[k] for k in ("id", "kind", "title", "date", "text")} for r in found] or "Aucun souvenir pertinent."


def memory_remember(text: str) -> dict[str, Any]:
    return memory.get().remember(text, source="tool")


def memory_forget(query: str) -> dict[str, Any]:
    return memory.get().forget(query)


def memory_profile() -> str:
    return memory.get().profile_text() or "Profil vide."


def conversation_recall(query: str, days: int = 0) -> list[dict[str, str]] | str:
    found = memory.get().recall_conversations(query, 5, int(days) or None)
    return [{"date": time.strftime("%Y-%m-%d %H:%M", time.localtime(r["ts"])), "utilisateur": r["user"][:500],
             "jarvis": r["assistant"][:500]} for r in found] or "Aucun échange correspondant."


def note_read(ref: str) -> dict[str, Any]:
    return memory.get().read_note(ref)


def note_write(title: str, text: str) -> dict[str, Any]:
    return memory.get().write_note(title, text)


def register() -> None:
    q = {"query": {"type": "string", "description": "Sujet recherché, en quelques mots."}}
    reg(Tool("memory_search", "Cherche dans la mémoire de l'utilisateur : ses notes, les faits retenus sur lui et les échanges passés. "
             "Ne renvoie que des souvenirs pertinents.", _obj(q), "L0", memory_search, group=G))
    reg(Tool("memory_remember", "Retient un fait durable sur l'utilisateur (confirmé), ex. « je préfère le thé ».",
             _obj({"text": {"type": "string", "description": "Le fait, tel que dit par l'utilisateur."}}), "L1", memory_remember, group=G))
    reg(Tool("memory_forget", "Oublie un fait ou une note de capture (mis à la corbeille, récupérable).",
             _obj({"query": {"type": "string", "description": "Ce qu'il faut oublier."}}), "L1", memory_forget, group=G,
             destructive=True))
    reg(Tool("memory_profile", "Profil de l'utilisateur : préférences et faits connus.", _obj({}), "L0", memory_profile, group=G))
    reg(Tool("conversation_recall", "Retrouve ce que l'utilisateur a dit lors d'échanges passés (« hier », « lundi », « il y a 3 jours » "
             "sont compris dans la requête). days : limiter aux N derniers jours (0 = sans limite).",
             _obj({**q, "days": {"type": "integer", "description": "N derniers jours, 0 = tous."}}, ["query"]), "L0",
             conversation_recall, group=G))
    reg(Tool("note_read", "Lit une note entière (par id, titre ou chemin).",
             _obj({"ref": {"type": "string", "description": "Id, titre ou chemin de la note."}}), "L0", note_read, group=G))
    reg(Tool("note_write", "Crée une nouvelle note dans notes/captures (n'écrase jamais une note existante).",
             _obj({"title": {"type": "string"}, "text": {"type": "string"}}), "L1", note_write, group=G))
