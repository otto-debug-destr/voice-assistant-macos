"""Connecteurs vus depuis le HUD (Menu → Connecteurs) : état, enregistrement, retrait et test des clés, sans éditer config.json.

Les secrets ne sortent jamais : le navigateur ne reçoit que des masques (« ••••1234 ») et des booléens ; `config.save()` les
range au Trousseau. Un test n'appelle que des routes gratuites (liste de modèles, identité) : aucun quota de génération."""
from __future__ import annotations

import copy
import json
import re
import threading
import urllib.error
import urllib.request
from typing import Any

from jarvis import config
from jarvis.connectors import google, icloud, outlook

LLM_PROVIDERS = [
    ("groq", "Groq", "https://console.groq.com/keys", "Gratuit, très rapide"),
    ("openrouter", "OpenRouter", "https://openrouter.ai/keys", "Modèles gratuits, 50 requêtes/jour"),
    ("ollama", "Ollama (local)", "https://ollama.com/download", "Gratuit, sur votre Mac, sans clé"),
]
ELEVEN_VOICES = {"George": "JBFqnCBsd6RMkjVDRZzb", "Daniel": "onwK4e9ZLuTAKqWW03F9", "Brian": "nPczCjzI2devNBz1zQrb"}
VOICE_MODES = ("edge", "elevenlabs", "browser")
NAMES = ("brain", "voice", "google", "outlook", "icloud", "telegram")
SECRET = re.compile(r"^\S{6,400}$")
TELEGRAM = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{20,60}$")
SECRET_FIELDS = ("api_key", "client_secret", "app_password", "token")
NOT_CHAT = re.compile(r"whisper|orpheus|guard|embed|tts|moderation|image", re.I)
_lock = threading.Lock()


class ConnError(Exception):
    pass


def mask(v: Any) -> str:
    return "" if not config.key_ok(v) else "••••" + str(v)[-4:]


def _mask_mail(v: Any) -> str:
    s = str(v or "")
    if "@" not in s:
        return ""
    user, dom = s.split("@", 1)
    return user[:2] + "•••@" + dom


def clean(v: Any, kind: str = "secret") -> str:
    s = str(v or "").strip()
    if not s:
        return ""
    if kind == "secret" and not SECRET.match(s):
        raise ConnError("Valeur invalide : pas d'espace ni de retour à la ligne, 6 à 400 caractères.")
    if kind == "url" and not re.match(r"^https?://\S{3,200}$", s):
        raise ConnError("Adresse invalide (http:// ou https://).")
    if kind == "text" and (len(s) > 200 or "\n" in s):
        raise ConnError("Texte trop long ou multiligne.")
    return s


# ─────────── état (aucun secret) ───────────
def status() -> dict[str, Any]:
    cfg = config.get()
    provs = []
    for pid, label, url, note in LLM_PROVIDERS:
        p = (cfg.get("providers") or {}).get(pid) or {}
        key = p.get("api_key", "")
        provs.append({"id": pid, "label": label, "url": url, "note": note, "configured": config.key_ok(key), "mask": mask(key),
                      "base_url": p.get("base_url", ""), "needs_key": pid != "ollama"})
    fast = (cfg.get("tiers") or {}).get("fast") or []
    tts = cfg.get("tts") or {}
    el = tts.get("elevenlabs") or {}
    g, ic, tg = cfg.get("google") or {}, cfg.get("icloud") or {}, cfg.get("telegram") or {}
    return {
        "brain": {"model": "AUTO", "provider": str(fast[0]).split(":", 1)[0] if fast else "groq", "providers": provs,
                  "configured": any(p["configured"] for p in provs if p["needs_key"])},
        "voice": {"provider": tts.get("provider", "edge"), "configured": config.key_ok(el.get("api_key")), "mask": mask(el.get("api_key")),
                  "voice_id": el.get("voice_id", ""), "voices": ELEVEN_VOICES, "url": "https://elevenlabs.io/app/settings/api-keys"},
        "google": {"configured": google.configured(), "client_id_mask": mask(g.get("client_id")), "secret_mask": mask(g.get("client_secret")),
                   "connected": google.connected(), "url": "https://console.cloud.google.com/apis/credentials", "redirect": google.REDIRECT},
        "outlook": {"configured": outlook.configured(), "client_id_mask": mask((cfg.get("outlook") or {}).get("client_id")),
                    "connected": outlook.connected(), "redirect": outlook.REDIRECT,
                    "url": "https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/CreateApplicationBlade/isMSAApp~/false"},
        "icloud": {"configured": icloud.configured(), "apple_id": _mask_mail(ic.get("apple_id")), "mask": mask(ic.get("app_password")),
                   "calendar": ic.get("calendar", ""), "url": "https://account.apple.com/account/manage"},
        "telegram": {"configured": config.key_ok(tg.get("token")), "mask": mask(tg.get("token")), "paired": bool(tg.get("chat_id")),
                     "url": "https://t.me/BotFather"},
    }


