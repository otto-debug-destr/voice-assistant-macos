"""Contrôle du Mac (groupe « mac ») : apps, son, musique, notifications, presse-papiers, écran, fichiers, état système,
mode sombre, Raccourcis, Rappels, Messages.

Sécurité : aucune valeur n'est jamais insérée dans le texte d'un script. Les scripts AppleScript/JXA sont FIXES et
reçoivent les valeurs en arguments (`on run argv`), placés après « -- » pour qu'osascript ne les lise jamais comme des
options. `subprocess.run` avec une liste d'arguments, sans shell, toujours avec un délai. Rien de destructif : ni
suppression, ni réglage de sécurité, ni verrouillage ou extinction."""
from __future__ import annotations

import base64
import datetime
import difflib
import io
import json
import os
import pathlib
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from typing import Any, Callable

from jarvis import config
from jarvis.log import log
from jarvis.text import fold
from jarvis.tools import registry as reg

TIMEOUT = 8.0
SCREEN_TIMEOUT = 15.0
US, RS = "\x1f", "\x1e"                       # séparateurs de champs / d'enregistrements dans les sorties de scripts
PLAYERS = {"spotify": ("Spotify", "com.spotify.client"), "music": ("Music", "com.apple.Music")}
PLAYER_LABEL = {"spotify": "Spotify", "music": "Musique"}
MUSIC_NAMES = ("music", "musique", "apple music", "itunes")
STATES = {"playing": "en lecture", "paused": "en pause", "stopped": "arrêté"}
SETTINGS = "Réglages Système → Confidentialité et sécurité"


class MacError(RuntimeError):
    """Erreur lisible, en français, à dire telle quelle."""


# ─────────── exécution ───────────
def _run(cmd: list[str], timeout: float = TIMEOUT, stdin: str | None = None, what: str = "") -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(cmd, input=stdin, capture_output=True, check=False, encoding="utf-8", errors="replace",
                              timeout=timeout, env={**os.environ, "LANG": "fr_FR.UTF-8"})
    except subprocess.TimeoutExpired:
        raise MacError(f"{what or cmd[0]} ne répond pas (plus de {timeout:.0f} s). Si macOS affiche une demande "
                       "d'autorisation, acceptez-la puis redemandez.") from None
    except FileNotFoundError:
        raise MacError(f"commande macOS introuvable : {cmd[0]}") from None


def _osa_error(err: str, app: str) -> str:
    err = err.strip()
    m = re.search(r"\((-?\d+)\)$", err)
    code = int(m.group(1)) if m else 0
    low = fold(err)
    if code in (-1719, -25211) or "assistive" in low or "acces d'aide" in low or "accessibilit" in low:
        exe = os.path.realpath(sys.executable)
        return (f"Accessibilité refusée : Réglages Système → Confidentialité et sécurité → Accessibilité, bouton +, "
                f"Cmd+Maj+G, collez {exe} puis Ouvrir, et activez-le. Redemandez ensuite.")
    if code in (-1743, -10004) or "not authorized" in err.lower() or "pas autoris" in err.lower():
        return (f"Autorisation macOS refusée : ouvrez {SETTINGS} → Automatisation et autorisez l'app qui fait tourner "
                f"Jarvis à contrôler « {app or 'cette application'} ».")
    if code == -1712:
        return f"{app or 'macOS'} ne répond pas (délai dépassé)."
    if code == -600:
        return f"{app or 'L’application'} n'est pas lancée."
    msg = re.sub(r"^.*?(execution error|erreur d.ex[ée]cution)\s*:\s*", "", err, flags=re.IGNORECASE | re.DOTALL)
    msg = re.sub(r"\s*\(-?\d+\)$", "", msg)[:200]
    return f"{app or 'macOS'} : {msg or 'erreur inconnue'}"


def _osa(script: str, *args: object, app: str = "", js: bool = False, timeout: float = TIMEOUT) -> str:
    """Exécute un script FIXE ; les valeurs passent uniquement en arguments, après « -- »."""
    cmd = ["/usr/bin/osascript", *(["-l", "JavaScript"] if js else []), "-e", script, "--", *(str(a) for a in args)]
    r = _run(cmd, timeout, what=app or "macOS")
    if r.returncode != 0:
        raise MacError(_osa_error(r.stderr, app))
    return r.stdout.rstrip("\n")


def _fields(out: str) -> list[list[str]]:
    return [rec.split(US) for rec in out.split(RS) if rec.strip()]


def _flag(v: Any) -> bool:
    return v if isinstance(v, bool) else fold(str(v)).strip() in ("true", "1", "oui", "vrai", "on", "yes")


# ─────────── applications ───────────
RUNNING_JS = """ObjC.import("AppKit");
const ws = $.NSWorkspace.sharedWorkspace, list = ws.runningApplications, apps = [];
for (let i = 0; i < list.count; i++) {
  const a = list.objectAtIndex(i);
  if (a.activationPolicy == 0) apps.push({name: ObjC.unwrap(a.localizedName) || "", id: ObjC.unwrap(a.bundleIdentifier) || ""});
}
const f = ws.frontmostApplication;
JSON.stringify({apps: apps, front: f.isNil() ? "" : ObjC.unwrap(f.localizedName)});"""

QUIT_JS = """function run(argv) {
  ObjC.import("AppKit");
  const list = $.NSRunningApplication.runningApplicationsWithBundleIdentifier(argv[0]);
  let n = 0;
  for (let i = 0; i < list.count; i++) { const ok = list.objectAtIndex(i).terminate; if (ok) n++; }
  return String(n);
}"""

