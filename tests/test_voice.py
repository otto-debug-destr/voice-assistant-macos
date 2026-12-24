"""Voix côté serveur : mot d'éveil n'importe où, WAV, filtre d'hallucinations, transcription (Whisper simulé), synthèse inchangée."""
from __future__ import annotations

import hashlib
import pathlib
import re
import sys
import types
from typing import Any

import numpy as np
import pytest

from jarvis import paths
from jarvis.voice import stt, tts

ROOT = pathlib.Path(__file__).resolve().parent.parent

# ── mot d'éveil : (phrase entendue, commande attendue) ──
WAKE_CASES = [
    ("Salut Jarvis, comment ça va ?", "Salut, comment ça va ?"),
    ("Comment ça va, Jarvis ?", "Comment ça va ?"),
    ("Comment ça va Jarvis ?", "Comment ça va ?"),
    ("Jarvis, mets de la musique", "mets de la musique"),
    ("Jarvis", ""),
    ("Jarvis.", ""),
    ("Jarvis ?", ""),
    ("jarvis ouvre mes mails", "ouvre mes mails"),
    ("Hey Jarvis, quoi de neuf ?", "quoi de neuf ?"),
    ("Ok Jarvis, lance la musique", "lance la musique"),
    ("Dis Jarvis, combien font 3 fois 4 ?", "combien font 3 fois 4 ?"),
    ("Dis-moi Jarvis, quelle heure est-il ?", "Dis-moi, quelle heure est-il ?"),
    ("Bonjour, Jarvis commencée.", "Bonjour, commencée."),
    ("Bonjour Jarvis", "Bonjour"),
    ("Merci beaucoup Jarvis !", "Merci beaucoup !"),
    ("Salut Jarvis comment tu vas", "Salut, comment tu vas"),
    ("Bon, Jarvis, ouvre Safari", "ouvre Safari"),
    ("J'ai besoin, Jarvis, que tu m'aides", "J'ai besoin que tu m'aides"),
    ("Il fait beau. Jarvis, ouvre Safari.", "Il fait beau. ouvre Safari."),
    ("Ça va Jarvis, et toi ?", "Ça va, et toi ?"),
    ("JARVIS : ajoute une note", "ajoute une note"),
    ("Jarvis. Quelle est la météo ?", "Quelle est la météo ?"),
    ("Jarvis, Jarvis, éteins la lumière", "éteins la lumière"),
    # variantes de transcription
    ("Djarvis, rappelle-moi demain", "rappelle-moi demain"),
    ("Jarvice, stop tout", "stop tout"),
    ("Jervis, tu m'entends ?", "tu m'entends ?"),
    ("Jarviss, quelle heure est-il ?", "quelle heure est-il ?"),
    ("Charvis, quelle heure est-il ?", "quelle heure est-il ?"),
    ("Garvis, éteins l'écran", "éteins l'écran"),
    ("Jarbis tu m'entends ?", "tu m'entends ?"),
    ("Merci Jarvice", "Merci"),
    ("J'arrive, mets de la musique", "mets de la musique"),
    ("J'arrive.", ""),
]
NOT_WAKE = [
    "J'arrive dans cinq minutes",
    "Attends, j'arrive !",
    "Ok j'arrive tout de suite",
    "J'ai vu Jarvis dans le film hier",
    "On en parle à Jarvis plus tard",
    "Je regarde Iron Man avec Jarvis",
    "Merci à Jarvis.",
    "Jarvisland est un parc",
    "Il faut que je parle à Marc",
    "Le jardin est beau",
    "Jardinier demain à 9h",
    "Arvis est une marque",
    "Travis Scott en concert",
    "Quelle heure est-il ?",
    "Salut, on est trois.",
    "Comment ça va ?",
    "",
]


@pytest.mark.parametrize(("heard", "command"), WAKE_CASES)
def test_wake_anywhere(heard: str, command: str) -> None:
    assert stt.wake(heard) == (True, command)


