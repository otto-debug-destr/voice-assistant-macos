"""Cerveau (jarvis.llm), hors ligne : un faux fournisseur compatible OpenAI (http.server local, réponses SSE)."""
from __future__ import annotations

import base64
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterator

import pytest

from jarvis import db, llm
from jarvis.llm import client, router

QWEN, OSS20, OSS120 = "groq:qwen/qwen3.8-27b", "groq:openai/gpt-oss-20b", "groq:openai/gpt-oss-120b"
OR, OLLAMA = "openrouter:or/model:free", "ollama:qwen3:8b"
USER = [{"role": "user", "content": "Bonjour"}]


def delta(**d: Any) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": d}]}


def says(*pieces: str, **kw: Any) -> dict[str, Any]:
    return {"events": [delta(content=p) for p in pieces], **kw}


def calls_tool(name: str, args: dict[str, Any], cid: str = "call_1", **kw: Any) -> dict[str, Any]:
    return {"events": [delta(tool_calls=[{"index": 0, "id": cid, "type": "function",
                                          "function": {"name": name, "arguments": json.dumps(args)}}])], **kw}


def http_error(status: int, message: str = "erreur", headers: dict[str, str] | None = None) -> dict[str, Any]:
    return {"status": status, "error": {"error": {"message": message}}, "headers": headers or {}}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server

    def setup(self) -> None:
        super().setup()
        self.server.fake.connections += 1

    def log_message(self, *a: Any) -> None:
        pass

    def _chunk(self, data: bytes) -> None:
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()

    def do_POST(self) -> None:
        fake = self.server.fake
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        fake.requests.append({"provider": self.path.split("/")[1], "path": self.path, "body": body,
                              "auth": self.headers.get("Authorization")})
        queue = fake.script.get(f"{self.path.split('/')[1]}:{body['model']}") or [says("Réponse par défaut.")]
        r = queue.pop(0) if len(queue) > 1 else queue[0]
        time.sleep(r.get("delay", 0))
        status = r.get("status", 200)
        self.send_response(status)
        for k, v in r.get("headers", {}).items():
            self.send_header(k, v)
        if status != 200:
            data = json.dumps(r.get("error", {})).encode()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        time.sleep(r.get("first_delay", 0))
        for ev in r.get("events", []):
            if ev == "ABORT":
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            self._chunk(b": keep-alive\n\n" if ev == "COMMENT" else f"data: {json.dumps(ev)}\n\n".encode())
        self._chunk(b"data: [DONE]\n\n")
        self.wfile.write(b"0\r\n\r\n")
        self.close_connection = bool(r.get("close"))      # fermeture sans prévenir le client (connexion périmée)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    fake: FakeLLM

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass                                                # client parti (délai dépassé) : sans importance


class FakeLLM:
    def __init__(self) -> None:
        self.script: dict[str, list[dict[str, Any]]] = {}
        self.requests: list[dict[str, Any]] = []
        self.connections = 0
        self.srv = _Server(("127.0.0.1", 0), _Handler)
        self.srv.fake = self
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()

    def url(self, provider: str) -> str:
        return f"http://127.0.0.1:{self.srv.server_address[1]}/{provider}/v1"

    def on(self, model: str, *replies: dict[str, Any]) -> None:
        """Réponses servies dans l'ordre à `model` (« fournisseur:nom ») ; la dernière se répète."""
        self.script.setdefault(model, []).extend(replies)

    def models(self) -> list[str]:
        return [f"{r['provider']}:{r['body']['model']}" for r in self.requests]

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def fake(isolated: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeLLM]:
    srv = FakeLLM()
    cfg = isolated["cfg"]
    cfg["providers"] = {"groq": {"base_url": srv.url("groq"), "api_key": "k-groq"},
                        "openrouter": {"base_url": srv.url("openrouter"), "api_key": "k-or"},
                        "ollama": {"base_url": srv.url("ollama"), "api_key": "ollama"}}
    cfg["tiers"] = {"fast": [QWEN, OSS20, OR], "smart": [OSS120, QWEN, OLLAMA], "vision": [QWEN, OR]}
    monkeypatch.setattr(client, "FIRST_WORD", {"fast": 0.4, "smart": 0.4, "vision": 0.4})
    router.reset()
    client.close_all()
    yield srv
    client.close_all()
    router.reset()
    srv.close()


