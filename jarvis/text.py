"""Outils de texte communs : normalisation, mots-clés (BM25), texte prononçable."""
from __future__ import annotations

import re
import unicodedata

STOP = set("""le la les un une des du de d l et ou a au aux en dans sur pour par avec sans ce cette ces est sont ete etre
a ai as avons ont il elle ils elles je tu nous vous on que qui quoi dont ne pas plus se sa son ses mon ma mes ton ta tes
the of and to in is are was for on with at by from as an it this that be or what who how when where quel quelle quels
quelles combien comment pourquoi quand y moi toi lui leur eux me te lui mon ton notre votre alors aussi bien tres plus moins si sinon donc car mais fait faire fais peux veux dois dit dis sincerement franchement jarvis""".split())


def fold(s: str) -> str:
    """minuscules, sans accents."""
    s = unicodedata.normalize("NFKD", (s or "").lower().replace("œ", "oe").replace("æ", "ae"))
    return "".join(c for c in s if not unicodedata.combining(c))


def stem(w: str) -> str:
    for suf in ("ements", "ement", "ations", "ation", "ees", "ee", "es", "s", "x"):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[: -len(suf)]
    return w


def tokens(s: str) -> list[str]:
    return [stem(w) for w in re.findall(r"[a-z0-9]+", fold(s)) if w not in STOP and len(w) > 1]


def speakable(text: str) -> str:
    """Texte lisible à voix haute : symboles monétaires en mots, pas de markdown ni de liens."""
    t = re.sub(r"https?://\S+", "", text or "")
    t = re.sub(r"\$\s?([\d][\d,\.]*)", r"\1 dollars", t)
    t = re.sub(r"€\s?([\d][\d,\. ]*)", r"\1 euros", t)
    t = re.sub(r"([\d][\d,\. ]*)\s?€", r"\1 euros", t)
    t = re.sub(r"[*_#`>|~^]+", "", t)
    return re.sub(r"\s+", " ", t).strip()