ALIASES = {
    "musique": "Music", "itunes": "Music", "apple music": "Music", "rappels": "Reminders", "calendrier": "Calendar",
    "agenda": "Calendar", "plans": "Maps", "reglages": "System Settings", "reglages systeme": "System Settings",
    "preferences systeme": "System Settings", "calculatrice": "Calculator", "calculette": "Calculator", "horloge": "Clock",
    "apercu": "Preview", "livres": "Books", "meteo": "Weather", "bourse": "Stocks", "dictionnaire": "Dictionary",
    "raccourcis": "Shortcuts", "memos vocaux": "VoiceMemos", "dictaphone": "VoiceMemos", "localiser": "FindMy",
    "telephone": "Phone", "echecs": "Chess", "jeux": "Games", "maison": "Home", "photomaton": "Photo Booth",
    "moniteur d'activite": "Activity Monitor", "utilitaire de disque": "Disk Utility", "capture d'ecran": "Screenshot",
    "editeur de texte": "TextEdit", "quicktime": "QuickTime Player", "vs code": "Visual Studio Code",
    "vscode": "Visual Studio Code", "recopie de l'iphone": "iPhone Mirroring",
    # erreurs de transcription fréquentes (Whisper)
    "chat gpt": "ChatGPT", "tchat gpt": "ChatGPT", "tchatgpt": "ChatGPT", "chat gp": "ChatGPT", "chat jpt": "ChatGPT",
    "kjpt": "ChatGPT", "kgpt": "ChatGPT", "gpt": "ChatGPT", "chat g p t": "ChatGPT", "chatgpt atlas": "ChatGPT Atlas",
    "apple store": "App Store", "appstore": "App Store", "l'app store": "App Store", "gemini": "Google Gemini",
    "geforce now": "GeForceNOW", "geforce": "GeForceNOW", "lcl": "Mes Comptes - LCL", "ma banque": "Mes Comptes - LCL",
    "mails": "Mail", "mail": "Mail", "visual studio": "Visual Studio Code", "word": "Microsoft Word", "excel": "Microsoft Excel",
    "galerie": "Photos", "photo": "Photos", "facetime": "FaceTime", "whatsapp": "WhatsApp", "whats app": "WhatsApp", "spotifi": "Spotify",
}


FR_NAMES = {"Music": "Musique", "Calculator": "la Calculatrice", "Reminders": "Rappels", "Calendar": "Calendrier",
            "Maps": "Plans", "System Settings": "les Réglages", "Clock": "Horloge", "Preview": "Aperçu", "Books": "Livres",
            "Weather": "Météo", "Stocks": "Bourse", "Dictionary": "le Dictionnaire", "Shortcuts": "Raccourcis",
            "VoiceMemos": "Dictaphone", "FindMy": "Localiser", "Phone": "Téléphone", "Chess": "Échecs", "Games": "Jeux",
            "Home": "Maison", "Activity Monitor": "le Moniteur d'activité", "Disk Utility": "l'Utilitaire de disque",
            "Screenshot": "Capture d'écran", "Photo Booth": "Photo Booth", "iPhone Mirroring": "la Recopie de l'iPhone"}


def say_name(label: str) -> str:
    """Nom à prononcer : français pour les apps d'Apple (« la Calculatrice »), tel quel sinon."""
    return FR_NAMES.get(label, label)


def _app_dirs() -> list[pathlib.Path]:
    base = [pathlib.Path("/Applications"), pathlib.Path("/System/Applications"), pathlib.Path.home() / "Applications"]
    return base + [d / "Utilities" for d in base]


def installed_apps() -> dict[str, pathlib.Path]:
    """Nom du paquet (« Google Chrome ») -> chemin du .app."""
    out: dict[str, pathlib.Path] = {}
    for d in _app_dirs():
        try:
            for p in sorted(d.iterdir()):
                if p.suffix == ".app":
                    out.setdefault(p.stem, p)
        except OSError:
            continue
    finder = pathlib.Path("/System/Library/CoreServices/Finder.app")
    if finder.exists():
        out.setdefault("Finder", finder)
    return out


def resolve_app(name: str) -> tuple[str, pathlib.Path]:
    """Nom tolérant (« chrome », « musique », « whatsapp », faute légère) -> (nom, chemin) d'une app installée."""
    apps = installed_apps()
    keys = {fold(k): k for k in apps}
    q = re.sub(r"\.app$", "", fold(name).strip().replace("’", "'"))
    q = re.sub(r"^(l'application |l'appli |application |appli |app |l'|le |la |les |mon |ma |mes )", "", q).strip()
    q = fold(ALIASES.get(q, q))
    if not q:
        raise MacError("quelle application ?")
    if q in keys:
        return keys[q], apps[keys[q]]
    if q in WEB_ONLY or q.split(".")[0] in WEB_ONLY:  # « gmail » est un site, pas l'app Mail
        raise MacError(f"« {name} » est un site web, pas une application installée.")
    hits = [k for f, k in keys.items() if q in f.split()]
    if not hits and len(q) >= 3:                     # « ca » ne doit pas ouvrir Calendar
        hits = [k for f, k in keys.items() if f.startswith(q)] or [k for f, k in keys.items() if q in f]
    if not hits and re.search(r"[gj] ?[pb] ?[td]", q) and "ChatGPT" in apps:   # « 4JPT », « chat j'ai pété » : GPT dit à la française
        hits = ["ChatGPT"]
    if not hits:
        hits = [keys[f] for f in difflib.get_close_matches(q, list(keys), n=1, cutoff=0.75)]
    if not hits:
        hits = _by_sound(q, apps)
    if not hits:
        near = ", ".join(_near(q, apps)) or "aucune"
        raise MacError(f"application « {name} » introuvable parmi les apps installées (les plus proches : {near}).")
    best = min(hits, key=len)
    return best, apps[best]


WEB_ONLY = {"gmail", "youtube", "google", "netflix", "facebook", "instagram", "twitter", "linkedin", "amazon", "leboncoin",
            "deezer", "tiktok", "reddit", "wikipedia", "outlook", "hotmail", "doctolib", "ameli", "caf", "impots"}


def sound(s: str) -> str:
    """Squelette sonore (« katgpt », « tchat gpt » et « ChatGPT » donnent tous « ktjpt ») pour rattraper la transcription."""
    s = re.sub(r"^ou(?=[aei])", "w", re.sub(r"[^a-z]", "", fold(s)))      # « ouatsape » = WhatsApp
    for a, b in (("ce", "se"), ("ci", "si"), ("tch", "k"), ("sch", "k"), ("ch", "k"), ("ph", "f"), ("qu", "k"), ("ck", "k"), ("c", "k"), ("q", "k"),
                 ("g", "j"), ("y", "i"), ("w", "v"), ("z", "s"), ("x", "ks")):
        s = s.replace(a, b)
    s = s[:1] + re.sub(r"[aeiouh]", "", s[1:])
    return re.sub(r"(.)\1+", r"\1", s)


def _sound_scores(q: str, apps: dict[str, pathlib.Path]) -> list[tuple[float, str]]:
    sq = sound(q)
    names = {**{k: k for k in apps}, **{a: v for a, v in ALIASES.items() if v in apps}}
    best: dict[str, float] = {}
    for n, app in names.items():
        sn = sound(n)
        same = sq[:1] == sn[:1] and 0.7 <= len(sq) / max(len(sn), 1) <= 1.45     # même attaque, longueur voisine
        r = difflib.SequenceMatcher(None, sq, sn).ratio() if same else 0.0
        best[app] = max(best.get(app, 0.0), r)
    return sorted(((r, a) for a, r in best.items()), reverse=True)


def _by_sound(q: str, apps: dict[str, pathlib.Path]) -> list[str]:
    """Rapprochement à l'oreille, seulement s'il est net (même début, ressemblance ≥ 0,75, nettement devant le 2e)."""
    if len(sound(q)) < 3:
        return []
    sc = _sound_scores(q, apps)
    if sc and sc[0][0] >= 0.75 and (len(sc) < 2 or sc[0][0] - sc[1][0] >= 0.1):
        return [sc[0][1]]
    return []


def _near(q: str, apps: dict[str, pathlib.Path]) -> list[str]:
    by_text = difflib.get_close_matches(q, list(apps), n=3, cutoff=0.4)
    by_sound = [a for r, a in _sound_scores(q, apps)[:3] if r >= 0.5]
    return list(dict.fromkeys(by_sound + by_text))[:3]


def _bundle_id(path: pathlib.Path) -> str:
    try:
        with open(path / "Contents" / "Info.plist", "rb") as f:
            return str(plistlib.load(f).get("CFBundleIdentifier", ""))
    except (OSError, plistlib.InvalidFileException):
        return ""


def _running() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(_osa(RUNNING_JS, app="macOS", js=True) or "{}")
    return data


def mac_apps() -> dict[str, Any]:
    r = _running()
    return {"au_premier_plan": r.get("front", ""), "ouvertes": [a["name"] for a in r.get("apps", [])]}


def mac_open_app(name: str) -> str:
    label, path = resolve_app(name)
    r = _run(["/usr/bin/open", "-a", str(path)], what=label)
    if r.returncode != 0:
        raise MacError(f"impossible d'ouvrir {label} : {r.stderr.strip()[:200]}")
    return f"J'ai ouvert {say_name(label)}."


def mac_quit_app(name: str) -> str:
    label, path = resolve_app(name)
    bid = _bundle_id(path)
    if not bid or bid not in {a["id"] for a in _running().get("apps", [])}:
        return f"{say_name(label)} n'est pas ouverte."
    if _osa(QUIT_JS, bid, app=label, js=True) == "0":
        raise MacError(f"{label} refuse de se fermer.")
    return f"J'ai fermé {say_name(label)}."


# ─────────── son et musique ───────────
VOLUME = """on run argv
	if item 1 of argv is not "" then set volume output volume ((item 1 of argv) as integer)
	if item 2 of argv is "true" then set volume output muted true
	if item 2 of argv is "false" then set volume output muted false
	set s to get volume settings
	return ((output volume of s) as text) & "," & ((output muted of s) as text)
end run"""

PLAYER_COMMANDS = {"play": "play", "pause": "pause", "toggle": "playpause", "next": "next track",
                   "previous": "previous track", "status": ""}
ACTIONS = {"play": "play", "lecture": "play", "joue": "play", "reprends": "play", "reprendre": "play", "pause": "pause",
           "toggle": "toggle", "playpause": "toggle", "next": "next", "suivant": "next", "suivante": "next",
           "previous": "previous", "precedent": "previous", "precedente": "previous", "status": "status",
           "etat": "status", "statut": "status"}

PLAYER_STATE = """	set ps to player state as text
	set n to ""
	set a to ""
	try
		set n to name of current track
		set a to artist of current track
	end try"""

SPOTIFY_PLAY = f"""on run argv
	set uri to item 1 of argv
	if application "Spotify" is not running then
		tell application "Spotify" to launch
		delay 2.5
	end if
	tell application "Spotify"
		play track uri
		delay 1.2
{PLAYER_STATE}
	end tell
	return ps & (character id 31) & n & (character id 31) & a
end run"""

MUSIC_PLAY = """on run argv
	set q to item 1 of argv
	set US to character id 31
	tell application "Music"
		set pls to (every user playlist whose name is q)
		if pls is {} then set pls to (every user playlist whose name contains q)
		if pls is not {} then
			play (item 1 of pls)
			return "playlist" & US & (name of item 1 of pls)
		end if
		set found to search library playlist 1 for q
		if found is missing value or found is {} then return "none"
		play (item 1 of found)
		return "track" & US & (name of item 1 of found) & US & (artist of item 1 of found)
	end tell
end run"""