def text_of(events: Any) -> str:
    return "".join(v for k, v in events if k == "text")


# ─────────── diffusion ───────────
def test_chat_streams_text_with_reasoning_settings(fake: FakeLLM) -> None:
    fake.on(QWEN, says("Bon", "jour", " monsieur."))
    events = list(llm.chat(USER))
    assert events == [("text", "Bonjour monsieur.")]       # Qwen : texte gardé jusqu'à la fin (brouillon sans balise ouvrante)
    req = fake.requests[0]
    assert req["path"] == "/groq/v1/chat/completions" and req["auth"] == "Bearer k-groq"
    b = req["body"]
    assert b["model"] == "qwen/qwen3.8-27b" and b["stream"] is True and b["max_tokens"] == 800
    assert b["reasoning_effort"] == "none" and "tools" not in b


def test_reasoning_by_family() -> None:
    assert client.reasoning("groq", "openai/gpt-oss-120b", "smart") == {"reasoning_effort": "low"}
    assert client.reasoning("groq", "qwen/qwen3.8-27b", "fast") == {"reasoning_effort": "none"}
    assert client.reasoning("ollama", "qwen3:8b", "smart") == {"reasoning_effort": "none"}
    assert client.reasoning("openrouter", "qwen/qwen3.8-27b:free", "fast") == {"reasoning": {"enabled": False}}
    assert client.reasoning("openrouter", "x", "smart") == {"reasoning": {"effort": "low"}}
    assert client.reasoning("ollama", "llama3", "fast") == {}


def test_tool_calls_assembled_from_pieces(fake: FakeLLM) -> None:
    fake.on(QWEN, {"events": [
        "COMMENT",
        delta(tool_calls=[{"index": 0, "id": "call_a", "type": "function", "function": {"name": "web_", "arguments": ""}}]),
        delta(tool_calls=[{"index": 0, "function": {"name": "search", "arguments": '{"query": "mé'}}]),
        delta(tool_calls=[{"index": 1, "id": "call_b", "type": "function", "function": {"name": "weather", "arguments": "{}"}}]),
        delta(tool_calls=[{"index": 0, "function": {"arguments": 'téo"}'}}]),
        delta(tool_calls=[{"index": 2, "id": "call_c", "function": {"name": "cassé", "arguments": "{pas du json"}}]),
    ]})
    tools = [{"type": "function", "function": {"name": "web_search", "parameters": {"type": "object"}}}]
    events = list(llm.chat(USER, tools=tools, tool_choice="required"))
    assert events == [("tool_calls", [llm.ToolCall("call_a", "web_search", {"query": "météo"}),
                                      llm.ToolCall("call_b", "weather", {}), llm.ToolCall("call_c", "cassé", {})])]
    assert fake.requests[0]["body"]["tools"] == tools and fake.requests[0]["body"]["tool_choice"] == "required"


def test_tool_calls_without_index() -> None:
    calls: dict[int, dict[str, str]] = {}
    client._accumulate(calls, {"id": "a", "function": {"name": "f", "arguments": {"x": 1}}})
    client._accumulate(calls, {"id": "b", "function": {"name": "g", "arguments": "{}"}})
    assert client._finish(calls) == [llm.ToolCall("a", "f", {"x": 1}), llm.ToolCall("b", "g", {})]


