"""Boucle planifier → agir → vérifier avec un faux modèle : succès, L2 en attente puis reprise, refus, L3, budget."""
from __future__ import annotations

import json
from typing import Any

import pytest

from jarvis import db
from jarvis.daemon import approvals, planner, tasks
from jarvis.tools import registry


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    st: dict[str, Any] = {"plans": [], "notes": [], "sent": [], "read": 0, "llm": []}

    def complete(messages: list[dict[str, Any]], tier: str = "fast", max_tokens: int = 800, json_mode: bool = False) -> str:
        system = messages[0]["content"]
        st["llm"].append(system[:30])
        if system.startswith("Tu es le planificateur"):
            return "```json\n" + json.dumps(st["plans"].pop(0)) + "\n```"
        if "Résume en 2 à 4 phrases" in system:
            return "Rapport : tout est fait."
        if "leçon" in system:
            return '{"topic": "mails", "lesson": "Vérifier l\'adresse avant d\'envoyer."}'
        return "Synthèse rédigée à partir des notes."

    monkeypatch.setattr("jarvis.llm.complete", complete)
    monkeypatch.setattr("jarvis.daemon.notify.notify", lambda title, text, **kw: st["notes"].append((title, text, kw)) or {})

    def lire() -> str:
        st["read"] += 1
        return "trois notes trouvées"
    registry.register(registry.Tool("lire", "lit les notes", {"type": "object", "properties": {}}, "L0", lire))
    registry.register(registry.Tool("envoyer", "envoie un mail", {"type": "object", "properties": {"to": {"type": "string"}}}, "L2",
                                    lambda to: st["sent"].append(to) or f"envoyé à {to}", preview=lambda a: f"Mail à {a['to']}"))
    registry.register(registry.Tool("interdit", "paie", {"type": "object", "properties": {}}, "L3", lambda: "payé"))
    return st


def _run(tid: int) -> dict[str, Any]:
    t = tasks.claim("w")
    assert t is not None and t["id"] == tid
    planner.run_task(t)
    out = tasks.get(tid)
    assert out is not None
    return out


def test_success_with_report(env: Any) -> None:
    env["plans"].append({"steps": [{"title": "Lire", "tool": "lire", "args": {}, "success": "notes"},
                                   {"title": "Résumer", "tool": None, "args": {"instruction": "résume {{step:0}}"}, "success": "ok"}],
                         "report": "dire le résumé"})
    tid = tasks.create("Résume mes notes")
    t = _run(tid)
    assert t["status"] == "done" and t["result"] == "Rapport : tout est fait."
    assert [s["status"] for s in tasks.steps(tid)] == ["done", "done"] and env["read"] == 1
    assert env["notes"][-1][0] == "Tâche terminée"
    assert t["spent"]["model_calls"] == 3                     # plan + rédaction + compte rendu


def test_l2_waits_for_approval_then_resumes_once(env: Any) -> None:
    env["plans"].append({"steps": [{"title": "Envoyer", "tool": "envoyer", "args": {"to": "prof@ecole.fr"}, "success": "envoyé"}]})
    tid = tasks.create("Envoie le compte rendu")
    t = _run(tid)
    assert t["status"] == "waiting_approval" and env["sent"] == []
    a = db.one("SELECT * FROM approvals WHERE task_id=?", (tid,))
    assert a["status"] == "pending" and a["step_id"] == tasks.steps(tid)[0]["id"] and a["preview"] == "Mail à prof@ecole.fr"
    assert any(n[0] == "Accord nécessaire" and n[2]["actions"] == [{"approval": a["id"]}] for n in env["notes"])
    assert tasks.claim("w") is None                           # rien ne part avant l'accord
    assert "reprend" in approvals.decide(int(a["id"]), True, "test")
    t = _run(tid)
    assert t["status"] == "done" and env["sent"] == ["prof@ecole.fr"]
    assert db.one("SELECT status FROM approvals WHERE id=?", (a["id"],))["status"] == "used"
    assert "déjà traitée" in approvals.decide(int(a["id"]), True, "test") and env["sent"] == ["prof@ecole.fr"]


def test_rejected_action_is_skipped(env: Any) -> None:
    env["plans"].append({"steps": [{"title": "Envoyer", "tool": "envoyer", "args": {"to": "x@y.fr"}, "success": "envoyé"}]})
    tid = tasks.create("Envoie")
    _run(tid)
    a = db.one("SELECT id FROM approvals WHERE task_id=?", (tid,))
    approvals.decide(int(a["id"]), False, "test")
    t = _run(tid)
    assert t["status"] == "done" and env["sent"] == [] and tasks.steps(tid)[0]["status"] == "skipped"
    assert "refusée(s) par vous" in t["result"]


def test_l3_refused_without_replanning(env: Any) -> None:
    env["plans"].append({"steps": [{"title": "Payer", "tool": "interdit", "args": {}, "success": "payé"}]})
    tid = tasks.create("Paie la facture")
    t = _run(tid)
    assert t["status"] == "failed" and "REFUSÉ" in t["error"]
    assert env["plans"] == [] and sum(x.startswith("Tu es le planificateur") for x in env["llm"]) == 1
    assert env["notes"][-1][0] == "Tâche échouée" and env["notes"][-1][2]["priority"] == "high"
    assert db.one("SELECT COUNT(*) n FROM lessons")["n"] == 1


def test_failing_tool_replans_then_fails(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(planner.time, "sleep", lambda s: None)
    registry.register(registry.Tool("casse", "toujours en panne", {"type": "object", "properties": {}}, "L0",
                                    lambda: (_ for _ in ()).throw(OSError("disque"))))
    env["plans"] += [{"steps": [{"title": f"Essai {i}", "tool": "casse", "args": {}, "success": "ok"}]} for i in range(4)]
    tid = tasks.create("Tâche impossible")
    t = _run(tid)
    assert t["status"] == "failed" and "disque" in t["error"] and t["checkpoint"]["replans"] == planner.MAX_REPLANS
    assert env["plans"] == []


def test_unknown_tool_becomes_writing_step_and_budget_stops(env: Any) -> None:
    env["plans"].append({"steps": [{"title": "Magie", "tool": "baguette", "args": {}, "success": "ok"}]})
    tid = tasks.create("Fais de la magie", budget={"model_calls": 1})
    t = _run(tid)
    assert tasks.steps(tid)[0]["tool"] is None
    assert t["status"] == "failed" and "budget" in t["error"]


def test_parse_json_tolerates_noise() -> None:
    assert planner.parse_json('<think>{"x": 0}</think> Voici : {"a": {"b": 1}} merci') == {"a": {"b": 1}}
    with pytest.raises(ValueError):
        planner.parse_json("aucun objet")
