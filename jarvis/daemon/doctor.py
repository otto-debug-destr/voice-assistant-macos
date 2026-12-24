"""Diagnostic lisible : `python -m jarvis doctor`. Chaque ligne est vérifiée pour de vrai (RÉEL OK / RÉEL ÉCHEC) ou
signalée NON CONFIGURÉ. Seules des routes gratuites sont appelées (listes de modèles, identité) : aucun quota consommé."""
from __future__ import annotations

import dataclasses
import json
import pathlib
import platform
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from jarvis import config, db

OK, FAIL, NA = "RÉEL OK", "RÉEL ÉCHEC", "NON CONFIGURÉ"
CHROME = pathlib.Path("/Applications/Google Chrome.app")
PLIST = pathlib.Path.home() / "Library/LaunchAgents/com.jarvis.agent.plist"
MAC_ONLY = {"Ollama (local)", "Embeddings bge-m3", "Whisper (écoute locale)", "Google Chrome", "LaunchAgent com.jarvis.agent", "mac", "pilotage"}
HF_CACHE = pathlib.Path.home() / ".cache/huggingface/hub"


@dataclasses.dataclass
class Check:
    group: str
    name: str
    status: str
    detail: str


def get_json(url: str, headers: dict[str, str] | None = None, timeout: float = 10) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "jarvis/3", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _err(e: Exception) -> str:
    if isinstance(e, urllib.error.HTTPError):
        return f"HTTP {e.code}"
    if isinstance(e, urllib.error.URLError):
        return f"injoignable ({e.reason})"
    return f"{type(e).__name__}: {str(e)[:120]}"


def _tier_models(cfg: dict[str, Any], provider: str) -> set[str]:
    return {m.split(":", 1)[1] for tier in (cfg.get("tiers") or {}).values() for m in tier if m.startswith(provider + ":")}


def check_groq(cfg: dict[str, Any]) -> Check:
    p = (cfg.get("providers") or {}).get("groq") or {}
    if not config.key_ok(p.get("api_key")):
        return Check("Cerveau", "Groq", NA, "aucune clé (gratuite sur console.groq.com/keys)")
    try:
        ids = {m.get("id") for m in get_json(p["base_url"].rstrip("/") + "/models", {"Authorization": "Bearer " + p["api_key"]}).get("data", [])}
    except Exception as e:  # noqa: BLE001
        return Check("Cerveau", "Groq", FAIL, _err(e))
    missing = sorted(_tier_models(cfg, "groq") - ids)
    return Check("Cerveau", "Groq", OK, f"clé valide, {len(ids)} modèles" + (f" ; absents des niveaux : {', '.join(missing)}" if missing else
                                                                              " ; tous les modèles des niveaux existent"))


def check_openrouter(cfg: dict[str, Any]) -> Check:
    p = (cfg.get("providers") or {}).get("openrouter") or {}
    if not config.key_ok(p.get("api_key")):
        return Check("Cerveau", "OpenRouter", NA, "aucune clé (secours, 50 requêtes/jour gratuites)")
    try:
        d = get_json(p["base_url"].rstrip("/") + "/key", {"Authorization": "Bearer " + p["api_key"]}).get("data") or {}
    except Exception as e:  # noqa: BLE001
        return Check("Cerveau", "OpenRouter", FAIL, _err(e))
    return Check("Cerveau", "OpenRouter", OK, f"clé valide ({'offre gratuite' if d.get('is_free_tier') else 'compte'})")


def check_ollama(cfg: dict[str, Any]) -> list[Check]:
    base = ((cfg.get("providers") or {}).get("ollama") or {}).get("base_url", "http://localhost:11434/v1")
    try:
        have = {m.get("name", "") for m in get_json(base.rstrip("/").removesuffix("/v1") + "/api/tags", timeout=3).get("models", [])}
    except Exception as e:  # noqa: BLE001
        return [Check("Cerveau", "Ollama (local)", FAIL, f"{_err(e)} : lancez l'app Ollama"),
                Check("Mémoire", "Embeddings bge-m3", FAIL, "Ollama injoignable")]
    names = have | {n.split(":")[0] for n in have}
    missing = sorted(m for m in _tier_models(cfg, "ollama") if m not in names)
    emb = str((cfg.get("memory") or {}).get("embed_model", "bge-m3"))
    return [Check("Cerveau", "Ollama (local)", FAIL if missing else OK,
                  f"{len(have)} modèle(s)" + (f" ; à installer : ollama pull {' '.join(missing)}" if missing else "")),
            Check("Mémoire", f"Embeddings {emb}", OK if emb in names else FAIL, "présent" if emb in names else f"ollama pull {emb}")]


def check_whisper(cfg: dict[str, Any]) -> Check:
    name = str((cfg.get("voice") or {}).get("stt_model", "small"))
    try:
        import mlx_whisper  # type: ignore[import-untyped]  # noqa: F401
        from jarvis.voice import stt
        repo = str(getattr(stt, "MODELS", {}).get(name, name))
    except Exception as e:  # noqa: BLE001
        return Check("Voix", "Whisper (écoute locale)", FAIL, _err(e))
    cached = (HF_CACHE / ("models--" + repo.replace("/", "--"))).exists()
    return Check("Voix", "Whisper (écoute locale)", OK if cached else FAIL,
                 f"{repo} en cache" if cached else f"{repo} absent : téléchargé au premier usage (connexion nécessaire)")