@pytest.mark.parametrize("heard", NOT_WAKE)
def test_no_wake(heard: str) -> None:
    woke, rest = stt.wake(heard)
    assert not woke and rest == heard


def test_wake_corpus_size() -> None:
    assert len(WAKE_CASES) + len(NOT_WAKE) >= 30


# ── audio ──
def test_wav_resample_stereo_to_16k_mono() -> None:
    a = (np.sin(np.linspace(0, 200, 48000)) * 0.3).astype(np.float32)
    stereo = np.repeat(a, 2)
    import io
    import wave
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes((stereo * 32767).astype("<i2").tobytes())
    out = stt.wav_to_array(b.getvalue())
    assert out.dtype == np.float32 and abs(len(out) - 16000) <= 2 and float(np.max(np.abs(out))) > 0.25


def test_wav_roundtrip_16k() -> None:
    a = (np.sin(np.linspace(0, 50, 8000)) * 0.5).astype(np.float32)
    out = stt.wav_to_array(stt.array_to_wav(a))
    assert len(out) == 8000 and np.allclose(out, a, atol=1e-3)


def test_wav_rejects_bad_input() -> None:
    import io
    import wave
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(1)
        w.setframerate(16000)
        w.writeframes(b"\x80" * 100)
    with pytest.raises(ValueError):
        stt.wav_to_array(b.getvalue())
    with pytest.raises(ValueError):
        stt.wav_to_array(b"RIFF pas un wav")


# ── filtre d'hallucinations ──
@pytest.mark.parametrize("text", ["Sous-titres réalisés par la communauté d'Amara.org", "Merci d'avoir regardé cette vidéo !", "Merci.",
                                  "...", "Abonnez-vous !", "Thanks for watching!", "Musique", "Euh...", "Hmm", "Ahem."])
def test_hallucinations_dropped(text: str) -> None:
    assert stt.clean([], text) == ""


def test_real_sentence_kept_and_segments_cleaned() -> None:
    assert stt.clean([], "Quel temps fait-il à Nice ?") == "Quel temps fait-il à Nice ?"
    seg = [{"text": " Bonjour", "no_speech_prob": 0.1, "avg_logprob": -0.2, "compression_ratio": 1.1},
           {"text": " et et et et et et et et", "no_speech_prob": 0.1, "avg_logprob": -0.2, "compression_ratio": 3.4},
           {"text": " bruit", "no_speech_prob": 0.9, "avg_logprob": -1.2, "compression_ratio": 1.0},
           {"text": " Bonjour", "no_speech_prob": 0.1, "avg_logprob": -0.2, "compression_ratio": 1.1}]
    assert stt.clean(seg, "") == "Bonjour"


