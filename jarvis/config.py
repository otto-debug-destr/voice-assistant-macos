"""Configuration de Jarvis : config.json (aucun secret sur disque) + secrets résolus depuis le Trousseau macOS.

`get()` renvoie la config en mémoire (un dict, secrets compris) ; `save(cfg)` réécrit config.json avec des références
« keychain:… » à la place des secrets. Les anciennes clés de la v2 (téléphonie, ancien fournisseur, alias de modèles…) sont retirées."""
from __future__ import annotations

import copy
import json
import os
import threading
from typing import Any

from jarvis import paths, secrets

PLACEHOLDER = "PUT-YOUR-KEY-HERE"

DEFAULTS: dict[str, Any] = {
    # Fournisseurs compatibles OpenAI. Un modèle s'écrit « fournisseur:nom », ex. « groq:openai/gpt-oss-120b ».
    "providers": {
        "groq": {"base_url": "https://api.groq.com/openai/v1", "api_key": ""},
        "openrouter": {"base_url": "https://openrouter.ai/api/v1", "api_key": ""},
        "ollama": {"base_url": "http://localhost:11434/v1", "api_key": "ollama"},
    },
    # Chaînes de modèles par niveau, essayées dans l'ordre (repli automatique : quota, débit, erreur, lenteur).
    # Groq gratuit : 8 000 tokens/minute PAR MODÈLE -> la charge est répartie sur les trois modèles Groq.
    # Modèles ordonnés par latence réelle mesurée (premier mot, 2026-10-12) : Groq d'abord (1000 req/jour, rapide),
    # puis OpenRouter en réserve (50 req/jour partagées), Ollama en dernier recours. « fast » = le plus rapide d'abord ;
    # « smart » = le meilleur modèle d'abord. nemotron-3.5-lightning (267 ms) remplace super (1047 ms) en tête du repli OpenRouter.
    "tiers": {
        "fast": ["groq:qwen/qwen3.8-27b", "groq:openai/gpt-oss-20b", "groq:openai/gpt-oss-120b",
                 "openrouter:nvidia/nemotron-3.5-lightning:free",
                 "openrouter:nvidia/nemotron-3-super-120b-a12b:free", "ollama:qwen3:8b"],
        "smart": ["groq:openai/gpt-oss-120b", "groq:qwen/qwen3.8-27b", "groq:openai/gpt-oss-20b",
                  "openrouter:nvidia/nemotron-3-super-120b-a12b:free",
                  "openrouter:nvidia/nemotron-3.5-lightning:free", "ollama:qwen3:8b"],
        "vision": ["groq:qwen/qwen3.8-27b", "openrouter:nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"],
    },
    # Limites gratuites connues, vérifiées AVANT l'appel (rpd = requêtes/jour, rpm = requêtes/min, tpm = tokens/min ; par modèle chez Groq).
    "rate_limits": {
        "groq": {"rpd": 1000, "rpm": 30, "tpm": 8000, "per_model": True},
        "openrouter": {"rpd": 50, "rpm": 20, "per_model": False},
        "ollama": {},
    },
    "home": {"city": "Nice", "lat": 48.8566, "lon": 2.3522},
    "agent": {"workers": 2},
    "briefing": {"news_topics": []},        # actualités thématiques ajoutées au briefing du matin
    "notes_dir": "./notes",
    "language": "fr-FR",
    "google": {"client_id": "", "client_secret": ""},
    "outlook": {"client_id": ""},
    "icloud": {"apple_id": "", "app_password": "", "calendar": ""},
    "telegram": {"token": "", "chat_id": None},
    # Voix de sortie : NE PAS MODIFIER (validée par l'utilisateur).
    "tts": {"provider": "edge", "voice": "fr-FR-RemyMultilingualNeural", "rate": "-6%", "pitch": "-6Hz",
            "elevenlabs": {"api_key": "", "voice_id": "onwK4e9ZLuTAKqWW03F9", "model": "eleven_flash_v2_5"}},
    # Écoute : transcription locale (Whisper MLX), mot d'éveil « Jarvis » n'importe où dans la phrase, interruption par « Jarvis ».
    "voice": {"stt": "local", "stt_model": "small", "wake_word": True, "barge_in": True, "always_listen": True,
              "follow_up_s": 20, "barge_threshold": 0.02, "end_silence_ms": 1500},
    "memory": {"enabled": True, "hybrid": True, "embed_model": "bge-m3", "profile_max_chars": 1500,
               "history_turns": 12, "auto_capture": True, "extra_notes_dirs": []},
    "browser": {"headless": True, "idle_close_s": 600},
    "mac": {"enabled": True},
    "remote": {"hosts": []},              # accès mobile privé (Tailscale) : noms d'hôte *.ts.net autorisés
}

