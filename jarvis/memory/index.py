"""Index BM25 des souvenirs (notes, faits, échanges), en segments indépendants qui partagent les mêmes statistiques.

Un segment se reconstruit seul (notes au rechargement, faits à chaque changement) ou grandit par ajout (échanges) :
la recherche reste en quelques millisecondes sur des milliers de souvenirs."""
from __future__ import annotations

import dataclasses
import math
import re
from typing import Callable, Iterable, Iterator

from jarvis import text

KINDS = ("note", "fact", "episode")
# Mots sans valeur pour retrouver un souvenir (en plus de jarvis.text.STOP).
MSTOP = {"utilisateur", "qu", "ca", "va", "bonjour", "salut", "merci", "ok", "oui", "non", "euh", "bah", "bon", "voila", "hein"}


LIGATURES = str.maketrans({"œ": "oe", "Œ": "Oe", "æ": "ae", "Æ": "Ae"})     # text.fold ne les décompose pas


def toks(s: str) -> list[str]:
    """Mots-clés (racines) ; les mots vides le restent après racinisation (« faites » -> « fait »)."""
    return [w for w in text.tokens(s.translate(LIGATURES)) if w not in MSTOP and w not in text.STOP]


@dataclasses.dataclass
class Doc:
    key: str                  # « note:12 », « fact:3 », « episode:57 »
    kind: str                 # note | fact | episode
    ref: int                  # id du nœud du graphe, du fait ou du message de l'utilisateur
    title: str
    text: str
    ts: float
    path: str = ""
    channel: str = ""
    status: str = ""          # faits : confirmed | auto ; échanges : said | chat
    terms: frozenset[str] = frozenset()

    def embed_text(self) -> str:
        return (f"{self.title}\n" if self.kind == "note" else "") + self.text[:2000]


class Segment:
    def __init__(self, docs: Iterable[Doc] = ()) -> None:
        self.docs: list[Doc] = []
        self.tf: list[dict[str, int]] = []
        self.titles: list[set[str]] = []
        self.dl: list[int] = []
        self.post: dict[str, list[int]] = {}
        self.df: dict[str, int] = {}
        self.total = 0
        for d in docs:
            self.add(d)

    def add(self, d: Doc) -> None:
        body, title = toks(d.text), set(toks(d.title))
        tf: dict[str, int] = {}
        for w in body:
            tf[w] = tf.get(w, 0) + 1
        d.terms = frozenset(tf) | title
        i = len(self.docs)
        self.docs.append(d)
        self.tf.append(tf)
        self.titles.append(title)
        self.dl.append(len(body) or 1)
        self.total += len(body) or 1
        for w in d.terms:
            self.post.setdefault(w, []).append(i)
            self.df[w] = self.df.get(w, 0) + 1


class Index:
    def __init__(self) -> None:
        self.seg: dict[str, Segment] = {k: Segment() for k in KINDS}

    def replace(self, kind: str, docs: Iterable[Doc]) -> None:
        self.seg[kind] = Segment(docs)

    def add(self, kind: str, docs: Iterable[Doc]) -> None:
        for d in docs:
            self.seg[kind].add(d)

    def docs(self, kinds: Iterable[str] = KINDS) -> Iterator[Doc]:
        for k in kinds:
            yield from self.seg[k].docs

    def size(self) -> int:
        return sum(len(s.docs) for s in self.seg.values())

    def idf(self, w: str, n: int) -> float:
        df = sum(s.df.get(w, 0) for s in self.seg.values())
        return math.log(1 + (n - df + 0.5) / (df + 0.5))

    def bm25(self, qt: set[str], kinds: Iterable[str] = KINDS, pred: Callable[[Doc], bool] | None = None,
             limit: int = 30) -> list[tuple[float, Doc]]:
        n = self.size()
        if not n or not qt:
            return []
        avg = sum(s.total for s in self.seg.values()) / n
        idf = {w: self.idf(w, n) for w in qt}
        out: list[tuple[float, Doc]] = []
        for kind in kinds:
            s = self.seg[kind]
            scores: dict[int, float] = {}
            for w in qt:
                for i in s.post.get(w, ()):
                    f = s.tf[i].get(w, 0)
                    sc = idf[w] * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * s.dl[i] / avg)) if f else 0.0
                    if w in s.titles[i]:
                        sc += idf[w] * 3                     # un mot du titre pèse plus
                    scores[i] = scores.get(i, 0.0) + sc
            out += [(sc, s.docs[i]) for i, sc in scores.items() if sc > 0 and (pred is None or pred(s.docs[i]))]
        out.sort(key=lambda x: -x[0])
        return out[:limit]


    def weights(self, qt: set[str]) -> dict[str, float]:
        n = self.size()
        return {w: self.idf(w, n) for w in qt}


def coverage(qt: set[str], d: Doc, weights: dict[str, float] | None = None) -> float:
    """Part des mots de la question présents dans le souvenir, pondérée par leur rareté si `weights` (idf) est fourni :
    un mot banal (« jour ») ne suffit pas à rendre pertinent un souvenir. Barrière anti-hors-sujet."""
    if not qt:
        return 0.0
    if weights is None:
        return len(qt & d.terms) / len(qt)
    total = sum(weights.values())
    return sum(v for w, v in weights.items() if w in d.terms) / total if total else 0.0


def snippet(body: str, qt: set[str], limit: int) -> str:
    """Les lignes du texte qui contiennent le plus de mots de la question, dans l'ordre d'origine, sans dépasser limit."""
    lines = [ln.strip(" -*\t") for ln in body.splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith("#") and not re.match(r"^Date\s*:", ln)]
    if not lines:
        return ""
    ranked = sorted(range(len(lines)), key=lambda i: (-len(qt & set(toks(lines[i]))), i))
    keep: list[int] = []
    used = 0
    for i in ranked:
        if used and used + len(lines[i]) > limit:
            continue
        keep.append(i)
        used += len(lines[i]) + 1
    out = " ".join(lines[i] for i in sorted(keep))
    return out if len(out) <= limit else out[: max(limit - 1, 0)].rstrip() + "…"
