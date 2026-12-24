"""Migration v2 -> v3 de la mémoire : faux state.json et faux Profil.md, idempotente, sans perte."""
from __future__ import annotations

import json

import pytest

from jarvis import db
from jarvis import memory as jmemory
from jarvis.memory import facts, migrate

PROFILE_V2 = """# Profil

Préférences (modifiables à la main ; ce fichier est ajouté au prompt de Jarvis à chaque question, gardez-le court) :
- Langue : français. Jarvis vouvoie l'utilisateur et l'appelle « monsieur » avec parcimonie.

## Préférences apprises
- Réponses très courtes le matin

## Faits durables
- Alexandr est le nom de l'utilisateur (retenu le 2026-09-29)
- L'utilisateur étudie à l'ESSCA (retenu le 2026-09-30)
"""
LONG = "Demain, à Nice, ciel couvert, entre 19 et 24 °C. " * 12
STATE_V2 = {
    "cards": [], "awaiting": None, "journaled": ["2026-09-29"],
    "exchange_log": [
        {"ts": 1790719292.0, "q": "Bonjour Jarvis ça va", "a": "Très bien, monsieur."},
        {"ts": 1790719400.0, "q": "j'ai un partiel de finance lundi", "a": "Bon courage."},
        {"ts": 1790800000.0, "q": "quel temps fait-il demain à Nice ?", "a": LONG[:300]},
    ],
    "history": [{"role": "user", "content": "quel temps fait-il demain à Nice ?"}, {"role": "assistant", "content": LONG},
                {"role": "user", "content": "et après-demain ?"}, {"role": "assistant", "content": "Grand soleil."}],
    "history_ts": 1790800100.0,
}


@pytest.fixture
def v2(isolated, monkeypatch):
    monkeypatch.setattr("jarvis.paths.ROOT", isolated["tmp"])
    monkeypatch.setattr(jmemory, "_instance", None)
    isolated["cfg"]["memory"]["hybrid"] = False
    (isolated["tmp"] / "state.json").write_text(json.dumps(STATE_V2), encoding="utf-8")
    prof = isolated["notes"] / "Mémoire" / "Profil.md"
    prof.parent.mkdir()
    prof.write_text(PROFILE_V2, encoding="utf-8")
    return isolated


def test_migration_conversations_and_facts(v2):
    m = jmemory.Memory()
    rows = db.q("SELECT ts, role, content FROM conversations ORDER BY id")
    assert len(rows) == 8 and [r["role"] for r in rows[:2]] == ["user", "assistant"]
    assert rows[0]["ts"] == 1790719292.0 and rows[0]["content"] == "Bonjour Jarvis ça va"
    weather = [i for i, r in enumerate(rows) if r["content"] == "quel temps fait-il demain à Nice ?"]
    assert len(weather) == 1 and rows[weather[0] + 1]["content"] == LONG                 # texte complet, pas la version tronquée
    assert rows[-2]["content"] == "et après-demain ?" and rows[-2]["ts"] < 1790800100.0
    got = {(r["text"], r["status"], r["source"]) for r in facts.active()}
    assert got == {("Alexandr est le nom de l'utilisateur", "confirmed", "v2"), ("L'utilisateur étudie à l'ESSCA", "confirmed", "v2")}
    assert facts.day(facts.active()[0]["ts"]) == "2026-09-29"
    prof = (v2["notes"] / "Mémoire" / "Profil.md").read_text(encoding="utf-8")
    assert "Faits durables" not in prof and "Réponses très courtes le matin" in prof and "Langue : français" in prof
    assert (v2["notes"] / "Mémoire" / "Profil.md.bak-v2").read_text(encoding="utf-8") == PROFILE_V2
    faits = (v2["notes"] / "Mémoire" / "Faits.md").read_text(encoding="utf-8")
    assert "- Alexandr est le nom de l'utilisateur (retenu le 2026-09-29)" in faits
    assert "Réponses très courtes le matin" in m.profile_text() and "étudie à l'ESSCA" in m.profile_text()
    assert db.kv_get("memory.journal:2026-09-29") == "v2"
    assert json.loads(db.kv_get(migrate.FLAG) or "{}") == {"conversations": 4, "facts": 2}
    assert json.loads((v2["tmp"] / "state.json").read_text(encoding="utf-8")) == STATE_V2       # jamais modifié
    assert [r["user"] for r in m.recall_conversations("partiel de finance")] == ["j'ai un partiel de finance lundi"]


def test_migration_idempotent(v2):
    jmemory.Memory()
    assert migrate.run(v2["notes"]) is None
    db.x("DELETE FROM kv WHERE key=?", (migrate.FLAG,))                                  # drapeau perdu : rien n'est doublé
    prof = v2["notes"] / "Mémoire" / "Profil.md"
    prof.write_text(PROFILE_V2, encoding="utf-8")
    assert migrate.run(v2["notes"]) == {"conversations": 0, "facts": 0}
    assert db.one("SELECT count(*) c FROM conversations")["c"] == 8 and len(facts.active()) == 2
    assert (v2["notes"] / "Mémoire" / "Profil.md.bak-v2").read_text(encoding="utf-8") == PROFILE_V2


def test_migration_without_v2_data(isolated, monkeypatch):
    monkeypatch.setattr("jarvis.paths.ROOT", isolated["tmp"])
    isolated["cfg"]["memory"]["hybrid"] = False
    (isolated["tmp"] / "state.json").write_text("{pas du json", encoding="utf-8")
    m = jmemory.Memory()
    assert json.loads(db.kv_get(migrate.FLAG) or "{}") == {"conversations": 0, "facts": 0}
    assert (isolated["notes"] / "Mémoire" / "Profil.md").exists() and m.history() == []