SPOTIFY_URL = re.compile(r"^https://open\.spotify\.com/(?:intl-[a-z-]+/)?(?:embed/)?(track|album|playlist|artist)/([A-Za-z0-9]{22})\b")


def _player_script(key: str, action: str) -> str:
    """Script de lecteur construit UNIQUEMENT à partir de constantes (nom d'app et commande en liste blanche)."""
    app, command = PLAYERS[key][0], PLAYER_COMMANDS[action]
    wait = "\tdelay 0.6\n" if action in ("play", "toggle", "next", "previous") else ""
    return (f'tell application "{app}"\n' + (f"\t{command}\n{wait}" if command else "") + PLAYER_STATE
            + "\nend tell\nreturn ps & (character id 31) & n & (character id 31) & a")


def _state(key: str, out: str) -> dict[str, Any]:
    st, title, artist = (out.split(US) + ["", "", ""])[:3]
    return {"lecteur": PLAYER_LABEL[key], "etat": STATES.get(st, st), "titre": title, "artiste": artist}


def _player_cmd(key: str, action: str) -> dict[str, Any]:
    return _state(key, _osa(_player_script(key, action), app=PLAYER_LABEL[key]))


def _player(app: str, launch: bool) -> str | None:
    a = fold(app).strip()
    ids = {x["id"] for x in _running().get("apps", [])}
    if a == "spotify" or a in MUSIC_NAMES:
        key = "spotify" if a == "spotify" else "music"
        if key == "spotify" and "Spotify" not in installed_apps():
            raise MacError("Spotify n'est pas installé.")
        if not launch and PLAYERS[key][1] not in ids:
            raise MacError(f"{PLAYER_LABEL[key]} n'est pas lancé.")
        return key
    running = [k for k, (_, bid) in PLAYERS.items() if bid in ids]
    for k in running:
        if _player_cmd(k, "status")["etat"] == STATES["playing"]:
            return k
    if running:
        return running[0]
    if launch:
        return "spotify" if "Spotify" in installed_apps() else "music"
    return None


def mac_volume(level: int | None = None, mute: bool | None = None) -> dict[str, Any]:
    lvl = ""
    if level is not None:
        try:
            lvl = str(max(0, min(100, int(level))))
        except (TypeError, ValueError):
            raise MacError("niveau de volume invalide : un nombre de 0 à 100.") from None
        if mute is None and int(lvl) > 0:
            mute = False
    out = _osa(VOLUME, lvl, "" if mute is None else str(_flag(mute)).lower(), app="Son")
    vol, _, muted = out.partition(",")
    return {"volume": int(vol) if vol.isdigit() else None, "muet": muted.strip() == "true"}


def mac_media(action: str, app: str = "auto") -> dict[str, Any] | str:
    act = ACTIONS.get(fold(action).strip())
    if act is None:
        raise MacError("action inconnue : play, pause, toggle, next, previous ou status.")
    key = _player(app, launch=act in ("play", "toggle"))
    if key is None:
        return "Aucun lecteur ouvert (ni Spotify ni Musique)."
    return _player_cmd(key, act)


def _spotify_uri(query: str) -> tuple[str, str] | None:
    """Recherche gratuite et sans clé (DuckDuckGo) d'une page open.spotify.com -> (URI spotify:…, titre)."""
    try:
        from ddgs import DDGS
        results = DDGS(timeout=5).text(f"{query} site:open.spotify.com", max_results=8)
    except Exception as e:  # noqa: BLE001 — la recherche est un bonus : on retombe sur la recherche dans Spotify
        log(f"mac_play : recherche Spotify indisponible ({type(e).__name__})")
        return None
    for r in results or []:
        m = SPOTIFY_URL.match(str(r.get("href", "")))
        if m:
            return f"spotify:{m.group(1)}:{m.group(2)}", str(r.get("title", ""))
    return None


def mac_play(query: str, app: str = "spotify") -> str:
    q = " ".join(query.split())[:200]
    if not q:
        raise MacError("que faut-il jouer ?")
    if fold(app).strip() in MUSIC_NAMES or "Spotify" not in installed_apps():
        return _play_music(q)
    found = _spotify_uri(q)
    if found:
        try:
            st = _state("spotify", _osa(SPOTIFY_PLAY, found[0], app="Spotify"))
            if st["etat"] == STATES["playing"]:
                return f"Lecture lancée dans Spotify : « {st['titre']} » de {st['artiste']}."
        except MacError as e:
            if str(e).startswith("Autorisation"):
                raise
            log(f"mac_play : lecture directe impossible ({e})")
    r = _run(["/usr/bin/open", "spotify:search:" + urllib.parse.quote(q)], what="Spotify")
    if r.returncode != 0:
        raise MacError(f"impossible d'ouvrir Spotify : {r.stderr.strip()[:200]}")
    return f"Recherche « {q} » ouverte dans Spotify : lecture non lancée automatiquement, choisissez un résultat."


def _play_music(q: str) -> str:
    kind, *rest = _osa(MUSIC_PLAY, q, app="Musique").split(US)
    if kind == "playlist":
        return f"Lecture lancée dans Musique : playlist « {rest[0]} »."
    if kind == "track":
        return f"Lecture lancée dans Musique : « {rest[0]} » de {rest[1] if len(rest) > 1 else '?'}."
    return f"Rien trouvé pour « {q} » dans votre bibliothèque Musique."


# ─────────── notifications, presse-papiers, écran ───────────
NOTIFY = """on run argv
	display notification (item 2 of argv) with title (item 1 of argv)
end run"""


def mac_notify(title: str, text: str) -> str:
    _osa(NOTIFY, title[:120], text[:400], app="Notifications")
    return "Notification affichée."


