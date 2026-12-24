"""Base SQLite de Jarvis (jarvis.db, mode WAL) : conversations, faits, cartes, tâches, étapes, approbations, audit, quotas.

Une connexion par thread. Le journal d'audit est en ajout seul : des déclencheurs SQL refusent toute modification ou
suppression, et chaque ligne porte l'empreinte de la précédente (chaîne de hachage) pour détecter une altération du fichier."""
from __future__ import annotations

import hashlib
import json
import pathlib
import sqlite3
import threading
import time
from typing import Any, Iterator

from jarvis import paths

DB_PATH = paths.DB
_extra_schema: list[str] = []
_local = threading.local()
_audit_lock = threading.Lock()
_init_lock = threading.Lock()          # première ouverture : PRAGMA WAL + schéma, un thread à la fois (sinon « database is locked »)

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, source TEXT NOT NULL, kind TEXT NOT NULL,
  payload TEXT NOT NULL DEFAULT '{}', handled INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS events_open ON events(handled, ts);

CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY, created REAL NOT NULL, updated REAL NOT NULL, goal TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'agent', status TEXT NOT NULL DEFAULT 'pending', priority INTEGER NOT NULL DEFAULT 5,
  due REAL, parent_id INTEGER REFERENCES tasks(id), channel TEXT NOT NULL DEFAULT 'desk',
  plan TEXT, checkpoint TEXT NOT NULL DEFAULT '{}', attempts INTEGER NOT NULL DEFAULT 0,
  budget TEXT NOT NULL DEFAULT '{}', spent TEXT NOT NULL DEFAULT '{}', result TEXT, error TEXT, worker TEXT);
CREATE INDEX IF NOT EXISTS tasks_status ON tasks(status, priority, due);

CREATE TABLE IF NOT EXISTS steps (
  id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id), idx INTEGER NOT NULL,
  title TEXT NOT NULL, tool TEXT, args TEXT NOT NULL DEFAULT '{}', success TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending', output TEXT, attempts INTEGER NOT NULL DEFAULT 0, started REAL, ended REAL,
  UNIQUE(task_id, idx));

CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY, created REAL NOT NULL, task_id INTEGER, step_id INTEGER, tool TEXT NOT NULL,
  level TEXT NOT NULL, preview TEXT NOT NULL, args TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
  decided REAL, via TEXT, note TEXT);
CREATE INDEX IF NOT EXISTS approvals_open ON approvals(status);

CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, tool TEXT,
  level TEXT, decision TEXT, approval_id INTEGER, task_id INTEGER, model TEXT, cost REAL NOT NULL DEFAULT 0,
  detail TEXT NOT NULL DEFAULT '', prev TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT, 'audit en ajout seul'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT, 'audit en ajout seul'); END;

CREATE TABLE IF NOT EXISTS usage (
  day TEXT NOT NULL, provider TEXT NOT NULL, calls INTEGER NOT NULL DEFAULT 0, tokens INTEGER NOT NULL DEFAULT 0,
  errors INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day, provider));

CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS vectors (
  path TEXT PRIMARY KEY, mtime REAL NOT NULL, model TEXT NOT NULL, dim INTEGER NOT NULL, vec BLOB NOT NULL);

