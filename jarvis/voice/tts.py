# mypy: ignore-errors
"""Voix de Jarvis : synthèse neuronale côté serveur (edge-tts : voix Microsoft Edge, gratuites, sans clé).
CONFIDENTIALITÉ : chaque phrase prononcée est envoyée au service de synthèse Microsoft. Mets tts.provider à "browser" dans config.json
pour rester 100 % local (voix du navigateur, moins belles)."""
from __future__ import annotations

import asyncio
import collections
import hashlib
import threading
import time

from jarvis import paths

CACHE_DIR = paths.TTS_CACHE     # hors du dossier viewer : jamais servi ; économise le quota des voix payantes
_eleven_down_until = 0                                                # après un échec ElevenLabs (quota, clé…), on retombe sur la voix gratuite 10 min

_cache = collections.OrderedDict()   # (voix, rate, pitch, texte) -> mp3 ; garde les 80 dernières phrases (salutations instantanées)
_lock = threading.Lock()


class TTSError(Exception):
    pass


# ── voix LOCALE de secours (Piper, hors ligne, gratuite, illimitée) ──
PIPER_MODEL = paths.VOICE_MODELS / "fr_FR-tom-medium.onnx"
_piper = None
_piper_lock = threading.Lock()


def piper_available():
    return PIPER_MODEL.exists()


def _piper_wav(text):
    global _piper
    import io
    import wave
    with _piper_lock:
        if _piper is None:
            from piper import PiperVoice
            _piper = PiperVoice.load(str(PIPER_MODEL))
        b = io.BytesIO()
        with wave.open(b, "wb") as w:
            _piper.synthesize_wav(text, w)
    return b.getvalue()


def mime(audio):
    return "audio/wav" if audio[:4] == b"RIFF" else "audio/mpeg"


_patched = False


def _force_french():
    """edge-tts écrit xml:lang='en-US' dans chaque requête : une voix MULTILINGUE (Rémy) dérive alors vers l'accent anglais,
    surtout sur les mots anglais. On impose le français ."""
    global _patched
    if _patched:
        return
    import edge_tts.communicate as C
    orig = C.mkssml

    def mkssml(tc, escaped_text):
        if isinstance(escaped_text, bytes):
            escaped_text = escaped_text.decode("utf-8")
        return orig(tc, escaped_text).replace("xml:lang='en-US'", "xml:lang='fr-FR'")     # (la balise <lang> est refusée par le service)
    C.mkssml = mkssml
    _patched = True


async def _synth(text, voice, rate, pitch):
    _force_french()
    import edge_tts
    out = bytearray()
    async for chunk in edge_tts.Communicate(text, voice, rate=rate, pitch=pitch).stream():
        if chunk["type"] == "audio":
            out += chunk["data"]
    return bytes(out)


def _eleven(text, e):
    import json
    import urllib.error
    import urllib.request
    if not e.get("api_key") or str(e["api_key"]).startswith("PUT-"):
        raise TTSError("clé ElevenLabs absente : renseigne tts.elevenlabs.api_key dans config.json")
    body = {"text": text, "model_id": e.get("model", "eleven_flash_v2_5"),
            "voice_settings": {"stability": 0.5, "similarity_boost": 0.8, "style": 0.2, "use_speaker_boost": True}}
    req = urllib.request.Request(f"https://api.elevenlabs.io/v1/text-to-speech/{e.get('voice_id', 'JBFqnCBsd6RMkjVDRZzb')}?output_format=mp3_44100_128",
                                 json.dumps(body).encode(), {"xi-api-key": e["api_key"], "Content-Type": "application/json", "Accept": "audio/mpeg"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read()
    except urllib.error.HTTPError as ex:
        raise TTSError(f"ElevenLabs HTTP {ex.code}: {ex.read()[:160].decode('utf-8', 'replace')}")


def _disk_key(t, text, provider):
    v = (t.get("elevenlabs") or {}).get("voice_id") if provider == "elevenlabs" else t.get("voice")
    m = (t.get("elevenlabs") or {}).get("model") if provider == "elevenlabs" else f"{t.get('rate')}{t.get('pitch')}"
    return hashlib.sha1(f"{provider}|{v}|{m}|{text}".encode()).hexdigest()


def synthesize(text, cfg):
    """Renvoie du MP3. Ordre : cache mémoire/disque -> fournisseur choisi -> (si ElevenLabs échoue) voix gratuite Edge."""
    global _eleven_down_until
    t = cfg.get("tts") or {}
    provider = t.get("provider")
    if provider not in ("edge", "elevenlabs", "piper"):
        raise TTSError("synthèse serveur désactivée (tts.provider)")
    text = " ".join(text.split())[:600]
    if not text:
        raise TTSError("texte vide")
    use = provider
    e = t.get("elevenlabs") or {}
    if provider == "elevenlabs" and (not e.get("api_key") or str(e["api_key"]).startswith("PUT-") or time.time() < _eleven_down_until):
        use = "edge"                       # pas de clé (ou en panne) : voix gratuite, sans erreur
    key = (use, t.get("voice"), e.get("voice_id"), t.get("rate"), t.get("pitch"), text)
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    path = CACHE_DIR / (_disk_key(t, text, use) + ".mp3")
    try:
        if path.exists():
            audio = path.read_bytes()
        else:
            audio = None
    except OSError:
        audio = None
    if audio is None:
        # cascade : ElevenLabs -> Edge (Microsoft, gratuite) -> Piper (locale, hors ligne)
        order = {"elevenlabs": ["elevenlabs", "edge", "piper"], "edge": ["edge", "piper"], "piper": ["piper"]}[use]
        err = None
        for u in order:
            if u == "piper" and not piper_available():
                continue
            try:
                audio = _generate(u, text, t)
                use = u
                break
            except TTSError as e:
                err = e
                if u == "elevenlabs":
                    _eleven_down_until = time.time() + 600
                    print(f"[tts] ElevenLabs indisponible ({e}) : voix gratuite pendant 10 min")
        if audio is None:
            raise err or TTSError("aucune voix disponible")
        try:
            CACHE_DIR.mkdir(exist_ok=True)
            path = CACHE_DIR / (_disk_key(t, text, use) + ".mp3")
            if use != "piper":                  # la voix locale ne consomme aucun quota : inutile de la garder sur disque
                path.write_bytes(audio)
        except OSError:
            pass
    with _lock:
        _cache[key] = audio
        while len(_cache) > 80:
            _cache.popitem(last=False)
    return audio


def _generate(use, text, t):
    try:
        if use == "elevenlabs":
            audio = _eleven(text, t.get("elevenlabs") or {})
        elif use == "piper":
            audio = _piper_wav(text)
        else:
            audio = asyncio.run(asyncio.wait_for(_synth(text, t.get("voice", "fr-FR-RemyMultilingualNeural"), t.get("rate", "+0%"), t.get("pitch", "+0Hz")), 20))
    except TTSError:
        raise
    except Exception as e:
        raise TTSError(f"{type(e).__name__}: {e}")
    if not audio:
        raise TTSError("audio vide")
    return audio
