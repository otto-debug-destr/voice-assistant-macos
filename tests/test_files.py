"""Outils fichiers : dossiers autorisés, chemins interdits, traversée « .. », liens, écriture dans workspace/ sans écrasement."""
from __future__ import annotations

import pathlib
from typing import Any

import pytest

from jarvis import paths
from jarvis.tools import files, registry


@pytest.fixture
def home(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    h = tmp_path / "home"
    for d in ("projets", "Documents", "Desktop", "Downloads", ".ssh"):
        (h / d).mkdir(parents=True)
    (h / "Documents" / "cours.md").write_text("# Finance\nVAN = somme des flux actualisés", encoding="utf-8")
    (h / "Documents" / ".cache").write_text("caché", encoding="utf-8")
    (h / "Documents" / "google_token.json").write_text("{}", encoding="utf-8")
    (h / "Desktop" / "liste.txt").write_text("pain, lait", encoding="utf-8")
    (h / ".ssh" / "id_rsa").write_text("CLÉ PRIVÉE", encoding="utf-8")
    (h / "secret.txt").write_text("hors des dossiers", encoding="utf-8")
    monkeypatch.setenv("HOME", str(h))
    files.register()
    return h


def test_list_allowed_and_aliases(home: pathlib.Path) -> None:
    r = files.files_list("Documents")
    assert [e["name"] for e in r["entries"]] == ["cours.md"]                     # ni fichier caché ni jeton
    assert [e["name"] for e in files.files_list("Bureau")["entries"]] == ["liste.txt"]
    assert files.files_list(str(home / "Downloads"))["entries"] == []
    assert len(files.files_list("")["folders"]) == 4                             # workspace/ pas encore créé


def test_read_text_and_truncation(home: pathlib.Path) -> None:
    r = files.file_read("~/Documents/cours.md")
    assert "VAN" in r["content"] and not r["truncated"]
    (home / "Downloads" / "long.txt").write_text("a" * 20000, encoding="utf-8")
    r = files.file_read("Téléchargements/long.txt")
    assert r["truncated"] and r["content"].endswith("[… tronqué]") and len(r["content"]) < 12100


@pytest.mark.parametrize("bad", ["~/Documents/../.ssh/id_rsa", "~/Documents/../secret.txt", "/etc/passwd", "Documents/../../..",
                                 "~/.ssh/id_rsa", "~/Documents/.cache", "~/Documents/google_token.json", "Library/Keychains"])
def test_read_refused(home: pathlib.Path, bad: str) -> None:
    with pytest.raises(PermissionError):
        files.file_read(bad)


def test_symlink_escape_refused(home: pathlib.Path) -> None:
    (home / "Documents" / "lien").symlink_to(home / ".ssh" / "id_rsa")
    with pytest.raises(PermissionError):
        files.file_read("~/Documents/lien")


def test_pdf_without_pypdf_and_binary(home: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (home / "Documents" / "td.pdf").write_bytes(b"%PDF-1.4 ...")

    def missing(name: str) -> Any:
        raise ModuleNotFoundError(name)
    monkeypatch.setattr(files.importlib, "import_module", missing)
    with pytest.raises(RuntimeError, match="pypdf"):
        files.file_read("~/Documents/td.pdf")
    (home / "Documents" / "photo.png").write_bytes(b"\x89PNG\x00\x00\x00")
    with pytest.raises(ValueError, match="binaire"):
        files.file_read("~/Documents/photo.png")
    with pytest.raises(IsADirectoryError):
        files.file_read("~/Documents")


def test_write_workspace_only_never_overwrites(home: pathlib.Path) -> None:
    a = files.file_write("plan.md", "v1")
    b = files.file_write("plan.md", "v2")
    assert a["name"] == "plan.md" and b["name"] == "plan (2).md" and b["renamed"]
    assert (paths.WORKSPACE / "plan.md").read_text(encoding="utf-8") == "v1"
    evil = files.file_write("../../.zshrc", "x")
    assert pathlib.Path(evil["written"]).parent == paths.WORKSPACE and evil["name"] == "zshrc.txt"
    assert files.file_write("notes de cours / séance 1?", "x")["name"] == "séance 1_.txt"
    assert files.file_read("workspace/plan (2).md")["content"] == "v2"
    assert not (home / ".zshrc").exists()


def test_registry_levels(home: pathlib.Path) -> None:
    t = {n: registry.get(n) for n in registry.names("files")}
    assert {n: x.level for n, x in t.items() if x} == {"files_list": "L0", "file_read": "L0", "file_write": "L1"}
    assert t["file_read"].reads_untrusted and not t["file_write"].destructive  # type: ignore[union-attr]
