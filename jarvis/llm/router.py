"""Routeur des modèles gratuits. Pour chaque modèle : marge de débit (en-têtes x-ratelimit-* de Groq, sinon compteurs
locaux tirés de config « rate_limits »), quota du jour (table usage) et refroidissement après erreur.

`plan()` ordonne la chaîne d'un niveau : d'abord les modèles qui ont la marge, dans l'ordre de la chaîne, puis les
autres, du plus vite disponible au plus lent (essayés quand même plutôt que d'échouer). Thread-safe."""
from __future__ import annotations

import dataclasses
import json
import math
import re
import threading
import time
from typing import Any

from jarvis import config, db
from jarvis.log import log

LOCAL = ("ollama",)                 # fournisseurs locaux, essayés après un modèle distant qui attend peu
SLOW = {"openrouter": 6.0}         # pénalité (s) : latence typique d'un modèle gratuit OpenRouter avant le 1er mot
MAX_WAIT = 8.0              # attente acceptée (s) pour un modèle distant dont la marge revient vite (mieux que le local)
IMAGE_TOKENS = 1500         # coût estimé d'une image dans le prompt
_DATA_URL = re.compile(r"data:image/[^\"]+")
_DURATION = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)?")
_UNIT = {"ms": 0.001, "h": 3600.0, "m": 60.0, "s": 1.0, "": 1.0}


@dataclasses.dataclass
class Bucket:
    """Seau à jetons : au plus `limit`, rempli au débit `rate` par seconde ; `left` mesuré à l'instant `seen`."""
    limit: float
    left: float
    rate: float
    seen: float

    def at(self, now: float) -> float:
        return min(self.limit, self.left + self.rate * (now - self.seen))

    def wait(self, need: float, now: float) -> float:
        have = self.at(now)
        if have >= need:
            return 0.0
        if need > self.limit or self.rate <= 0:
            return math.inf
        return (need - have) / self.rate

    def take(self, n: float, now: float) -> None:
        self.left, self.seen = self.at(now) - n, now


@dataclasses.dataclass
class _Model:
    tokens: Bucket | None = None        # tokens/minute (en-têtes, sinon « tpm » de la config)
    minute: Bucket | None = None        # requêtes/minute (« rpm » de la config)
    day: Bucket | None = None           # requêtes/jour restantes selon les en-têtes
    from_headers: bool = False
    cool_until: float = 0.0
    error: str = ""
    error_at: float = 0.0
    calls: int = 0
    fails: int = 0
    ms: int = 0                         # délai du dernier premier mot


_state: dict[str, _Model] = {}
_lock = threading.Lock()


def split(model: str) -> tuple[str, str]:
    """« groq:openai/gpt-oss-120b » -> (« groq », « openai/gpt-oss-120b »)."""
    prov, _, name = model.partition(":")
    return prov, name


def _limits(provider: str) -> dict[str, Any]:
    lim = (config.get().get("rate_limits") or {}).get(provider)
    return lim if isinstance(lim, dict) else {}


def usable(model: str) -> bool:
    """Fournisseur configuré, avec une clé."""
    prov, name = split(model)
    p = (config.get().get("providers") or {}).get(prov)
    return bool(name) and isinstance(p, dict) and bool(p.get("base_url")) and config.key_ok(p.get("api_key"))


def quota_key(model: str) -> str:
    """Clé du quota journalier : le modèle (« groq:<modèle> ») si les limites sont par modèle, sinon le fournisseur."""
    prov = split(model)[0]
    return model if _limits(prov).get("per_model") else prov


def parse_duration(v: str | None) -> float:
    """« 7.66s », « 1m2.5s », « 120ms », « 7 » -> secondes (0 si illisible)."""
    return sum(float(n) * _UNIT[u] for n, u in _DURATION.findall(v or ""))


def estimate(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, max_tokens: int) -> int:
    """Tokens consommés par une requête : prompt (≈ caractères du JSON / 3,2, images comptées à part) + réponse maximale."""
    s = json.dumps([messages, tools or []], ensure_ascii=False, default=str)
    images = len(_DATA_URL.findall(s))
    if images:
        s = _DATA_URL.sub("", s)
    return int(len(s) / 3.2) + images * IMAGE_TOKENS + max_tokens


def _local(per_minute: Any, now: float) -> Bucket | None:
    return Bucket(float(per_minute), float(per_minute), float(per_minute) / 60, now) if per_minute else None


def _get(model: str, now: float) -> _Model:
    s = _state.get(model)
    if s is None:
        lim = _limits(split(model)[0])
        s = _state[model] = _Model(tokens=_local(lim.get("tpm"), now), minute=_local(lim.get("rpm"), now))
    return s


def _wait(s: _Model, need: int, now: float) -> float:
    w = s.cool_until - now
    for b, n in ((s.tokens, need), (s.minute, 1), (s.day, 1)):
        if b is not None:
            w = max(w, b.wait(n, now))
    return w


def _daily_wait(model: str, now: float) -> float:
    rpd = _limits(split(model)[0]).get("rpd")
    if not rpd:
        return 0.0
    try:
        used = db.usage_today(quota_key(model))["calls"]
    except Exception as e:          # base indisponible : on ne bloque pas le cerveau pour autant
        log("llm: quota illisible", type(e).__name__, e)
        return 0.0
    if used < int(rpd):
        return 0.0
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday + 1, 0, 0, 0, 0, 0, -1)) - now