def mac_clipboard_get() -> str:
    text = _run(["/usr/bin/pbpaste"], what="Le presse-papiers").stdout
    if not text.strip():
        return "Le presse-papiers est vide (ou ne contient pas de texte)."
    return text if len(text) <= 4000 else text[:4000] + " … (tronqué)"


def mac_clipboard_set(text: str) -> str:
    r = _run(["/usr/bin/pbcopy"], stdin=text[:100_000], what="Le presse-papiers")
    if r.returncode != 0:
        raise MacError("impossible d'écrire dans le presse-papiers.")
    return f"Texte copié dans le presse-papiers ({len(text[:100_000])} caractères)."


def _jpeg_b64(path: pathlib.Path) -> str:
    from PIL import Image
    buf = io.BytesIO()
    with Image.open(path) as im:
        im.thumbnail((1280, 1280))
        im.convert("RGB").save(buf, "JPEG", quality=70)
    return base64.b64encode(buf.getvalue()).decode()


def mac_screen(question: str) -> str:
    fd, raw = tempfile.mkstemp(prefix="jarvis-ecran-", suffix=".jpg")
    os.close(fd)
    path = pathlib.Path(raw)
    try:
        r = _run(["/usr/sbin/screencapture", "-x", "-t", "jpg", str(path)], SCREEN_TIMEOUT, what="La capture d'écran")
        if r.returncode != 0 or path.stat().st_size == 0:
            raise MacError(f"capture impossible : ouvrez {SETTINGS} → Enregistrement de l'écran et de l'audio système, "
                           "et autorisez l'app qui fait tourner Jarvis.")
        image = _jpeg_b64(path)
    finally:
        path.unlink(missing_ok=True)
    from jarvis import llm
    prompt = ("Capture de l'écran du Mac de l'utilisateur. Réponds en français, en quelques phrases, à : "
              + (question.strip() or "que voit-on à l'écran ?"))
    return llm.vision(prompt, image)


# ─────────── fichiers ───────────
KINDS = {
    "pdf": ["com.adobe.pdf"],
    "image": ["public.image"], "photo": ["public.image"], "images": ["public.image"], "photos": ["public.image"],
    "document": ["public.composite-content", "public.plain-text", "public.rtf", "org.openxmlformats.wordprocessingml.document",
                 "com.microsoft.word.doc", "com.apple.iwork.pages.sffpages"],
    "texte": ["public.plain-text"], "text": ["public.plain-text"],
    "presentation": ["public.presentation"], "tableur": ["public.spreadsheet"], "spreadsheet": ["public.spreadsheet"],
    "audio": ["public.audio"], "musique": ["public.audio"], "video": ["public.movie"], "film": ["public.movie"],
    "dossier": ["public.folder"], "folder": ["public.folder"],
}
RISKY = {".app", ".command", ".sh", ".bash", ".zsh", ".csh", ".tool", ".terminal", ".pkg", ".mpkg", ".dmg", ".scpt",
         ".scptd", ".applescript", ".workflow", ".action", ".jar", ".py", ".pl", ".rb", ".mobileconfig", ".prefpane",
         ".kext", ".shortcut", ".webloc", ".inetloc", ".fileloc", ".url", ".saver", ".plugin", ".bundle", ".service", ".osax"}


def _visible(p: str, home: str) -> bool:
    rel = p[len(home):]
    return p.startswith(home + "/") and not rel.startswith("/Library/") and "/." not in rel and ".app/" not in rel \
        and "/node_modules/" not in rel


def mac_find_files(query: str, kind: str = "") -> list[dict[str, Any]] | str:
    home = str(pathlib.Path.home())
    words = re.findall(r"[\w.\-]+", query)
    k = fold(kind).strip()
    k = k if k in KINDS else k.rstrip("s")
    if k and k not in KINDS:
        raise MacError(f"type inconnu « {kind} » : {', '.join(sorted(set(KINDS)))}.")
    if k:
        parts = [f'(kMDItemDisplayName == "*{w}*"cdw || kMDItemTextContent == "{w}*"cdw)' for w in words]
        parts.append("(" + " || ".join(f'kMDItemContentTypeTree == "{t}"' for t in KINDS[k]) + ")")
        spotlight = " && ".join(parts)
    elif words:
        spotlight = query.strip().lstrip("-")        # jamais lu comme une option de mdfind
    else:
        raise MacError("que faut-il chercher ?")
    r = _run(["/usr/bin/mdfind", "-onlyin", home, spotlight], what="Spotlight")
    if r.returncode != 0:
        raise MacError(f"Spotlight : {r.stderr.strip().splitlines()[-1][:200] if r.stderr.strip() else 'erreur'}")
    found: list[tuple[bool, float, str, bool]] = []
    for p in [p for p in r.stdout.splitlines() if _visible(p, home)][:400]:
        try:
            st = os.stat(p)
        except OSError:
            continue
        name = fold(os.path.basename(p))
        found.append((bool(words) and all(fold(w) in name for w in words), st.st_mtime, p, os.path.isdir(p)))
    if not found:
        return f"Aucun fichier trouvé pour « {query} »" + (f" ({kind})" if kind else "") + "."
    found.sort(key=lambda f: (not f[0], -f[1]))
    return [{"chemin": "~" + p[len(home):], "modifie": datetime.datetime.fromtimestamp(m).strftime("%Y-%m-%d %H:%M")}
            | ({"dossier": True} if d else {}) for _, m, p, d in found[:15]]


