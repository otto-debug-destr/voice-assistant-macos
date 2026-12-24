"""Démarrage de Jarvis (un seul processus, lancé par launchd) : configuration, outils, mémoire, cerveau, écoute, tâches de
fond, rappels, proactivité, Telegram, santé, puis serveur du HUD. Fermer le navigateur n'arrête rien."""
from __future__ import annotations

import signal
import sys
import threading
import time
from typing import Callable

from jarvis import config, db
from jarvis.log import log

MEMORY_TICK_S = 600


def _background(name: str, fn: Callable[[], None]) -> None:
    def run() -> None:
        try:
            fn()
        except Exception as e:  # noqa: BLE001 — un préchargement raté ne bloque jamais le démarrage
            log(f"{name} : échec ({type(e).__name__}: {str(e)[:160]})")
    threading.Thread(target=run, daemon=True, name=f"jarvis-{name}").start()


def _warm_stt(model: str) -> None:
    from jarvis.voice import stt
    stt.use_model(model)
    t0 = time.time()
    stt.warm()
    log(f"écoute locale prête (whisper {model}, {time.time() - t0:.1f} s)")


def _memory_loop() -> None:
    from jarvis import memory
    time.sleep(60)
    while True:
        try:
            memory.get().tick()
        except Exception as e:  # noqa: BLE001
            log("mémoire : tick", type(e).__name__, str(e)[:120])
        time.sleep(MEMORY_TICK_S)


def _stop(*_: object) -> None:
    raise KeyboardInterrupt


def _quiet(fn: Callable[[], object]) -> None:
    try:
        fn()
    except Exception as e:  # noqa: BLE001 — fermeture : on journalise et on continue
        log("arrêt :", type(e).__name__, str(e)[:120])


def main(port: int | None = None) -> int:
    from jarvis import llm, memory, tools
    from jarvis.channels import telegram
    from jarvis.daemon import health, planner, proactive, scheduler, tasks
    from jarvis.server import http
    cfg = config.load()
    try:
        srv = http.make_server(port)               # le port d'abord : une deuxième instance s'arrête avant de lancer quoi que ce soit
    except OSError as e:
        log(f"port {port or http.PORT} occupé ({e.strerror}) : Jarvis tourne déjà ?")
        return 1
    loaded = tools.load_all()
    log(f"outils : {len(loaded)}/{len(tools.MODULES)} modules chargés")
    mem = memory.get()
    _background("cerveau", llm.warm)
    voice = cfg.get("voice") or {}
    if voice.get("stt", "local") == "local":
        _background("écoute", lambda: _warm_stt(str(voice.get("stt_model", "small"))))
    n = tasks.recover()
    if n:
        log(f"reprise : {n} tâche(s) interrompue(s) relancée(s) depuis leur point de contrôle")
    workers = int((cfg.get("agent") or {}).get("workers", 2))
    tasks.start_pool(planner.run_task, workers)
    scheduler.start()
    proactive.start()
    if telegram.start():
        log("telegram : bot actif")
    threading.Thread(target=_memory_loop, daemon=True, name="jarvis-memory").start()
    health.start()
    db.audit("jarvisd", "start", detail=f"workers={workers} ; outils={len(loaded)}")
    log(f"Jarvis prêt : http://127.0.0.1:{srv.server_address[1]}  ({len(mem.graph().get('nodes') or [])} nœuds de mémoire)")
    if not http.brain_ready(cfg):
        log("attention : aucune clé Groq ni OpenRouter, seul Ollama local répondra")
    signal.signal(signal.SIGTERM, _stop)          # launchd arrête le service par SIGTERM : on ferme proprement
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        health.anti_sleep(False)
        _quiet(lambda: __import__("jarvis.tools.browser", fromlist=["shutdown"]).shutdown())
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
