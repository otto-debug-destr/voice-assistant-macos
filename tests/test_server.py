"""Serveur HTTP du HUD, sur un port libre, avec orchestrateur, écoute, voix, mémoire et connecteurs factices."""
from __future__ import annotations

import http.client
import importlib
import json
import sys
import threading
import types
from typing import Any

import pytest

from jarvis import db
from jarvis.server import http as jhttp
from jarvis.tools import policy, registry


class FakeOrch:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def handle(self, text: str, channel: str = "desk", emit: Any = None, on_event: Any = None) -> dict[str, Any]:
        self.calls.append((text, channel))
        if text == "boum":
            raise RuntimeError("cerveau en panne")
        if on_event:
            on_event({"t": "agent", "name": "web", "title": "Recherche web"})
            on_event({"t": "tool", "name": "web_search"})
            on_event({"t": "hint", "nodes": ["n1"]})
        for x in ("Bonjour ", "monsieur."):
            if emit:
                emit(x)
        return {"answer": "Bonjour monsieur.", "agents": ["web"], "tools": ["web_search"], "nodes": ["n1"], "about_notes": False,
                "action": None, "ms_first": 5, "ms_total": 10}


class FakeMem:
    def __init__(self) -> None:
        self.remembered: list[str] = []

    def graph(self) -> dict[str, Any]:
        return {"nodes": [{"id": "n1", "label": "Nice"}], "links": []}

    def remember(self, text: str, source: str = "user") -> dict[str, Any]:
        self.remembered.append(text)
        return {"ok": True, "id": 1, "text": text}

    def reload(self) -> None:
        pass


def _module(monkeypatch: pytest.MonkeyPatch, name: str, **attrs: Any) -> types.ModuleType:
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    pkg, _, leaf = name.rpartition(".")
    monkeypatch.setitem(sys.modules, name, m)
    monkeypatch.setattr(importlib.import_module(pkg), leaf, m, raising=False)
    return m


@pytest.fixture
def srv(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    viewer = tmp_path / "viewer"
    viewer.mkdir()
    (viewer / "index.html").write_text("<h1>HUD</h1>", encoding="utf-8")
    (viewer / "app.js").write_text("console.log(1);", encoding="utf-8")
    (viewer / ".cache.js").write_text("secret", encoding="utf-8")
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("jarvis.paths.VIEWER", viewer)
    orch, mem = FakeOrch(), FakeMem()
    monkeypatch.setattr(jhttp, "_orch", orch)
    monkeypatch.setattr(jhttp, "_notes_cache", (0.0, 0))
    monkeypatch.setattr("jarvis.memory.get", lambda: mem)

    class TTSError(Exception):
        pass
    _module(monkeypatch, "jarvis.voice.stt", ready=lambda: True,
            transcribe=lambda data: {"text": "Salut Jarvis, quelle heure est-il ?", "ms": 12, "duration": 1.4},
            wake=lambda t: (True, "Salut, quelle heure est-il ?"),
            hear=lambda data, open_=False: {"text": "Salut Jarvis, quelle heure est-il ?", "ms": 12, "duration": 1.4,
                               "wake": True, "command": "Salut, quelle heure est-il ?"})
    _module(monkeypatch, "jarvis.voice.tts", TTSError=TTSError, synthesize=lambda text, cfg: b"ID3" + text.encode(),
            mime=lambda audio: "audio/mpeg")
    _module(monkeypatch, "jarvis.connectors.manage",
            status=lambda: {"brain": {"configured": True}, "google": {"configured": True, "connected": False},
                            "telegram": {"configured": False, "paired": False}},
            save=lambda name, fields: None, clear=lambda name: None, test=lambda name, fields: {"ok": True, "detail": "ok"})
    s = jhttp.make_server(0)
    th = threading.Thread(target=s.serve_forever, daemon=True)
    th.start()
    yield types.SimpleNamespace(port=s.server_address[1], orch=orch, mem=mem)
    s.shutdown()
    s.server_close()


def req(port: int, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None,
        raw: bytes | None = None) -> tuple[int, dict[str, str], bytes]:
    h = {"Host": f"127.0.0.1:{port}"}
    if method == "POST":
        h["Origin"] = f"http://127.0.0.1:{port}"
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    c.request(method, path, body=data, headers={k: v for k, v in h.items() if v})
    r = c.getresponse()
    out = (r.status, {k.lower(): v for k, v in r.getheaders()}, r.read())
    c.close()
    return out


def test_host_and_origin_checks(srv: Any) -> None:
    assert req(srv.port, "GET", "/status", headers={"Host": "evil.example:4700"})[0] == 421
    assert req(srv.port, "POST", "/chat", {"text": "x"}, headers={"Origin": ""})[0] == 403
    assert req(srv.port, "POST", "/chat", {"text": "x"}, headers={"Origin": "https://evil.example"})[0] == 403
    assert req(srv.port, "POST", "/chat", {"text": "x"}, headers={"Host": "evil.example"})[0] == 421
    assert srv.orch.calls == []


def test_cross_site_can_only_navigate(srv: Any) -> None:
    assert req(srv.port, "GET", "/app.js", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "script"})[0] == 403
    assert req(srv.port, "GET", "/status", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "document"})[0] == 403
    assert req(srv.port, "GET", "/", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "document"})[0] == 200