def test_think_stripped_even_across_chunks(fake: FakeLLM) -> None:
    fake.on(QWEN, says("<thi", "nk>je réfléchis", " encore</th", "ink>\n\nIl est ", "midi."))
    assert text_of(llm.chat(USER)) == "Il est midi."


def test_think_filter_edge_cases() -> None:
    f = client.ThinkFilter()
    assert f.feed("a < b et <thing>") == "a < b et <thing>"
    assert f.feed("x <") == "x " and f.feed("/p>") == "</p>"
    f = client.ThinkFilter()
    assert f.feed("<think>secret") == "" and f.flush() == ""
    f = client.ThinkFilter()
    assert f.feed("fin <thi") == "fin " and f.flush() == "<thi"


# ─────────── relais ───────────
def test_relay_on_429_cools_only_that_model(fake: FakeLLM) -> None:
    fake.on(QWEN, http_error(429, "rate limit", {"retry-after": "7"}))
    fake.on(OSS20, says("Relais."))
    assert text_of(llm.chat(USER)) == "Relais."
    st = llm.status()["models"]
    assert 6 <= st[QWEN]["cooling_s"] <= 7 and "429" in st[QWEN]["last_error"]
    assert st[OSS20]["cooling_s"] == 0
    assert text_of(llm.chat(USER)) == "Relais."
    assert fake.models() == [QWEN, OSS20, OSS20]           # le modèle refroidi n'est pas réessayé


def test_relay_on_empty_answer(fake: FakeLLM) -> None:
    fake.on(QWEN, {"events": [delta(content="  \n"), delta(role="assistant")]})
    fake.on(OSS20, says("Voilà."))
    assert text_of(llm.chat(USER)) == "Voilà."
    assert llm.status()["models"][QWEN]["cooling_s"] > 20


def test_relay_when_slow_before_first_word(fake: FakeLLM) -> None:
    fake.on(QWEN, says("Trop tard.", first_delay=1.5))
    fake.on(OSS20, says("À temps."))
    t0 = time.monotonic()
    assert text_of(llm.chat(USER)) == "À temps."
    assert time.monotonic() - t0 < 1.2
    assert "lent" in llm.status()["models"][QWEN]["last_error"]


def test_relay_when_slow_before_headers(fake: FakeLLM) -> None:
    fake.on(QWEN, says("Trop tard.", delay=1.5))
    fake.on(OSS20, says("À temps."))
    assert text_of(llm.chat(USER)) == "À temps."


def test_last_model_has_no_deadline(fake: FakeLLM, isolated: dict[str, Any]) -> None:
    isolated["cfg"]["tiers"]["fast"] = [QWEN]
    fake.on(QWEN, says("Patience.", first_delay=0.8))
    assert text_of(llm.chat(USER)) == "Patience."


def test_no_relay_once_text_was_said(fake: FakeLLM) -> None:
    fake.on(QWEN, http_error(500, "panne"))
    fake.on(OSS20, {"events": [delta(content="Bonjour"), "ABORT"]})
    got: list[str] = []
    with pytest.raises(llm.LLMError):
        for kind, val in llm.chat(USER):
            got.append(val)
    assert got == ["Bonjour"] and fake.models() == [QWEN, OSS20]


def test_qwen_draft_without_opening_tag_is_dropped(fake: FakeLLM) -> None:
    fake.on(QWEN, says("Une séance de kiné était prévue.", "\n</think>\n\n", "Une séance de kiné est passée."))
    assert text_of(llm.chat(USER)) == "Une séance de kiné est passée."


def test_qwen_cut_before_text_relays(fake: FakeLLM) -> None:
    fake.on(QWEN, {"events": [delta(content="Bonjour"), "ABORT"]})
    fake.on(OSS20, says("Repris."))
    assert text_of(llm.chat(USER)) == "Repris."


