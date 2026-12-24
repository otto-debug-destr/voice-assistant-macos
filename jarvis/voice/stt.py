"""Transcription vocale LOCALE (Whisper via MLX, sur la puce Apple) et mot d'éveil « Jarvis ».

Le navigateur capte le micro, découpe la parole (VAD) et envoie chaque segment en WAV 16 kHz mono sur POST /stt.
Ici : décodage, transcription, filtre anti-hallucinations, détection du mot d'éveil N'IMPORTE OÙ dans la phrase
(quand c'est un vocatif : « Salut Jarvis, ça va ? », « Comment ça va, Jarvis ? »)."""
from __future__ import annotations

import io
import json
import re
import secrets
import threading
import time
import urllib.request
import wave
from typing import Any

import numpy as np

from jarvis import config
from jarvis.log import log
from jarvis.text import fold

MODELS = {"base": "mlx-community/whisper-base-mlx",              # mesuré sur Mac M4 : 0,45–0,66 s, petites erreurs
          "small": "mlx-community/whisper-small-mlx",            # 0,9–1,1 s, exact sur les phrases de test (défaut)
          "turbo": "mlx-community/whisper-large-v3-turbo"}     # 2,8 s, plus robuste au bruit et aux accents
MODEL: str | None = None            # None : celui de config voice.stt_model
PROMPT = "Jarvis."                  # invite initiale : aide Whisper à écrire « Jarvis » correctement

_lock = threading.Lock()            # une transcription à la fois (le GPU est partagé)
_loaded = False

# Phrases que Whisper « hallucine » sur du silence ou du bruit (sous-titres de vidéos dans ses données d'entraînement).
HALLU = re.compile(r"sous-titr|sous titr|amara\.org|merci d'avoir regard|abonnez-vous|n'oubliez pas de (vous abonner|liker)|"
                   r"thanks for watching|subtitles by|^\W*(merci|merci\.|\.+|…)\W*$|^\W*musique\W*$|radio-canada|^\W*bon appetit\W*$"
                   r"|^\W*(a+h*e+m+|hem|hum+|hm+|mh+|mmh+|euh+|heu+|bah|ben|oh+|ah+|eh+|pff+|tss+)\W*$", re.IGNORECASE)

# Mot d'éveil et ses transcriptions approximatives, en mot entier (« Jarvisland » ne compte pas).
WAKE_WORD = re.compile(r"(?<![\w'’-])(?:jarvis|jarviss|jarvisse|jarvise|jarvice|jarviz|jarvys|jarvi|djarvis|jervis|jarbis|"
                       r"charvis|garvis|jarwis)(?![\w'’-])", re.IGNORECASE)
# « J'arrive » est souvent « Jarvis » mal transcrit, mais seulement en tout début d'énoncé, seul ou suivi d'une ponctuation.
JARRIVE = re.compile(r"^\W*j['’]arrive(?=\s*(?:[,.!?:;…]|$))", re.IGNORECASE)
WORD = re.compile(r"[\w'’-]+")
FILLERS = {"ok", "okay", "hey", "he", "eh", "dis", "allo", "yo", "euh", "heu", "bah", "ben", "bon", "ah", "oh", "hep", "hello"}
GREETINGS = {"salut", "bonjour", "bonsoir", "coucou", "merci", "oui", "non", "alors", "ecoute", "dis-moi", "pardon",
             "excuse-moi", "re"}
# Devant ces mots, « Jarvis » est un complément, pas un appel (« j'en parle à Jarvis », « avec Jarvis »).
NOT_VOCATIVE = {"a", "au", "aux", "de", "du", "des", "avec", "pour", "par", "sur", "chez", "sans", "vers", "contre", "entre",
                "le", "la", "les", "un", "une", "ce", "cet", "cette", "mon", "ton", "son", "ma", "ta", "sa", "notre", "votre",
                "leur", "dans", "comme", "et", "ou", "que", "of", "the"}
PUNCT_END = re.compile(r"[\s.!?…,;:)»\"-]*")


def use_model(name: str) -> None:
    global MODEL
    MODEL = MODELS.get(name, name)


def model() -> str:
    return MODEL or MODELS.get(str((config.get().get("voice") or {}).get("stt_model", "small")), MODELS["small"])


def wav_to_array(data: bytes) -> np.ndarray:
    """WAV PCM 16 bits (mono ou stéréo, toute fréquence) -> float32 mono 16 kHz."""
    try:
        with wave.open(io.BytesIO(data)) as w:
            ch, rate, width, n = w.getnchannels(), w.getframerate(), w.getsampwidth(), w.getnframes()
            raw = w.readframes(n)
    except (wave.Error, EOFError) as e:
        raise ValueError(f"WAV invalide : {e}") from e
    if width != 2:
        raise ValueError("WAV 16 bits attendu")
    a = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    if rate != 16000 and len(a):                        # rééchantillonnage linéaire (suffisant pour la parole)
        m = int(len(a) * 16000 / rate)
        a = np.interp(np.linspace(0, len(a) - 1, m), np.arange(len(a)), a).astype(np.float32)
    return a