def test_security_headers_and_statics(srv: Any) -> None:
    code, h, body = req(srv.port, "GET", "/")
    assert code == 200 and body == b"<h1>HUD</h1>" and h["content-type"].startswith("text/html")
    assert "frame-ancestors 'none'" in h["content-security-policy"] and h["x-frame-options"] == "DENY"
    code, h, _ = req(srv.port, "GET", "/app.js")
    assert code == 200 and h["content-type"].startswith("application/javascript")
    for bad in ("/.cache.js", "/../config.json", "/%2e%2e/config.json", "/nope.html", "/app.py"):
        assert req(srv.port, "GET", bad)[0] == 404, bad
    assert req(srv.port, "POST", "/nope", {})[0] == 404


def test_chat_stream_ndjson(srv: Any) -> None:
    code, h, body = req(srv.port, "POST", "/chat_stream", {"text": "Quel temps fait-il ?"})
    assert code == 200 and h["content-type"].startswith("application/x-ndjson")
    events = [json.loads(line) for line in body.decode().splitlines() if line.strip()]
    assert [e["t"] for e in events] == ["agent", "tool", "hint", "delta", "delta", "done"]
    assert events[0] == {"t": "agent", "name": "web", "title": "Recherche web"}
    assert "".join(e["x"] for e in events if e["t"] == "delta") == "Bonjour monsieur."
    done = events[-1]
    assert done["answer"] == "Bonjour monsieur." and done["agents"] == ["web"] and done["ms_total"] == 10
    assert srv.orch.calls == [("Quel temps fait-il ?", "desk")]


def test_chat_stream_error_is_reported(srv: Any) -> None:
    events = [json.loads(x) for x in req(srv.port, "POST", "/chat_stream", {"text": "boum"})[2].decode().splitlines()]
    assert events[-1]["t"] == "done" and events[-1]["error"] == "RuntimeError" and "cerveau en panne" in events[-1]["answer"]


def test_stt_wake_and_command(srv: Any) -> None:
    wav = b"RIFF" + b"\0" * 100
    code, _, body = req(srv.port, "POST", "/stt", raw=wav, headers={"Content-Type": "audio/wav"})
    r = json.loads(body)
    assert code == 200 and r["wake"] is True and r["command"] == "Salut, quelle heure est-il ?" and r["ms"] == 12
    assert req(srv.port, "POST", "/stt", raw=b"NOPE" + b"\0" * 100)[0] == 400
    assert req(srv.port, "POST", "/stt", raw=b"RIFF")[0] == 413


