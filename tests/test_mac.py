"""Contrôle du Mac, hors ligne : `subprocess.run` simulé (aucune app pilotée), échappement anti-injection, erreurs claires."""
from __future__ import annotations

import base64
import datetime
import io
import json
import pathlib
import plistlib
import subprocess
import sys
import types
from typing import Any, Callable

import pytest

from jarvis import config
from jarvis.tools import mac, policy, registry

INJECTION = '"; do shell script "rm -rf ~" -- -e'
OSA = "/usr/bin/osascript"
Result = tuple[int, str, str]


class FakeRun:
    """Remplace subprocess.run : enregistre chaque appel et répond selon le motif le plus récent reconnu dans un argument
    (égalité pour un motif court, inclusion sinon)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.rules: list[tuple[str, Result | Callable[[list[str], dict[str, Any]], Result]]] = []

    def when(self, key: str, rc: int = 0, out: str = "", err: str = "",
             fn: Callable[[list[str], dict[str, Any]], Result] | None = None) -> None:
        self.rules.append((key, fn or (rc, out, err)))

    def __call__(self, cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        assert isinstance(cmd, list) and not kw.get("shell")
        self.calls.append({"cmd": list(cmd), **kw})
        for key, res in reversed(self.rules):
            if any(key == c or (len(key) >= 5 and key in c) for c in cmd):
                rc, out, err = res(cmd, kw) if callable(res) else res
                return subprocess.CompletedProcess(cmd, rc, out, err)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def cmds(self, exe: str | None = None) -> list[list[str]]:
        return [c["cmd"] for c in self.calls if exe is None or c["cmd"][0] == exe]


def running(*apps: tuple[str, str], front: str = "") -> str:
    return json.dumps({"apps": [{"name": n, "id": i} for n, i in apps], "front": front})


def assert_data_only(cmd: list[str], payload: str) -> None:
    """Le script (avant « -- ») ne contient jamais la valeur ; elle passe telle quelle en argument."""
    sep = cmd.index("--")
    assert all(payload not in part for part in cmd[:sep])
    assert payload in cmd[sep + 1:]


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> FakeRun:
    fake = FakeRun()
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(sys, "platform", "darwin")
    return fake


@pytest.fixture
def apps(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    root = tmp_path / "Applications"
    for name, bid in [("Google Chrome", "com.google.Chrome"), ("Spotify", "com.spotify.client"), ("WhatsApp", "net.whatsapp.WhatsApp"),
                      ("Music", "com.apple.Music"), ("Microsoft Word", "com.microsoft.Word"), ("ChatGPT", "com.openai.chat"),
                      ("ChatGPT Atlas", "com.openai.atlas")]:
        contents = root / f"{name}.app" / "Contents"
        contents.mkdir(parents=True)
        (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": bid}))
    monkeypatch.setattr(mac, "_app_dirs", lambda: [root])
    return root


@pytest.fixture
def home(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    h = tmp_path / "home"
    (h / "Documents").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    return h


# ─────────── enregistrement ───────────
def test_register_levels_flags_and_availability(run: FakeRun, monkeypatch: pytest.MonkeyPatch) -> None:
    mac.register()
    levels = {n: registry.get(n).level for n in registry.names("mac")}  # type: ignore[union-attr]
    assert levels == {
        "mac_apps": "L0", "mac_open_app": "L1", "mac_quit_app": "L1", "mac_volume": "L1", "mac_media": "L1", "mac_play": "L1",
        "mac_notify": "L1", "mac_clipboard_get": "L0", "mac_clipboard_set": "L1", "mac_screen": "L0", "mac_find_files": "L0",
        "mac_open": "L1", "mac_system": "L0", "mac_dark_mode": "L1", "mac_shortcuts_list": "L0", "mac_shortcut_run": "L2",
        "reminders_add": "L1", "reminders_list": "L0", "messages_send": "L2"}
    untrusted = {n for n in levels if registry.get(n).reads_untrusted}  # type: ignore[union-attr]
    assert untrusted == {"mac_clipboard_get", "mac_screen", "mac_shortcut_run"}
    send = registry.get("messages_send")
    assert send is not None and send.daily_cap == 20 and not send.reversible and send.preview is not None
    assert send.preview({"to": "Maman", "text": "J'arrive"}) == "Message iMessage à Maman : « J'arrive »"
    assert policy.check("messages_send", {"to": "Maman", "text": "J'arrive"}, {}).verdict == "approve"
    assert len(registry.openai_tools(registry.names("mac"))) == 19
    config.get()["mac"]["enabled"] = False
    assert registry.openai_tools(registry.names("mac")) == []
    config.get()["mac"]["enabled"] = True
    monkeypatch.setattr(sys, "platform", "linux")
    assert not mac.available()
    assert run.calls == []


# ─────────── sécurité : échappement, délais, pas de shell ───────────
def test_injection_never_reaches_scripts(run: FakeRun, apps: pathlib.Path) -> None:
    run.when(OSA, out="Rappels")
    mac.mac_notify(INJECTION, INJECTION)
    mac.reminders_add(INJECTION, list_name=INJECTION)
    mac.reminders_list(INJECTION)
    run.when("search library playlist", out="none")
    mac.mac_play(INJECTION, app="music")
    mac.messages_send("+33 6 12 34 56 78", INJECTION)
    with pytest.raises(mac.MacError):
        mac.messages_send(INJECTION, "salut")                 # nom inconnu : recherche dans Contacts, aucun envoi
    calls = run.cmds(OSA)
    assert len(calls) == 6
    for cmd in calls:
        assert_data_only(cmd, INJECTION)
    mac.mac_dark_mode(INJECTION)  # type: ignore[arg-type]  # booléen : jamais transmis tel quel
    assert run.cmds(OSA)[-1][-2:] == ["--", "false"]
    with pytest.raises(mac.MacError, match="volume invalide"):
        mac.mac_volume(level='50; do shell script "rm -rf ~"')  # type: ignore[arg-type]


def test_timeouts_bounded_and_no_shell(run: FakeRun, apps: pathlib.Path, home: pathlib.Path) -> None:
    run.when(OSA, out=running())
    mac.mac_apps()
    mac.mac_open_app("chrome")
    mac.mac_volume()
    mac.mac_clipboard_get()
    mac.mac_find_files("facture")
    mac.mac_system()
    with pytest.raises(mac.MacError):
        mac.mac_screen("quoi ?")                              # capture simulée vide -> erreur claire
    for c in run.calls:
        assert "shell" not in c
        limit = 15 if c["cmd"][0] == "/usr/sbin/screencapture" else 8
        assert 0 < c["timeout"] <= limit


def test_errors_are_clear_french(run: FakeRun, monkeypatch: pytest.MonkeyPatch) -> None:
    run.when(OSA, rc=1, err="execution error: Not authorized to send Apple events to Reminders. (-1743)")
    with pytest.raises(mac.MacError, match="Automatisation.*Rappels"):
        mac.reminders_list()
    assert "Automatisation" in mac._osa_error("erreur d’exécution : Jarvis n’est pas autorisé à envoyer des Apple Events. (-1743)", "Musique")
    assert mac._osa_error("execution error: Spotify got an error: Application isn’t running. (-600)", "Spotify") == "Spotify n'est pas lancée."
    assert mac._osa_error("execution error: liste « X » introuvable (1404)", "Rappels") == "Rappels : liste « X » introuvable"

    def slow(cmd: list[str], **kw: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])
    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(mac.MacError, match="ne répond pas.*autorisation"):
        mac.mac_notify("a", "b")


# ─────────── applications ───────────
def test_resolve_app_tolerant(apps: pathlib.Path) -> None:
    for asked, expected in [("chrome", "Google Chrome"), ("Musique", "Music"), ("whatsapp", "WhatsApp"), ("spotifi", "Spotify"),
                            ("Word", "Microsoft Word"), ("chatgpt", "ChatGPT"), ("l'application Chrome", "Google Chrome"),
                            ("Spotify.app", "Spotify")]:
        assert mac.resolve_app(asked)[0] == expected
    with pytest.raises(mac.MacError, match="introuvable"):
        mac.resolve_app("photoshop")


def test_apps_open_quit(run: FakeRun, apps: pathlib.Path) -> None:
    run.when(OSA, out=running(("Safari", "com.apple.Safari"), ("Spotify", "com.spotify.client"), front="Safari"))
    assert mac.mac_apps() == {"au_premier_plan": "Safari", "ouvertes": ["Safari", "Spotify"]}
    assert mac.mac_open_app("chrome") == "J'ai ouvert Google Chrome."
    assert run.cmds("/usr/bin/open")[-1] == ["/usr/bin/open", "-a", str(apps / "Google Chrome.app")]
    assert mac.mac_quit_app("chrome") == "Google Chrome n'est pas ouverte."
    run.when("runningApplicationsWithBundleIdentifier", out="1")
    assert mac.mac_quit_app("spotify") == "J'ai fermé Spotify."
    assert run.cmds(OSA)[-1][-2:] == ["--", "com.spotify.client"]


# ─────────── son et musique ───────────
def test_volume(run: FakeRun) -> None:
    run.when("get volume settings", out="44,false")
    assert mac.mac_volume() == {"volume": 44, "muet": False}
    assert run.cmds(OSA)[-1][-3:] == ["--", "", ""]
    mac.mac_volume(level=150)
    assert run.cmds(OSA)[-1][-2:] == ["100", "false"]             # borné, et le son revient
    mac.mac_volume(mute=True)
    assert run.cmds(OSA)[-1][-2:] == ["", "true"]
    run.when("get volume settings", out="missing value,false")
    assert mac.mac_volume()["volume"] is None


def test_media_auto_status_and_errors(run: FakeRun, apps: pathlib.Path) -> None:
    run.when(OSA, out=running(("Spotify", "com.spotify.client")))
    run.when('tell application "Spotify"', out="playing\x1fAround the World\x1fDaft Punk")
    assert mac.mac_media("status") == {"lecteur": "Spotify", "etat": "en lecture", "titre": "Around the World", "artiste": "Daft Punk"}
    mac.mac_media("suivant")
    assert "next track" in run.cmds(OSA)[-1][2]
    with pytest.raises(mac.MacError, match="action inconnue"):
        mac.mac_media("rembobine")
    run.when("NSWorkspace", out=running())
    assert mac.mac_media("status") == "Aucun lecteur ouvert (ni Spotify ni Musique)."
    with pytest.raises(mac.MacError, match="Spotify n'est pas lancé"):
        mac.mac_media("pause", "spotify")


def test_player_script_only_from_whitelist() -> None:
    with pytest.raises(KeyError):
        mac._player_script("spotify", 'play" & do shell script "x')
    with pytest.raises(KeyError):
        mac._player_script('Finder"', "play")


def test_play_spotify_direct_then_fallback(run: FakeRun, apps: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    uri = "spotify:track:" + "a" * 22
    monkeypatch.setattr(mac, "_spotify_uri", lambda q: (uri, "Around the World"))
    run.when("play track uri", out="playing\x1fAround the World\x1fDaft Punk")
    assert mac.mac_play("daft punk around the world") == "Lecture lancée dans Spotify : « Around the World » de Daft Punk."
    assert run.cmds(OSA)[-1][-2:] == ["--", uri]
    run.when("play track uri", out="paused\x1f\x1f")
    assert mac.mac_play("daft punk").startswith("Recherche « daft punk » ouverte dans Spotify")
    assert run.cmds("/usr/bin/open")[-1] == ["/usr/bin/open", "spotify:search:daft%20punk"]
    monkeypatch.setattr(mac, "_spotify_uri", lambda q: None)
    mac.mac_play('a"b')
    assert run.cmds("/usr/bin/open")[-1] == ["/usr/bin/open", "spotify:search:a%22b"]
    monkeypatch.setattr(mac, "_spotify_uri", lambda q: (uri, ""))
    run.when("play track uri", rc=1, err="execution error: Not authorized to send Apple events to Spotify. (-1743)")
    with pytest.raises(mac.MacError, match="Automatisation"):
        mac.mac_play("daft punk")


def test_spotify_uri_from_free_search(monkeypatch: pytest.MonkeyPatch) -> None:
    class DDGS:
        def __init__(self, timeout: int) -> None:
            pass

        def text(self, query: str, max_results: int) -> list[dict[str, str]]:
            assert query.endswith("site:open.spotify.com")
            return [{"href": "https://example.com/x", "title": "x"},
                    {"href": "https://open.spotify.com/intl-fr/artist/4tZwfgrHOc3mvqYlEYSvVi?si=1", "title": "Daft Punk"}]
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=DDGS))
    assert mac._spotify_uri("daft punk") == ("spotify:artist:4tZwfgrHOc3mvqYlEYSvVi", "Daft Punk")

    class Broken:
        def __init__(self, timeout: int) -> None:
            raise OSError("hors ligne")
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=Broken))
    assert mac._spotify_uri("daft punk") is None


def test_play_music_library(run: FakeRun, apps: pathlib.Path) -> None:
    run.when("search library playlist", out="track\x1fGet Lucky\x1fDaft Punk")
    assert mac.mac_play("get lucky", app="musique") == "Lecture lancée dans Musique : « Get Lucky » de Daft Punk."
    run.when("search library playlist", out="playlist\x1fChill")
    assert mac.mac_play("chill", app="music") == "Lecture lancée dans Musique : playlist « Chill »."
    run.when("search library playlist", out="none")
    assert mac.mac_play("zzz", app="music") == "Rien trouvé pour « zzz » dans votre bibliothèque Musique."
    (apps / "Spotify.app" / "Contents" / "Info.plist").unlink()
    (apps / "Spotify.app" / "Contents").rmdir()
    (apps / "Spotify.app").rmdir()
    assert mac.mac_play("zzz").startswith("Rien trouvé")      # Spotify absent : bibliothèque Musique


# ─────────── notifications, presse-papiers, écran ───────────
def test_clipboard(run: FakeRun) -> None:
    run.when("pbpaste", out="bonjour")
    assert mac.mac_clipboard_get() == "bonjour"
    run.when("pbpaste", out="x" * 5000)
    assert mac.mac_clipboard_get().endswith("(tronqué)")
    run.when("pbpaste", out="  ")
    assert "vide" in mac.mac_clipboard_get()
    assert mac.mac_clipboard_set(INJECTION) == f"Texte copié dans le presse-papiers ({len(INJECTION)} caractères)."
    last = run.calls[-1]
    assert last["cmd"] == ["/usr/bin/pbcopy"] and last["input"] == INJECTION and last["env"]["LANG"].endswith("UTF-8")


def test_screen_resized_sent_to_vision_and_deleted(run: FakeRun, monkeypatch: pytest.MonkeyPatch) -> None:
    from PIL import Image
    shots: list[pathlib.Path] = []

    def capture(cmd: list[str], kw: dict[str, Any]) -> Result:
        shots.append(pathlib.Path(cmd[-1]))
        Image.new("RGB", (3000, 2000), "navy").save(cmd[-1], "JPEG")
        return 0, "", ""
    run.when("screencapture", fn=capture)
    seen: dict[str, str] = {}
    monkeypatch.setattr("jarvis.llm.vision", lambda prompt, b64, max_tokens=600: seen.update(prompt=prompt, b64=b64) or "Un écran bleu.")
    assert mac.mac_screen("Qu'est-ce qui est affiché ?") == "Un écran bleu."
    assert "Qu'est-ce qui est affiché ?" in seen["prompt"]
    with Image.open(io.BytesIO(base64.b64decode(seen["b64"]))) as im:
        assert im.format == "JPEG" and max(im.size) <= 1280
    assert run.cmds("/usr/sbin/screencapture")[0][:2] == ["/usr/sbin/screencapture", "-x"]
    assert not shots[0].exists()
    run.when("screencapture", rc=1, err="could not create image from display")
    with pytest.raises(mac.MacError, match="Enregistrement de l'écran"):
        mac.mac_screen("?")
    assert not pathlib.Path(run.cmds("/usr/sbin/screencapture")[-1][-1]).exists()


# ─────────── fichiers ───────────
def test_find_files(run: FakeRun, home: pathlib.Path) -> None:
    docs = home / "Documents"
    (docs / "facture-edf.pdf").write_text("x")
    (docs / "releve.pdf").write_text("x")
    for hidden in (home / "Library" / "Mail" / "facture.pdf", home / ".cache" / "facture.pdf"):
        hidden.parent.mkdir(parents=True)
        hidden.write_text("x")
    paths = [docs / "releve.pdf", home / "Library" / "Mail" / "facture.pdf", home / ".cache" / "facture.pdf",
             docs / "facture-edf.pdf", docs / "disparu.pdf"]
    run.when("mdfind", out="\n".join(map(str, paths)))
    found = mac.mac_find_files("facture")
    assert isinstance(found, list) and [f["chemin"] for f in found] == ["~/Documents/facture-edf.pdf", "~/Documents/releve.pdf"]
    assert run.cmds("/usr/bin/mdfind")[-1] == ["/usr/bin/mdfind", "-onlyin", str(home), "facture"]
    mac.mac_find_files('facture" || kMDItemFSName == "*', kind="PDFs")
    query = run.cmds("/usr/bin/mdfind")[-1][-1]
    assert 'kMDItemContentTypeTree == "com.adobe.pdf"' in query and '"*facture*"cdw' in query and 'facture"' not in query
    mac.mac_find_files("-live")
    assert run.cmds("/usr/bin/mdfind")[-1][-1] == "live"
    with pytest.raises(mac.MacError, match="type inconnu"):
        mac.mac_find_files("x", kind="hologramme")
    with pytest.raises(mac.MacError):
        mac.mac_find_files("  ")
    run.when("mdfind", out="")
    assert mac.mac_find_files("rien") == "Aucun fichier trouvé pour « rien »."


def test_open_target_limited_to_home_and_urls(run: FakeRun, home: pathlib.Path, tmp_path: pathlib.Path) -> None:
    assert mac.mac_open("https://www.lemonde.fr") == "J'ai ouvert https://www.lemonde.fr dans le navigateur."
    doc = home / "Documents" / "cours.pdf"
    doc.write_text("x")
    doc.chmod(0o755)                                          # un PDF exécutable reste un document
    assert mac.mac_open("~/Documents/cours.pdf") == "J'ai ouvert ~/Documents/cours.pdf."
    assert run.cmds("/usr/bin/open")[-1] == ["/usr/bin/open", str(doc.resolve())]
    (home / "Evil.app").mkdir()
    (home / "outil").write_text("#!/bin/sh")
    (home / "outil").chmod(0o755)
    (home / "x.command").write_text("x")
    outside = tmp_path / "ailleurs.txt"
    outside.write_text("x")
    (home / "lien").symlink_to(outside)
    for bad, why in [("file:///etc/passwd", "http"), ("x-apple.systempreferences:", "http"), ("/etc/hosts", "dossier personnel"),
                     ("~/lien", "dossier personnel"), ("~/Evil.app", "sécurité"), ("~/outil", "sécurité"),
                     ("~/x.command", "sécurité"), ("~/absent.pdf", "introuvable")]:
        with pytest.raises(mac.MacError, match=why):
            mac.mac_open(bad)
    assert len(run.cmds("/usr/bin/open")) == 2


# ─────────── état du système, apparence ───────────
def test_system(run: FakeRun) -> None:
    run.when("pmset", out="Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t95%; discharging; 9:27 remaining present: true")
    run.when("getsummary", out="<dictionary> {\n  InterfaceType : WiFi\n  LinkStatusActive : TRUE\n  SSID : <redacted>\n}")
    run.when("AppleInterfaceStyle", out="Dark\n")
    run.when("kern.boottime", out="{ sec = 1791370353, usec = 727208 } Wed Oct  7 12:52:33 2026")
    run.when(OSA, out=running(front="Safari"))
    info = mac.mac_system()
    assert info["batterie"] == {"pourcentage": 95, "etat": "sur batterie", "secteur": False}
    assert info["wifi"] == "connecté (nom du réseau masqué par macOS)"
    assert info["mode_sombre"] is True and info["app_au_premier_plan"] == "Safari"
    assert info["demarrage"] == datetime.datetime.fromtimestamp(1791370353).strftime("%Y-%m-%d %H:%M")
    assert info["disque"]["libre_go"] > 0

    def slow(cmd: list[str], kw: dict[str, Any]) -> Result:
        raise subprocess.TimeoutExpired(cmd, 8)
    run.when("pmset", fn=slow)
    assert mac.mac_system()["batterie"].startswith("indisponible")


def test_dark_mode(run: FakeRun) -> None:
    assert mac.mac_dark_mode(True) == "Mode sombre activé."
    assert run.cmds(OSA)[-1][-2:] == ["--", "true"]
    assert mac.mac_dark_mode(False) == "Mode clair activé."
    assert run.cmds(OSA)[-1][-1] == "false"


# ─────────── Raccourcis ───────────
SHORTCUTS = ("Nouv. raccourci (93D71327-5923-4D41-8860-8FB63302A257)\n"
             "Connecte toi a vpn  (00000000-0000-4000-8000-000000000001)\n"
             "Raccourci Shazam (00000000-0000-4000-8000-000000000002)\n")


def test_shortcuts_list_and_run(run: FakeRun) -> None:
    run.when("list", out=SHORTCUTS)
    assert mac.mac_shortcuts_list() == ["Nouv. raccourci", "Connecte toi a vpn", "Raccourci Shazam"]

    def execute(cmd: list[str], kw: dict[str, Any]) -> Result:
        pathlib.Path(cmd[cmd.index("-o") + 1]).write_text("VPN connecté")
        assert pathlib.Path(cmd[cmd.index("-i") + 1]).read_text() == INJECTION
        return 0, "", ""
    run.when("run", fn=execute)
    assert mac.mac_shortcut_run("connecte toi a VPN", input=INJECTION) == "Raccourci « Connecte toi a vpn » exécuté. Résultat : VPN connecté"
    cmd = run.cmds("/usr/bin/shortcuts")[-1]
    assert cmd[-2:] == ["--", "00000000-0000-4000-8000-000000000001"] and INJECTION not in cmd
    before = len(run.calls)
    with pytest.raises(mac.MacError, match="introuvable"):
        mac.mac_shortcut_run("Efface tout")
    with pytest.raises(mac.MacError, match="plusieurs"):
        mac.mac_shortcut_run("raccourci")
    assert all(c["cmd"][1] == "list" for c in run.calls[before:])


# ─────────── Rappels ───────────
def test_reminders_add(run: FakeRun) -> None:
    run.when("Reminders", out="Rappels")
    assert mac.reminders_add("Appeler la CAF", "2026-10-09T09:30") == "Rappel « Appeler la CAF » ajouté dans la liste « Rappels », pour le 09/10/2026 à 09:30."
    assert run.cmds(OSA)[-1][-9:] == ["--", "Appeler la CAF", "", "2026", "10", "9", "9", "30", "time"]
    mac.reminders_add("Loyer", "2026-10-31", "Perso")
    assert run.cmds(OSA)[-1][-8:] == ["Loyer", "Perso", "2026", "10", "31", "0", "0", "allday"]
    mac.reminders_add("Sport")
    assert run.cmds(OSA)[-1][-3:] == ["--", "Sport", ""]
    local = datetime.datetime(2026, 10, 9, 7, 30, tzinfo=datetime.UTC).astimezone()
    mac.reminders_add("Réunion", "2026-10-09T07:30:00Z")
    assert run.cmds(OSA)[-1][-3:-1] == [str(local.hour), str(local.minute)]
    n = len(run.calls)
    with pytest.raises(mac.MacError, match="date invalide"):
        mac.reminders_add("x", "demain")
    with pytest.raises(mac.MacError):
        mac.reminders_add("   ")
    assert len(run.calls) == n


def test_reminders_list_sorted(run: FakeRun) -> None:
    run.when("Reminders", out="Pain\x1f\x1fCourses\x1eAppeler\x1f2026-10-09T10:00\x1fPerso\x1eDentiste\x1f2026-10-08T08:00\x1fPerso")
    assert mac.reminders_list() == [{"titre": "Dentiste", "echeance": "2026-10-08T08:00", "liste": "Perso"},
                                    {"titre": "Appeler", "echeance": "2026-10-09T10:00", "liste": "Perso"},
                                    {"titre": "Pain", "echeance": "", "liste": "Courses"}]
    run.when("Reminders", out="")
    assert mac.reminders_list("Perso") == "Aucun rappel en cours."


# ─────────── Messages ───────────
def test_messages_send_resolution(run: FakeRun) -> None:
    assert mac.messages_send("+33 6 12 34 56 78", "Salut") == "Message iMessage remis à Messages pour +33 6 12 34 56 78."
    assert run.cmds(OSA)[-1][-3:] == ["--", "+33612345678", "Salut"]
    mac.messages_send("ami@example.com", "Salut")
    assert run.cmds(OSA)[-1][-2:] == ["ami@example.com", "Salut"]
    run.when("Contacts", out="Karim Benali\x1femail\x1fk@b.fr\x1f_$!<Home>!$_\x1e"
                              "Karim Benali\x1fphone\x1f06 11 22 33 44\x1f_$!<Mobile>!$_\x1e"
                              "Karima Test\x1fphone\x1f0700000000\x1fmissing value")
    assert mac.messages_send("karim", "On se voit ?") == "Message iMessage remis à Messages pour Karim Benali (0611223344)."
    assert run.cmds(OSA)[-1][-2:] == ["0611223344", "On se voit ?"]
    run.when("Contacts", out="Karim A\x1fphone\x1f0611111111\x1fmobile\x1eKarim B\x1fphone\x1f0622222222\x1fmobile")
    sent = len(run.cmds(OSA))
    with pytest.raises(mac.MacError, match="plusieurs contacts"):
        mac.messages_send("Karim", "x")
    run.when("Contacts", out="Samir Ben\x1fphone\x1f0633333333\x1fmobile")
    with pytest.raises(mac.MacError, match="aucun contact"):
        mac.messages_send("Sami", "x")                        # « Sami » ne désigne pas « Samir »
    with pytest.raises(mac.MacError, match="vide"):
        mac.messages_send("Maman", "  ")
    assert not any("send msg" in c[2] for c in run.cmds(OSA)[sent:])