-- v3 : historique de conversation (mémoire courte + épisodique), une ligne par message
CREATE TABLE IF NOT EXISTS conversations (
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, channel TEXT NOT NULL DEFAULT 'desk', role TEXT NOT NULL,
  content TEXT NOT NULL, meta TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS conversations_ts ON conversations(channel, ts);

-- v3 : faits sur l'utilisateur. status : confirmed (dit explicitement ou validé) | auto (déduit, non confirmé) | forgotten
CREATE TABLE IF NOT EXISTS facts (
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, text TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'fact',
  status TEXT NOT NULL DEFAULT 'confirmed', source TEXT NOT NULL DEFAULT '', updated REAL);
CREATE INDEX IF NOT EXISTS facts_status ON facts(status);

-- v3 : cartes (notifications affichées dans le HUD, poussées sur Telegram)
CREATE TABLE IF NOT EXISTS cards (
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, title TEXT NOT NULL, text TEXT NOT NULL, priority TEXT NOT NULL DEFAULT 'normal',
  source TEXT NOT NULL DEFAULT 'jarvis', silent INTEGER NOT NULL DEFAULT 0, pushed INTEGER NOT NULL DEFAULT 0,
  actions TEXT NOT NULL DEFAULT '[]');
"""


def register_schema(sql: str) -> None:
    """Un module ajoute ses propres tables (CREATE TABLE IF NOT EXISTS …). Appliqué aux connexions ouvertes et futures."""
    _extra_schema.append(sql)
    c = getattr(_local, "c", None)
    if c is not None:
        c.executescript(sql)


def conn() -> sqlite3.Connection:
    """Connexion propre au thread courant (sqlite3 n'aime pas le partage entre threads)."""
    c: sqlite3.Connection | None = getattr(_local, "c", None)
    path = str(DB_PATH)
    if c is None or getattr(_local, "path", None) != path:
        c = sqlite3.connect(path, timeout=15, isolation_level=None, check_same_thread=True)
        c.row_factory = sqlite3.Row
        with _init_lock:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.executescript(SCHEMA)
            for extra in _extra_schema:
                c.executescript(extra)
        _local.c, _local.path = c, path
        try:
            DB_PATH.chmod(0o600)
        except OSError:
            pass
    return c


def use(path: pathlib.Path) -> None:
    """Tests : bascule vers une autre base (fichier temporaire)."""
    global DB_PATH
    DB_PATH = path
    _local.c = None


# ─────────── cartes ───────────
def add_card(title: str, text: str, priority: str = "normal", source: str = "jarvis", silent: bool = False,
             actions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    cid = x("INSERT INTO cards(ts,title,text,priority,source,silent,actions) VALUES(?,?,?,?,?,?,?)",
            (time.time(), title, text, priority, source, int(silent), dumps(actions or [])))
    return card(cid) or {}


def card(cid: int) -> dict[str, Any] | None:
    r = one("SELECT * FROM cards WHERE id=?", (cid,))
    if not r:
        return None
    d = dict(r)
    d["silent"], d["pushed"], d["actions"] = bool(d["silent"]), bool(d["pushed"]), loads(d["actions"], [])
    return d


def cards_since(since: int, limit: int = 50) -> list[dict[str, Any]]:
    return [c for c in (card(int(r["id"])) for r in q("SELECT id FROM cards WHERE id>? ORDER BY id LIMIT ?", (since, limit))) if c]


def mark_pushed(cid: int) -> bool:
    """Vrai une seule fois par carte (garantit UN seul envoi Telegram)."""
    return x("UPDATE cards SET pushed=1 WHERE id=? AND pushed=0", (cid,)) == 1


def q(sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    return list(conn().execute(sql, args).fetchall())


def one(sql: str, args: tuple[Any, ...] = ()) -> sqlite3.Row | None:
    r: sqlite3.Row | None = conn().execute(sql, args).fetchone()
    return r


def x(sql: str, args: tuple[Any, ...] = ()) -> int:
    """Exécute ; renvoie lastrowid (INSERT) ou le nombre de lignes touchées."""
    cur = conn().execute(sql, args)
    return int(cur.lastrowid or 0) if sql.lstrip().upper().startswith("INSERT") else cur.rowcount


class tx:
    """Transaction explicite (BEGIN IMMEDIATE) : `with db.tx(): ...`."""

    def __enter__(self) -> sqlite3.Connection:
        c = conn()
        c.execute("BEGIN IMMEDIATE")
        return c

    def __exit__(self, et: Any, ev: Any, tb: Any) -> None:
        conn().execute("ROLLBACK" if et else "COMMIT")


def dumps(o: Any) -> str:
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"))


def loads(s: str | None, default: Any = None) -> Any:
    if not s:
        return default
    try:
        return json.loads(s)
    except ValueError:
        return default


# ─────────── kv ───────────
def kv_get(key: str, default: str | None = None) -> str | None:
    r = one("SELECT value FROM kv WHERE key=?", (key,))
    return str(r["value"]) if r else default


def kv_set(key: str, value: str) -> None:
    x("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


# ─────────── événements ───────────
def emit_event(source: str, kind: str, payload: dict[str, Any] | None = None) -> int:
    return x("INSERT INTO events(ts,source,kind,payload) VALUES(?,?,?,?)", (time.time(), source, kind, dumps(payload or {})))


def open_events(limit: int = 50) -> list[sqlite3.Row]:
    return q("SELECT * FROM events WHERE handled=0 ORDER BY ts LIMIT ?", (limit,))


def mark_event(eid: int, handled: int = 1) -> None:
    x("UPDATE events SET handled=? WHERE id=?", (handled, eid))


# ─────────── audit (ajout seul, chaîne de hachage) ───────────
def audit(actor: str, action: str, tool: str | None = None, level: str | None = None, decision: str | None = None,
          approval_id: int | None = None, task_id: int | None = None, model: str | None = None, cost: float = 0.0,
          detail: str = "") -> int:
    with _audit_lock, tx():
        last = one("SELECT hash FROM audit ORDER BY id DESC LIMIT 1")
        prev = str(last["hash"]) if last else "0" * 64
        ts = time.time()
        body = dumps([ts, actor, action, tool, level, decision, approval_id, task_id, model, cost, detail[:2000], prev])
        h = hashlib.sha256(body.encode()).hexdigest()
        return x("INSERT INTO audit(ts,actor,action,tool,level,decision,approval_id,task_id,model,cost,detail,prev,hash) "
                 "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (ts, actor, action, tool, level, decision, approval_id, task_id, model, cost, detail[:2000], prev, h))


def audit_verify() -> tuple[bool, int]:
    """(chaîne intacte ?, nombre de lignes). Recalcule chaque empreinte."""
    prev, n = "0" * 64, 0
    for r in q("SELECT * FROM audit ORDER BY id"):
        body = dumps([r["ts"], r["actor"], r["action"], r["tool"], r["level"], r["decision"], r["approval_id"],
                      r["task_id"], r["model"], r["cost"], r["detail"], prev])
        if r["prev"] != prev or hashlib.sha256(body.encode()).hexdigest() != r["hash"]:
            return False, n
        prev, n = str(r["hash"]), n + 1
    return True, n


def audit_tail(limit: int = 50) -> Iterator[dict[str, Any]]:
    for r in q("SELECT id,ts,actor,action,tool,level,decision,approval_id,task_id,model,detail FROM audit ORDER BY id DESC LIMIT ?", (limit,)):
        yield dict(r)


# ─────────── quotas / usage ───────────
def today() -> str:
    return time.strftime("%Y-%m-%d")


def usage_add(provider: str, calls: int = 1, tokens: int = 0, errors: int = 0) -> None:
    x("INSERT INTO usage(day,provider,calls,tokens,errors) VALUES(?,?,?,?,?) ON CONFLICT(day,provider) DO UPDATE SET "
      "calls=calls+excluded.calls, tokens=tokens+excluded.tokens, errors=errors+excluded.errors",
      (today(), provider, calls, tokens, errors))


def usage_today(provider: str) -> dict[str, int]:
    r = one("SELECT calls,tokens,errors FROM usage WHERE day=? AND provider=?", (today(), provider))
    return {"calls": int(r["calls"]), "tokens": int(r["tokens"]), "errors": int(r["errors"])} if r else {"calls": 0, "tokens": 0, "errors": 0}


def usage_all_today() -> list[dict[str, Any]]:
    return [dict(r) for r in q("SELECT provider,calls,tokens,errors FROM usage WHERE day=? ORDER BY calls DESC", (today(),))]
