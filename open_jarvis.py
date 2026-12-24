#!/usr/bin/env python3
"""Ouvre Jarvis dans SA PROPRE fenêtre Chrome (profil séparé, jamais votre Chrome personnel) :
son et micro sans clic, écoute permanente, réponse seulement quand vous dites « Jarvis ».
  open_jarvis.py            ouvre la fenêtre
  open_jarvis.py --login    l'ouvre aussi automatiquement à chaque ouverture de session (--no-login pour retirer)
La première fois, Chrome demande l'accès au micro : cliquez « Autoriser » (mémorisé dans ce profil)."""
import os, pathlib, plistlib, subprocess, sys

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PROFILE = pathlib.Path.home() / "Library/Application Support/Jarvis/chrome-profile"
LABEL = "com.jarvis.window"
PLIST = pathlib.Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
URL = "http://127.0.0.1:4700"


def open_window():
    import time, urllib.request
    for _ in range(60):                                   # à l'ouverture de session : on attend que le daemon Jarvis réponde
        try:
            urllib.request.urlopen(URL + "/status", timeout=2); break
        except Exception:
            time.sleep(1)
    PROFILE.mkdir(parents=True, exist_ok=True)
    # via LaunchServices (open -na) : Chrome est le processus « responsable » du micro pour macOS, en priorité normale
    subprocess.Popen(["open", "-na", "Google Chrome", "--args", f"--user-data-dir={PROFILE}", f"--app={URL}", "--autoplay-policy=no-user-gesture-required",
                      "--no-first-run", "--no-default-browser-check", "--disable-background-timer-throttling",
                      "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows", "--window-size=1100,800"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def login(on):
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"], capture_output=True)
    if not on:
        PLIST.unlink(missing_ok=True); print("Ouverture automatique retirée."); return
    PLIST.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": [sys.executable, str(pathlib.Path(__file__).resolve())],
                                      "RunAtLoad": True}))
    subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(PLIST)], capture_output=True)
    print("La fenêtre Jarvis s'ouvrira à chaque ouverture de session.")


if __name__ == "__main__":
    if not os.path.exists(CHROME):
        sys.exit("Google Chrome introuvable dans /Applications.")
    if "--login" in sys.argv:
        login(True)
    elif "--no-login" in sys.argv:
        login(False)
    else:
        open_window()