def plan(chain: list[str], need: int) -> list[tuple[str, float]]:
    """[(modèle, attente estimée en s)] dans l'ordre d'essai ; seuls les modèles utilisables (clé présente) y figurent."""
    now = time.time()
    models = [m for m in dict.fromkeys(chain) if usable(m)]
    daily = {m: _daily_wait(m, now) for m in models}
    with _lock:
        waits = {m: max(daily[m], _wait(_get(m, now), need, now)) for m in models}
    local = {m for m in models if split(m)[0] in LOCAL}
    # Un modèle gratuit OpenRouter met souvent plus de 5 s à répondre (HUD, 2026-10-13) : quelques secondes d'attente chez
    # Groq valent mieux. Ordre = attente + pénalité du fournisseur, l'ordre de la chaîne départageant les égalités.
    rank = {m: i for i, m in enumerate(models)}
    near = sorted((m for m in models if waits[m] <= MAX_WAIT and m not in local),
                  key=lambda m: (max(0.0, waits[m]) + SLOW.get(split(m)[0], 0.0), rank[m]))
    last = [(m, waits[m]) for m in models if m in local]          # local : lent et peu fiable avec les outils -> dernier recours
    later = sorted(((m, waits[m]) for m in models if waits[m] > MAX_WAIT and m not in local), key=lambda r: r[1])
    return [(m, max(0.0, waits[m])) for m in near] + last + later


def wait(model: str, need: int) -> float:
    """Attente estimée (s) avant que `model` ait la marge pour `need` tokens."""
    now = time.time()
    daily = _daily_wait(model, now)
    with _lock:
        return max(daily, _wait(_get(model, now), need, now))


def reserve(model: str, need: int) -> None:
    """Décompte local à l'envoi (corrigé par les en-têtes de la réponse)."""
    now = time.time()
    with _lock:
        s = _get(model, now)
        s.calls += 1
        for b, n in ((s.tokens, need), (s.minute, 1), (s.day, 1)):
            if b is not None:
                b.take(n, now)


def _from_headers(h: dict[str, str], kind: str, period: float, now: float) -> Bucket | None:
    try:
        limit, left = float(h[f"x-ratelimit-limit-{kind}"]), float(h[f"x-ratelimit-remaining-{kind}"])
    except (KeyError, ValueError):
        return None
    reset = parse_duration(h.get(f"x-ratelimit-reset-{kind}"))
    rate = (limit - left) / reset if reset > 0 and limit > left else limit / period
    return Bucket(limit, left, rate, now)


def observe(model: str, headers: dict[str, str], ok: bool) -> None:
    """Lit les en-têtes x-ratelimit-* (clés en minuscules) d'une réponse ; ok = réponse 200 (appel compté pour le jour)."""
    now = time.time()
    tokens = _from_headers(headers, "tokens", 60.0, now)          # Groq : tokens par minute
    day = _from_headers(headers, "requests", 86400.0, now)        # Groq : requêtes par jour
    with _lock:
        s = _get(model, now)
        if tokens is not None:
            s.tokens, s.from_headers = tokens, True
        if day is not None:
            s.day, s.from_headers = day, True
    if ok:
        _count(model, calls=1)


def succeeded(model: str, ms: int, tokens: int) -> None:
    with _lock:
        _get(model, time.time()).ms = ms
    if tokens:
        _count(model, tokens=tokens)


def failed(model: str, error: str, cool: float) -> None:
    """Erreur sur `model` : mémorisée, et modèle évité pendant `cool` secondes."""
    now = time.time()
    with _lock:
        s = _get(model, now)
        s.cool_until = max(s.cool_until, now + min(cool, 6 * 3600))
        s.error, s.error_at, s.fails = error[:240], now, s.fails + 1
    _count(model, errors=1)


def _count(model: str, calls: int = 0, tokens: int = 0, errors: int = 0) -> None:
    prov = split(model)[0]
    try:
        db.usage_add(prov, calls, tokens, errors)
        if _limits(prov).get("per_model"):
            db.usage_add(model, calls, tokens, errors)
    except Exception as e:
        log("llm: usage non enregistré", type(e).__name__, e)


def snapshot(models: list[str]) -> dict[str, Any]:
    """État lisible de chaque modèle (pour status())."""
    now = time.time()
    out: dict[str, Any] = {}
    for m in dict.fromkeys(models):
        rpd = _limits(split(m)[0]).get("rpd")
        try:
            today = db.usage_today(quota_key(m))["calls"]
        except Exception:
            today = -1
        with _lock:
            s = _get(m, now)
            out[m] = {
                "usable": usable(m),
                "cooling_s": round(max(0.0, s.cool_until - now), 1),
                "tokens_left": int(s.tokens.at(now)) if s.tokens else None,
                "tokens_limit": int(s.tokens.limit) if s.tokens else None,
                "requests_left_minute": int(s.minute.at(now)) if s.minute else None,
                "requests_left_day": int(s.day.at(now)) if s.day else (int(rpd) - today if rpd and today >= 0 else None),
                "limits_from": "en-têtes" if s.from_headers else "local",
                "calls_today": today, "calls": s.calls, "fails": s.fails, "last_first_word_ms": s.ms,
                "last_error": s.error, "last_error_age_s": round(now - s.error_at) if s.error else None,
            }
    return out


def reset() -> None:
    """Oublie l'état des modèles (tests, rechargement de la config)."""
    with _lock:
        _state.clear()