# ─────────── nouvelles valeurs (validées, sans rien écrire) ; un champ vide conserve la valeur actuelle ───────────
def _brain(cfg: dict[str, Any], f: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    prov = str(f.get("provider") or "")
    if prov not in [p[0] for p in LLM_PROVIDERS]:
        raise ConnError("Fournisseur inconnu (groq, openrouter ou ollama).")
    p = dict((cfg.get("providers") or {}).get(prov) or config.DEFAULTS["providers"][prov])
    key = "ollama" if prov == "ollama" else clean(f.get("api_key"))
    if key:
        p["api_key"] = key
    if f.get("base_url"):
        p["base_url"] = clean(f["base_url"], "url").rstrip("/")
    return prov, p


def _voice(cfg: dict[str, Any], f: dict[str, Any]) -> dict[str, Any]:
    tts = copy.deepcopy(cfg.get("tts") or {})
    el = tts.setdefault("elevenlabs", {})
    prov = str(f.get("provider") or tts.get("provider", "edge"))
    if prov not in VOICE_MODES:
        raise ConnError("Mode de voix inconnu.")
    key = clean(f.get("api_key"))
    if key:
        el["api_key"] = key
    if prov == "elevenlabs" and not config.key_ok(el.get("api_key")):
        raise ConnError("Une clé ElevenLabs est nécessaire pour ce mode.")
    tts["provider"] = prov
    return tts


def _google(cfg: dict[str, Any], f: dict[str, Any]) -> dict[str, Any]:
    g = dict(cfg.get("google") or {})
    cid, cs = clean(f.get("client_id")), clean(f.get("client_secret"))
    if cid and not cid.endswith(".apps.googleusercontent.com"):
        raise ConnError("Le client_id doit se terminer par .apps.googleusercontent.com.")
    g.update({k: v for k, v in (("client_id", cid), ("client_secret", cs)) if v})
    return g


def _outlook(cfg: dict[str, Any], f: dict[str, Any]) -> dict[str, Any]:
    o = dict(cfg.get("outlook") or {})
    cid = clean(f.get("client_id"))
    if cid and not outlook.GUID.match(cid):
        raise ConnError("Identifiant invalide : il ressemble à 12345678-abcd-1234-abcd-1234567890ab (« ID d'application (client) »).")
    if cid:
        o["client_id"] = cid
    return o


def _icloud(cfg: dict[str, Any], f: dict[str, Any]) -> dict[str, Any]:
    i = {"apple_id": "", "app_password": "", "calendar": "", **(cfg.get("icloud") or {})}
    aid = clean(f.get("apple_id"), "text")
    if aid and not icloud.EMAIL.match(aid):
        raise ConnError("Identifiant Apple invalide : c'est l'adresse e-mail de votre compte Apple.")
    pw = re.sub(r"[\s-]+", "", str(f.get("app_password") or "")).lower()        # « ABCD EFGH IJKL MNOP » accepté
    pw = "-".join(pw[i:i + 4] for i in range(0, len(pw), 4)) if len(pw) == 16 else pw
    if pw and not icloud.APP_PW.match(pw):
        raise ConnError("Ce n'est pas un mot de passe POUR APP : il ressemble à abcd-efgh-ijkl-mnop (créé sur account.apple.com). "
                        "N'utilisez jamais votre mot de passe Apple.")
    if aid:
        i["apple_id"] = aid
    if pw:
        i["app_password"] = pw
    if f.get("calendar") is not None:
        i["calendar"] = clean(f.get("calendar"), "text")
    return i


def _telegram(cfg: dict[str, Any], f: dict[str, Any]) -> dict[str, Any]:
    t = {"token": "", "chat_id": None, **(cfg.get("telegram") or {})}
    tk = clean(f.get("token"))
    if tk and not TELEGRAM.match(tk):
        raise ConnError("Jeton Telegram invalide : il ressemble à 123456789:AAE… (donné par @BotFather).")
    if tk:
        t.update(token=tk, chat_id=None)                          # nouveau bot : il faudra ré-appairer
    return t


def save(name: str, fields: dict[str, Any] | None) -> dict[str, Any]:
    """Enregistre les champs fournis (le masque affiché ne remplace jamais un secret). Renvoie le nouvel état."""
    if name not in NAMES:
        raise ConnError("Connecteur inconnu.")
    f = fields or {}
    with _lock:
        cfg = config.get()
        if name == "brain":
            prov, p = _brain(cfg, f)
            cfg.setdefault("providers", {})[prov] = p
        elif name == "voice":
            cfg["tts"] = _voice(cfg, f)
        elif name == "google":
            cfg["google"] = _google(cfg, f)
        elif name == "outlook":
            cfg["outlook"] = _outlook(cfg, f)
        elif name == "icloud":
            cfg["icloud"] = _icloud(cfg, f)
            icloud.reset()
        else:
            cfg["telegram"] = _telegram(cfg, f)
        config.save(cfg)
    return status()


def clear(name: str) -> dict[str, Any]:
    """Retire les secrets d'un connecteur (action explicite de l'utilisateur). Renvoie le nouvel état."""
    if name not in NAMES:
        raise ConnError("Connecteur inconnu.")
    if name == "brain":
        raise ConnError("Pour changer de cerveau, enregistrez un autre fournisseur.")
    with _lock:
        cfg = config.get()
        if name == "voice":
            tts = cfg.setdefault("tts", {})
            tts.setdefault("elevenlabs", {})["api_key"] = ""
            tts["provider"] = "edge"
        elif name == "google":
            cfg["google"] = {"client_id": "", "client_secret": ""}
            google.disconnect()
        elif name == "outlook":
            cfg["outlook"] = {"client_id": ""}
            outlook.disconnect()
        elif name == "icloud":
            cfg["icloud"] = {"apple_id": "", "app_password": "", "calendar": ""}
            icloud.reset()
        else:
            cfg["telegram"] = {"token": "", "chat_id": None}
        config.save(cfg)
    return status()


# ─────────── tests : routes gratuites uniquement (identité, liste de modèles) ───────────
def _get(url: str, headers: dict[str, str]) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "jarvis/3", **headers})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            out: dict[str, Any] = json.load(r)
            return out
    except urllib.error.HTTPError as e:
        raise ConnError(f"HTTP {e.code} : {e.read()[:160].decode('utf-8', 'replace')}") from None
    except urllib.error.URLError as e:
        raise ConnError(f"Injoignable : {e.reason}") from None