def check_browser() -> list[Check]:
    out = [Check("Navigateur", "Google Chrome", OK if CHROME.exists() else FAIL, str(CHROME) if CHROME.exists() else "introuvable dans /Applications")]
    try:
        import playwright.sync_api  # noqa: F401
        out.append(Check("Navigateur", "Playwright", OK, "importable"))
    except Exception as e:  # noqa: BLE001
        out.append(Check("Navigateur", "Playwright", FAIL, _err(e)))
    return out


def check_connectors() -> list[Check]:
    from jarvis.channels import telegram
    from jarvis.connectors import manage
    out = []
    st = manage.status()
    for name, label in (("icloud", "iCloud"), ("google", "Google"), ("outlook", "Outlook"), ("telegram", "Telegram")):
        if not (st.get(name) or {}).get("configured"):
            out.append(Check("Comptes", label, NA, "non configuré (Menu → Connecteurs)"))
            continue
        r = manage.test(name, {})
        detail = str(r.get("detail", ""))
        if name == "telegram" and r.get("ok") and not telegram.paired_chat():
            detail += " ; pas encore appairé"
        out.append(Check("Comptes", label, OK if r.get("ok") else FAIL, detail))
    return out


def check_tools() -> list[Check]:
    from jarvis import tools
    from jarvis.tools import registry
    loaded = tools.load_all()
    out = [Check("Outils", m.rsplit(".", 1)[-1], FAIL, "module non chargé (voir le journal)") for m in tools.MODULES if m not in loaded]
    groups: dict[str, list[Any]] = {}
    for t in registry.all_tools(available_only=False):
        groups.setdefault(t.group, []).append(t)
    for g, ts in sorted(groups.items()):
        ready = [t for t in ts if t.is_available()]
        out.append(Check("Outils", g, OK if ready else NA, f"{len(ready)}/{len(ts)} disponibles : {', '.join(t.name for t in ts)[:160]}"))
    return out


def check_service() -> list[Check]:
    from jarvis.server import http
    v = db.kv_get("heartbeat")
    age = time.time() - float(v) if v else None
    out = [Check("Service", "Battement de cœur", OK if age is not None and age < 60 else FAIL,
                 f"il y a {age:.0f} s" if age is not None else "jamais : Jarvis n'a pas encore tourné"),
           Check("Service", "LaunchAgent com.jarvis.agent", OK if PLIST.exists() else NA, str(PLIST) if PLIST.exists() else "python install.py")]
    try:
        get_json(f"http://127.0.0.1:{http.PORT}/status", {"Host": f"127.0.0.1:{http.PORT}"}, timeout=3)
        out.append(Check("Service", f"HUD http://127.0.0.1:{http.PORT}", OK, "répond"))
    except Exception as e:  # noqa: BLE001
        out.append(Check("Service", f"HUD http://127.0.0.1:{http.PORT}", FAIL, _err(e)))
    ok, n = db.audit_verify()
    out.append(Check("Service", "Journal d'audit", OK if ok else FAIL, f"{n} lignes, chaîne {'intacte' if ok else 'ALTÉRÉE'}"))
    return out


def run(cfg: dict[str, Any] | None = None) -> list[Check]:
    cfg = cfg or config.get()
    steps: list[tuple[str, Callable[[], Check | list[Check]]]] = [
        ("Groq", lambda: check_groq(cfg)), ("OpenRouter", lambda: check_openrouter(cfg)), ("Ollama", lambda: check_ollama(cfg)),
        ("Whisper", lambda: check_whisper(cfg)), ("Navigateur", check_browser), ("Comptes", check_connectors),
        ("Outils", check_tools), ("Service", check_service)]
    out: list[Check] = []
    for name, step in steps:
        try:
            r = step()
        except Exception as e:  # noqa: BLE001 — un contrôle en panne est lui-même un résultat
            r = Check("Diagnostic", name, FAIL, _err(e))
        out += r if isinstance(r, list) else [r]
    if platform.system() != "Darwin":  # serveur : ces pièces n'existent que sur le Mac, ce n'est pas une panne
        out = [dataclasses.replace(c, status=NA, detail="sur le Mac seulement") if c.name in MAC_ONLY else c for c in out]
    return out


def save(checks: list[Check]) -> None:
    """Résultats lisibles par le HUD (Menu → Système)."""
    db.kv_set("doctor", db.dumps({f"{c.group} · {c.name}": {"status": c.status, "detail": c.detail} for c in checks}))


def render(checks: list[Check]) -> str:
    lines, group = [], ""
    for c in checks:
        if c.group != group:
            group = c.group
            lines.append(f"\n{group.upper()}")
        lines.append(f"  {c.status:<14} {c.name} — {c.detail}")
    fails = sum(c.status == FAIL for c in checks)
    lines.append(f"\n{len(checks)} contrôles : {sum(c.status == OK for c in checks)} OK, {fails} en échec, "
                 f"{sum(c.status == NA for c in checks)} non configurés.")
    return "\n".join(lines)


def main() -> int:
    checks = run()
    save(checks)
    print("Jarvis — diagnostic" + render(checks))
    return 1 if any(c.status == FAIL for c in checks) else 0
