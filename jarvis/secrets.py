"""Secrets de Jarvis dans le Trousseau macOS (service « jarvis »). config.json ne garde que des références « keychain:<nom> ».

Principe : en mémoire, la config contient les vraies valeurs (le reste du code ne change pas) ; sur disque, jamais.
Les tests utilisent `use_memory()` : ils ne touchent jamais au vrai Trousseau."""
from __future__ import annotations

import sys

import copy
import json
import pathlib
import threading
from typing import Any

SERVICE = "jarvis"
PREFIX = "keychain:"

# Chemins (dans config.json) des champs secrets. « providers.* » = tous les fournisseurs sauf ceux de NOT_SECRET.
SECRET_PATHS = [
    "providers.*.api_key", "google.client_secret", "icloud.app_password", "telegram.token", "tts.elevenlabs.api_key",
]
NOT_SECRET = {"providers.ollama.api_key"}   # « ollama » : valeur fixe, pas un secret
PLACEHOLDER = "PUT-YOUR-KEY-HERE"


class SecretsError(Exception):
    pass


class _Keychain:
    def __init__(self) -> None:
        import keyring
        self.k: Any = keyring

    def get(self, name: str) -> str | None:
        v = self.k.get_password(SERVICE, name)
        return None if v is None else str(v)

    def set(self, name: str, value: str) -> None:
        self.k.set_password(SERVICE, name, value)

    def delete(self, name: str) -> None:
        try:
            self.k.delete_password(SERVICE, name)
        except self.k.errors.PasswordDeleteError:
            pass


class _File:
    """Serveur Linux (pas de Trousseau) : ~/.config/jarvis/secrets.json, lisible par son seul propriétaire (0600)."""

    def __init__(self) -> None:
        import pathlib
        self.p = pathlib.Path.home() / ".config" / "jarvis" / "secrets.json"

    def _all(self) -> dict[str, str]:
        import json
        try:
            return dict(json.loads(self.p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return {}

    def _save(self, d: dict[str, str]) -> None:
        import json
        import os
        self.p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.p.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(tmp, self.p)

    def get(self, name: str) -> str | None:
        return self._all().get(name)

    def set(self, name: str, value: str) -> None:
        d = self._all()
        d[name] = value
        self._save(d)

    def delete(self, name: str) -> None:
        d = self._all()
        if d.pop(name, None) is not None:
            self._save(d)


class _Memory:
    def __init__(self) -> None:
        self.d: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.d.get(name)

    def set(self, name: str, value: str) -> None:
        self.d[name] = value

    def delete(self, name: str) -> None:
        self.d.pop(name, None)


_backend: _Keychain | _File | _Memory | None = None
_lock = threading.RLock()


def backend() -> _Keychain | _File | _Memory:
    global _backend
    with _lock:
        if _backend is None:
            _backend = _Keychain() if sys.platform == "darwin" else _File()
        return _backend


def use_memory() -> _Memory:
    """Tests : Trousseau en mémoire, jetable."""
    global _backend
    _backend = _Memory()
    return _backend


def is_memory() -> bool:
    return isinstance(_backend, _Memory)


def is_ref(v: Any) -> bool:
    return isinstance(v, str) and v.startswith(PREFIX)


def _paths(cfg: dict[str, Any]) -> list[str]:
    """Liste concrète des chemins secrets présents dans cfg (le joker « * » est développé)."""
    out = []
    for p in SECRET_PATHS:
        parts = p.split(".")
        if "*" in parts:
            i = parts.index("*")
            node = _get(cfg, parts[:i])
            if isinstance(node, dict):
                for k in node:
                    q = ".".join(parts[:i] + [k] + parts[i + 1:])
                    if q not in NOT_SECRET:
                        out.append(q)
        else:
            out.append(p)
    return out


def _get(cfg: Any, parts: list[str]) -> Any:
    node = cfg
    for k in parts:
        if not isinstance(node, dict) or k not in node:
            return None
        node = node[k]
    return node


def _set(cfg: dict[str, Any], parts: list[str], value: Any) -> None:
    node = cfg
    for k in parts[:-1]:
        node = node.setdefault(k, {})
    node[parts[-1]] = value


def _real(v: Any) -> bool:
    return isinstance(v, str) and v != "" and v != PLACEHOLDER and not is_ref(v)


def resolve(cfg: dict[str, Any]) -> dict[str, Any]:
    """Remplace les références par les vraies valeurs (en mémoire). Une référence introuvable reste une référence :
    `config.key_ok` la rejette, et une sauvegarde ne l'efface pas du Trousseau."""
    for p in _paths(cfg):
        v = _get(cfg, p.split("."))
        if is_ref(v):
            try:
                real = backend().get(v[len(PREFIX):])
            except Exception as e:     # Trousseau verrouillé ou refusé : on garde la référence
                real = None
                from jarvis.log import log
                log("trousseau: lecture impossible", p, type(e).__name__)
            if real is not None:  # noqa
                _set(cfg, p.split("."), real)
    return cfg


def disk_form(cfg: dict[str, Any]) -> dict[str, Any]:
    """Copie de cfg destinée au disque : chaque secret réel part au Trousseau et est remplacé par sa référence.
    Un champ vidé ("") supprime l'entrée du Trousseau (bouton « retirer »)."""
    out = copy.deepcopy(cfg)
    for p in _paths(cfg):
        parts = p.split(".")
        v = _get(cfg, parts)
        if _real(v):
            b = backend()
            if b.get(p) != v:
                b.set(p, v)
            _set(out, parts, PREFIX + p)
        elif v == "":
            backend().delete(p)
    return out


def plaintext_paths(disk_cfg: dict[str, Any]) -> list[str]:
    """Secrets encore en clair dans une config telle qu'écrite sur disque."""
    return [p for p in _paths(disk_cfg) if _real(_get(disk_cfg, p.split(".")))]


# ─────────── jetons OAuth (JSON) ───────────
def get_json(name: str) -> Any:
    raw = backend().get(name)
    return json.loads(raw) if raw else None


def set_json(name: str, data: Any) -> None:
    backend().set(name, json.dumps(data, separators=(",", ":")))


def delete(name: str) -> None:
    backend().delete(name)


def has(name: str) -> bool:
    try:
        return backend().get(name) is not None
    except Exception:
        return False


class TokenBox:
    """Jeton OAuth rangé au Trousseau. Un ancien fichier *_token.json est migré puis supprimé à la première lecture."""

    def __init__(self, name: str, legacy_path: pathlib.Path | None = None) -> None:
        self.name, self.legacy = name, legacy_path

    def _migrate(self) -> None:
        if self.legacy is not None and self.legacy.exists():
            set_json(self.name, json.load(open(self.legacy)))
            if get_json(self.name) is not None:      # relu depuis le Trousseau avant de supprimer le fichier
                self.legacy.unlink()

    def exists(self) -> bool:
        self._migrate()
        return has(self.name)

    def load(self) -> Any:
        self._migrate()
        return get_json(self.name)

    def save(self, data: Any) -> None:
        set_json(self.name, data)

    def clear(self) -> None:
        delete(self.name)
        if self.legacy is not None and self.legacy.exists():
            self.legacy.unlink()