def _test(name: str, cfg: dict[str, Any], f: dict[str, Any]) -> dict[str, Any]:
    if name == "brain":
        fast = (cfg.get("tiers") or {}).get("fast") or ["groq:"]
        prov, p = _brain(cfg, {**f, "provider": f.get("provider") or str(fast[0]).split(":", 1)[0]})
        key = str(p.get("api_key", ""))
        if prov != "ollama" and not config.key_ok(key):
            raise ConnError("Aucune clé saisie.")
        data = _get(str(p["base_url"]).rstrip("/") + "/models", {"Authorization": "Bearer " + key})
        raw = data.get("data") or data.get("models") or []
        ids = sorted({str(m.get("id") or m.get("name", "")) for m in raw if isinstance(m, dict)} - {""})
        ids = [i for i in ids if not NOT_CHAT.search(i)]
        return {"ok": True, "detail": f"Clé valide, {len(ids)} modèles de discussion.", "models": ids}
    if name == "voice":
        key = clean(f.get("api_key")) or str(((cfg.get("tts") or {}).get("elevenlabs") or {}).get("api_key", ""))
        if not config.key_ok(key):
            raise ConnError("Aucune clé saisie.")
        u = _get("https://api.elevenlabs.io/v1/user", {"xi-api-key": key}).get("subscription") or {}
        return {"ok": True, "detail": f"Clé valide : {u.get('character_count', '?')} / {u.get('character_limit', '?')} caractères utilisés ce mois-ci."}
    if name == "google":
        g = _google(cfg, f)
        if not (config.key_ok(g.get("client_id")) and config.key_ok(g.get("client_secret"))):
            raise ConnError("client_id et client_secret requis.")
        if google.connected() and not (f.get("client_id") or f.get("client_secret")):
            return {"ok": True, "detail": "Connecté : " + google.whoami()}
        return {"ok": True, "detail": "Identifiants au bon format. Enregistrez, puis cliquez sur « Connecter Google »."}
    if name == "outlook":
        o = _outlook(cfg, f)
        if not config.key_ok(o.get("client_id")):
            raise ConnError("Aucun identifiant saisi.")
        if outlook.connected() and not f.get("client_id"):
            return {"ok": True, "detail": "Connecté : " + outlook.whoami()}
        return {"ok": True, "detail": "Identifiant au bon format. Enregistrez, puis cliquez sur « Connecter Outlook »."}
    if name == "icloud":
        acct = _icloud(cfg, f)                                    # valeurs saisies, SANS les enregistrer
        if not icloud.configured(acct):
            raise ConnError("Identifiant Apple et mot de passe pour app requis.")
        return {"ok": True, "detail": "Connecté : " + icloud.whoami(acct)}
    if name == "telegram":
        tk = str(_telegram(cfg, f).get("token", ""))
        if not config.key_ok(tk):
            raise ConnError("Aucun jeton saisi.")
        r = _get(f"https://api.telegram.org/bot{tk}/getMe", {})
        return {"ok": True, "detail": "Bot valide : @" + str((r.get("result") or {}).get("username", "?"))}
    raise ConnError("Connecteur inconnu.")


