"""Transport vers les fournisseurs compatibles OpenAI (Groq, OpenRouter, Ollama) : connexions HTTP persistantes par hôte,
un appel diffusé (SSE) avec appels d'outils, raisonnement réglé par famille de modèles, balises <think> retirées.
Chaque appel met à jour l'état du routeur (en-têtes de limites, usage, erreurs et refroidissement)."""
from __future__ import annotations

import dataclasses
import http.client
import json
import select
import threading
import time
import urllib.parse
import uuid
from typing import Any, Iterator

from jarvis import config
from jarvis.llm import router
from jarvis.log import log

FIRST_WORD = {"fast": 2.5, "smart": 5.0, "vision": 8.0}   # délai max (s) avant le premier mot, sauf pour le dernier recours
NO_DEADLINE = 120.0         # attente max du dernier recours (chargement d'un modèle Ollama compris)
READ_TIMEOUT = 60.0         # silence max entre deux morceaux une fois la réponse commencée
IDLE_MAX = 120.0            # une connexion inactive depuis plus longtemps est jugée périmée
POOL_MAX = 4                # connexions inactives gardées par hôte
OPTIONAL = ("response_format", "reasoning_effort", "reasoning", "tool_choice")   # retirés si le fournisseur les refuse


class LLMError(Exception):
    def __init__(self, msg: str, status: int | None = None, retry_after: float = 0.0) -> None:
        super().__init__(msg)
        self.status = status
        self.retry_after = retry_after


@dataclasses.dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclasses.dataclass
class _Target:
    provider: str
    name: str
    scheme: str
    host: str
    path: str
    key: str


Conn = http.client.HTTPConnection
_pool: dict[tuple[str, str], list[tuple[Conn, float]]] = {}
_pool_lock = threading.Lock()
_refused: dict[str, set[str]] = {}          # modèle -> paramètres refusés par son fournisseur


# ─────────── connexions persistantes ───────────
def _alive(conn: Conn) -> bool:
    """Une connexion inactive qui a quelque chose à lire a été fermée par le serveur."""
    if conn.sock is None:
        return False
    try:
        readable, _, _ = select.select([conn.sock], [], [], 0)
    except (OSError, ValueError):
        return False
    return not readable


def _take(scheme: str, host: str) -> tuple[Conn, bool]:
    now = time.monotonic()
    with _pool_lock:
        idle = _pool.get((scheme, host), [])
        while idle:
            conn, since = idle.pop()
            if now - since < IDLE_MAX and _alive(conn):
                return conn, True
            conn.close()
    cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    return cls(host, timeout=NO_DEADLINE), False


def _give(scheme: str, host: str, conn: Conn) -> None:
    with _pool_lock:
        idle = _pool.setdefault((scheme, host), [])
        if len(idle) < POOL_MAX:
            idle.append((conn, time.monotonic()))
            return
    conn.close()


def _release(t: _Target, conn: Conn, resp: http.client.HTTPResponse, clean: bool) -> None:
    if clean and not resp.will_close:
        try:
            resp.read()
            _give(t.scheme, t.host, conn)
            return
        except (http.client.HTTPException, OSError):
            pass
    conn.close()


def _settimeout(conn: Conn, seconds: float) -> None:
    conn.timeout = seconds
    if conn.sock is not None:
        conn.sock.settimeout(seconds)


def close_all() -> None:
    with _pool_lock:
        for idle in _pool.values():
            for conn, _ in idle:
                conn.close()
        _pool.clear()


def warm(models: list[str]) -> None:
    """Ouvre à l'avance une connexion (TLS) vers chaque hôte qui n'en a pas déjà une libre."""
    for scheme, host in {(t.scheme, t.host) for t in map(_target, models)}:
        conn, reused = _take(scheme, host)
        if not reused:
            _settimeout(conn, 3.0)
            try:
                conn.connect()
            except OSError:
                conn.close()
                continue
        _give(scheme, host, conn)


# ─────────── requête ───────────
def _target(model: str) -> _Target:
    prov, name = router.split(model)
    p = config.get()["providers"][prov]
    u = urllib.parse.urlparse(str(p["base_url"]).rstrip("/"))
    return _Target(prov, name, u.scheme, u.netloc, u.path + "/chat/completions", str(p.get("api_key") or ""))


def reasoning(provider: str, name: str, tier: str) -> dict[str, Any]:
    """Raisonnement réduit au minimum utile (latence) selon la famille du modèle."""
    if provider == "openrouter":
        return {"reasoning": {"effort": "low"}} if tier == "smart" else {"reasoning": {"enabled": False}}
    n = name.lower()
    if "gpt-oss" in n:
        return {"reasoning_effort": "low"}
    if "qwen3" in n:
        return {"reasoning_effort": "none"}
    return {}


