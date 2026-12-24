"""Journal texte (stdout -> ~/Library/Logs/jarvis/jarvis.log sous launchd)."""
from __future__ import annotations

import threading
import time
from typing import Any

_lock = threading.Lock()


def log(*a: Any) -> None:
    with _lock:
        print(time.strftime("%H:%M:%S"), *a, flush=True)
