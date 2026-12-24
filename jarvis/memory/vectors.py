"""Embeddings LOCAUX des souvenirs (Ollama, bge-m3) : rien ne part sur Internet.

Vecteurs en cache dans jarvis.db (table vectors, clé = empreinte du contenu : un souvenir inchangé n'est jamais ré-encodé),
encodage en arrière-plan, question encodée en 1,2 s au plus ; au-delà, ou sans Ollama, la recherche passe en mots-clés seuls."""
from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
from typing import Callable

import numpy as np

from jarvis import db
from jarvis.log import log
from jarvis.memory.index import Doc

# Souvenir retenu « par le sens » : cos ≥ SIM_MIN ET écart à la moyenne des cos de la question ≥ GAP_MIN (calibré avec bge-m3 sur
# evals/retrieval.jsonl et 16 questions hors sujet : les hors-sujet ont un profil plat, écart ≤ 0,10 ; les paraphrases ≥ 0,11).
SIM_MIN = 0.47
GAP_MIN = 0.12
QUERY_TIMEOUT = 1.2
DOWN_S = 120              # Ollama absent ou lent : pas de nouvel essai avant 2 min
Embedder = Callable[[list[str]], list[list[float]]]
ERRORS = (urllib.error.URLError, OSError, RuntimeError, ValueError)


def ollama(base: str, model: str, timeout: float) -> Embedder:
    def embed(texts: list[str]) -> list[list[float]]:
        body = json.dumps({"model": model, "input": texts, "truncate": True, "keep_alive": "24h"}).encode()
        req = urllib.request.Request(base.rstrip("/") + "/api/embed", body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
        if "embeddings" not in data:
            raise RuntimeError(str(data.get("error", "réponse sans embeddings"))[:200])
        return [list(map(float, v)) for v in data["embeddings"]]
    return embed


class Vectors:
    def __init__(self, model: str, base: str, embed: Embedder | None = None) -> None:
        self.model = model
        self.embed_docs: Embedder = embed or ollama(base, model, 120)
        self.embed_query: Embedder = embed or ollama(base, model, QUERY_TIMEOUT)
        self.vecs: dict[str, np.ndarray] = {}         # clé du souvenir -> vecteur normé
        self.hashes: dict[str, str] = {}
        self.down_until = 0.0
        self.lock = threading.Lock()
        self.busy = threading.Lock()                  # un seul encodage de fond à la fois
        self.qcache: dict[str, np.ndarray] = {}
        self._mat: tuple[list[str], np.ndarray] | None = None

    def available(self) -> bool:
        return time.time() >= self.down_until

    def _fail(self, e: Exception) -> None:
        self.down_until = time.time() + DOWN_S
        log(f"mémoire : embeddings indisponibles ({type(e).__name__}: {str(e)[:80]}), mots-clés seuls")

    def digest(self, d: Doc) -> str:
        return hashlib.sha1(f"{self.model}|{d.embed_text()}".encode()).hexdigest()

    def attach(self, docs: list[Doc]) -> list[Doc]:
        """Reprend en base les vecteurs déjà calculés, oublie ceux des souvenirs disparus ; renvoie les souvenirs à encoder."""
        want = {d.key: self.digest(d) for d in docs}
        stale = [k for k, h in want.items() if self.hashes.get(k) != h]
        hs = sorted({want[k] for k in stale})
        found: dict[str, np.ndarray] = {}
        for j in range(0, len(hs), 500):
            chunk = hs[j:j + 500]
            for r in db.q(f"SELECT path, vec FROM vectors WHERE model=? AND path IN ({','.join('?' * len(chunk))})",
                          (self.model, *chunk)):
                found[str(r["path"])] = np.frombuffer(r["vec"], dtype=np.float32)
        todo: set[str] = set()
        with self.lock:
            for k in [k for k in self.vecs if k not in want]:
                del self.vecs[k], self.hashes[k]
            for k in stale:
                if want[k] in found:
                    self.vecs[k], self.hashes[k] = found[want[k]], want[k]
                else:
                    self.vecs.pop(k, None)
                    self.hashes.pop(k, None)
                    todo.add(k)
            self._mat = None
        return [d for d in docs if d.key in todo]

    def sync(self, docs: list[Doc]) -> int:
        """Encode les souvenirs sans vecteur (appelé en arrière-plan). Renvoie le nombre de souvenirs encodés."""
        if not self.available() or not self.busy.acquire(blocking=False):
            return 0
        try:
            todo, n = self.attach(docs), 0
            for j in range(0, len(todo), 16):
                chunk = todo[j:j + 16]
                try:
                    raw = self.embed_docs([d.embed_text() for d in chunk])
                except ERRORS as e:
                    self._fail(e)
                    break
                rows = []
                for d, v in zip(chunk, raw):
                    a = np.asarray(v, dtype=np.float32)
                    a /= (np.linalg.norm(a) or 1.0)
                    rows.append((d.key, self.digest(d), a))
                    db.x("INSERT OR REPLACE INTO vectors(path,mtime,model,dim,vec) VALUES(?,?,?,?,?)",
                         (rows[-1][1], time.time(), self.model, len(a), a.tobytes()))
                with self.lock:
                    for k, h, a in rows:
                        self.vecs[k], self.hashes[k] = a, h
                    self._mat = None
                n += len(rows)
            return n
        finally:
            self.busy.release()

    def _query(self, q: str) -> np.ndarray:
        v = self.qcache.get(q)
        if v is None:
            a = np.asarray(self.embed_query([q])[0], dtype=np.float32)
            v = a / (np.linalg.norm(a) or 1.0)
            if len(self.qcache) > 256:
                self.qcache.clear()
            self.qcache[q] = v
        return v

    def sims(self, q: str) -> dict[str, float]:
        """Cosinus de la question avec chaque souvenir encodé ; {} si Ollama ne répond pas à temps."""
        if not self.vecs or not self.available():
            return {}
        try:
            qv = self._query(q)
        except ERRORS as e:
            self._fail(e)
            return {}
        with self.lock:
            if self._mat is None:
                keys = list(self.vecs)
                self._mat = (keys, np.vstack([self.vecs[k] for k in keys]))
            keys, mat = self._mat
        if mat.shape[1] != qv.shape[0]:
            return {}
        return dict(zip(keys, (mat @ qv).tolist()))
