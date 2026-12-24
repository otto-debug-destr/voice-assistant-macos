"""Approbations humaines des actions engageantes (L2) : demande avec carte « Accord nécessaire », décision, exécution unique.

Une approbation acceptée ne sert qu'UNE fois : `consume` la fait passer de « approved » à « used » de façon atomique,
et seul l'appel qui réussit ce passage exécute l'outil."""
from __future__ import annotations

import json
from typing import Any

from jarvis import db
from jarvis.log import log


def ask(tool: str, args: dict[str, Any], task_id: int | None = None, step_id: int | None = None) -> int:
    """Enregistre la demande (aperçu exact) et publie la carte. Une demande issue d'une conversation est muette :
    Jarvis l'annonce déjà dans sa réponse."""
    from jarvis.daemon.notify import notify
    from jarvis.tools import policy
    aid = policy.request_approval(tool, args, task_id, step_id)
    a = db.one("SELECT preview FROM approvals WHERE id=?", (aid,))
    where = f" (tâche n° {task_id})" if task_id else ""
    notify("Accord nécessaire", f"n° {aid}{where} : {a['preview'] if a else tool}", priority="high", source="approval",
           silent=task_id is None, actions=[{"approval": aid}])
    return aid


def status(aid: int) -> str | None:
    r = db.one("SELECT status FROM approvals WHERE id=?", (aid,))
    return str(r["status"]) if r else None


def consume(aid: int) -> bool:
    """Vrai pour le SEUL appel qui utilise cette approbation."""
    return db.x("UPDATE approvals SET status='used' WHERE id=? AND status='approved'", (aid,)) == 1


RECENT_S = 180


def latest(max_age: float = RECENT_S) -> int | None:
    """Dernière demande d'une conversation encore en attente, posée il y a moins de `max_age` s (pour « oui » / « non »)."""
    import time
    row = db.one("SELECT id FROM approvals WHERE status='pending' AND task_id IS NULL AND created >= ? ORDER BY id DESC LIMIT 1",
                 (time.time() - max_age,))
    return int(row["id"]) if row else None


def decide(aid: int, approve: bool, via: str) -> str:
    """Décision HUMAINE (HUD, voix, Telegram). Renvoie une phrase à dire."""
    from jarvis.daemon import tasks
    from jarvis.tools import policy
    a = policy.decide(aid, approve, via)
    if a is None:
        return f"La demande n° {aid} est introuvable ou déjà traitée, monsieur."
    if a["task_id"]:
        tasks.poke()
        return f"Accord n° {aid} {'donné' if approve else 'refusé'} : la tâche {a['task_id']} reprend."
    if not approve:
        return f"Entendu, monsieur : l'action n° {aid} est annulée."
    return execute(aid)


def execute(aid: int) -> str:
    """Exécute UNE fois l'action approuvée d'une conversation (re-vérifiée par la politique) et publie le résultat."""
    from jarvis.daemon.notify import notify
    from jarvis.tools import policy, registry
    a = db.one("SELECT * FROM approvals WHERE id=?", (aid,))
    if not a:
        return f"La demande n° {aid} est introuvable."
    if a["status"] == "used":
        return f"L'action n° {aid} a déjà été exécutée."
    name, args = str(a["tool"]), db.loads(a["args"], {})
    d = policy.check(name, args, {"approved_id": aid})
    t = registry.get(name)
    if d.verdict != "allow" or t is None:
        return f"Action n° {aid} refusée par la politique : {d.reason}."
    if not consume(aid):
        return f"L'action n° {aid} a déjà été exécutée."
    try:
        out = t.fn(**args)
    except Exception as e:  # noqa: BLE001 — l'échec est annoncé, jamais rejoué
        db.audit("jarvis", "tool_error", tool=name, level=t.level, approval_id=aid, detail=f"{type(e).__name__}: {e}"[:400])
        log("accord", aid, name, "échec", type(e).__name__)
        notify("Action échouée", f"n° {aid} ({name}) : {e}", source="approval", silent=True)
        return f"L'action n° {aid} a échoué : {e}"
    text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str)
    db.audit("jarvis", "tool_done", tool=name, level=t.level, approval_id=aid, detail=text[:400])
    notify("Action effectuée", f"n° {aid} ({name}) : {text[:500]}", source="approval", silent=True)
    short = f" {out}" if isinstance(out, str) and len(out) <= 200 else ""
    return f"C'est fait, monsieur : action n° {aid} exécutée.{short}"
