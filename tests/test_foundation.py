"""Socle : config, base, registre, politique."""
from __future__ import annotations

from jarvis import config, db
from jarvis.tools import policy, registry


def test_config_defaults_free_only():
    cfg = config.get()
    for tier in cfg["tiers"].values():
        for m in tier:
            assert m.split(":", 1)[0] in ("groq", "openrouter", "ollama")
    assert cfg["tts"]["voice"] == "fr-FR-RemyMultilingualNeural"


def test_migrate_drops_legacy():
    cur = config._migrate({"legacy_api_key": "x", "telephony": {}, "providers": {"gemini": {"api_key": ""},
                           "groq": {"api_key": "k", "extra_fast": {}}}, "tiers": {"action": [], "fast": []}})
    assert "legacy_api_key" not in cur and "telephony" not in cur
    assert "gemini" not in cur["providers"] and "extra_fast" not in cur["providers"]["groq"]
    assert "tiers" not in cur


def test_cards_once():
    c = db.add_card("Titre", "Texte")
    assert db.cards_since(0)[0]["title"] == "Titre"
    assert db.mark_pushed(c["id"]) and not db.mark_pushed(c["id"])


def test_policy_levels():
    registry.register(registry.Tool("lire", "lit", {"type": "object", "properties": {}}, "L0", lambda: "ok"))
    registry.register(registry.Tool("envoyer", "envoie", {"type": "object", "properties": {"to": {"type": "string"}}}, "L2",
                                    lambda to: "ok", preview=lambda a: f"À {a['to']}"))
    assert policy.check("lire", {}, {}).verdict == "allow"
    assert policy.check("envoyer", {"to": "a@b.c"}, {}).verdict == "approve"
    assert policy.check("inconnu", {}, {}).verdict == "refuse"
    policy.stop_all("test")
    assert policy.check("lire", {}, {}).verdict == "refuse"
    policy.resume_all("test")
    assert policy.check("lire", {}, {}).verdict == "allow"


def test_openai_tools_skips_unavailable():
    registry.register(registry.Tool("a", "A", {"type": "object", "properties": {}}, "L0", lambda: 1))
    registry.register(registry.Tool("b", "B", {"type": "object", "properties": {}}, "L0", lambda: 1, available=lambda: False))
    assert [t["function"]["name"] for t in registry.openai_tools(["a", "b", "zz"])] == ["a"]


def test_db_concurrent_first_open():
    import threading
    errs = []

    def go():
        try:
            db.kv_set("k", "v")
        except Exception as e:  # noqa: BLE001
            errs.append(e)
    ts = [threading.Thread(target=go) for _ in range(12)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs
