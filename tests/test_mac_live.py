"""Contrôle du Mac, en réel et STRICTEMENT en lecture seule (lancer avec -m live) : aucun message, aucun changement de
volume, aucune musique, aucune capture d'écran, aucune app ouverte ou fermée."""
from __future__ import annotations

import pathlib
import subprocess
import sys
from typing import Any, Callable

import pytest

from jarvis.tools import mac

pytestmark = [pytest.mark.live, pytest.mark.skipif(sys.platform != "darwin", reason="macOS uniquement")]

ECHO = """on run argv
	return item 1 of argv
end run"""


def _or_skip_permission(fn: Callable[[], Any]) -> Any:
    """Une autorisation macOS non encore accordée n'est pas un bogue du module : le test est sauté avec le message clair."""
    try:
        return fn()
    except mac.MacError as e:
        if "Autorisation" in str(e) or "ne répond pas" in str(e):
            pytest.skip(str(e))
        raise


def test_live_scripts_compile(tmp_path: pathlib.Path) -> None:
    """Chaque script est compilé (osacompile) sans être exécuté."""
    scripts = {n: getattr(mac, n) for n in ("VOLUME", "SPOTIFY_PLAY", "MUSIC_PLAY", "NOTIFY", "DARK_MODE", "REMINDER_ADD",
                                            "REMINDERS_LIST", "CONTACT_FIND", "MESSAGE_SEND")}
    scripts |= {f"{k}_{a}": mac._player_script(k, a) for k in mac.PLAYERS for a in mac.PLAYER_COMMANDS}
    for name, script in scripts.items() | {"RUNNING_JS": mac.RUNNING_JS, "QUIT_JS": mac.QUIT_JS}.items():
        lang = ["-l", "JavaScript"] if name.endswith("_JS") else []
        r = subprocess.run(["/usr/bin/osacompile", *lang, "-o", str(tmp_path / f"{name}.scpt"), "-e", script],
                           capture_output=True, text=True, timeout=20, check=False)
        assert r.returncode == 0, f"{name} : {r.stderr}"


def test_live_injection_stays_data(tmp_path: pathlib.Path) -> None:
    witness = tmp_path / "injecte"
    payload = f'"; do shell script "touch {witness}" -- -e'
    assert mac._osa(ECHO, payload) == payload
    assert mac._osa(ECHO, "-e", 'do shell script "touch ' + str(witness) + '"') == "-e"
    assert not witness.exists()


def test_live_system() -> None:
    info = mac.mac_system()
    assert set(info) == {"batterie", "wifi", "disque", "mode_sombre", "app_au_premier_plan", "demarrage"}
    assert info["disque"]["libre_go"] > 0 and isinstance(info["mode_sombre"], bool)


def test_live_apps() -> None:
    apps = mac.mac_apps()
    assert "Finder" in apps["ouvertes"] and isinstance(apps["au_premier_plan"], str)


def test_live_volume_read_only() -> None:
    v = mac.mac_volume()
    assert v["volume"] is None or 0 <= v["volume"] <= 100
    assert isinstance(v["muet"], bool)


def test_live_shortcuts_list() -> None:
    names = mac.mac_shortcuts_list()
    assert names == "Aucun raccourci." or all(isinstance(n, str) and n for n in names)


def test_live_reminders_list() -> None:
    rows = _or_skip_permission(mac.reminders_list)
    assert rows == "Aucun rappel en cours." or all(set(r) == {"titre", "echeance", "liste"} for r in rows)


def test_live_find_files() -> None:
    found = mac.mac_find_files("", kind="pdf")
    assert isinstance(found, str) or (len(found) <= 15 and all(f["chemin"].startswith("~/") and "/Library/" not in f["chemin"]
                                                              for f in found))