def mac_open(target: str) -> str:
    t = target.strip()
    if re.match(r"(?i)^https?://[^\s/]+", t):
        r = _run(["/usr/bin/open", t], what="Le navigateur")
        if r.returncode != 0:
            raise MacError(f"impossible d'ouvrir {t}")
        return f"J'ai ouvert {t} dans le navigateur."
    if re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*:", t):
        raise MacError("seules les adresses http(s) et les fichiers de votre dossier personnel peuvent être ouverts.")
    home = pathlib.Path.home().resolve()
    p = pathlib.Path(t).expanduser()
    p = (p if p.is_absolute() else home / p).resolve()
    if not p.is_relative_to(home):
        raise MacError("seuls les fichiers et dossiers de votre dossier personnel peuvent être ouverts.")
    if not p.exists():
        raise MacError(f"introuvable : {t}")
    # Un exécutable sans extension serait lancé dans le Terminal par `open`.
    if any(part.suffix.lower() in RISKY for part in (p, *p.parents)) or (p.is_file() and not p.suffix and os.access(p, os.X_OK)):
        raise MacError("par sécurité, je n'ouvre ni application, ni script, ni installeur : ouvrez-le vous-même.")
    r = _run(["/usr/bin/open", str(p)], what="Le Finder")
    if r.returncode != 0:
        raise MacError(f"impossible d'ouvrir {t} : {r.stderr.strip()[:200]}")
    return f"J'ai ouvert ~/{p.relative_to(home)}."


# ─────────── état du système, apparence ───────────
BATTERY = {"charging": "en charge", "discharging": "sur batterie", "charged": "chargée", "finishing charge": "fin de charge",
           "ac attached": "branchée, sans charger"}
DARK_MODE = """on run argv
	tell application "System Events" to tell appearance preferences to set dark mode to ((item 1 of argv) is "true")
end run"""


def _battery() -> dict[str, Any] | str:
    out = _run(["/usr/bin/pmset", "-g", "batt"]).stdout
    m = re.search(r"(\d+)%;\s*([^;]+)", out)
    if not m:
        return "pas de batterie"
    return {"pourcentage": int(m.group(1)), "etat": BATTERY.get(m.group(2).strip().lower(), m.group(2).strip()),
            "secteur": "AC Power" in out}


def _wifi() -> str:
    for dev in ("en0", "en1"):
        out = _run(["/usr/sbin/ipconfig", "getsummary", dev]).stdout
        if "InterfaceType : WiFi" not in out:
            continue
        if "LinkStatusActive : TRUE" not in out:
            return "non connecté"
        m = re.search(r"^\s*SSID : (.+)$", out, re.MULTILINE)
        return m.group(1).strip() if m and "redacted" not in m.group(1) else "connecté (nom du réseau masqué par macOS)"
    return "pas de Wi-Fi"


def _disk() -> dict[str, float]:
    u = shutil.disk_usage(pathlib.Path.home())
    return {"libre_go": round(u.free / 1e9, 1), "total_go": round(u.total / 1e9, 1)}


def _dark() -> bool:
    return _run(["/usr/bin/defaults", "read", "-g", "AppleInterfaceStyle"]).stdout.strip() == "Dark"


def _boot() -> str:
    m = re.search(r"sec = (\d+)", _run(["/usr/sbin/sysctl", "-n", "kern.boottime"]).stdout)
    return datetime.datetime.fromtimestamp(int(m.group(1))).strftime("%Y-%m-%d %H:%M") if m else "inconnue"


def mac_system() -> dict[str, Any]:
    parts = {"batterie": _battery, "wifi": _wifi, "disque": _disk, "mode_sombre": _dark,
             "app_au_premier_plan": lambda: _running().get("front", ""), "demarrage": _boot}
    out: dict[str, Any] = {}
    for key, fn in parts.items():
        try:
            out[key] = fn()
        except (MacError, OSError, ValueError) as e:
            out[key] = f"indisponible ({e})"[:160]
    return out


def mac_dark_mode(on: bool) -> str:
    _osa(DARK_MODE, str(_flag(on)).lower(), app="System Events")
    return "Mode sombre activé." if _flag(on) else "Mode clair activé."


# ─────────── Raccourcis ───────────
def _shortcuts() -> list[tuple[str, str]]:
    r = _run(["/usr/bin/shortcuts", "list", "--show-identifiers"], what="Raccourcis")
    if r.returncode != 0:
        raise MacError(f"Raccourcis : {r.stderr.strip()[:200]}")
    return [(m.group(1), m.group(2)) for line in r.stdout.splitlines()
            if (m := re.match(r"^(.*) \(([0-9A-Fa-f-]{36})\)$", line))]


def mac_shortcuts_list() -> list[str] | str:
    return [n.strip() for n, _ in _shortcuts()] or "Aucun raccourci."


def mac_shortcut_run(name: str, input: str = "") -> str:
    items = _shortcuts()
    q = fold(name).strip()
    hits = [x for x in items if fold(x[0]).strip() == q] or [x for x in items if q and q in fold(x[0])]
    if not hits:
        raise MacError(f"raccourci « {name} » introuvable. Existants : " + ", ".join(n.strip() for n, _ in items)[:400])
    if len(hits) > 1:
        raise MacError("plusieurs raccourcis correspondent : " + ", ".join(n.strip() for n, _ in hits)[:400])
    label, ident = hits[0][0].strip(), hits[0][1]
    with tempfile.TemporaryDirectory(prefix="jarvis-raccourci-") as d:
        out = pathlib.Path(d) / "sortie"
        cmd = ["/usr/bin/shortcuts", "run", "-o", str(out)]
        if input:
            (pathlib.Path(d) / "entree.txt").write_text(input, encoding="utf-8")
            cmd += ["-i", str(pathlib.Path(d) / "entree.txt")]
        r = _run([*cmd, "--", ident], what=f"Le raccourci « {label} »")
        if r.returncode != 0:
            raise MacError(f"le raccourci « {label} » a échoué : {r.stderr.strip()[:200]}")
        data = out.read_bytes() if out.exists() else b""
    if not data.strip():
        return f"Raccourci « {label} » exécuté."
    if b"\0" in data:
        return f"Raccourci « {label} » exécuté (résultat non textuel)."
    return f"Raccourci « {label} » exécuté. Résultat : {data.decode('utf-8', 'replace').strip()[:1500]}"


