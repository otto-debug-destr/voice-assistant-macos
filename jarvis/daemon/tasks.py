"""File de tâches persistante (SQLite) : création, réservation atomique, étapes, points de contrôle, reprise après plantage.

États : pending → planning → running → waiting_approval → done | failed | cancelled (états finaux, jamais quittés).
Au démarrage, toute tâche restée « planning/running » (processus tué) repart en « pending » avec son point de contrôle :
les étapes déjà réussies ne sont pas rejouées. Le bouton d'arrêt (« stop tout ») est celui de `jarvis.tools.policy`."""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from typing import Any, Callable

from jarvis import db
from jarvis.log import log

FINAL = ("done", "failed", "cancelled")
DEFAULT_BUDGET = {"model_calls": 30, "seconds": 1800, "steps": 25}


def create(goal: str, channel: str = "desk", priority: int = 5, due: float | None = None,
           budget: dict[str, Any] | None = None) -> int:
    now = time.time()
    tid = db.x("INSERT INTO tasks(created,updated,goal,priority,due,channel,budget) VALUES(?,?,?,?,?,?,?)",
               (now, now, goal, priority, due, channel, db.dumps({**DEFAULT_BUDGET, **(budget or {})})))
    db.audit("jarvis", "task_create", task_id=tid, detail=goal[:300])
    return tid


def launch(goal: str, channel: str = "desk") -> int:
    """Crée la tâche et réveille un worker."""
    tid = create(goal, channel)
    poke()
    return tid


def get(tid: int) -> dict[str, Any] | None:
    r = db.one("SELECT * FROM tasks WHERE id=?", (tid,))
    if not r:
        return None
    t = dict(r)
    for k in ("checkpoint", "budget", "spent"):
        t[k] = db.loads(t[k], {})
    t["plan"] = db.loads(t["plan"], None)
    return t


def claim(worker: str) -> dict[str, Any] | None:
    """Réserve atomiquement la tâche due la plus prioritaire (priorité basse = plus urgent). Rien pendant « stop tout »."""
    from jarvis.tools import policy
    if policy.stopped():
        return None
    with db.tx():
        r = db.one("SELECT id FROM tasks WHERE status='pending' AND (due IS NULL OR due<=?) "
                   "ORDER BY priority, COALESCE(due,created) LIMIT 1", (time.time(),))
        if not r:
            return None
        db.x("UPDATE tasks SET status='running', worker=?, attempts=attempts+1, updated=? WHERE id=?", (worker, time.time(), r["id"]))
    return get(int(r["id"]))


def set_status(tid: int, status: str, result: str | None = None, error: str | None = None) -> bool:
    """Change l'état, sauf si la tâche est déjà dans un état final. Vrai si la ligne a changé."""
    n = db.x("UPDATE tasks SET status=?, updated=?, result=COALESCE(?,result), error=COALESCE(?,error), "
             "worker=CASE WHEN ? IN ('running','planning') THEN worker ELSE NULL END "
             "WHERE id=? AND status NOT IN ('done','failed','cancelled')", (status, time.time(), result, error, status, tid))
    if n and status in FINAL:
        db.audit("jarvis", "task_" + status, task_id=tid, detail=(error or result or "")[:500])
    return n == 1


def save_plan(tid: int, plan: dict[str, Any]) -> None:
    """Remplace les étapes non terminées par celles du plan (les étapes réussies ou écartées restent)."""
    with db.tx():
        db.x("UPDATE tasks SET plan=?, updated=? WHERE id=?", (db.dumps(plan), time.time(), tid))
        kept = db.one("SELECT MAX(idx) m FROM steps WHERE task_id=? AND status IN ('done','skipped')", (tid,))
        start = int(kept["m"]) + 1 if kept and kept["m"] is not None else 0
        db.x("DELETE FROM steps WHERE task_id=? AND status NOT IN ('done','skipped')", (tid,))
        for i, s in enumerate(plan.get("steps", [])):
            db.x("INSERT INTO steps(task_id,idx,title,tool,args,success) VALUES(?,?,?,?,?,?)",
                 (tid, start + i, str(s.get("title", ""))[:300], s.get("tool"), db.dumps(s.get("args") or {}), str(s.get("success", ""))[:500]))


def steps(tid: int) -> list[dict[str, Any]]:
    return [dict(r) | {"args": db.loads(r["args"], {})} for r in db.q("SELECT * FROM steps WHERE task_id=? ORDER BY idx", (tid,))]


def next_step(tid: int) -> dict[str, Any] | None:
    return next((s for s in steps(tid) if s["status"] not in ("done", "skipped")), None)


