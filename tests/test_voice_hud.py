"""HUD (viewer/) : syntaxe JS, cohérence HTML/JS, et parcours réel dans Chrome sans interface face à un faux serveur
(écoute réservée à « Jarvis », fusion des fragments, interruption, libellé d'agent, carte d'accord, connecteurs)."""
from __future__ import annotations

import http.server
import json
import pathlib
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from typing import Any, ClassVar

import pytest

VIEWER = pathlib.Path(__file__).resolve().parent.parent / "viewer"
APP = (VIEWER / "app.js").read_text(encoding="utf-8")
HTML = (VIEWER / "index.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["app.js", "orb.js", "vad-worklet.js"])
def test_js_syntax(name: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node absent")
    r = subprocess.run([node, "--check", str(VIEWER / name)], capture_output=True, text=True, timeout=30, check=False)
    assert r.returncode == 0, r.stderr


def test_every_id_used_by_app_exists() -> None:
    ids = set(re.findall(r'\bid="([^"]+)"', HTML))
    dynamic = {"b-prov", "b-key", "v-prov", "v-key", "v-voice", "g-id", "g-sec", "o-id", "i-id", "i-pw", "i-cal", "t-tok", "nt", "tlist"}
    used = set(re.findall(r'\$\("([^"]+)"\)', APP)) - dynamic
    assert used <= ids, used - ids


def test_dead_features_removed() -> None:
    text = (APP + HTML).lower()
    for gone in ("retell", "k-phone", "phone_setup", "b-model", "chip-model", "hotline", "clock", "id=\"conn\"", "browserears", "speechrecognition"):
        assert gone not in text, gone


# ── faux serveur Jarvis ──
class Fake:
    posts: ClassVar[list[tuple[str, Any]]] = []
    cards: ClassVar[list[dict[str, Any]]] = []
    approvals: ClassVar[list[dict[str, Any]]] = []


STREAM_START: list[dict[str, Any]] = [{"t": "agent", "name": "web", "title": "Recherche web"}, {"t": "tool", "name": "web_search"}, {"t": "hint", "nodes": [1]}]
STREAM_END: list[dict[str, Any]] = [{"t": "delta", "x": "Voici. "}, {"t": "done", "answer": "Voici.", "agents": ["web"], "tools": ["web_search"],
                                                                     "nodes": [], "about_notes": False, "action": None, "ms_first": 1, "ms_total": 2}]


GRAPH = {"nodes": [{"id": 1, "label": "Note", "group": "a", "excerpt": "x"}, {"id": 2, "label": "Autre", "group": "b", "excerpt": "y"}],
         "links": [{"source": 1, "target": 2}]}
CONNECTORS = {
    "brain": {"configured": True, "provider": "groq", "providers": [
        {"id": "groq", "label": "Groq", "url": "https://console.groq.com/keys", "note": "rapide", "configured": True, "mask": "…abcd", "needs_key": True},
        {"id": "openrouter", "label": "OpenRouter", "url": "https://openrouter.ai/keys", "note": "", "configured": False, "mask": "", "needs_key": True},
        {"id": "ollama", "label": "Ollama", "url": "https://ollama.com", "note": "local", "configured": False, "mask": "", "needs_key": False}]},
    "voice": {"provider": "edge", "configured": False, "mask": "", "voice_id": "", "voices": {"George": "a"}, "url": "https://elevenlabs.io"},
    "google": {"configured": False, "client_id_mask": "", "secret_mask": "", "connected": False, "url": "https://x", "redirect": "http://localhost:4700/oauth/callback"},
    "outlook": {"configured": False, "client_id_mask": "", "connected": False, "url": "https://x", "redirect": "http://localhost:4700/oauth/ms_callback"},
    "icloud": {"configured": False, "apple_id": "", "mask": "", "calendar": "", "url": "https://x"},
    "telegram": {"configured": False, "mask": "", "paired": False, "url": "https://t.me/BotFather"},
}


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, directory=str(VIEWER), **kw)

    def log_message(self, *a: Any) -> None:
        pass

    def send_json(self, obj: Any) -> None:
        b = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self) -> None:
        p = self.path.split("?")[0]
        if p == "/graph-data.js":
            b = ("const GRAPH = " + json.dumps(GRAPH) + ";").encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.end_headers()
            self.wfile.write(b)
            return
        routes: dict[str, Any] = {
            "/status": {"notes": 2, "lang": "fr-FR", "greeting": "Bonjour, monsieur.", "tts": True, "brain_key": True},
            "/voice": {"stt": "local", "wake_word": True, "barge_in": True, "always_listen": False, "follow_up_s": 0, "end_silence_ms": 1100, "stt_ready": True},
            "/cards": {"cards": Fake.cards}, "/tasks": {"tasks": [], "approvals": Fake.approvals, "stopped": False},
            "/connectors": CONNECTORS, "/skills": {"pending": []},
        }
        if p in routes:
            return self.send_json(routes[p])
        super().do_GET()

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        p = self.path
        Fake.posts.append((p, json.loads(body or b"{}") if p != "/stt" else None))
        if p == "/chat_stream":
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            for ev in STREAM_START:
                self.wfile.write((json.dumps(ev) + "\n").encode())
                self.wfile.flush()
            time.sleep(0.6)                                  # délégation en cours : le HUD affiche le titre de l'agent
            for ev in STREAM_END:
                self.wfile.write((json.dumps(ev) + "\n").encode())
            return
        if p == "/approvals/decide":
            return self.send_json({"answer": "C'est envoyé, monsieur."})
        self.send_json({"ok": True})