# ─────────── Rappels ───────────
REMINDER_ADD = """on run argv
	set t to item 1 of argv
	set ln to item 2 of argv
	set dueKind to "none"
	if (count of argv) > 2 then
		set dt to current date
		set day of dt to 1
		set year of dt to (item 3 of argv) as integer
		set month of dt to (item 4 of argv) as integer
		set day of dt to (item 5 of argv) as integer
		set time of dt to ((item 6 of argv) as integer) * 3600 + ((item 7 of argv) as integer) * 60
		set dueKind to item 8 of argv
	end if
	tell application "Reminders"
		if ln is "" then
			set L to default list
		else
			if not (exists list ln) then error "liste « " & ln & " » introuvable" number 1404
			set L to list ln
		end if
		if dueKind is "allday" then
			tell L to make new reminder with properties {name:t, allday due date:dt}
		else if dueKind is "time" then
			tell L to make new reminder with properties {name:t, due date:dt}
		else
			tell L to make new reminder with properties {name:t}
		end if
		return name of L
	end tell
end run"""

REMINDERS_LIST = """on pad(n)
	return text -2 thru -1 of ("0" & n)
end pad
on iso(d)
	if d is missing value then return ""
	return ((year of d) as text) & "-" & pad((month of d) as integer) & "-" & pad(day of d) & "T" & pad(hours of d) & ":" & pad(minutes of d)
end iso
on run argv
	set ln to item 1 of argv
	set US to character id 31
	set out to {}
	tell application "Reminders"
		if ln is "" then
			set ls to every list
		else
			if exists list ln then
				set ls to {list ln}
			else
				set ls to every list
			end if
		end if
		repeat with L in ls
			set lname to name of L
			set ns to name of (reminders of L whose completed is false)
			set ds to due date of (reminders of L whose completed is false)
			repeat with i from 1 to count of ns
				set end of out to (item i of ns) & US & my iso(item i of ds) & US & lname
			end repeat
		end repeat
	end tell
	set AppleScript's text item delimiters to character id 30
	return out as text
end run"""


def _parse_due(due_iso: str) -> tuple[datetime.datetime, bool]:
    s = due_iso.strip().replace("Z", "+00:00")
    try:
        d = datetime.datetime.fromisoformat(s)
    except ValueError:
        raise MacError("date invalide : format ISO attendu, ex. 2026-10-08T09:00 ou 2026-10-08.") from None
    if d.tzinfo is not None:
        d = d.astimezone().replace(tzinfo=None)
    return d, len(s) <= 10


def reminders_add(title: str, due_iso: str = "", list_name: str = "") -> str:
    t = " ".join(title.split())[:300]
    if not t:
        raise MacError("quel est le rappel ?")
    args = [t, list_name.strip()]
    when = ""
    if due_iso.strip():
        d, allday = _parse_due(due_iso)
        args += [str(d.year), str(d.month), str(d.day), str(d.hour), str(d.minute), "allday" if allday else "time"]
        when = f", pour le {d:%d/%m/%Y}" + ("" if allday else f" à {d:%H:%M}")
    ln = _osa(REMINDER_ADD, *args, app="Rappels")
    return f"Rappel « {t} » ajouté dans la liste « {ln} »{when}."


def reminders_list(list_name: str = "") -> list[dict[str, str]] | str:
    rows = [f for f in _fields(_osa(REMINDERS_LIST, list_name.strip(), app="Rappels")) if len(f) == 3]
    if not rows:
        return "Aucun rappel en cours."
    rows.sort(key=lambda f: (not f[1], f[1]))
    return [{"titre": t, "echeance": due, "liste": ln} for t, due, ln in rows[:50]]


# ─────────── Messages (L2) ───────────
CONTACT_FIND = """on run argv
	set q to item 1 of argv
	set US to character id 31
	set out to {}
	tell application "Contacts"
		repeat with p in (every person whose name contains q)
			set nm to name of p
			repeat with ph in phones of p
				set end of out to nm & US & "phone" & US & (value of ph) & US & ((label of ph) as text)
			end repeat
			repeat with em in emails of p
				set end of out to nm & US & "email" & US & (value of em) & US & ((label of em) as text)
			end repeat
		end repeat
	end tell
	set AppleScript's text item delimiters to character id 30
	return out as text
end run"""

MESSAGE_SEND = """on run argv
	set dest to item 1 of argv
	set msg to item 2 of argv
	tell application "Messages"
		set svc to 1st account whose service type = iMessage
		send msg to participant dest of svc
	end tell
end run"""


def _resolve_contact(to: str) -> tuple[str, str]:
    """Numéro, e-mail ou nom de contact -> (identifiant iMessage, libellé). Un nom doit désigner UN seul contact."""
    t = " ".join(to.split())
    if re.fullmatch(r"\+?[\d\s.\-()]{6,20}", t):
        return re.sub(r"[\s.\-()]", "", t), t
    if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", t):
        return t, t
    if len(t) < 2:
        raise MacError("destinataire manquant.")
    words = set(fold(t).split())
    people: dict[str, list[tuple[str, str, str]]] = {}
    for f in _fields(_osa(CONTACT_FIND, t, app="Contacts")):
        if len(f) == 4 and words <= set(fold(f[0]).split()):
            people.setdefault(f[0], []).append((f[1], f[2], f[3]))
    exact = {n: h for n, h in people.items() if fold(n) == fold(t)}
    people = exact or people
    if not people:
        raise MacError(f"aucun contact « {t} » avec un numéro ou un e-mail. Donnez le numéro.")
    if len(people) > 1:
        raise MacError("plusieurs contacts correspondent : " + ", ".join(sorted(people)[:6]) + ". Précisez le nom complet ou le numéro.")
    name, handles = next(iter(people.items()))
    phones = [h for h in handles if h[0] == "phone"]
    best = ([h for h in phones if re.search(r"mobile|iphone|portable", fold(h[2]))] or phones or handles)[0]
    value = re.sub(r"[\s.\-()]", "", best[1]) if best[0] == "phone" else best[1]
    return value, f"{name} ({value})"


