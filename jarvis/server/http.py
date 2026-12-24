"""Serveur HTTP local du HUD : 127.0.0.1 seulement (port JARVIS_PORT, 4700 par défaut), un thread par requête.

Sécurité conservée de la v2 : en-tête Host vérifié (anti DNS-rebinding), Origin exigée sur tout POST, Sec-Fetch : un site
tiers peut seulement NAVIGUER vers l'app, jamais charger ses fichiers ; CSP stricte ; corps plafonnés ; aucun secret renvoyé.
Routes : docs/CONTRACTS.md §5."""
from __future__ import annotations

import base64
import http.server
import json
import os
import pathlib
import re
import socketserver
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

from jarvis import config, db, paths
from jarvis.log import log

PORT = int(os.environ.get("JARVIS_PORT", 4700))
TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".png": "image/png", ".ico": "image/x-icon", ".svg": "image/svg+xml", ".webmanifest": "application/manifest+json"}
MAX_BODY, MAX_IMG, MAX_WAV = 64 * 1024, 8 * 1024 * 1024, 3 * 1024 * 1024
CDN = "https://cdn.jsdelivr.net"
CSP = (f"default-src 'self'; script-src 'self' {CDN}; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
CROSS_SITE_PAGES = ("/", "/index.html", "/oauth/callback", "/oauth/ms_callback")
GREETING = "Bonjour, monsieur."
STARTED = time.time()

_orch: Any = None
_orch_lock = threading.Lock()
_notes_cache: tuple[float, int] = (0.0, 0)


def orchestrator() -> Any:
    """Instance unique de l'orchestrateur (créée au premier message)."""
    global _orch
    with _orch_lock:
        if _orch is None:
            from jarvis.agents import Orchestrator
            _orch = Orchestrator()
        return _orch


def notes_count() -> int:
    """Nombre de nœuds du graphe de mémoire (mis en cache 30 s : /status est interrogé souvent)."""
    global _notes_cache
    if time.time() - _notes_cache[0] > 30:
        from jarvis import memory
        try:
            _notes_cache = (time.time(), len(memory.get().graph().get("nodes") or []))
        except Exception as e:  # noqa: BLE001 — mémoire indisponible : 0 affiché, le HUD reste utilisable
            log("statut : graphe illisible", type(e).__name__)
            _notes_cache = (time.time(), 0)
    return _notes_cache[1]


def _connectors() -> dict[str, Any]:
    from jarvis.connectors import manage
    st: dict[str, Any] = manage.status()
    return st


def brain_ready(cfg: dict[str, Any]) -> bool:
    prov = cfg.get("providers") or {}
    return any(config.key_ok((prov.get(p) or {}).get("api_key")) for p in ("groq", "openrouter"))


def status() -> dict[str, Any]:
    from jarvis import llm
    from jarvis.channels import telegram
    cfg = config.get()
    try:
        conn = _connectors()
    except Exception as e:  # noqa: BLE001
        log("statut : connecteurs illisibles", type(e).__name__)
        conn = {}

    def flag(name: str, key: str) -> bool:
        return bool((conn.get(name) or {}).get(key))
    ready = brain_ready(cfg)
    return {
        "chip": "AUTO", "notes": notes_count(), "lang": cfg.get("language", "fr-FR"), "greeting": GREETING,
        "tts": (cfg.get("tts") or {}).get("provider") in ("edge", "elevenlabs"),
        "brain_key": ready, "brain_error": None if ready else "Aucune clé Groq ni OpenRouter : ajoutez-en une dans Menu → Connecteurs.",
        "google_configured": flag("google", "configured"), "google_connected": flag("google", "connected"),
        "outlook_configured": flag("outlook", "configured"), "outlook_connected": flag("outlook", "connected"),
        "icloud_connected": flag("icloud", "configured"), "telegram": telegram.configured(), "paired": bool(telegram.paired_chat()),
        "connectors": {k: {"configured": bool(v.get("configured")), "connected": bool(v.get("connected", v.get("paired", False)))}
                       for k, v in conn.items() if isinstance(v, dict)},
        "quotas": llm.status(),
    }


def system() -> dict[str, Any]:
    from jarvis.daemon import health, tasks
    from jarvis.tools import policy, registry
    ok, n = db.audit_verify()
    p = tasks.pool()
    return {"stopped": policy.stopped(), "uptime_s": int(time.time() - STARTED), "workers": p.size if p else 0, "busy": p.active() if p else 0,
            "heartbeat_age_s": health.heartbeat_age(), "usage": db.usage_all_today(), "audit_ok": ok, "audit_rows": n,
            "live": db.loads(db.kv_get("doctor"), {}),
            "errors": [a for a in db.audit_tail(80) if a["action"] in ("tool_error", "task_failed", "rules_invalid")][:8],
            "tools": [{"name": t.name, "level": t.level, "group": t.group} for t in registry.all_tools()]}


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def __init__(self, port: int) -> None:
        super().__init__(("127.0.0.1", port), Desk)                  # jamais 0.0.0.0
        port = self.server_address[1]
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        for h in (config.get().get("remote") or {}).get("hosts") or []:   # accès mobile privé (Tailscale serve, HTTPS)
            if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.ts\.net", str(h)):
                self.hosts.add(str(h))
                self.origins.add(f"https://{h}")


_relayed: dict[str, bytes] = {}


def relay_tts(text: str) -> bytes | None:
    """Microsoft refuse parfois la connexion du Mac (HTTP 403) : la MÊME voix (mêmes
    réglages) est alors synthétisée par le serveur Jarvis, joint par le tunnel SSH local (config tts.relay)."""
    url = str((config.get().get("tts") or {}).get("relay") or "")
    if not url or not text.strip():
        return None
    if text in _relayed:
        return _relayed[text]
    body = json.dumps({"text": text}).encode()
    req = urllib.request.Request(url.rstrip("/") + "/tts", data=body, headers={
        "Content-Type": "application/json", "Host": "127.0.0.1:4700", "Origin": "http://127.0.0.1:4700"})
    audio = b""
    for attempt in range(3):                       # Edge coupe aussi ~1 requête sur 3 côté serveur : on réessaie
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                audio = bytes(r.read())
            break
        except OSError as e:
            if attempt == 2:
                log("voix : relais serveur indisponible", type(e).__name__, str(e)[:100])
                return None
            time.sleep(0.3)
    if len(_relayed) > 300:
        _relayed.clear()
    _relayed[text] = audio
    return audio


def make_server(port: int | None = None) -> Server:
    """Ouvre le port (lève OSError s'il est pris). `serve_forever()` à appeler ensuite."""
    return Server(PORT if port is None else port)


class Desk(http.server.BaseHTTPRequestHandler):
    server: Server
    server_version = "Jarvis"
    timeout = 30

    def log_message(self, *a: Any) -> None:
        pass

    # ---- réponses ----
    def security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)

    def send_bytes(self, data: bytes, ctype: str, code: int = 200) -> None:
        self.send_response(code)
        self.security_headers()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def deny(self, code: int = 403, msg: str = "refusé") -> None:
        self.send_bytes(msg.encode(), "text/plain; charset=utf-8", code)

    def send_json(self, obj: Any, code: int = 200) -> None:
        self.send_bytes(json.dumps(obj, ensure_ascii=False, default=str).encode(), "application/json; charset=utf-8", code)

    def redirect(self, url: str) -> None:
        self.send_response(302)
        self.send_header("Location", url)
        self.security_headers()
        self.end_headers()

    def body(self, limit: int) -> dict[str, Any] | None:
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            return None
        try:
            d = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return {}
        return d if isinstance(d, dict) else {}

    def host_ok(self) -> bool:
        return (self.headers.get("Host") or "") in self.server.hosts

    # ---- GET ----
    def do_GET(self) -> None:
        if not self.host_ok():
            return self.deny(421, "host refusé")
        u = urllib.parse.urlparse(self.path)
        site, dest = self.headers.get("Sec-Fetch-Site"), self.headers.get("Sec-Fetch-Dest")
        if site == "cross-site" and (dest not in ("document", None) or (dest is None and self.headers.get("Origin"))
                                     or u.path not in CROSS_SITE_PAGES):
            return self.deny()
        try:
            self.route_get(u.path, urllib.parse.parse_qs(u.query))
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001 — une route en panne renvoie une erreur lisible, le serveur continue
            log("erreur GET", u.path, repr(e)[:200])
            self.send_json({"error": f"{type(e).__name__}: {str(e)[:200]}"}, 500)

    def route_get(self, p: str, qs: dict[str, list[str]]) -> None:
        from jarvis.daemon import tasks
        from jarvis.tools import policy
        if p == "/status":
            return self.send_json(status())
        if p == "/voice":
            return self.voice()
        if p == "/cards":
            return self.send_json({"cards": db.cards_since(int((qs.get("since") or ["0"])[0] or 0))})
        if p == "/tasks":
            return self.send_json({"tasks": tasks.listing(40), "approvals": policy.pending_approvals(), "stopped": policy.stopped()})
        m = re.fullmatch(r"/tasks/(\d+)", p)
        if m:
            tid = int(m.group(1))
            return self.send_json({"task": tasks.get(tid), "steps": tasks.steps(tid)})
        if p == "/skills":
            from jarvis.tools import skills
            return self.send_json({"pending": [{**s, "diff": skills.diff_for_approval(s["name"])} for s in skills.pending()]})
        if p == "/system":
            return self.send_json(system())
        if p == "/connectors":
            return self.send_json(_connectors())
        if p == "/permissions":                    # vérifié dans le service : c'est lui que macOS autorise
            from jarvis.tools import control
            return self.send_json(control.permissions())
        if p == "/graph-data.js":
            from jarvis import memory
            js = "const GRAPH = " + json.dumps(memory.get().graph(), ensure_ascii=False) + ";\n"
            return self.send_bytes(js.encode(), TYPES[".js"])
        if p in ("/oauth/start", "/oauth/ms_start", "/oauth/callback", "/oauth/ms_callback"):
            return self.oauth(p, qs)
        return self.static(p)

    def voice(self) -> None:
        cfg = config.get()
        try:
            from jarvis.voice import stt
            ready = bool(stt.ready())
        except Exception:  # noqa: BLE001 — module de voix absent : écoute signalée comme non prête
            ready = False
        self.send_json({**(cfg.get("voice") or {}), "stt_ready": ready, "tts": (cfg.get("tts") or {}).get("provider")})

    def oauth(self, p: str, qs: dict[str, list[str]]) -> None:
        """Connexion Google / Outlook : redirection vers le fournisseur, puis retour avec le code d'autorisation."""
        import importlib
        mod = importlib.import_module("jarvis.connectors." + ("outlook" if "/ms_" in p else "google"))
        try:
            if p.endswith("start"):
                return self.redirect(mod.auth_url())
            mod.handle_callback(qs)
        except Exception as e:  # noqa: BLE001
            return self.deny(400, f"connexion impossible : {str(e)[:200]}")
        self.redirect("/?outlook=ok" if "/ms_" in p else "/?google=ok")

    def static(self, p: str) -> None:
        p = "/index.html" if p == "/" else p
        root = pathlib.Path(paths.VIEWER).resolve()
        rel = pathlib.PurePosixPath(urllib.parse.unquote(p)).relative_to("/") if p.startswith("/") else None
        target = (root / rel).resolve() if rel else None
        if (rel is None or target is None or root not in target.parents or target.suffix not in TYPES or not target.is_file()
                or any(part.startswith(".") for part in rel.parts) or "config" in target.name):
            return self.deny(404, "introuvable")
        self.send_bytes(target.read_bytes(), TYPES[target.suffix])

    # ---- POST ----
    def do_POST(self) -> None:
        if not self.host_ok():
            return self.deny(421, "host refusé")
        if self.headers.get("Origin") not in self.server.origins:
            return self.deny(403, "origine refusée")
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/stt":
                return self.stt()
            d = self.body(MAX_IMG if path == "/see" else MAX_BODY)
            if d is None:
                return self.deny(413, "corps trop gros")
            self.route_post(path, d)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            log("erreur POST", path, repr(e)[:200])
            self.send_json({"answer": f"Erreur : {e}", "error": type(e).__name__, "nodes": [], "about_notes": False})

    def route_post(self, path: str, d: dict[str, Any]) -> None:
        from jarvis.daemon import approvals, tasks
        from jarvis.tools import policy
        text = str(d.get("text", ""))
        if path == "/chat_stream":
            return self.chat_stream(text[:2000])
        if path == "/chat":
            return self.send_json(orchestrator().handle(text[:2000], "desk"))
        if path == "/tts":
            return self.tts(text)
        if path == "/see":
            return self.see(text[:1000], str(d.get("image", "")))
        if path == "/remember":
            return self.remember(text[:4000])
        if path.startswith("/connectors/"):
            return self.connectors(path.split("/")[2], d)
        if path == "/approvals/decide":
            return self.send_json({"answer": approvals.decide(int(d.get("id", 0)), bool(d.get("approve")), "hud")})
        if path == "/skills/decide":                             # décision HUMAINE uniquement (jamais un outil du modèle)
            return self.skills_decide(str(d.get("name", "")), bool(d.get("approve")))
        if path == "/tasks/new":
            goal = str(d.get("goal", "")).strip()[:2000]
            if not goal:
                return self.send_json({"error": "but vide"}, 400)
            return self.send_json({"task_id": tasks.launch(goal, "desk")})
        if path == "/tasks/cancel":
            return self.send_json({"ok": tasks.cancel(int(d.get("id", 0)))})
        if path == "/stop_all":
            return self.send_json({"frozen": policy.stop_all("hud")})
        if path == "/resume_all":
            policy.resume_all("hud")
            tasks.poke()
            return self.send_json({"ok": True})
        if path == "/reload":
            from jarvis import memory
            memory.get().reload()
            global _notes_cache
            _notes_cache = (0.0, 0)
            return self.send_json({"notes": notes_count()})
        self.deny(404, "introuvable")

    def chat_stream(self, text: str) -> None:
        """NDJSON : un objet JSON par ligne (delta, agent, tool, hint), puis « done ». Les premiers mots partent avant la fin."""
        self.send_response(200)
        self.security_headers()
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        lock = threading.Lock()                                  # plusieurs spécialistes peuvent émettre en parallèle

        def w(obj: dict[str, Any]) -> None:
            with lock:
                self.wfile.write((json.dumps(obj, ensure_ascii=False, default=str) + "\n").encode())
                self.wfile.flush()
        t0 = time.time()
        log("Q:", repr(text[:140]))
        try:
            r = orchestrator().handle(text, "desk", lambda x: w({"t": "delta", "x": x}), w)
            r.setdefault("ms_total", round((time.time() - t0) * 1000))
            w({"t": "done", **r})
            log(f"   -> {r.get('agents') or r.get('action') or '-'} | {r.get('ms_first', '-')} ms 1er mot, {r['ms_total']} ms | {str(r.get('answer', ''))[:90]!r}")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001 — l'erreur est montrée à l'utilisateur, jamais un flux coupé en silence
            log("erreur flux", repr(e)[:200])
            try:
                w({"t": "done", "answer": f"Désolé, monsieur : {str(e)[:200] or type(e).__name__}", "error": type(e).__name__,
                   "agents": [], "tools": [], "nodes": [], "about_notes": False, "action": "error", "ms_first": 0,
                   "ms_total": round((time.time() - t0) * 1000)})
            except OSError:
                pass

    def stt(self) -> None:
        from jarvis.voice import stt
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_WAV or n < 44:
            return self.deny(413, "segment audio refusé")
        data = self.rfile.read(n)
        if data[:4] != b"RIFF":
            return self.send_json({"error": "WAV attendu"}, 400)
        try:
            self.send_json(stt.hear(data, open_=self.headers.get("X-Jarvis-Open") == "1"))
        except Exception as e:  # noqa: BLE001
            log("stt", repr(e)[:160])
            self.send_json({"error": f"transcription impossible : {type(e).__name__}"}, 503)

    def tts(self, text: str) -> None:
        from jarvis.voice import tts
        try:
            audio = tts.synthesize(text, config.get())
        except tts.TTSError as e:
            audio = relay_tts(text)
            if audio is None:
                log("voix : synthèse impossible", str(e)[:120])
                return self.send_json({"error": str(e)}, 503)
        self.send_bytes(audio, tts.mime(audio))

    def see(self, prompt: str, image_b64: str) -> None:
        from jarvis import llm
        img = base64.b64decode(image_b64, validate=False)
        if img[:3] != b"\xff\xd8\xff":
            return self.send_json({"error": "image/jpeg attendu"}, 400)
        answer = llm.vision(prompt or "Que voyez-vous sur cette image ?", base64.b64encode(img).decode())
        self.send_json({"answer": answer, "nodes": [], "about_notes": False})

    def remember(self, text: str) -> None:
        from jarvis import memory
        if not text.strip():
            return self.send_json({"answer": "Rien à retenir.", "nodes": [], "about_notes": False, "action": "error"})
        r = memory.get().remember(text.strip(), source="hud")
        ok = bool(r.get("ok"))
        self.send_json({"answer": "Noté, monsieur." if ok else "ÉCHEC : rien n'a été retenu.", "nodes": [], "about_notes": False,
                        "action": "remember" if ok else "error", "fact": r})

    def connectors(self, action: str, d: dict[str, Any]) -> None:
        from jarvis.channels import telegram
        from jarvis.connectors import manage
        name, fields = str(d.get("name", "")), d.get("fields") or {}
        try:
            if action == "save":
                manage.save(name, fields)
                if name == "telegram":
                    telegram.start()
                return self.send_json({"ok": True, "state": _connectors()})
            if action == "clear":
                manage.clear(name)
                if name == "telegram":
                    telegram.stop()
                return self.send_json({"ok": True, "state": _connectors()})
            if action == "test":
                return self.send_json(manage.test(name, fields))
            if action == "pair":
                if not telegram.configured():
                    return self.send_json({"ok": False, "detail": "Enregistrez d'abord le jeton du bot."})
                telegram.start()
                return self.send_json({"ok": True, "code": telegram.mint_pair_code(),
                                       "detail": "Envoyez ce code seul, en entier, à votre bot dans les 10 minutes."})
        except Exception as e:  # noqa: BLE001 — message lisible dans le panneau des connecteurs (ConnError compris)
            log("connecteurs", action, name, type(e).__name__)
            return self.send_json({"ok": False, "detail": str(e)[:300] or type(e).__name__})
        self.deny(404, "introuvable")

    def skills_decide(self, name: str, approve: bool) -> None:
        from jarvis.tools import skills
        try:
            if approve:
                skills.approve(name, "hud")
                return self.send_json({"answer": f"Compétence « {name} » activée (exécution au bac à sable)."})
            skills.reject(name, "hud")
            return self.send_json({"answer": f"Compétence « {name} » rejetée."})
        except skills.SkillError as e:
            return self.send_json({"answer": str(e)})
