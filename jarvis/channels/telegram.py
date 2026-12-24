"""Telegram : bot en long polling (aucun tunnel). Inactif sans jeton.

Appairage par code aléatoire (10 min, message entier, usage unique, invalidé après 5 erreurs) ; seul le chat appairé est
servi. Texte → orchestrateur ; note vocale → transcription locale (Whisper) ; boutons Valider/Refuser → approvals.decide ;
chaque carte n'est poussée qu'UNE fois (db.mark_pushed)."""
from __future__ import annotations

import hmac
import json
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.request
from typing import Any

from jarvis import config, db
from jarvis.log import log

API = "https://api.telegram.org"
MAX_TEXT = 4000

_pair: dict[str, Any] | None = None
_lock = threading.Lock()
_thread: threading.Thread | None = None
_halt = threading.Event()
_orch: Any = None


def token() -> str:
    return str((config.get().get("telegram") or {}).get("token") or "")


def configured() -> bool:
    return config.key_ok(token())


def paired_chat() -> int | None:
    v = (config.get().get("telegram") or {}).get("chat_id")
    return int(v) if v else None


def call(method: str, data: dict[str, Any] | None = None, timeout: float = 40) -> dict[str, Any]:
    req = urllib.request.Request(f"{API}/bot{token()}/{method}", json.dumps(data or {}).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        out: dict[str, Any] = json.load(r)
        return out


def send(chat: int, text: str, markup: dict[str, Any] | None = None, reply_to: int | None = None) -> None:
    data: dict[str, Any] = {"chat_id": chat, "text": text[:MAX_TEXT] or "…"}
    if markup is not None:
        data["reply_markup"] = markup
    if reply_to is not None:
        data["reply_to_message_id"] = reply_to
    call("sendMessage", data)


# ─────────── appairage ───────────
def mint_pair_code() -> str:
    global _pair
    code = "".join(secrets.choice("0123456789") for _ in range(8))
    with _lock:
        _pair = {"code": code, "expires": time.time() + 600, "fails": 0}
    return code


def _try_pair(chat: int, text: str) -> bool:
    global _pair
    with _lock:
        p = _pair
        if not p or p["expires"] < time.time():
            return False
        if hmac.compare_digest(text.strip().encode(), str(p["code"]).encode()):
            _pair = None                                   # usage unique
        else:
            p["fails"] += 1
            if p["fails"] >= 5:
                _pair = None
            return False
    cfg = config.get()
    cfg.setdefault("telegram", {})["chat_id"] = chat
    config.save(cfg)
    db.audit("user", "telegram_paired", detail=f"chat {chat}")
    return True


# ─────────── envoi des cartes ───────────
def push_card(card: dict[str, Any]) -> bool:
    """UN seul envoi par carte (réservation atomique en base). Une carte d'accord porte les boutons Valider / Refuser."""
    chat = paired_chat()
    if not (configured() and chat) or not db.mark_pushed(int(card["id"])):
        return False
    acts = [a for a in card.get("actions") or [] if isinstance(a, dict)]
    aid = next((a.get("approval") for a in acts if a.get("approval")), None)
    rid = next((a.get("done_reminder") for a in acts if a.get("done_reminder")), None)
    markup = ({"inline_keyboard": [[{"text": "Valider", "callback_data": f"ap:{aid}:y"},
                                    {"text": "Refuser", "callback_data": f"ap:{aid}:n"}]]} if aid
              else {"inline_keyboard": [[{"text": "✅ C'est fait", "callback_data": f"rm:{int(rid)}:done"}]]} if rid else None)
    send(chat, f"{card['title']} — {card['text']}", markup)
    return True


# ─────────── réception ───────────
def _orchestrator() -> Any:
    global _orch
    if _orch is None:
        from jarvis.agents import Orchestrator
        _orch = Orchestrator()
    return _orch


def on_update(u: dict[str, Any]) -> None:
    if u.get("callback_query"):
        return on_callback(u["callback_query"])
    m = u.get("message")
    if not m:
        return
    chat = int(m["chat"]["id"])
    text = str(m.get("text") or "")
    if chat != paired_chat():
        # Inconnu : une seule réponse, rien d'autre (pas de transcription ni de modèle gratuits pour un inconnu).
        send(chat, "Appairé." if text and _try_pair(chat, text) else "Ce bot est privé.")
        return
    if m.get("voice"):
        try:
            text = transcribe(str(m["voice"]["file_id"]))
        except Exception as e:  # noqa: BLE001
            send(chat, f"Transcription impossible : {e}")
            return
    if not text.strip():
        return
    try:
        reply = str(_orchestrator().handle(text, "telegram").get("answer") or "…")
    except Exception as e:  # noqa: BLE001
        log("telegram : erreur de traitement", type(e).__name__, str(e)[:120])
        reply = f"Erreur : {e}"
    reply = sir(reply)
    if m.get("voice"):                                   # question vocale -> réponse vocale SEULE (demande de l'utilisateur)
        try:
            return send_voice(chat, reply)
        except Exception as e:  # noqa: BLE001 — voix indisponible : le texte part à la place
            log("telegram : réponse vocale impossible", type(e).__name__, str(e)[:120])
    send(chat, reply)


def sir(reply: str) -> str:
    """Chaque réponse finit par « monsieur » (demande de l'utilisateur), sauf si elle le contient déjà à la fin."""
    r = reply.rstrip()
    if not r or "monsieur" in r[-40:].lower():
        return r
    if "\n" in r[-60:]:                                  # liste à puces : « Monsieur. » sur sa propre ligne
        return f"{r}\n\nMonsieur."
    m = re.match(r"(.*?)(\s*[.!?…]+)?$", r, re.S)
    body, tail = (m.group(1), m.group(2) or ".") if m else (r, ".")
    return f"{body}, monsieur{tail}"


def send_voice(chat: int, text: str) -> None:
    """Synthèse (voix inchangée de tts.py) -> OGG/Opus (format des notes vocales Telegram) -> sendVoice."""
    from jarvis.voice import tts
    for attempt in range(4):  # Edge coupe ~1 requête sur 3 depuis le serveur : on réessaie, même voix
        try:
            mp3 = tts.synthesize(text, config.get())
            break
        except Exception:  # noqa: BLE001
            if attempt == 3:
                raise
            time.sleep(1 + attempt)
    ff = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    ogg = subprocess.run([ff, "-loglevel", "error", "-i", "pipe:0", "-c:a", "libopus", "-b:a", "32k", "-f", "ogg", "pipe:1"],
                         input=mp3, capture_output=True, timeout=60).stdout
    if not ogg:
        raise RuntimeError("encodage OGG impossible (ffmpeg)")
    bound = "jarvis" + secrets.token_hex(8)
    body = (b"--" + bound.encode() + b'\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n' + str(chat).encode() +
            b"\r\n--" + bound.encode() + b'\r\nContent-Disposition: form-data; name="voice"; filename="jarvis.ogg"\r\n'
            b"Content-Type: audio/ogg\r\n\r\n" + ogg + b"\r\n--" + bound.encode() + b"--\r\n")
    req = urllib.request.Request(f"{API}/bot{token()}/sendVoice", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={bound}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        r.read()


def on_callback(cq: dict[str, Any]) -> None:
    from jarvis.daemon import approvals
    msg = cq.get("message") or {}
    chat = (msg.get("chat") or {}).get("id")
    data = str(cq.get("data") or "")
    answer = "Refusé : conversation non appairée."
    if chat is not None and int(chat) == paired_chat() and data.startswith("rm:"):
        from jarvis.agents import commands
        try:
            answer = commands.done_phrase(int(data.split(":")[1]))
        except Exception as e:  # noqa: BLE001
            answer = f"Erreur : {e}"
        try:
            call("editMessageReplyMarkup", {"chat_id": chat, "message_id": msg["message_id"], "reply_markup": {"inline_keyboard": []}})
            send(int(chat), answer, reply_to=int(msg["message_id"]))
        except Exception as e:  # noqa: BLE001
            log("telegram : mise à jour du message impossible", type(e).__name__)
    elif chat is not None and int(chat) == paired_chat() and data.startswith("ap:"):
        try:
            _, aid, yn = data.split(":")
            answer = approvals.decide(int(aid), yn == "y", "telegram")
        except Exception as e:  # noqa: BLE001
            answer = f"Erreur : {e}"
        try:
            call("editMessageReplyMarkup", {"chat_id": chat, "message_id": msg["message_id"], "reply_markup": {"inline_keyboard": []}})
            send(int(chat), answer, reply_to=int(msg["message_id"]))
        except Exception as e:  # noqa: BLE001
            log("telegram : mise à jour du message impossible", type(e).__name__)
    call("answerCallbackQuery", {"callback_query_id": cq.get("id"), "text": answer[:190]})




def _groq_transcribe(audio: bytes) -> str:
    """Serveur sans Whisper local : transcription Groq de la note vocale OGG."""
    from jarvis.voice import stt
    return stt.cloud(audio, "voice.ogg", "audio/ogg")


def transcribe(file_id: str) -> str:
    """Note vocale transcrite : sur le Mac EN LOCAL (ffmpeg -> WAV 16 kHz -> Whisper), sur un serveur par Groq."""
    import sys
    info = call("getFile", {"file_id": file_id})["result"]
    with urllib.request.urlopen(f"{API}/file/bot{token()}/{info['file_path']}", timeout=30) as r:
        audio = r.read()
    if sys.platform != "darwin":
        text = _groq_transcribe(audio)
        if not text:
            raise RuntimeError("aucune parole reconnue")
        return text
    from jarvis.voice import stt
    ff = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    wav = subprocess.run([ff, "-loglevel", "error", "-i", "pipe:0", "-ar", "16000", "-ac", "1", "-f", "wav", "pipe:1"],
                         input=audio, capture_output=True, timeout=60).stdout
    if not wav:
        raise RuntimeError("décodage audio impossible (ffmpeg)")
    text = str(stt.transcribe(wav).get("text") or "")
    if not text:
        raise RuntimeError("aucune parole reconnue")
    return text


def start() -> bool:
    """Lance la boucle de réception (idempotent). Faux si aucun jeton n'est configuré."""
    global _thread
    if not configured() or (config.get().get("telegram") or {}).get("poll", True) is False:
        return False                                      # poll=false : un autre Jarvis (le serveur) reçoit les messages
    with _lock:
        _halt.clear()                                     # une boucle encore vivante (arrêt demandé) continue simplement
        if _thread is not None and _thread.is_alive():
            return True
        _thread = threading.Thread(target=_loop, daemon=True, name="jarvis-telegram")
        _thread.start()
    return True


def stop() -> None:
    _halt.set()


def _loop() -> None:
    offset = 0
    while not _halt.is_set() and configured():
        try:
            r = call("getUpdates", {"offset": offset, "timeout": 25}, timeout=40)
            for u in r.get("result", []):
                offset = int(u["update_id"]) + 1
                try:
                    on_update(u)
                except Exception as e:  # noqa: BLE001 — un message en échec ne bloque pas les suivants
                    log("telegram : message ignoré", type(e).__name__, str(e)[:120])
        except Exception as e:  # noqa: BLE001 — réseau coupé : on réessaie
            log("telegram : réception", type(e).__name__, str(e)[:120])
            _halt.wait(5)
