"""Notifications : carte en base (lue et prononcée par le HUD), notification macOS, envoi Telegram (une seule fois par carte).

Heures calmes (rules.yaml → quiet_hours) : une carte non urgente reste affichée mais muette, sans notification ni Telegram.
Une carte « high » passe toujours."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from typing import Any, Callable

from jarvis import db
from jarvis.log import log

# Le texte et le titre passent en ARGUMENTS au script AppleScript : aucun échappement à faire, aucune injection possible.
OSA = ["/usr/bin/osascript", "-e", "on run argv", "-e",
       'display notification (item 1 of argv) with title "Jarvis" subtitle (item 2 of argv)', "-e", "end run"]


def notify(title: str, text: str, priority: str = "normal", source: str = "jarvis", silent: bool = False,
           actions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    hush = silent or (priority != "high" and quiet_now())
    card = db.add_card(title, text, priority, source, hush, actions)
    if not hush:
        _background(_deliver, card)
    return card


def _background(fn: Callable[..., None], *args: Any) -> None:
    threading.Thread(target=fn, args=args, daemon=True, name="jarvis-notify").start()


def _deliver(card: dict[str, Any]) -> None:
    mac_notify(card["title"], card["text"])
    try:
        from jarvis.channels import telegram
        telegram.push_card(card)
    except Exception as e:  # noqa: BLE001 — Telegram injoignable : la carte reste dans le HUD
        log("telegram : envoi impossible", type(e).__name__, str(e)[:120])


def mac_notify(title: str, text: str) -> None:
    """Notification du Centre de notifications macOS (jamais pendant les tests)."""
    if os.environ.get("JARVIS_TEST"):
        return
    try:
        subprocess.Popen([*OSA, text[:240], title[:120]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def is_quiet(now_hm: str, start: str, end: str) -> bool:
    """Heures calmes [start, end[ ; gère le passage de minuit (22:30 → 07:30)."""
    return (start <= now_hm or now_hm < end) if start > end else (start <= now_hm < end)


def hm(v: Any) -> str:
    """« 7:30 » -> « 07:30 ». YAML lit 22:30 sans guillemets comme un entier sexagésimal (1350) : converti aussi."""
    if isinstance(v, int):
        return f"{v // 60:02d}:{v % 60:02d}"
    h, _, m = str(v).partition(":")
    return f"{int(h):02d}:{int(m or 0):02d}"


def quiet_now() -> bool:
    from jarvis.tools import policy
    q = policy.rules().get("quiet_hours") or {}
    try:
        return is_quiet(time.strftime("%H:%M"), hm(q["start"]), hm(q["end"]))
    except (KeyError, TypeError, ValueError):
        return False
