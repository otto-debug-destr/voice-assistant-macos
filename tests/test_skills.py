"""Outils créés par Jarvis : analyse statique, niveaux autorisés, tests et exécution au bac à sable, approbation humaine."""
from __future__ import annotations

from typing import Any

import pytest

from jarvis.tools import registry, sandbox, skills

GOOD = "def run(text=''):\n    return {'mots': len(text.split())}\n"
TESTS = ("from tool import run\n\ndef test_deux():\n    assert run(text='a b') == {'mots': 2}\n\n"
         "def test_vide():\n    assert run(text='') == {'mots': 0}\n")
needs_sandbox = pytest.mark.skipif(not sandbox.available(), reason="sandbox-exec indisponible")


@pytest.fixture(autouse=True)
def skills_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    monkeypatch.setattr("jarvis.paths.SKILLS", tmp_path / "skills")
    return tmp_path / "skills"


def test_static_check_rejects_dangerous_code() -> None:
    assert skills.static_check(GOOD) == []
    assert any("socket" in p for p in skills.static_check("import socket\ndef run(): pass"))
    assert any("eval" in p for p in skills.static_check("def run(x):\n    return eval(x)"))
    assert any("system" in p for p in skills.static_check("import os\ndef run():\n    os.system('ls')"))
    assert any("jarvis" in p for p in skills.static_check("from jarvis import db\ndef run(): pass"))
    assert "fonction run(**args) absente" in skills.static_check("x = 1")


def test_levels_and_names_are_restricted() -> None:
    with pytest.raises(skills.SkillError):
        skills.propose_skill("envoi_mail", "envoie", GOOD, TESTS, level="L2")
    with pytest.raises(skills.SkillError):
        skills.propose_skill("../evasion", "x", GOOD, TESTS)


def test_unapproved_or_failing_skill_cannot_be_activated() -> None:
    skills.propose_skill("compte_mots", "compte les mots", "import socket\n" + GOOD, TESTS)
    assert not skills.run_skill_tests("compte_mots")["ok"]
    with pytest.raises(skills.SkillError):
        skills.approve("compte_mots", "test")
    assert registry.get("compte_mots") is None
    skills.reject("compte_mots", "test")
    assert skills.pending() == []


@needs_sandbox
def test_sandbox_blocks_network_and_user_files() -> None:
    r = sandbox.run_python("import socket\nsocket.create_connection(('1.1.1.1', 80), timeout=3)")
    assert not r.ok
    r = sandbox.run_python("import pathlib\nprint(pathlib.Path.home().joinpath('.zshrc').read_text())")
    assert not r.ok
    assert sandbox.run_python("print(6 * 7)").stdout.strip() == "42"


@needs_sandbox
def test_full_cycle_in_sandbox() -> None:
    meta = skills.propose_skill("compte_mots", "compte les mots", GOOD, TESTS,
                                schema={"type": "object", "properties": {"text": {"type": "string"}}})
    assert meta["static_problems"] == []
    res = skills.run_skill_tests("compte_mots")
    assert res["ok"] and res["passed"] == 2
    assert "compte les mots" in skills.diff_for_approval("compte_mots")
    skills.approve("compte_mots", "hud")
    t = registry.get("compte_mots")
    assert t is not None and t.level == "L0" and t.group == skills.GROUP
    assert t.fn(text="un deux trois") == {"mots": 3}
    registry.clear()
    skills.register()
    assert registry.get("compte_mots") is not None and registry.get("skill_request") is not None
