"""Jarvis sur serveur Linux : secrets en fichier 0600, notes vocales Telegram transcrites par Groq."""
from __future__ import annotations

import json
import os
import pathlib
from typing import Any

import pytest

from jarvis import secrets


def test_file_secrets_are_private(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pathlib.Path, "home", lambda: tmp_path)
    f = secrets._File()
    f.set("groq", "gsk_test")
    assert f.get("groq") == "gsk_test" and oct(os.stat(f.p).st_mode & 0o777) == "0o600"
    f.delete("groq")
    assert f.get("groq") is None


def test_groq_transcription_sends_ogg(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis import config
    from jarvis.channels import telegram
    cfg = config.get()
    cfg["providers"]["groq"]["api_key"] = "gsk_test"
    sent: dict[str, Any] = {}

    class R:
        def __enter__(self) -> R:
            return self

        def __exit__(self, *a: object) -> None:
            pass

        def read(self) -> bytes:
            return json.dumps({"text": " Jarvis, quelle heure est-il ? "}).encode()

    def fake(req: Any, timeout: float = 0) -> R:
        sent["url"], sent["body"], sent["auth"] = req.full_url, req.data, req.headers["Authorization"]
        sent["ua"] = req.get_header("User-agent")
        return R()

    from jarvis.voice import stt
    monkeypatch.setattr(stt.urllib.request, "urlopen", fake)
    assert telegram._groq_transcribe(b"OggS-audio") == "Jarvis, quelle heure est-il ?"
    assert sent["url"] == stt.GROQ_STT and sent["auth"] == "Bearer gsk_test" and sent["ua"] == "Jarvis/3"
    assert b"whisper-large-v3-turbo" in sent["body"] and b"OggS-audio" in sent["body"] and b'name="language"' in sent["body"]