def messages_send(to: str, text: str) -> str:
    if not text.strip():
        raise MacError("message vide.")
    handle, label = _resolve_contact(to)
    _osa(MESSAGE_SEND, handle, text, app="Messages")
    return f"Message iMessage remis à Messages pour {label}."


def message_preview(a: dict[str, Any]) -> str:
    return f"Message iMessage à {a.get('to', '')} : « {a.get('text', '')} »"


# ─────────── enregistrement ───────────
def available() -> bool:
    return sys.platform == "darwin" and bool((config.get().get("mac") or {}).get("enabled"))


def _add(name: str, description: str, level: str, fn: Callable[..., Any], props: dict[str, Any] | None = None,
         required: list[str] | None = None, **meta: Any) -> None:
    reg.register(reg.Tool(name=name, description=description, level=level, fn=fn, group="mac", available=available,
                          input_schema={"type": "object", "properties": props or {}, "required": required or []}, **meta))


def register() -> None:
    s: dict[str, Any] = {"type": "string"}
    _add("mac_apps", "Apps ouvertes et app au premier plan.", "L0", mac_apps)
    _add("mac_open_app", "Ouvre (ou met au premier plan) une app : « chrome », « musique », « whatsapp »…", "L1",
         mac_open_app, {"name": s}, ["name"])
    _add("mac_quit_app", "Ferme une app proprement (elle peut proposer d'enregistrer).", "L1", mac_quit_app,
         {"name": s}, ["name"])
    _add("mac_volume", "Volume du Mac : sans argument, lit l'état ; level 0-100 et/ou mute pour régler.", "L1", mac_volume,
         {"level": {"type": "integer", "minimum": 0, "maximum": 100}, "mute": {"type": "boolean"}})
    _add("mac_media", "Contrôle Spotify ou Musique : play, pause, toggle, next, previous, status (titre en cours).", "L1",
         mac_media, {"action": {"type": "string", "enum": list(PLAYER_COMMANDS)},
                     "app": {"type": "string", "enum": ["auto", "spotify", "music"]}}, ["action"])
    _add("mac_play", ("Lance une musique, un artiste, un album ou une playlist (Spotify par défaut, « music » pour la "
                      "bibliothèque Musique). Dit si la lecture a démarré ou si seule la recherche est ouverte."), "L1",
         mac_play, {"query": s, "app": {"type": "string", "enum": ["spotify", "music"]}}, ["query"],
         cost="1 recherche web gratuite")
    _add("mac_notify", "Affiche une notification macOS.", "L1", mac_notify, {"title": s, "text": s}, ["title", "text"])
    _add("mac_clipboard_get", "Lit le texte du presse-papiers.", "L0", mac_clipboard_get, reads_untrusted=True)
    _add("mac_clipboard_set", "Copie un texte dans le presse-papiers.", "L1", mac_clipboard_set, {"text": s}, ["text"])
    _add("mac_screen", "Regarde l'écran du Mac et répond à une question sur ce qui s'y trouve.", "L0", mac_screen,
         {"question": s}, ["question"], reads_untrusted=True, cost="1 appel modèle vision")
    _add("mac_find_files", ("Cherche des fichiers du dossier personnel (Spotlight) ; kind : pdf, image, document, "
                            "presentation, tableur, audio, video, dossier, texte."), "L0", mac_find_files,
         {"query": s, "kind": s}, ["query"])
    _add("mac_open", "Ouvre un fichier ou dossier du dossier personnel (app par défaut) ou une adresse http(s).", "L1",
         mac_open, {"target": s}, ["target"])
    _add("mac_system", "État du Mac : batterie, Wi-Fi, disque libre, mode sombre, app au premier plan, démarrage.", "L0",
         mac_system)
    _add("mac_dark_mode", "Active (on=true) ou désactive (on=false) le mode sombre.", "L1", mac_dark_mode,
         {"on": {"type": "boolean"}}, ["on"])
    _add("mac_shortcuts_list", "Liste les Raccourcis de l'utilisateur.", "L0", mac_shortcuts_list)
    # Un raccourci peut tout faire : refusé dans un tour qui a lu du contenu externe (destructive), sortie non fiable.
    _add("mac_shortcut_run", "Exécute un Raccourci EXISTANT (nom de la liste), avec un texte d'entrée facultatif ; "
         "demande l'accord.", "L2", mac_shortcut_run, {"name": s, "input": s}, ["name"], reads_untrusted=True,
         destructive=True, preview=lambda a: f"Lancer le Raccourci « {a.get('name', '')} »"
                                             + (f" avec « {a['input']} »" if a.get("input") else "") + ".")
    _add("reminders_add", "Ajoute un rappel dans l'app Rappels ; due_iso facultatif (2026-10-08T09:00, ou une date seule).",
         "L1", reminders_add, {"title": s, "due_iso": s, "list_name": s}, ["title"])
    _add("reminders_list", "Rappels non terminés (toutes les listes, ou une liste).", "L0", reminders_list, {"list_name": s})
    _add("messages_send", "ENVOIE un iMessage (numéro, e-mail ou nom de contact) après accord de l'utilisateur.", "L2",
         messages_send, {"to": s, "text": s}, ["to", "text"], preview=message_preview, daily_cap=20, reversible=False)