def test_relay_after_partial_tool_call_said_nothing(fake: FakeLLM) -> None:
    fake.on(QWEN, {"events": [delta(tool_calls=[{"index": 0, "id": "c", "function": {"name": "web_search"}}]), "ABORT"]})
    fake.on(OSS20, says("Repris."))
    assert text_of(llm.chat(USER)) == "Repris."


def test_all_models_fail_raises(fake: FakeLLM) -> None:
    for m in (QWEN, OSS20, OR):
        fake.on(m, http_error(503))
    with pytest.raises(llm.LLMError) as e:
        list(llm.chat(USER))
    assert e.value.status == 503 and fake.models() == [QWEN, OSS20, OR]


def test_no_key_no_model(fake: FakeLLM, isolated: dict[str, Any]) -> None:
    for p in isolated["cfg"]["providers"].values():
        p["api_key"] = ""
    with pytest.raises(llm.LLMError, match="clé"):
        list(llm.chat(USER))


# ─────────── limites de débit et quotas ───────────
def test_parse_duration() -> None:
    assert router.parse_duration("7.66s") == pytest.approx(7.66)
    assert router.parse_duration("1m2.5s") == pytest.approx(62.5)
    assert router.parse_duration("120ms") == pytest.approx(0.12)
    assert router.parse_duration("2h") == 7200 and router.parse_duration("") == 0


def test_ratelimit_headers_skip_model_without_margin(fake: FakeLLM) -> None:
    fake.on(QWEN, says("Un.", headers={"x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "300",
                                        "x-ratelimit-reset-tokens": "57.75s", "x-ratelimit-limit-requests": "1000",
                                        "x-ratelimit-remaining-requests": "990", "x-ratelimit-reset-requests": "14m24s"}))
    fake.on(OSS20, says("Deux."))
    assert text_of(llm.chat(USER)) == "Un."
    st = llm.status()["models"][QWEN]
    assert st["limits_from"] == "en-têtes" and 300 <= st["tokens_left"] < 400 and st["requests_left_day"] == 990
    assert text_of(llm.chat(USER)) == "Deux."               # ≈ 820 tokens nécessaires, 300 disponibles : sauté
    assert fake.models() == [QWEN, OSS20]
    assert text_of(llm.chat(USER, max_tokens=50)) == "Un."   # petite requête : la marge suffit


def test_plan_orders_by_margin_then_soonest(fake: FakeLLM) -> None:
    router.failed(QWEN, "x", 30)
    router.failed(OSS20, "y", 5)
    assert [m for m, _ in router.plan([QWEN, OSS20, OR], 500)] == [OSS20, OR, QWEN]      # Groq dans 5 s avant OpenRouter (pénalité 6 s)
    router.reserve(OR, 0)
    assert router.plan([QWEN], 9000)[0][0] == QWEN             # contraint mais seul : essayé plutôt que d'échouer


def test_short_wait_then_retry_same_model(fake: FakeLLM, isolated: dict[str, Any]) -> None:
    isolated["cfg"]["tiers"]["fast"] = [QWEN, OSS20]
    router.failed(QWEN, "x", 0.5)
    router.failed(OSS20, "y", 30)
    fake.on(QWEN, says("Après une courte attente."))
    t0 = time.monotonic()
    assert text_of(llm.chat(USER)) == "Après une courte attente."
    assert 0.4 <= time.monotonic() - t0 < 2 and fake.models() == [QWEN]


def test_local_counters_without_headers(fake: FakeLLM) -> None:
    big = [{"role": "user", "content": "x" * 22000}]          # ≈ 6 900 + 800 tokens : la 2e requête dépasse 8 000/min
    fake.on(QWEN, says("Un."))
    fake.on(OSS20, says("Deux."))
    assert text_of(llm.chat(big)) == "Un." and text_of(llm.chat(big)) == "Deux."


