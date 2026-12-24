"""File de tâches SQLite : réservation, états finaux, plan, budget, reprise après plantage, pool de workers."""
from __future__ import annotations

import time
from typing import Any

from jarvis import db
from jarvis.daemon import health, tasks
from jarvis.tools import policy


def test_claim_priority_and_final_states() -> None:
    low = tasks.create("plus tard", priority=9)
    high = tasks.create("urgent", priority=1)
    t = tasks.claim("w")
    assert t and t["id"] == high and t["status"] == "running" and t["attempts"] == 1
    assert tasks.set_status(high, "done", result="ok")
    assert not tasks.set_status(high, "running")             # un état final n'est jamais quitté
    assert not tasks.cancel(high)
    assert tasks.cancel(low) and tasks.get(low)["status"] == "cancelled"  # type: ignore[index]
    assert tasks.claim("w") is None


def test_stop_all_blocks_claims() -> None:
    tasks.create("tâche")
    policy.stop_all("test")
    assert tasks.claim("w") is None
    policy.resume_all("test")
    assert tasks.claim("w") is not None


def test_plan_keeps_done_steps_and_budget() -> None:
    tid = tasks.create("but", budget={"model_calls": 2})
    tasks.save_plan(tid, {"steps": [{"title": "a", "tool": "x"}, {"title": "b", "tool": None}]})
    s0 = tasks.steps(tid)[0]
    tasks.update_step(int(s0["id"]), status="done", output="résultat a")
    tasks.save_plan(tid, {"steps": [{"title": "c", "tool": None}]})
    st = tasks.steps(tid)
    assert [(s["idx"], s["title"], s["status"]) for s in st] == [(0, "a", "done"), (1, "c", "pending")]
    assert tasks.next_step(tid)["title"] == "c"  # type: ignore[index]
    assert tasks.over_budget(tid) is None
    tasks.spend(tid, model_calls=2)
    assert "model_calls" in (tasks.over_budget(tid) or "")
    assert "seconds" in (tasks.over_budget(tasks.create("x"), extra_seconds=4000) or "")


def test_recover_after_crash() -> None:
    tid = tasks.create("but")
    tasks.claim("w")
    tasks.save_plan(tid, {"steps": [{"title": "a", "tool": None}]})
    tasks.update_step(int(tasks.steps(tid)[0]["id"]), status="running")
    assert tasks.recover() == 1
    assert tasks.get(tid)["status"] == "pending" and tasks.steps(tid)[0]["status"] == "pending"  # type: ignore[index]
    assert tasks.recover() == 0


def test_pool_runs_tasks_and_survives_errors() -> None:
    seen: list[int] = []

    def run(t: dict[str, Any]) -> None:
        seen.append(int(t["id"]))
        if t["goal"] == "boum":
            raise RuntimeError("panne")
        tasks.set_status(int(t["id"]), "done", result="ok")
    tasks.recover()                                           # comme app.main : la base existe avant les workers
    pool = tasks.start_pool(run, 2)
    try:
        a, b = tasks.launch("boum"), tasks.launch("normal")
        deadline = time.time() + 10
        while time.time() < deadline and {tasks.get(a)["status"], tasks.get(b)["status"]} != {"failed", "done"}:  # type: ignore[index]
            time.sleep(0.05)
        assert tasks.get(a)["status"] == "failed" and "panne" in tasks.get(a)["error"]  # type: ignore[index]
        assert tasks.get(b)["status"] == "done" and sorted(seen) == [a, b]  # type: ignore[index]
        assert pool.revive() == 0 and pool.active() == 0
    finally:
        pool.stop()


def test_health_unsticks_decided_approvals_and_beats() -> None:
    tid = tasks.create("but")
    tasks.set_status(tid, "waiting_approval")
    db.x("INSERT INTO approvals(created,task_id,tool,level,preview,args,status) VALUES(?,?,?,?,?,?,?)",
         (time.time(), tid, "envoyer", "L2", "aperçu", "{}", "pending"))
    assert health.unstick() == 0
    db.x("UPDATE approvals SET status='approved'")
    assert health.unstick() == 1 and tasks.get(tid)["status"] == "pending"  # type: ignore[index]
    health.beat()
    assert (health.heartbeat_age() or 99) < 5


def test_anti_sleep_spawns_caffeinate_with_pid(monkeypatch: Any) -> None:
    calls: list[list[str]] = []

    class P:
        def __init__(self, args: list[str]) -> None:
            calls.append(args)

        def terminate(self) -> None:
            calls.append(["terminate"])
    monkeypatch.setattr(health.subprocess, "Popen", P)
    health.anti_sleep(True)
    health.anti_sleep(True)
    health.anti_sleep(False)
    assert calls[0][:3] == ["/usr/bin/caffeinate", "-i", "-w"] and calls[1:] == [["terminate"]]
