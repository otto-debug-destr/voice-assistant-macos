"""Isolation complète des tests : Trousseau en mémoire, base SQLite temporaire, config par défaut, notes temporaires.
Aucun test ne touche aux vraies données (config.json, jarvis.db, notes/, Trousseau)."""
from __future__ import annotations

import copy
import os
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["JARVIS_TEST"] = "1"

from jarvis import config as jconfig, db, secrets  # noqa: E402
from jarvis.tools import registry  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "live: appelle un vrai service (exclu par défaut, lancer avec -m live)")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if "live" in (config.getoption("-m") or ""):
        return
    skip = pytest.mark.skip(reason="test réel : lancer avec -m live")
    for it in items:
        if "live" in it.keywords:
            it.add_marker(skip)


@pytest.fixture(autouse=True)
def isolated(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    """Chaque test : Trousseau jetable, base neuve, config par défaut pointant vers un dossier de notes temporaire."""
    secrets.use_memory()
    db.use(tmp_path / "test.db")
    notes = tmp_path / "notes"
    notes.mkdir()
    cfg = copy.deepcopy(jconfig.DEFAULTS)
    cfg["notes_dir"] = str(notes)
    cfg["providers"]["groq"]["api_key"] = "test-groq-key"
    jconfig.use(cfg)
    monkeypatch.setattr("jarvis.paths.WORKSPACE", tmp_path / "workspace")
    monkeypatch.setattr("jarvis.paths.RULES", tmp_path / "rules.yaml")
    monkeypatch.setattr("jarvis.tools.policy.RULES_PATH", tmp_path / "rules.yaml")
    monkeypatch.setattr("jarvis.secrets.TokenBox._migrate", lambda self: None)   # jamais de migration d'un vrai *_token.json
    yield {"tmp": tmp_path, "notes": notes, "cfg": cfg}
    registry.clear()


def _real_config_path() -> pathlib.Path:
    """config.json du dépôt principal, même depuis une copie de travail."""
    p = ROOT / "config.json"
    if not p.exists() and ".assistant" in ROOT.parts:
        p = ROOT.parents[2] / "config.json"
    return p


@pytest.fixture
def live_config():
    """Pour les tests @pytest.mark.live : vraie config (lecture seule) et vrai Trousseau, rétablis en mémoire ensuite."""
    secrets._backend = None  # type: ignore[attr-defined]
    os.environ.pop("JARVIS_TEST", None)
    try:
        cfg = jconfig.load(_real_config_path())
    finally:
        os.environ["JARVIS_TEST"] = "1"
    jconfig.use(cfg)
    yield cfg
    secrets.use_memory()
