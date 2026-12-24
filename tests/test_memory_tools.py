"""Outils du groupe « memory » : enregistrement, niveaux, politique, exécution."""
from __future__ import annotations

import datetime
import shutil

import pytest

from jarvis import db
from jarvis import memory as jmemory
from jarvis.tools import memory_tools, policy, registry

from tests.test_memory import FIXTURES, turn

NAMES = {"memory_search": "L0", "memory_remember": "L1", "memory_forget": "L1", "memory_profile": "L0",
         "conversation_recall": "L0", "note_read": "L0", "note_write": "L1"}


@pytest.fixture
def tools(isolated, monkeypatch):
    shutil.copytree(FIXTURES / "notes", isolated["notes"], dirs_exist_ok=True)
    monkeypatch.setattr("jarvis.paths.ROOT", isolated["tmp"])
    monkeypatch.setattr(jmemory, "_instance", None)
    isolated["cfg"]["memory"]["hybrid"] = False
    memory_tools.register()
    yield isolated
    jmemory.get().wait()


def run(name: str, **args: object) -> object:
    assert policy.check(name, args, {}).verdict == "allow"
    t = registry.get(name)
    assert t is not None
    return t.fn(**args)


def test_registered_levels_and_schemas(tools):
    assert set(registry.names("memory")) == set(NAMES)
    for name, level in NAMES.items():
        t = registry.get(name)
        assert t is not None and t.level == level and t.input_schema["type"] == "object"
    assert registry.get("memory_forget").destructive                       # type: ignore[union-attr]
    assert len(registry.openai_tools(list(NAMES))) == 7
    assert registry.get("conversation_recall").input_schema["required"] == ["query"]   # type: ignore[union-attr]


def test_tools_end_to_end(tools):
    assert run("memory_remember", text="je suis en M1 à l'ESSCA")["ok"]
    assert "L'utilisateur est en M1 à l'ESSCA" in run("memory_profile")
    found = run("memory_search", query="Camille congés")
    assert isinstance(found, list) and found[0]["title"] == "Camille Design" and set(found[0]) == {"id", "kind", "title", "date", "text"}
    assert run("memory_search", query="président des États-Unis") == "Aucun souvenir pertinent."
    w = run("note_write", title="Courses", text="Acheter du pain complet")
    assert w["path"] == "captures/Courses.md"
    assert run("note_read", ref="Courses")["text"].strip().endswith("Acheter du pain complet")
    assert run("memory_forget", query="le pain complet")["removed"] == ["note : captures/Courses.md"]
    yesterday = datetime.datetime.combine(datetime.date.today() - datetime.timedelta(days=1), datetime.time(15)).timestamp()
    turn(yesterday, "mon oral de finance est jeudi prochain", "Bon courage.")
    jmemory.get().reload()
    r = run("conversation_recall", query="qu'est-ce que je t'ai dit hier sur l'oral de finance", days=0)
    assert isinstance(r, list) and r[0]["utilisateur"] == "mon oral de finance est jeudi prochain" and r[0]["date"].endswith("15:00")
    assert run("conversation_recall", query="oral de finance", days=0)[0]["jarvis"] == "Bon courage."
    assert run("conversation_recall", query="vacances au ski") == "Aucun échange correspondant."
    assert db.one("SELECT count(*) c FROM facts WHERE status='confirmed'")["c"] == 1


def test_forget_refused_after_untrusted_read(tools):
    assert policy.check("memory_forget", {"query": "x"}, {"read_untrusted": True}).verdict == "refuse"