def array_to_wav(a: np.ndarray, rate: int = 16000) -> bytes:
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(a, -1, 1) * 32767).astype("<i2").tobytes())
    return b.getvalue()


def clean(segments: list[dict[str, Any]], text: str) -> str:
    """Retire les segments sans parole ou hallucinés, et les répétitions en boucle."""
    keep: list[str] = []
    for s in segments or [{"text": text, "no_speech_prob": 0.0, "avg_logprob": 0.0, "compression_ratio": 1.0}]:
        t = str(s.get("text", "")).strip()
        if not t or HALLU.search(fold(t)):
            continue
        if float(s.get("no_speech_prob", 0)) > 0.6 and float(s.get("avg_logprob", 0)) < -0.8:
            continue
        if float(s.get("compression_ratio", 1)) > 2.6:           # « et et et et… » : boucle de décodage
            continue
        if keep and fold(t) == fold(keep[-1]):
            continue
        keep.append(t)
    out = " ".join(keep).strip()
    return "" if HALLU.search(fold(out)) else out


def _words(s: str) -> list[str]:
    return [fold(w).strip("'’-") for w in WORD.findall(s)]


def _at_start(before: str) -> bool:
    return all(w in FILLERS or w in GREETINGS for w in _words(before))


def _vocative(text: str, m: re.Match[str]) -> bool:
    before, after = text[:m.start()], text[m.end():]
    if _at_start(before) or re.search(r"[,;:.!?…]\s*$", before):     # « Jarvis, … » · « …, Jarvis »
        return True
    if _words(before)[-1] in NOT_VOCATIVE:
        return False
    return bool(PUNCT_END.fullmatch(after) or re.match(r"\s*[,;:.!?…]", after))   # « Comment ça va Jarvis ? » · « … Jarvis, … »


# « Je suis un peu de Jarvis », « …la Jarvis ? » : un appel en fin de phrase déformé par Whisper (« à Jarvis », « avec
# Jarvis » restent des mentions).
GARBLED = {"de", "la", "le", "du", "un", "une", "des", "les", "et", "en"}


def _garbled(text: str, m: re.Match[str]) -> list[re.Match[str]]:
    before = _words(text[:m.start()])
    return [m] if before and before[-1] in GARBLED and PUNCT_END.fullmatch(text[m.end():]) else []


def _cut(text: str, m: re.Match[str]) -> str:
    """Retire le mot d'éveil en gardant une phrase propre."""
    before, after = text[:m.start()], text[m.end():]
    if _at_start(before):                                             # « Salut Jarvis, ça va ? » -> « Salut, ça va ? »
        kept = " ".join(w for w in WORD.findall(before) if fold(w).strip("'’-") not in FILLERS)
        rest = re.sub(r"^[\s,;:.!?…—-]+", "", after)
        return f"{kept}, {rest}" if kept and rest else kept or rest
    if PUNCT_END.fullmatch(after):                                    # « Comment ça va, Jarvis ? » -> « Comment ça va ? »
        term = after.strip(" ,;:—-")
        return before.rstrip(" ,;:—-") + (" " if after[:1].isspace() and term else "") + term
    b, a = before.rstrip(), after.lstrip()
    if b[-1:] in (".", "!", "?", "…"):
        return f"{b} {a.lstrip(',;: ')}"
    if b[-1:] in (",", ";", ":") and a[:1] in (",", ";", ":"):         # incise : « J'ai besoin, Jarvis, que tu… »
        return f"{b[:-1]} {a[1:].lstrip()}"
    if a[:1] in (",", ";", ":"):
        return b + a
    return f"{b.rstrip(',;:')} {a}"


def wake(text: str) -> tuple[bool, str]:
    """(« Jarvis » prononcé comme un appel, n'importe où ?, phrase sans le mot d'éveil)."""
    t = (text or "").strip()
    m = JARRIVE.match(t)
    if m:
        t, hits = t[m.end():], []
    else:
        found = list(WAKE_WORD.finditer(t))
        if not found:
            return False, text
        hits = [h for h in found if _vocative(t, h)] or _garbled(t, found[-1])
        if not hits:
            return False, text
    for h in reversed(hits):
        t = _cut(t, h)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^[\s,;:.!?…—-]+", "", t).rstrip(" ,;:—-")
    return True, t


def ready() -> bool:
    return _loaded


def warm() -> None:
    """Charge le modèle (premier appel : téléchargement depuis Hugging Face, une seule fois)."""
    t = np.linspace(0, 1, 16000, dtype=np.float32)
    transcribe(0.1 * np.sin(2 * np.pi * 220 * t).astype(np.float32))      # un vrai passage dans le modèle (le silence est court-circuité)


def transcribe(audio: bytes | np.ndarray, lang: str = "fr") -> dict[str, Any]:
    global _loaded
    a = wav_to_array(audio) if isinstance(audio, (bytes, bytearray)) else audio
    dur = len(a) / 16000
    if dur < 0.3 or float(np.abs(a).max() if len(a) else 0) < 0.003:
        return {"text": "", "ms": 0, "duration": round(dur, 2), "reason": "silence"}
    import mlx_whisper  # type: ignore[import-untyped]
    t0 = time.time()
    with _lock:
        r = mlx_whisper.transcribe(a, path_or_hf_repo=model(), language=lang, temperature=0.0, condition_on_previous_text=False,
                                   no_speech_threshold=0.6, hallucination_silence_threshold=1.0, initial_prompt=PROMPT)
        _loaded = True
    text = clean(list(r.get("segments") or []), str(r.get("text", "")))
    return {"text": text, "ms": int((time.time() - t0) * 1000), "duration": round(dur, 2)}


GROQ_STT = "https://api.groq.com/openai/v1/audio/transcriptions"


def _dist(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def suspect(text: str) -> bool:
    """« Jusri », « Jardis », « Harvis »… : un mot proche de « Jarvis » au début ou à la fin de l'énoncé, que Whisper
    local a mal écrit. Seuls ces énoncés-là sont revérifiés par Groq (le bruit de fond n'y part jamais)."""
    w = [x for x in _words(text) if x]
    edge = w[:3] + w[-2:]
    return any(4 <= len(x) <= 8 and x[0] in "jgchdz" and _dist(x, "jarvis") <= (3 if x[0] == "j" else 2) for x in edge)


def cloud(audio: bytes, filename: str = "voice.wav", ctype: str = "audio/wav", timeout: float = 60) -> str:
    """Transcription Groq (whisper-large-v3-turbo, gratuite, bien plus juste que « small ») : notes vocales Telegram, et
    vérification des demandes entendues au HUD. Lève une exception si la clé manque ou si Groq ne répond pas."""
    key = str(((config.get().get("providers") or {}).get("groq") or {}).get("api_key") or "")
    if not config.key_ok(key):
        raise RuntimeError("clé Groq absente")
    bound = "jarvis" + secrets.token_hex(8)
    parts = [(b"model", b"whisper-large-v3-turbo"), (b"language", b"fr"), (b"prompt", PROMPT.encode())]
    body = b"".join(b"--" + bound.encode() + b'\r\nContent-Disposition: form-data; name="' + k + b'"\r\n\r\n' + v + b"\r\n"
                    for k, v in parts)
    body += (b"--" + bound.encode() + b'\r\nContent-Disposition: form-data; name="file"; filename="' + filename.encode() + b'"\r\n'
             b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + audio + b"\r\n--" + bound.encode() + b"--\r\n")
    req = urllib.request.Request(GROQ_STT, data=body, headers={"Authorization": f"Bearer {key}", "User-Agent": "Jarvis/3",
                                                               "Content-Type": f"multipart/form-data; boundary={bound}"})
    # User-Agent obligatoire : Cloudflare (devant Groq) refuse « Python-urllib » (erreur 1010, HTTP 403).
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return str(json.loads(r.read()).get("text") or "").strip()


def hear(audio: bytes | np.ndarray, open_: bool = False) -> dict[str, Any]:
    """Réponse complète de POST /stt : {"text", "ms", "duration", "wake", "command"} (journalisée).
    Whisper local trie d'abord (rapide, gratuit, illimité) ; ce qui vous est adressé (« Jarvis » entendu, ou conversation
    ouverte) est retranscrit par Groq : « Lance Potify » redevient « Lance Spotify ». Groq en panne : le texte local reste."""
    r = transcribe(audio)
    woke, command = wake(r["text"])
    src = ""
    if r["text"] and (woke or open_ or suspect(r["text"])) and isinstance(audio, (bytes, bytearray)):
        t0 = time.time()
        try:
            better = clean([], cloud(bytes(audio), timeout=4))
        except Exception as e:  # noqa: BLE001 — le texte local suffit
            better, src = "", f" (Groq indisponible : {type(e).__name__})"
        if better:
            w2, c2 = wake(better)
            if woke:
                command = c2 if w2 else better
            else:
                woke, command = w2, c2 if w2 else better
            r = {**r, "text": better, "ms": int(r.get("ms") or 0) + int((time.time() - t0) * 1000)}
            src = " (Groq)"
    if r["text"]:
        log(f"   oreille : {'JARVIS' if woke else 'suite' if open_ else 'ignoré'} | {r['text'][:80]!r} ({r.get('ms')} ms){src}")
    return {**r, "wake": woke, "command": command}