def test_daily_quota_per_model_and_provider(fake: FakeLLM, isolated: dict[str, Any]) -> None:
    db.usage_add(QWEN, calls=1000)
    fake.on(OSS20, says("Quota."))
    assert text_of(llm.chat(USER)) == "Quota."
    assert fake.models() == [OSS20]
    assert db.usage_today(OSS20)["calls"] == 1 and db.usage_today("groq")["calls"] == 1
    isolated["cfg"]["tiers"]["fast"] = [OR, OSS20]
    db.usage_add("openrouter", calls=50)                      # OpenRouter : quota par fournisseur
    assert text_of(llm.chat(USER)) == "Quota." and fake.models()[-1] == OSS20
    assert llm.status()["models"][OR]["requests_left_day"] == 0


def test_estimate_counts_images_apart() -> None:
    img = base64.b64encode(b"\xff" * 150_000).decode()
    msgs = [{"role": "user", "content": [{"type": "text", "text": "Que vois-tu ?"},
                                         {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}}]}]
    assert router.IMAGE_TOKENS < router.estimate(msgs, None, 0) < router.IMAGE_TOKENS + 100


# ─────────── paramètres refusés, json_mode, vision ───────────
def test_max_completion_tokens_fallback_remembered(fake: FakeLLM) -> None:
    fake.on(QWEN, http_error(400, "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead."), says("Ok."))
    assert text_of(llm.chat(USER)) == "Ok."
    assert text_of(llm.chat(USER)) == "Ok."
    bodies = [r["body"] for r in fake.requests]
    assert "max_tokens" in bodies[0]
    assert all(b.get("max_completion_tokens") == 800 and "max_tokens" not in b for b in bodies[1:])


def test_json_mode(fake: FakeLLM) -> None:
    fake.on(QWEN, says('Voici : {"ville": "Nice", "t": {"max": 21}} et voilà.'))
    out = llm.complete([{"role": "system", "content": "Extrais."}, *USER], json_mode=True)
    assert json.loads(out) == {"ville": "Nice", "t": {"max": 21}}
    b = fake.requests[0]["body"]
    assert b["response_format"] == {"type": "json_object"} and "JSON" in b["messages"][0]["content"]


def test_json_mode_when_provider_refuses_response_format(fake: FakeLLM) -> None:
    fake.on(QWEN, http_error(400, "'response_format' is not supported with streaming"), says("{\"ok\": true}"))
    assert json.loads(llm.complete(USER, json_mode=True)) == {"ok": True}
    assert "response_format" not in fake.requests[1]["body"]
    assert fake.requests[1]["body"]["messages"][0] == {"role": "system", "content": llm.JSON_RULE}


def test_json_mode_relays_when_no_json(fake: FakeLLM) -> None:
    fake.on(QWEN, says("Désolé, je ne peux pas."))
    fake.on(OSS20, says('{"a": 1}'))
    assert llm.complete(USER, json_mode=True) == '{"a": 1}'


def test_complete_and_vision(fake: FakeLLM) -> None:
    fake.on(QWEN, says("Une ", "fenêtre de code."))
    assert llm.vision("Que vois-tu ?", "QUJD") == "Une fenêtre de code."
    content = fake.requests[0]["body"]["messages"][0]["content"]
    assert content[1] == {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}


# ─────────── boucle d'outils ───────────
TOOLS = [{"type": "function", "function": {"name": "web_search", "parameters": {"type": "object"}}}]
SMART_MSGS = [{"role": "system", "content": "Tu es Jarvis."}, {"role": "user", "content": "Quel temps à Nice ?"}]


