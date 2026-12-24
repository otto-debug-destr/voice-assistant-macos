"""Santé du daemon : battement de cœur (kv), workers relancés, accords expirés, tâches débloquées, anti-veille pendant une tâche."""
from __future__ import annotations

import os
import subprocess
import threading
import time

from jarvis import db
from jarvis.log import log

EVERY_S = 15
_caff: subprocess.Popen[bytes] | None = None
_started = False


def beat() -> None:
    db.kv_set("heartbeat", str(time.time()))


def heartbeat_age() -> float | None:
    v = db.kv_get("heartbeat")
    return time.time() - float(v) if v else None


def unstick() -> int:
    """Accords de plus de 72 h expirés ; une tâche en attente d'accord sans demande encore ouverte repart (elle verra la décision)."""
    from jarvis.tools import policy
    policy.expire_old(72)
    return db.x("UPDATE tasks SET status='pending', updated=? WHERE status='waiting_approval' AND NOT EXISTS "
                "(SELECT 1 FROM approvals a WHERE a.task_id=tasks.id AND a.status='pending')", (time.time(),))


def anti_sleep(busy: bool) -> None:
    """`caffeinate -i -w <pid>` tant qu'une tâche tourne : le Mac ne s'endort pas, et caffeinate meurt avec Jarvis."""
    global _caff
    if busy and _caff is None:
        try:
            _caff = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])
        except OSError:
            _caff = None
    elif not busy and _caff is not None:
        _caff.terminate()
        _caff = None


def check() -> None:
    from jarvis.daemon import tasks
    beat()
    p = tasks.pool()
    if p is not None and p.revive():
        log("santé : worker relancé")
    if unstick():
        tasks.poke()
    anti_sleep(p is not None and p.active() > 0)


def start() -> None:
    global _started
    if _started:
        return
    _started = True

    def loop() -> None:
        while True:
            try:
                check()
            except Exception as e:  # noqa: BLE001 — la surveillance ne doit jamais mourir
                log("santé", type(e).__name__, str(e)[:120])
            time.sleep(EVERY_S)
    threading.Thread(target=loop, daemon=True, name="jarvis-health").start()