def _drop(body: dict[str, Any], param: str) -> None:
    if param == "max_tokens":
        body["max_completion_tokens"] = body.pop("max_tokens")
    else:
        body.pop(param, None)


def _refused_param(detail: str, body: dict[str, Any]) -> str | None:
    if "max_completion_tokens" in detail and "max_tokens" in body:
        return "max_tokens"
    return next((p for p in OPTIONAL if p in body and p in detail), None)


def _retry_after(headers: dict[str, str]) -> float:
    try:
        return max(0.0, float(headers.get("retry-after", "")))
    except ValueError:
        return 0.0


def cooling(e: LLMError) -> float:
    """Durée (s) pendant laquelle un modèle est évité après cette erreur."""
    if e.status == 429:
        return e.retry_after or 20.0
    if e.status is None:
        return 30.0                                 # injoignable (Ollama éteint, réseau coupé)
    return {400: 0.0, 413: 0.0, 422: 0.0, 401: 600.0, 403: 600.0, 404: 3600.0, 408: 15.0}.get(e.status, 20.0)


def _remaining(deadline: float | None, t0: float) -> float:
    return NO_DEADLINE if deadline is None else max(0.05, deadline - (time.monotonic() - t0))


def _open(t: _Target, model: str, body: dict[str, Any], deadline: float | None,
          t0: float) -> tuple[Conn, http.client.HTTPResponse]:
    hdr = {"Authorization": f"Bearer {t.key}", "Content-Type": "application/json", "Accept": "text/event-stream"}
    for _ in range(5):
        conn, reused = _take(t.scheme, t.host)
        _settimeout(conn, _remaining(deadline, t0))
        try:
            conn.request("POST", t.path, json.dumps(body).encode(), hdr)
            resp = conn.getresponse()
        except TimeoutError:
            conn.close()
            raise LLMError(f"{model} : trop lent (> {deadline or NO_DEADLINE:g} s sans réponse)", 408) from None
        except (http.client.HTTPException, OSError) as e:
            conn.close()
            if reused:                              # connexion périmée côté serveur : on retente avec une neuve
                continue
            raise LLMError(f"{model} : injoignable ({e})") from None
        headers = {k.lower(): v for k, v in resp.getheaders()}
        if resp.status == 200:
            router.observe(model, headers, ok=True)
            return conn, resp
        detail = resp.read().decode("utf-8", "replace")
        router.observe(model, headers, ok=False)
        _release(t, conn, resp, True)
        param = _refused_param(detail, body) if resp.status in (400, 422) else None
        if param:
            _drop(body, param)
            if param != "tool_choice":              # un refus de tool_choice peut être ponctuel : pas retenu
                _refused.setdefault(model, set()).add(param)
            continue
        raise LLMError(f"{model} : HTTP {resp.status} {' '.join(detail.split())[:240]}", resp.status, _retry_after(headers))
    raise LLMError(f"{model} : échec de connexion")


def stream(model: str, base: dict[str, Any], tier: str, deadline: float | None, need: int) -> Iterator[tuple[str, Any]]:
    """Un appel diffusé à `model` : ("text", morceau)… puis ("tool_calls", [ToolCall]) s'il y en a.
    deadline : délai max (s) avant le premier mot ou appel d'outil (None = aucun). Lève LLMError ; le modèle fautif est
    alors refroidi dans le routeur."""
    t = _target(model)
    body = {**base, "model": t.name, "stream": True, **reasoning(t.provider, t.name, tier)}
    for p in tuple(_refused.get(model, ())):
        if p in body:
            _drop(body, p)
    router.reserve(model, need)
    try:
        yield from _read(t, model, body, deadline)
    except LLMError as e:
        log(f"llm: {model} écarté : {e}")
        router.failed(model, str(e), cooling(e))
        raise


