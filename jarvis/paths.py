"""Emplacements de Jarvis. Les données personnelles (notes, base, cache) restent dans le dossier du projet, hors de git."""
from __future__ import annotations

import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent          # dossier du projet (contient config.json, notes/, viewer/)
CONFIG = ROOT / "config.json"
RULES = ROOT / "rules.yaml"
DB = ROOT / "jarvis.db"
VIEWER = ROOT / "viewer"
WORKSPACE = ROOT / "workspace"                                   # seul dossier où Jarvis écrit des fichiers
TTS_CACHE = ROOT / "tts-cache"
VOICE_MODELS = ROOT / "voice-models"
SKILLS = ROOT / "skills"
LOGS = pathlib.Path.home() / "Library/Logs/jarvis"
APP_SUPPORT = pathlib.Path.home() / "Library/Application Support/Jarvis"
BROWSER_PROFILE = APP_SUPPORT / "browser-profile"                # profil Chrome DÉDIÉ à Jarvis (jamais le vôtre)