# Clés de la v2 retirées à la migration (téléphonie, ancien fournisseur, alias de modèles, tunnel…).
LEGACY_KEYS = ("legacy_api_key", "model", "openrouter_key", "telephony", "speech", "model_aliases", "hotline_code",
               "tunnel_token", "ttft", "quotas")
DEAD_MODEL = "openrouter:qwen/qwen3.8-27b:free"     # retiré de l'offre gratuite (HTTP 404, 2026-10-08)
LEGACY_PROVIDERS = ("gemini", "mistral", "openai", "deepseek", "omniroute")

_lock = threading.RLock()
_cfg: dict[str, Any] | None = None


def _merge(default: dict[str, Any], cur: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(default)
    for k, v in cur.items():
        out[k] = _merge(default[k], v) if isinstance(default.get(k), dict) and isinstance(v, dict) else v
    return out


def _migrate(cur: dict[str, Any]) -> dict[str, Any]:
    cur = {k: v for k, v in cur.items() if k not in LEGACY_KEYS}
    prov = cur.get("providers")
    if isinstance(prov, dict):
        for p in LEGACY_PROVIDERS:
            if not (prov.get(p) or {}).get("api_key"):
                prov.pop(p, None)
        for p in prov.values():                      # réglages de raisonnement v2 : gérés par le code désormais
            if isinstance(p, dict):
                for k in [k for k in p if k.startswith("extra_")]:
                    p.pop(k)
    tiers = cur.get("tiers")
    if isinstance(tiers, dict) and ("action" in tiers or tiers.get("fast", [None, None])[1:2] == ["groq:openai/gpt-oss-20b"]
                                    or any(DEAD_MODEL in m for c in tiers.values() for m in c)):
        cur.pop("tiers")                             # chaînes v2 ou modèle retiré : remplacées par celles de la v3
    voice = cur.get("voice")
    if isinstance(voice, dict) and "follow_up" in voice:
        voice.pop("follow_up")
    return cur


def _testing() -> bool:
    return secrets.is_memory() or bool(os.environ.get("JARVIS_TEST"))


def load(path: Any = None) -> dict[str, Any]:
    """Relit config.json, migre, résout les secrets. Réécrit le fichier si la migration a changé quelque chose."""
    global _cfg
    p = path or paths.CONFIG
    with _lock:
        raw: dict[str, Any] = {}
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
        cur = _migrate(copy.deepcopy(raw))
        cfg = secrets.resolve(_merge(DEFAULTS, cur))
        if not _testing() and path is None:
            disk = secrets.disk_form(cfg)
            if disk != raw:
                _write(p, disk)
        _cfg = cfg
        return cfg


def get() -> dict[str, Any]:
    return _cfg if _cfg is not None else load()


def use(cfg: dict[str, Any]) -> None:
    """Tests : config en mémoire."""
    global _cfg
    _cfg = cfg


def save(cfg: dict[str, Any] | None = None) -> None:
    with _lock:
        c = cfg if cfg is not None else get()
        if _testing():
            return
        _write(paths.CONFIG, secrets.disk_form(c))


def _write(p: Any, data: dict[str, Any]) -> None:
    tmp = str(p) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def key_ok(v: Any) -> bool:
    return bool(v) and v != PLACEHOLDER and not str(v).startswith("PUT-") and not secrets.is_ref(v)


def notes_dir() -> Any:
    import pathlib
    d = pathlib.Path(get()["notes_dir"]).expanduser()
    return d if d.is_absolute() else paths.ROOT / d