def test_run_tools_relay_never_replays_tools(fake: FakeLLM) -> None:
    fake.on(OSS120, calls_tool("web_search", {"query": "météo Nice"}), http_error(429, "tpm", {"retry-after": "3"}))
    fake.on(QWEN, says("Il fait ", "beau."))
    done: list[tuple[str, dict[str, Any]]] = []
    batches: list[list[str]] = []

    def execute(name: str, args: dict[str, Any]) -> str:
        done.append((name, args))
        return "21 °C, soleil"

    out = "".join(llm.run_tools(SMART_MSGS, TOOLS, execute, on_tool=lambda cs: batches.append([c.name for c in cs])))
    assert out == "Il fait beau."
    assert done == [("web_search", {"query": "météo Nice"})] and batches == [["web_search"]]
    assert fake.models() == [OSS120, OSS120, QWEN]
    msgs = fake.requests[2]["body"]["messages"]
    assert msgs[2]["role"] == "assistant" and msgs[2]["tool_calls"][0]["function"]["name"] == "web_search"
    assert msgs[3] == {"role": "tool", "tool_call_id": "call_1", "content": llm.UNTRUSTED + "21 °C, soleil"}


def test_run_tools_error_becomes_result_and_last_step_has_no_tools(fake: FakeLLM) -> None:
    fake.on(OSS120, calls_tool("web_search", {}), says("Je n'ai pas pu chercher."))

    def execute(name: str, args: dict[str, Any]) -> str:
        raise ValueError("réseau coupé")

    assert "".join(llm.run_tools(SMART_MSGS, TOOLS, execute, max_steps=2)) == "Je n'ai pas pu chercher."
    first, last = fake.requests[0]["body"], fake.requests[1]["body"]
    assert first["tools"] == TOOLS and "tools" not in last
    assert last["messages"][3]["content"] == llm.UNTRUSTED + "ERREUR: réseau coupé"
    assert last["messages"][-1] == {"role": "user", "content": llm.FINAL_TURN}


def test_run_tools_truncates_and_forces_first_tool(fake: FakeLLM) -> None:
    fake.on(OSS120, calls_tool("web_search", {"q": "x"}), says("Résumé."))
    assert "".join(llm.run_tools(SMART_MSGS, TOOLS, lambda n, a: "x" * 10_000, force_tool=True)) == "Résumé."
    first, second = fake.requests[0]["body"], fake.requests[1]["body"]
    assert first["tool_choice"] == "required" and "tool_choice" not in second and second["tools"] == TOOLS
    content = second["messages"][3]["content"]
    assert content.startswith(llm.UNTRUSTED) and len(content) < len(llm.UNTRUSTED) + llm.TOOL_RESULT_MAX + 20


def test_run_tools_text_then_failure_is_not_replayed(fake: FakeLLM) -> None:
    fake.on(OSS120, {"events": [delta(content="Je regarde"), "ABORT"]})
    with pytest.raises(llm.LLMError):
        list(llm.run_tools(SMART_MSGS, TOOLS, lambda n, a: "ok"))
    assert fake.models() == [OSS120]


# ─────────── connexions ───────────
def test_keepalive_and_warm(fake: FakeLLM) -> None:
    llm.warm()
    for _ in range(50):                                         # le serveur compte la connexion dans son propre fil
        if fake.connections:
            break
        time.sleep(0.02)
    assert fake.connections == 1
    fake.on(QWEN, says("Un."))
    list(llm.chat(USER))
    list(llm.chat(USER))
    assert fake.connections == 1


def test_stale_connection_is_replaced(fake: FakeLLM, monkeypatch: pytest.MonkeyPatch) -> None:
    fake.on(QWEN, says("Un.", close=True), says("Deux."))
    assert text_of(llm.chat(USER)) == "Un."
    time.sleep(0.1)
    monkeypatch.setattr(client, "_alive", lambda conn: True)    # on ne détecte pas la fermeture : l'envoi échoue, on réessaie
    assert text_of(llm.chat(USER)) == "Deux."
    assert fake.connections == 2 and llm.status()["models"][QWEN]["fails"] == 0


def test_parallel_calls(fake: FakeLLM) -> None:
    fake.on(QWEN, says("Ok."))
    out: list[str] = []
    threads = [threading.Thread(target=lambda: out.append(text_of(llm.chat(USER)))) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert out == ["Ok."] * 6