@pytest.fixture(scope="module")
def page() -> Iterator[Any]:
    sync_api = pytest.importorskip("playwright.sync_api")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    errors: list[str] = []
    try:
        with sync_api.sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(channel="chrome", headless=True)
            except Exception as e:  # noqa: BLE001 — Chrome absent : test sauté
                pytest.skip(f"Chrome indisponible : {e}")
            pg = browser.new_page()
            pg.route(re.compile(r"https://(cdn\.jsdelivr\.net|fonts\.googleapis\.com|fonts\.gstatic\.com)/.*"), lambda r: r.abort())   # hors ligne : aucun réseau
            def console(m: Any) -> None:
                if m.type == "error" and "Failed to load resource" not in m.text:    # ressources externes bloquées : attendu
                    errors.append(m.text)
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("console", console)
            pg.goto(f"http://127.0.0.1:{srv.server_address[1]}/?mute=1")
            pg.wait_for_function("document.getElementById('status').textContent === 'EN VEILLE'")
            pg.evaluate("""() => {
              window.asked = []; window.spoken = []; window.Q = [];
              window.askReal = window.ask; window.ask = (t) => asked.push(t);
              Speaker.say = (t) => spoken.push(t);
              Ears.wanted = true;
              Ears.transcribe = async () => { await new Promise((r) => setTimeout(r, 60)); return Q.shift(); };
              window.T = {
                start() { Ears.speech = true; Ears.startAt = Date.now(); Ears.frames = []; Ears.barged = Speaker.active(); },
                end(ms) { Ears.frames = Array.from({ length: Math.ceil(ms / 20) }, () => new Float32Array(960)); Ears.endSegment(); },
                talk() { Speaker.items.push({ state: "sched", epoch: Speaker.epoch }); },
              };
              window.sleep = (ms) => new Promise((r) => setTimeout(r, ms));
            }""")
            pg.errors = errors
            yield pg
            browser.close()
    finally:
        srv.shutdown()


def reset(pg: Any) -> None:
    pg.evaluate("() => { asked.length = 0; spoken.length = 0; Q.length = 0; Ears.drop(); Ears.openUntil = 0; Ears.promptAt = 0; Speaker.items = []; }")


def test_loads_without_errors_and_is_clean(page: Any) -> None:
    assert page.errors == []
    assert page.locator("#status").inner_text() == "EN VEILLE"
    assert page.locator("#clock").count() == 0 and page.locator("#sources").count() == 0 and page.locator("#tag").count() == 0