def test(name: str, fields: dict[str, Any] | None = None) -> dict[str, Any]:
    """{"ok": bool, "detail": str, ["models": [...]]}. Utilise les valeurs saisies si fournies, sinon celles enregistrées.
    Aucun secret (saisi ou enregistré) n'apparaît dans la réponse."""
    f = fields or {}
    cfg = config.get()
    try:
        out = _test(name, cfg, f)
    except (ConnError, icloud.ICloudError, google.GoogleError, outlook.OutlookError, PermissionError) as e:
        out = {"ok": False, "detail": str(e)}
    except Exception as e:  # noqa: BLE001 — un test raté se dit, il ne plante pas le serveur
        out = {"ok": False, "detail": f"{type(e).__name__} : {str(e)[:160]}"}
    detail = str(out["detail"])
    for s in [str(f.get(k) or "").strip() for k in SECRET_FIELDS] + _secret_values(cfg):
        if len(s) >= 6:
            detail = detail.replace(s, "••••")
    return {**out, "detail": detail}


def _secret_values(cfg: dict[str, Any]) -> list[str]:
    tts = cfg.get("tts") or {}
    vals = [p.get("api_key", "") for k, p in (cfg.get("providers") or {}).items() if k != "ollama" and isinstance(p, dict)]
    vals += [(cfg.get("google") or {}).get("client_secret", ""), (cfg.get("icloud") or {}).get("app_password", ""),
             (cfg.get("telegram") or {}).get("token", ""), (tts.get("elevenlabs") or {}).get("api_key", "")]
    return [str(v) for v in vals if config.key_ok(v)]
