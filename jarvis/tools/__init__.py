"""Outils de Jarvis. `load_all()` enregistre tous les modules d'outils dans le registre (un module en échec n'empêche rien)."""
from __future__ import annotations

import importlib

from jarvis.log import log

MODULES = ("jarvis.tools.web", "jarvis.tools.browser", "jarvis.tools.info", "jarvis.tools.mac", "jarvis.tools.control",
           "jarvis.tools.agenda",
           "jarvis.tools.files", "jarvis.tools.memory_tools", "jarvis.daemon.tools", "jarvis.tools.skills")


def load_all() -> list[str]:
    """Renvoie la liste des modules chargés."""
    ok = []
    for name in MODULES:
        try:
            importlib.import_module(name).register()
            ok.append(name)
        except Exception as e:  # noqa: BLE001 — un domaine en panne ne doit pas empêcher Jarvis de démarrer
            log(f"outils : {name} non chargé ({type(e).__name__}: {str(e)[:120]})")
    return ok