def test_noise_and_side_talk_change_nothing(page: Any) -> None:
    reset(page)
    before = page.locator("#answer").inner_text()
    seen = page.evaluate("""async () => {
      const seen = new Set(), iv = setInterval(() => seen.add(document.getElementById("status").textContent), 20);
      Q.push({ text: "Salut, on est trois.", wake: false, command: "Salut, on est trois." });
      T.start(); await sleep(50); T.end(900); await sleep(1100); clearInterval(iv); return [...seen];
    }""")
    assert page.evaluate("asked") == [] and seen == ["EN VEILLE"]
    assert page.locator("#answer").inner_text() == before


def test_end_of_speech_waits_end_silence_ms(page: Any) -> None:
    reset(page)
    r = page.evaluate("""() => {
      const loud = () => Float32Array.from({ length: 960 }, (_, i) => 0.2 * Math.sin(i / 3)), calm = () => new Float32Array(960);
      Q.push({ text: "", wake: false, command: "" });
      Ears.floor = 0.004; Ears.speech = false; Ears.run = 0;
      for (let i = 0; i < 50; i++) Ears.frame(loud());
      const started = Ears.speech;
      for (let i = 0; i < 40; i++) Ears.frame(calm());          // 800 ms de silence : la phrase n'est pas finie
      const after800 = Ears.speech;
      for (let i = 0; i < 16; i++) Ears.frame(calm());          // 1 120 ms : fin de parole (end_silence_ms = 1100)
      return [started, after800, Ears.speech];
    }""")
    assert r == [True, True, False]


def test_fragments_after_wake_are_merged(page: Any) -> None:
    reset(page)
    page.evaluate("""async () => {
      Q.push({ text: "Jarvis, j'ai besoin", wake: true, command: "j'ai besoin" }, { text: "que tu m'aides", wake: false, command: "que tu m'aides" });
      T.start(); T.end(900);
      await sleep(400); T.start();                 // reprise de parole 0,4 s après la fin du 1er segment
      await sleep(1200); T.end(1200);
      await sleep(1200);
    }""")
    assert page.evaluate("asked") == ["j'ai besoin que tu m'aides"]


def test_wake_alone_then_open_window(page: Any) -> None:
    reset(page)
    page.evaluate("""async () => { Q.push({ text: "Jarvis.", wake: true, command: "" }); T.start(); T.end(600); await sleep(1100); }""")
    assert page.evaluate("spoken") == ["Monsieur ?"] and page.evaluate("asked") == []
    assert page.locator("#status").inner_text() == "ÉCOUTE"
    page.evaluate("""async () => { Q.push({ text: "Mets de la musique", wake: false, command: "Mets de la musique" }); T.start(); T.end(900); await sleep(1100); }""")
    assert page.evaluate("asked") == ["Mets de la musique"]


def test_only_jarvis_interrupts_while_speaking(page: Any) -> None:
    reset(page)
    page.evaluate("""async () => { T.talk(); Q.push({ text: "Il y a du bruit à côté", wake: false, command: "Il y a du bruit à côté" });
                      T.start(); T.end(900); await sleep(1100); }""")
    assert page.evaluate("Speaker.active()") and page.evaluate("asked") == []
    page.evaluate("""async () => { Q.push({ text: "Jarvis, tais-toi", wake: true, command: "tais-toi" }); T.start(); T.end(900); await sleep(300); }""")
    assert not page.evaluate("Speaker.active()") and page.evaluate("asked") == []
    page.evaluate("""async () => { T.talk(); Q.push({ text: "Jarvis, quelle heure est-il ?", wake: true, command: "quelle heure est-il ?" });
                      T.start(); T.end(900); await sleep(300); }""")
    assert not page.evaluate("Speaker.active()")
    page.wait_for_function("asked.length === 1")
    assert page.evaluate("asked") == ["quelle heure est-il ?"]