def _read(t: _Target, model: str, body: dict[str, Any], deadline: float | None) -> Iterator[tuple[str, Any]]:
    t0 = time.monotonic()
    conn, resp = _open(t, model, body, deadline, t0)
    think = ThinkFilter()
    # Qwen 3 écrit parfois son brouillon SANS balise ouvrante, puis « </think> » et la vraie réponse (HUD, 2026-10-13 : réponse
    # lue deux fois). Son texte est donc gardé jusqu'à la fin (Groq : quelques centaines de ms) puis coupé après « </think> ».
    held: list[str] | None = [] if "qwen" in t.name.lower() else None
    calls: dict[int, dict[str, str]] = {}
    alive = started = clean = finished = False
    ms = tokens = 0
    try:
        while True:
            if not alive and deadline is not None:
                if time.monotonic() - t0 >= deadline:
                    raise LLMError(f"{model} : trop lent (> {deadline:g} s avant le premier mot)", 408)
                _settimeout(conn, _remaining(deadline, t0))
            try:
                raw = resp.readline()
            except TimeoutError:
                waited = READ_TIMEOUT if alive else deadline or NO_DEADLINE
                raise LLMError(f"{model} : trop lent (> {waited:g} s sans nouveau mot)", 408) from None
            except (http.client.HTTPException, OSError) as e:
                raise LLMError(f"{model} : flux interrompu ({type(e).__name__})") from None
            if not raw:                             # une coupure de flux « chunked » se lit aussi comme une fin
                if finished:
                    break
                raise LLMError(f"{model} : flux interrompu avant la fin")
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue                            # lignes vides, commentaires « : OPENROUTER PROCESSING »
            data = line[5:].strip()
            if data == "[DONE]":
                clean = True
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if chunk.get("error"):
                raise _stream_error(model, chunk["error"])
            usage = chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage") or {}
            tokens = int(usage.get("total_tokens") or tokens)
            choice = (chunk.get("choices") or [{}])[0] or {}
            finished = finished or bool(choice.get("finish_reason"))
            delta = choice.get("delta") or {}
            text = think.feed(delta.get("content") or "")
            if not started:
                text = text.lstrip()
            if text or delta.get("tool_calls"):
                if not alive:
                    alive, ms = True, int((time.monotonic() - t0) * 1000)
                    _settimeout(conn, READ_TIMEOUT)
            if text:
                started = True
                if held is not None:
                    held.append(text)
                else:
                    yield "text", text.replace(ThinkFilter.CLOSE, "")
            for tc in delta.get("tool_calls") or []:
                _accumulate(calls, tc)
        rest = think.flush() if started else think.flush().lstrip()
        if held is not None:
            full = ("".join(held) + rest).rsplit(ThinkFilter.CLOSE, 1)[-1].strip()
            if full:
                yield "text", full
        elif rest:
            yield "text", rest.replace(ThinkFilter.CLOSE, "")
    finally:
        _release(t, conn, resp, clean)
    router.succeeded(model, ms, tokens)
    done = _finish(calls)
    if done:
        yield "tool_calls", done


def _stream_error(model: str, err: Any) -> LLMError:
    s = err if isinstance(err, str) else json.dumps(err, ensure_ascii=False)
    status = 429 if "rate_limit" in s else 400 if "invalid_request" in s or "tool_use_failed" in s else 502
    msg = err.get("message", s) if isinstance(err, dict) else s
    return LLMError(f"{model} : {msg}"[:300], status)


# ─────────── appels d'outils diffusés ───────────
def _accumulate(calls: dict[int, dict[str, str]], tc: dict[str, Any]) -> None:
    """Assemble un appel d'outil reçu en morceaux (index, id, nom, arguments)."""
    i = tc.get("index")
    if not isinstance(i, int):                      # fournisseur sans index : même id = même appel, nouvel id = nouvel appel
        same = [k for k, c in calls.items() if tc.get("id") and c["id"] == tc["id"]]
        i = same[0] if same else len(calls) if tc.get("id") or not calls else max(calls)
    c = calls.setdefault(i, {"id": "", "name": "", "arguments": ""})
    c["id"] = tc.get("id") or c["id"]
    f = tc.get("function") or {}
    name = f.get("name") or ""
    if name and name != c["name"]:
        c["name"] += name
    args = f.get("arguments")
    if args:
        c["arguments"] += args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)


def _finish(calls: dict[int, dict[str, str]]) -> list[ToolCall]:
    out = []
    for i in sorted(calls):
        c = calls[i]
        if not c["name"]:
            continue
        try:
            args = json.loads(c["arguments"] or "{}")
        except ValueError:
            args = {}
        out.append(ToolCall(c["id"] or f"call_{uuid.uuid4().hex[:12]}", c["name"], args if isinstance(args, dict) else {}))
    return out


# ─────────── balises <think> ───────────
class ThinkFilter:
    """Retire les blocs <think>…</think> d'un texte reçu par morceaux (balises éventuellement coupées entre deux morceaux)."""
    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self.buf, self.inside = "", False

    def feed(self, s: str) -> str:
        self.buf += s
        out = []
        while True:
            tag = self.CLOSE if self.inside else self.OPEN
            i = self.buf.find(tag)
            if i < 0:
                cut = len(self.buf) - _partial(self.buf, tag)
                if not self.inside:
                    out.append(self.buf[:cut])
                self.buf = self.buf[cut:]
                return "".join(out)
            if not self.inside:
                out.append(self.buf[:i])
            self.buf, self.inside = self.buf[i + len(tag):], not self.inside

    def flush(self) -> str:
        rest, self.buf = ("" if self.inside else self.buf), ""
        return rest


def _partial(s: str, tag: str) -> int:
    """Longueur du plus long suffixe de s qui est un début de la balise."""
    return next((k for k in range(min(len(s), len(tag) - 1), 0, -1) if s.endswith(tag[:k])), 0)
