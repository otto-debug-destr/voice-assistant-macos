#!/usr/bin/env python3
"""Accès mobile PRIVÉ à Jarvis via Tailscale (réseau privé chiffré entre VOS appareils ; rien n'est exposé sur Internet).
Prérequis (à faire vous-même, ~5 min) : installer Tailscale sur le Mac (brew install --cask tailscale, puis se connecter)
et sur le téléphone (App Store / Play Store, même compte).
  setup_mobile.py          active « tailscale serve » (HTTPS) vers Jarvis et autorise ce nom d'hôte
  setup_mobile.py --off    désactive
Ensuite, sur le téléphone : ouvrez https://<nom-du-mac>.<tailnet>.ts.net puis « Ajouter à l'écran d'accueil »."""
import json, shutil, subprocess, sys
from jarvis import config


def ts():
    exe = shutil.which("tailscale") or "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    return exe if shutil.which(exe) or __import__("os").path.exists(exe) else None


def main():
    exe = ts()
    if not exe:
        print("Tailscale introuvable. Installez-le : brew install --cask tailscale, ouvrez l'app, connectez-vous, puis relancez ce script.")
        return 1
    if "--off" in sys.argv:
        subprocess.run([exe, "serve", "reset"])
        cfg = config.load(); cfg["remote"]["hosts"] = []; config.save(cfg)
        print("Accès mobile désactivé."); return 0
    st = json.loads(subprocess.run([exe, "status", "--json"], capture_output=True, text=True).stdout or "{}")
    host = ((st.get("Self") or {}).get("DNSName") or "").rstrip(".")
    if not host:
        print("Tailscale n'est pas connecté : ouvrez l'app Tailscale et connectez-vous."); return 1
    r = subprocess.run([exe, "serve", "--bg", "--https=443", "http://127.0.0.1:4700"], capture_output=True, text=True)
    if r.returncode:
        print("Échec de « tailscale serve » :", r.stderr.strip() or r.stdout.strip()); return 1
    cfg = config.load()
    hosts = set(cfg["remote"].get("hosts") or []); hosts.add(host); cfg["remote"]["hosts"] = sorted(hosts); config.save(cfg)
    print(f"Accès mobile actif : https://{host}\nRelancez Jarvis (launchctl kickstart -k gui/$(id -u)/com.jarvis.agent), puis ouvrez cette adresse sur le téléphone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
