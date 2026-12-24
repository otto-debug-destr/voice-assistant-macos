"""Outils du groupe « tasks » : rappels, minuteurs et tâches de fond."""
from __future__ import annotations

import time
from typing import Any

from jarvis.daemon import scheduler, tasks
from jarvis.tools import policy
from jarvis.tools.registry import Tool, register as reg_add

LABELS = {"pending": "en attente", "planning": "planification", "running": "en cours", "waiting_approval": "attend votre accord"}


def _when(ts: float) -> str:
    return time.strftime("%d/%m à %H:%M", time.localtime(ts))


def remind_me(text: str, at_iso: str, urgent: bool = False) -> str:
    due = scheduler.parse_when(at_iso)
    if due <= time.time():
        raise ValueError("cette heure est déjà passée : donnez une date future")
    urgent = urgent is True or str(urgent).lower() in ("true", "1", "oui")
    rid = scheduler.add(text, due, urgent=urgent)
    if urgent:
        return (f"Rappel URGENT n° {rid} programmé le {_when(due)} : {text}. Relance toutes les 2 h jusqu'à ce que "
                f"l'utilisateur dise « c'est fait ».")
    return f"Rappel n° {rid} programmé le {_when(due)} : {text}"


def timer(minutes: float, label: str = "") -> str:
    if not 0 < float(minutes) <= 24 * 60:
        raise ValueError("durée invalide : entre quelques secondes et 24 heures")
    due = time.time() + float(minutes) * 60
    rid = scheduler.add(label, due, kind="timer")
    return f"Minuteur n° {rid} lancé : fin à {time.strftime('%H:%M:%S', time.localtime(due))}"


def task_start(goal: str) -> str:
    goal = goal.strip()
    if not goal:
        raise ValueError("but vide")
    tid = tasks.launch(goal[:2000])
    note = " L'arrêt d'urgence est actif : elle partira à la reprise." if policy.stopped() else ""
    return f"Tâche n° {tid} lancée en arrière-plan. Je vous préviens à la fin, et avant toute action engageante.{note}"


def task_status() -> dict[str, Any]:
    live = tasks.listing(10, include_final=False)
    recent = [t for t in tasks.listing(5) if t["status"] in tasks.FINAL]
    return {
        "en_cours": [{"id": t["id"], "but": t["goal"][:120], "état": LABELS.get(t["status"], t["status"])} for t in live],
        "récentes": [{"id": t["id"], "but": t["goal"][:80], "état": t["status"], "résultat": (t["result"] or t["error"] or "")[:200]} for t in recent],
        "accords_en_attente": [{"id": a["id"], "aperçu": str(a["preview"])[:160]} for a in policy.pending_approvals()],
        "rappels": [{"id": r["id"], "quand": _when(r["due"]), "texte": r["text"], "type": r["kind"]} for r in scheduler.upcoming(10)],
        "arrêt_d_urgence": policy.stopped(),
    }


def task_cancel(id: int) -> str:  # noqa: A002 — nom d'argument imposé par le contrat
    if not tasks.cancel(int(id)):
        raise ValueError(f"aucune tâche n° {id} en cours")
    return f"Tâche n° {id} annulée."


def _schema(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required}


def register() -> None:
    g = "tasks"
    reg_add(Tool("remind_me", "Programme un rappel (notification HUD + Telegram) à une date et heure précises.",
                 _schema({"text": {"type": "string", "description": "ce qu'il faut rappeler"},
                          "at_iso": {"type": "string", "description": "date et heure locales ISO, ex. 2026-10-07T18:30"},
                          "urgent": {"type": "boolean", "description": "true si l'utilisateur dit que c'est urgent : relance "
                                                                        "toutes les 2 h jusqu'à « c'est fait »"}}, ["text", "at_iso"]),
                 "L1", remind_me, group=g))
    reg_add(Tool("timer", "Lance un minuteur de N minutes.",
                 _schema({"minutes": {"type": "number"}, "label": {"type": "string", "description": "facultatif, ex. pâtes"}}, ["minutes"]),
                 "L1", timer, group=g))
    reg_add(Tool("task_start", "Lance une tâche de fond en plusieurs étapes (recherche, rédaction, organisation…) ; Jarvis prévient à la fin.",
                 _schema({"goal": {"type": "string", "description": "le but complet, avec les détails utiles"}}, ["goal"]),
                 "L1", task_start, group=g, cost="plusieurs appels modèle"))
    reg_add(Tool("task_status", "État des tâches de fond, accords en attente et rappels programmés.", _schema({}, []),
                 "L0", task_status, group=g))
    reg_add(Tool("task_cancel", "Annule une tâche de fond par son numéro.", _schema({"id": {"type": "integer"}}, ["id"]),
                 "L1", task_cancel, group=g))