def update_step(sid: int, **f: Any) -> None:
    if "args" in f:
        f["args"] = db.dumps(f["args"])
    db.x(f"UPDATE steps SET {', '.join(f'{k}=?' for k in f)} WHERE id=?", (*f.values(), sid))


def checkpoint(tid: int, **data: Any) -> None:
    t = get(tid)
    db.x("UPDATE tasks SET checkpoint=?, updated=? WHERE id=?", (db.dumps({**(t["checkpoint"] if t else {}), **data}), time.time(), tid))


def spend(tid: int, **inc: float) -> dict[str, float]:
    """Ajoute à la dépense de la tâche ; renvoie le total."""
    t = get(tid)
    sp: dict[str, float] = dict(t["spent"]) if t else {}
    for k, v in inc.items():
        sp[k] = sp.get(k, 0) + v
    db.x("UPDATE tasks SET spent=? WHERE id=?", (db.dumps(sp), tid))
    return sp


def over_budget(tid: int, extra_seconds: float = 0.0) -> str | None:
    t = get(tid)
    if not t:
        return None
    b, s = t["budget"], dict(t["spent"])
    s["seconds"] = s.get("seconds", 0) + extra_seconds
    for k in ("model_calls", "seconds", "steps"):
        if k in b and s.get(k, 0) >= b[k]:
            return f"budget « {k} » atteint ({s.get(k, 0):.0f}/{b[k]})"
    return None


def recover() -> int:
    """Au démarrage : tâches orphelines (processus tué) -> pending. Renvoie le nombre de tâches reprises."""
    n = db.x("UPDATE tasks SET status='pending', worker=NULL, updated=? WHERE status IN ('planning','running')", (time.time(),))
    db.x("UPDATE steps SET status='pending' WHERE status='running'")
    if n:
        db.audit("jarvisd", "recover", detail=f"{n} tâche(s) reprise(s) après arrêt")
    return n


def cancel(tid: int, why: str = "annulée par l'utilisateur") -> bool:
    return set_status(tid, "cancelled", error=why)


def listing(limit: int = 30, include_final: bool = True) -> list[dict[str, Any]]:
    sql = "SELECT id,created,updated,goal,status,priority,channel,result,error,spent FROM tasks"
    if not include_final:
        sql += " WHERE status NOT IN ('done','failed','cancelled')"
    return [dict(r) for r in db.q(sql + " ORDER BY updated DESC LIMIT ?", (limit,))]


# ─────────── pool de workers ───────────
class Pool:
    """N threads qui réservent et exécutent des tâches avec `run(task)` (planner.run_task)."""

    def __init__(self, run: Callable[[dict[str, Any]], None], size: int = 2) -> None:
        self.run, self.size = run, size
        self.threads: list[threading.Thread] = []
        self.busy: set[int] = set()
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.halt = False

    def start(self) -> None:
        self.threads = [self._spawn(i) for i in range(self.size)]

    def _spawn(self, i: int) -> threading.Thread:
        th = threading.Thread(target=self._loop, args=(f"w{i}-{os.getpid()}",), daemon=True, name=f"jarvis-worker-{i}")
        th.start()
        return th

    def revive(self) -> int:
        """Remplace les workers morts ; renvoie leur nombre."""
        dead = [i for i, th in enumerate(self.threads) if not th.is_alive()]
        for i in dead:
            self.threads[i] = self._spawn(i)
        return len(dead)

    def poke(self) -> None:
        self.wake.set()

    def stop(self) -> None:
        self.halt = True
        self.wake.set()

    def _loop(self, name: str) -> None:
        while not self.halt:
            try:
                t = claim(name)
            except sqlite3.OperationalError as e:      # base momentanément verrouillée : le worker survit et réessaie
                log("tâches : réservation impossible", str(e)[:80])
                t = None
            if not t:
                self.wake.wait(2.0)
                self.wake.clear()
                continue
            tid = int(t["id"])
            with self.lock:
                self.busy.add(tid)
            try:
                self.run(t)
            except Exception as e:           # une tâche ne doit jamais tuer le worker
                set_status(tid, "failed", error=f"{type(e).__name__}: {e}"[:500])
            finally:
                with self.lock:
                    self.busy.discard(tid)

    def active(self) -> int:
        with self.lock:
            return len(self.busy)


_pool: Pool | None = None


def start_pool(run: Callable[[dict[str, Any]], None], size: int = 2) -> Pool:
    global _pool
    _pool = Pool(run, size)
    _pool.start()
    return _pool


def pool() -> Pool | None:
    return _pool


def poke() -> None:
    if _pool is not None:
        _pool.poke()
