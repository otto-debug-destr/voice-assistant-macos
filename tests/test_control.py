"""Pilotage de l'écran (navigateur ouvert + apps) : osascript simulé, aucune action réelle."""
from __future__ import annotations

import json
import pathlib
from typing import Any

import pytest

from jarvis.tools import control, mac


class Osa:
    """Faux osascript : enregistre (script, args) et répond selon le contenu du script."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.label = "Boîte de réception"
        self.js_off = False

    def __call__(self, script: str, *args: object, app: str = "", js: bool = False, timeout: float = 0) -> str:
        self.calls.append((script, args))
        if script == control.FRONT_JS:
            return json.dumps({"front": "Safari", "running": ["Finder", "Safari", "Google Chrome"]})
        if script in control.EXEC.values():
            if self.js_off:
                raise mac.MacError("Safari : You must enable 'Allow JavaScript from Apple Events' in the Develop menu")
            code = str(args[0])
            if "label: label(e), kind: kind(e)" in code:
                return json.dumps({"label": self.label, "kind": "bouton"})
            if "elements: out" in code:
                return json.dumps({"title": "Gmail", "url": "https://mail.google.com", "text": "Boîte",
                                   "elements": [[1, "ligne", "Paul — Dîner jeudi"], [2, "bouton", "Envoyer"]]})
            return json.dumps({"ok": True, "title": "Gmail", "url": "https://mail.google.com"})
        if "UI_READ" in script or "KEEP" in script:
            return json.dumps({"app": "Notes", "window": "Notes", "elements": [["1.2", "bouton", "Nouvelle note"]]})
        if "label: nm(el)" in script:
            return json.dumps({"label": self.label, "role": "AXButton", "app": "Notes"})
        return "ok"


@pytest.fixture
def osa(monkeypatch: pytest.MonkeyPatch) -> Osa:
    o = Osa()
    monkeypatch.setattr(mac, "_osa", o)
    monkeypatch.setattr(control, "SETTLE_S", 0)
    monkeypatch.setattr(mac, "installed_apps", lambda: {a: pathlib.Path(f"/Applications/{a}.app") for a in ("Notes", "Safari")})
    return o


def test_front_browser_is_used_and_page_read_numbers_elements(osa: Osa) -> None:
    r = control.page_read()
    assert r["navigateur"] == "Safari" and r["elements"] == ["[1] ligne « Paul — Dîner jeudi »", "[2] bouton « Envoyer »"]
    assert osa.calls[1][0] == control.EXEC["Safari"]


def test_page_click_checks_label_before_clicking(osa: Osa) -> None:
    assert control.page_click("1", "Boîte de réception")["fait"] == "clic sur « Boîte de réception »"
    osa.label = "Supprimer le compte"
    n = len(osa.calls)
    with pytest.raises(mac.MacError, match="l'élément a changé"):
        control.page_click("1", "Boîte de réception")
    assert not any("e.click()" in str(a[0]) for _, a in osa.calls[n:] if a)


def test_injected_values_are_json_literals_never_raw(osa: Osa) -> None:
    control.page_type("3", "a'); alert(1); ('", label="Boîte", submit=True)
    code = str(osa.calls[-2][1][0])
    assert json.dumps("a'); alert(1); ('") in code and "})(\"3\", " in code


def test_js_disabled_gives_the_exact_setting(osa: Osa) -> None:
    osa.js_off = True
    with pytest.raises(mac.MacError, match="Autoriser le JavaScript depuis les Apple Events"):
        control.page_read()


def test_page_open_rejects_non_web_urls(osa: Osa, monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[list[str]] = []
    monkeypatch.setattr(mac, "_run", lambda cmd, *a, **k: runs.append(cmd) or type("R", (), {"returncode": 0})())
    monkeypatch.setattr(control.time, "sleep", lambda s: None)
    assert control.page_open("mail.google.com")["url"] == "https://mail.google.com"
    assert runs[-1] == ["/usr/bin/open", "-a", "Safari", "https://mail.google.com"]
    for bad in ("javascript:alert(1)", "file:///etc/passwd"):
        with pytest.raises(mac.MacError):
            control.page_open(bad)


def test_ui_tools_target_app_and_guards(osa: Osa, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mac, "_run", lambda cmd, *a, **k: type("R", (), {"returncode": 0})())
    monkeypatch.setattr(control.time, "sleep", lambda s: None)
    assert control.ui_read("notes")["elements"] == ["[1.2] bouton « Nouvelle note »"]
    assert osa.calls[-1][1][0] == "Notes"
    with pytest.raises(mac.MacError):
        control.ui_key("cmd+n; do shell script")
    for keys in ("cmd+delete", "cmd+shift+backspace", "cmd+option+escape", "ctrl+cmd+q", "cmd+shift+q"):
        assert control.forbidden_keys(keys), keys
    assert not control.forbidden_keys("cmd+n") and not control.forbidden_keys("enter")


@pytest.mark.parametrize("app", ["Terminal", "System Settings", "Passwords"])
def test_sensitive_apps_are_off_limits(osa: Osa, monkeypatch: pytest.MonkeyPatch, app: str) -> None:
    monkeypatch.setattr(mac, "installed_apps", lambda: {app: pathlib.Path(f"/Applications/{app}.app")})
    with pytest.raises(mac.MacError, match="par sécurité"):
        control.ui_type("rm -rf ~", app=app)


def test_every_screen_action_needs_approval_with_exact_preview(osa: Osa) -> None:
    from jarvis.tools import policy, registry
    control.register()
    for name in ("page_click", "page_type", "ui_click", "ui_type", "ui_key", "ui_menu"):
        assert registry.get(name).level == "L2", name
    for name in ("page_read", "page_tabs", "ui_read"):
        assert registry.get(name).level == "L0", name
    args = {"target": "2", "label": "Envoyer"}
    assert policy.check("page_click", args, {}).verdict == "approve"
    assert registry.get("page_click").preview(args) == "⚠ ACTION ENGAGEANTE. Cliquer sur « Envoyer » dans la page ouverte du navigateur."
    assert policy.check("page_click", {"target": "4", "label": "Payer maintenant"}, {}).verdict == "refuse"


@pytest.mark.parametrize("heard,app", [("katgpt", "ChatGPT"), ("4jpt", "ChatGPT"), ("tchat gpt", "ChatGPT"),
                                       ("spotifaille", "Spotify"), ("feissetime", "FaceTime"), ("ouatsape", "WhatsApp"),
                                       ("la galerie", "Photos")])
def test_app_names_understood_by_ear(monkeypatch: pytest.MonkeyPatch, heard: str, app: str) -> None:
    monkeypatch.setattr(mac, "installed_apps", lambda: {a: pathlib.Path(f"/Applications/{a}.app") for a in
                        ("ChatGPT", "Spotify", "FaceTime", "WhatsApp", "Assistant", "Photos", "Google Chrome", "Calendar",
                         "Mail", "Podcasts", "Contacts")})
    assert mac.resolve_app(heard)[0] == app


@pytest.mark.parametrize("heard", ["gmail", "youtube", "ça"])
def test_sites_and_vague_words_are_not_apps(monkeypatch: pytest.MonkeyPatch, heard: str) -> None:
    monkeypatch.setattr(mac, "installed_apps", lambda: {a: pathlib.Path(f"/Applications/{a}.app") for a in ("Mail", "Calendar")})
    with pytest.raises(mac.MacError):
        mac.resolve_app(heard)


def test_permissions_report(osa: Osa) -> None:
    r = control.permissions()
    assert r["system_events"] == "ok" and r["accessibilite"] == "ok" and r["Safari"] == "ok" and r["Google Chrome"] == "ok"


@pytest.mark.parametrize("text", ["quels onglets sont ouverts dans mon navigateur ?", "lis-moi le titre de la page ouverte dans Safari",
                                  "Bonjour. Clique sur le premier mail"])
def test_screen_questions_force_delegation(text: str) -> None:
    from jarvis.agents import commands, orchestrator
    from jarvis.text import fold
    said = fold(commands.normalize(text))
    assert orchestrator.SCREEN.search(said) or orchestrator.ACTION.search(said)