def test_own_echo_ignored(page: Any) -> None:
    reset(page)
    page.evaluate("""async () => { Speaker.said = [{ at: Date.now(), text: "Je suis Jarvis, votre assistant." }];
                      T.talk(); Q.push({ text: "Je suis Jarvis", wake: true, command: "Je suis" }); T.start(); T.end(900); await sleep(1100); }""")
    assert page.evaluate("Speaker.active()") and page.evaluate("asked") == []
    page.evaluate("() => { Speaker.said = []; }")


def test_agent_title_shown_during_delegation(page: Any) -> None:
    reset(page)
    labels = page.evaluate("""async () => {
      const seen = new Set(), iv = setInterval(() => seen.add(document.getElementById("status").textContent), 30);
      await askReal("cherche les actus d'OpenAI");
      clearInterval(iv); return [...seen, document.getElementById("status").textContent];
    }""")
    assert "RECHERCHE WEB" in labels and labels[-1] == "EN VEILLE"
    assert ("/chat_stream", {"text": "cherche les actus d'OpenAI"}) in Fake.posts


def test_approval_card_valider_posts_decision(page: Any) -> None:
    reset(page)
    Fake.cards.append({"id": 99, "title": "Accord nécessaire", "text": "Envoyer un mail à paul@example.com : Bonjour", "priority": "high",
                       "source": "approval", "silent": False, "actions": [{"approval": 7}]})
    Fake.approvals.append({"id": 7, "preview": "Envoyer un mail à paul@example.com : Bonjour"})
    page.wait_for_selector("#toast:not([hidden]) >> text=Valider", timeout=10000)
    assert "paul@example.com" in page.locator("#toast-t").inner_text()
    page.locator("#toast-b >> text=Valider").click()
    page.wait_for_function("document.getElementById('toast').hidden")
    deadline = time.time() + 5
    while time.time() < deadline and ("/approvals/decide", {"id": 7, "approve": True}) not in Fake.posts:
        time.sleep(0.1)
    assert ("/approvals/decide", {"id": 7, "approve": True}) in Fake.posts
    Fake.approvals.clear()


def test_connectors_without_phone_nor_model_choice(page: Any) -> None:
    page.evaluate("() => openConnectors()")
    page.wait_for_selector("#cmodal:not([hidden])")
    text = page.locator("#c-list").inner_text()
    assert "AUTOMATIQUE" in text and "RETELL" not in text.upper() and "TÉLÉPHONE (" not in text
    assert page.locator("#b-model").count() == 0 and page.locator("#c-tabs button").count() == 6
    page.evaluate("() => closeConnectors()")
    assert page.errors == []


def test_monsieur_never_spoken_alone(page: Any) -> None:
    """« monsieur. » envoyé seul à la voix multilingue = accent étranger (plainte du 2026-10-08)."""
    reset(page)
    chunks = page.evaluate("""() => {
      const s = new SentenceStreamer();
      for (const w of "Je ne peux pas vous ouvrir le magasin pour le moment, monsieur.".split(/(?<= )/)) s.push(w);
      s.flush(); return spoken.slice();
    }""")
    assert chunks == ["Je ne peux pas vous ouvrir le magasin pour le moment, monsieur."]


def test_speech_start_survives_syllable_gaps_and_keeps_one_second_before(page: Any) -> None:
    """Plainte du 2026-10-08 : le début des phrases (« Jarvis, … ») était coupé."""
    reset(page)
    r = page.evaluate("""() => {
      Ears.speech = false; Ears.run = 0; Ears.pre = []; Ears.floor = 0.003;
      const fr = (v) => new Float32Array(960).fill(v);
      for (let i = 0; i < 60; i++) Ears.frame(fr(0));                       // silence
      for (let i = 0; i < 24; i++) Ears.frame(fr(i % 4 === 3 ? 0 : 0.03));  // « Jar-vis, lan- » : creux toutes les 4 trames
      const out = {speech: Ears.speech, kept: Ears.frames.length};
      Ears.speech = false; Ears.frames = []; Ears.run = 0; return out;
    }""")
    assert r["speech"] is True and r["kept"] >= 50
