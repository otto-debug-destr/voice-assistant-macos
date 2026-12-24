#!/usr/bin/env python3
"""Installe Jarvis comme agent permanent macOS (launchd, com.jarvis.agent) : démarrage à l'ouverture de session,
redémarrage après plantage. Lance `<dossier>/.venv/bin/python -m jarvis`.
  python install.py            installe / met à jour et (re)démarre
  python install.py --remove   arrête et désinstalle
  python install.py --status   état
Journaux : ~/Library/Logs/jarvis/. Le Mac doit rester allumé (Jarvis empêche la veille seulement pendant une tâche)."""
from __future__ import annotations

import os
import pathlib
import plistlib
import subprocess
import sys
import time

LABEL = "com.jarvis.agent"
ROOT = pathlib.Path(__file__).resolve().parent
PLIST = pathlib.Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
LOGS = pathlib.Path.home() / "Library/Logs/jarvis"
DOMAIN = f"gui/{os.getuid()}"


def sh(*a: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(a), capture_output=True, text=True)


def plist() -> dict[str, object]:
    return {
        "Label": LABEL,
        "ProgramArguments": [str(ROOT / ".venv/bin/python"), "-m", "jarvis"],
        "WorkingDirectory": str(ROOT),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False, "Crashed": True},   # relancé après un plantage, pas après un arrêt volontaire
        "ThrottleInterval": 10,
        "ProcessType": "Interactive",
        "StandardOutPath": str(LOGS / "jarvis.log"),
        "StandardErrorPath": str(LOGS / "jarvis.err.log"),
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1", "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
    }


def install() -> int:
    if not (ROOT / ".venv/bin/python").exists():
        print(f"Environnement Python introuvable : {ROOT / '.venv'}")
        return 1
    LOGS.mkdir(parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    sh("launchctl", "bootout", f"{DOMAIN}/{LABEL}")
    PLIST.write_bytes(plistlib.dumps(plist()))
    for _ in range(20):                          # bootout est asynchrone : bootstrap échoue (5) tant que l'ancien tourne
        r = sh("launchctl", "bootstrap", DOMAIN, str(PLIST))
        if r.returncode in (0, 17):
            break
        time.sleep(0.5)
    if r.returncode not in (0, 17):
        print("échec launchctl bootstrap :", r.stderr.strip())
        return 1
    sh("launchctl", "kickstart", "-k", f"{DOMAIN}/{LABEL}")
    print(f"Installé : {PLIST}\nCommande : {ROOT / '.venv/bin/python'} -m jarvis\nJournaux : {LOGS}/jarvis.log")
    return 0


def remove() -> int:
    sh("launchctl", "bootout", f"{DOMAIN}/{LABEL}")
    PLIST.unlink(missing_ok=True)
    print("Désinstallé.")
    return 0


def status() -> int:
    r = sh("launchctl", "print", f"{DOMAIN}/{LABEL}")
    if r.returncode:
        print("non installé")
        return 1
    for line in r.stdout.splitlines():
        if any(k in line for k in ("state =", "pid =", "last exit code", "runs =", "program =", "arguments =")):
            print(line.strip())
    return 0


if __name__ == "__main__":
    sys.exit(remove() if "--remove" in sys.argv else status() if "--status" in sys.argv else install())