# ── transcription (Whisper remplacé par un faux) ──
@pytest.fixture
def fake_whisper(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def transcribe(a: np.ndarray, **kw: Any) -> dict[str, Any]:
        calls.append(kw)
        return {"text": " Salut Jarvis, comment ça va ?", "segments": [
            {"text": " Salut Jarvis, comment ça va ?", "no_speech_prob": 0.05, "avg_logprob": -0.2, "compression_ratio": 1.2}]}
    monkeypatch.setitem(sys.modules, "mlx_whisper", types.SimpleNamespace(transcribe=transcribe))
    monkeypatch.setattr(stt, "MODEL", None)
    return calls


def test_silence_short_circuits_model(fake_whisper: list[dict[str, Any]]) -> None:
    r = stt.transcribe(stt.array_to_wav(np.zeros(8000, dtype=np.float32)))
    assert r["reason"] == "silence" and r["text"] == "" and not fake_whisper


def test_transcribe_keeps_jarvis_prompt_and_config_model(fake_whisper: list[dict[str, Any]], isolated: dict[str, Any]) -> None:
    isolated["cfg"]["voice"]["stt_model"] = "turbo"
    a = (np.sin(np.linspace(0, 400, 16000)) * 0.3).astype(np.float32)
    r = stt.transcribe(stt.array_to_wav(a))
    assert r["text"] == "Salut Jarvis, comment ça va ?" and r["duration"] == 1.0
    assert fake_whisper[0]["initial_prompt"] == "Jarvis." and fake_whisper[0]["path_or_hf_repo"] == stt.MODELS["turbo"]
    assert fake_whisper[0]["language"] == "fr" and stt.ready()
    stt.use_model("base")
    assert stt.model() == stt.MODELS["base"]


def test_hear_answers_stt_contract(fake_whisper: list[dict[str, Any]]) -> None:
    a = (np.sin(np.linspace(0, 400, 16000)) * 0.3).astype(np.float32)
    r = stt.hear(stt.array_to_wav(a))
    assert {"text", "ms", "duration", "wake", "command"} <= set(r)
    assert r["wake"] is True and r["command"] == "Salut, comment ça va ?"


# ── synthèse : LA VOIX NE CHANGE PAS ──
TTS_LOGIC_SHA256 = "9b57336f1e59c5d1b9c57f55c54b238080faa9e3526cc2054e370c183c6697fa"   # lignes de logique de l'ancien tts.py validé


def _logic(src: str) -> list[str]:
    """Lignes de logique : sans imports, commentaires, lignes vides ni chemins (seules différences autorisées)."""
    out = []
    for ln in src.splitlines():
        s = ln.strip()
        if not s or s.startswith("#") or re.match(r"(import |from \S+ import )", s) or re.match(r"(CACHE_DIR|PIPER_MODEL) = ", s):
            continue
        out.append(ln.rstrip())
    return out


def test_tts_is_verbatim_copy() -> None:
    new = _logic((ROOT / "jarvis/voice/tts.py").read_text(encoding="utf-8"))
    assert hashlib.sha256("\n".join(new).encode()).hexdigest() == TTS_LOGIC_SHA256
    old = ROOT / "tts.py"
    if old.exists():                                     # tant que la v2 est encore là : comparaison directe, ligne à ligne
        assert new == _logic(old.read_text(encoding="utf-8"))


def test_tts_paths_and_voice_settings() -> None:
    assert tts.CACHE_DIR == paths.TTS_CACHE
    assert tts.PIPER_MODEL == paths.VOICE_MODELS / "fr_FR-tom-medium.onnx"
    from jarvis import config
    t = config.DEFAULTS["tts"]
    assert (t["provider"], t["voice"], t["rate"], t["pitch"]) == ("edge", "fr-FR-RemyMultilingualNeural", "-6%", "-6Hz")


@pytest.fixture
def tts_sandbox(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> list[str]:
    calls: list[str] = []

    def fake(use: str, text: str, t: dict[str, Any]) -> bytes:
        calls.append(use)
        if use in ("elevenlabs", "edge"):
            raise tts.TTSError(use + " KO")
        return b"RIFF" + b"x" * 100
    monkeypatch.setattr(tts, "_generate", fake)
    monkeypatch.setattr(tts, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(tts, "piper_available", lambda: True)
    monkeypatch.setattr(tts, "_eleven_down_until", 0)
    tts._cache.clear()
    return calls


def test_tts_cascade_to_piper_not_cached_on_disk(tts_sandbox: list[str]) -> None:
    cfg = {"tts": {"provider": "elevenlabs", "elevenlabs": {"api_key": "sk_xxxxxxxxxxxxxxxxxxxx", "voice_id": "v"}, "voice": "x", "rate": "+0%", "pitch": "+0Hz"}}
    out = tts.synthesize("Bonjour monsieur, test cascade.", cfg)
    assert tts_sandbox == ["elevenlabs", "edge", "piper"] and out.startswith(b"RIFF")
    assert tts.mime(out) == "audio/wav" and tts.mime(b"ID3...") == "audio/mpeg"
    assert not tts.CACHE_DIR.exists() or not list(tts.CACHE_DIR.glob("*"))
    tts.synthesize("Autre phrase.", cfg)
    assert tts_sandbox[3:] == ["edge", "piper"]          # ElevenLabs en panne : mis de côté 10 min


def test_tts_edge_cached_on_disk(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    monkeypatch.setattr(tts, "_generate", lambda use, text, t: b"ID3" + text.encode())
    monkeypatch.setattr(tts, "CACHE_DIR", tmp_path / "cache")
    tts._cache.clear()
    cfg = {"tts": {"provider": "edge", "voice": "fr-FR-RemyMultilingualNeural", "rate": "-6%", "pitch": "-6Hz"}}
    assert tts.synthesize("  Bonjour,   monsieur. ", cfg) == b"ID3Bonjour, monsieur."
    assert len(list((tmp_path / "cache").glob("*.mp3"))) == 1
    with pytest.raises(tts.TTSError):
        tts.synthesize("Bonjour", {"tts": {"provider": "browser"}})


@pytest.mark.parametrize("heard", ["Je suis un peu de Jarvis.", "Il est qui le rend la Jarvis ?"])
def test_garbled_call_at_end_still_wakes(heard: str) -> None:
    """Plainte du 2026-10-08 : appels réels déformés par Whisper, ignorés à tort."""
    assert stt.wake(heard)[0] is True


def test_hear_rechecks_addressed_speech_with_groq(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis.voice import stt
    monkeypatch.setattr(stt, "transcribe", lambda a: {"text": "Jarvis, lance Potify.", "ms": 900, "duration": 1.5})
    monkeypatch.setattr(stt, "cloud", lambda a, timeout=0: "Jarvis, lance Spotify.")
    r = stt.hear(b"RIFFxx")
    assert r["wake"] is True and r["command"] == "lance Spotify." and r["text"] == "Jarvis, lance Spotify."


def test_hear_follow_up_uses_groq_and_background_stays_local(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis.voice import stt
    calls: list[int] = []
    monkeypatch.setattr(stt, "transcribe", lambda a: {"text": "et demain ?", "ms": 500, "duration": 1.0})
    monkeypatch.setattr(stt, "cloud", lambda a, timeout=0: calls.append(1) or "Et demain ?")
    assert stt.hear(b"RIFFxx", open_=True)["command"] == "Et demain ?" and calls == [1]
    assert stt.hear(b"RIFFxx")["wake"] is False and calls == [1]            # bruit de fond : jamais envoyé à Groq


def test_hear_keeps_local_text_when_groq_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis.voice import stt
    monkeypatch.setattr(stt, "transcribe", lambda a: {"text": "Jarvis, quelle heure ?", "ms": 500, "duration": 1.0})

    def down(a: bytes, timeout: float = 0) -> str:
        raise TimeoutError
    monkeypatch.setattr(stt, "cloud", down)
    assert stt.hear(b"RIFFxx")["command"] == "quelle heure ?"


def test_misheard_wake_word_is_verified_by_groq(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis.voice import stt
    assert stt.suspect("Jardis lance Spotify") and stt.suspect("Harvis, quelle heure ?")
    assert not stt.suspect("Je vais vous parler de la religion.") and not stt.suspect("Il a parlé à Charles")
    monkeypatch.setattr(stt, "transcribe", lambda a: {"text": "Jardis, lance Spotify.", "ms": 500, "duration": 1.0})
    monkeypatch.setattr(stt, "cloud", lambda a, timeout=0: "Jarvis, lance Spotify.")
    r = stt.hear(b"RIFFxx")
    assert r["wake"] is True and r["command"] == "lance Spotify."
    monkeypatch.setattr(stt, "cloud", lambda a, timeout=0: "J'adore ce film.")
    assert stt.hear(b"RIFFxx")["wake"] is False