def test_tts_graph_and_status(srv: Any) -> None:
    code, h, body = req(srv.port, "POST", "/tts", {"text": "bonjour"})
    assert code == 200 and body == b"ID3bonjour" and h["content-type"] == "audio/mpeg"
    code, h, body = req(srv.port, "GET", "/graph-data.js")
    js = body.decode()
    assert code == 200 and js.startswith("const GRAPH = ") and js.rstrip().endswith(";")
    assert json.loads(js[len("const GRAPH = "):].rstrip().rstrip(";"))["nodes"][0]["id"] == "n1"
    st = json.loads(req(srv.port, "GET", "/status")[2])
    assert st["chip"] == "AUTO" and st["notes"] == 1 and "model" not in st and st["brain_key"] is True
    assert st["google_configured"] is True and st["google_connected"] is False and st["telegram"] is False
    v = json.loads(req(srv.port, "GET", "/voice")[2])
    assert v["stt_ready"] is True and v["tts"] == "edge" and v["wake_word"] is True


def test_remember_and_connectors(srv: Any) -> None:
    r = json.loads(req(srv.port, "POST", "/remember", {"text": "Mon train part à 7 h"})[2])
    assert r["action"] == "remember" and srv.mem.remembered == ["Mon train part à 7 h"]
    assert json.loads(req(srv.port, "GET", "/connectors")[2])["google"]["configured"] is True
    assert json.loads(req(srv.port, "POST", "/connectors/test", {"name": "groq"})[2])["ok"] is True
    pair = json.loads(req(srv.port, "POST", "/connectors/pair", {})[2])
    assert pair["ok"] is False and "jeton" in pair["detail"]


def test_tasks_and_stop(srv: Any) -> None:
    tid = json.loads(req(srv.port, "POST", "/tasks/new", {"goal": "Résumer mes notes"})[2])["task_id"]
    d = json.loads(req(srv.port, "GET", "/tasks")[2])
    assert d["tasks"][0]["id"] == tid and d["stopped"] is False
    assert json.loads(req(srv.port, "GET", f"/tasks/{tid}")[2])["task"]["goal"] == "Résumer mes notes"
    assert json.loads(req(srv.port, "POST", "/stop_all", {})[2]) == {"frozen": 0} and policy.stopped()
    assert json.loads(req(srv.port, "POST", "/resume_all", {})[2]) == {"ok": True} and not policy.stopped()
    assert json.loads(req(srv.port, "POST", "/tasks/cancel", {"id": tid})[2])["ok"] is True
    assert req(srv.port, "POST", "/tasks/new", {"goal": " "})[0] == 400


def test_approval_decided_from_hud_runs_once(srv: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis.daemon import approvals
    sent: list[str] = []
    registry.register(registry.Tool("envoyer", "envoie", {"type": "object", "properties": {"to": {"type": "string"}}}, "L2",
                                    lambda to: sent.append(to) or "envoyé", preview=lambda a: f"Mail à {a['to']}"))
    aid = approvals.ask("envoyer", {"to": "prof@ecole.fr"})
    r = json.loads(req(srv.port, "POST", "/approvals/decide", {"id": aid, "approve": True})[2])
    assert "C'est fait" in r["answer"] and sent == ["prof@ecole.fr"]
    r = json.loads(req(srv.port, "POST", "/approvals/decide", {"id": aid, "approve": True})[2])
    assert "déjà traitée" in r["answer"] and sent == ["prof@ecole.fr"]
    assert db.one("SELECT status FROM approvals WHERE id=?", (aid,))["status"] == "used"


# ─────────── démarrage ───────────
def test_second_instance_stops_before_starting_anything(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    from jarvis import app, config
    monkeypatch.setattr(config, "load", config.get)
    started: list[str] = []
    monkeypatch.setattr("jarvis.tools.load_all", lambda: started.append("outils") or [])
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        assert app.main(busy.getsockname()[1]) == 1
    assert started == []


def test_entry_point_and_launch_agent() -> None:
    import install
    from jarvis import __main__ as entry
    assert entry.main(["inconnu"]) == 2
    p = install.plist()
    assert p["ProgramArguments"] == [str(install.ROOT / ".venv/bin/python"), "-m", "jarvis"]
    assert p["WorkingDirectory"] == str(install.ROOT) and p["Label"] == "com.jarvis.agent"
    assert p["KeepAlive"] == {"SuccessfulExit": False, "Crashed": True}
    assert str(p["StandardOutPath"]).endswith("Library/Logs/jarvis/jarvis.log")
