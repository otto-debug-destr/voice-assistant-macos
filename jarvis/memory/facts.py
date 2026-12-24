"""Faits sur l'utilisateur (table facts) : confirmés (dits explicitement) ou déduits des conversations (capture automatique,
sans jamais poser de question). Rendus dans notes/Mémoire/Faits.md, fichier généré et lisible."""
from __future__ import annotations

import datetime
import difflib
import json
import pathlib
import re
import sqlite3
import time
from typing import Any

from jarvis import db
from jarvis.log import log
from jarvis.memory import phrasing
from jarvis.memory.index import LIGATURES, toks
from jarvis.text import fold

ACTIVE = ("confirmed", "auto")
# Faits à valeur unique : le plus récent remplace l'ancien (« je m'appelle Alexandre » corrige « Alexandr »).
# (motif sur le fait, à la 3e personne ; motif sur la phrase de l'utilisateur qui autorise un fait DÉDUIT à remplacer un fait confirmé)
SLOTS = {
    "nom": (re.compile(r"^l'utilisateur (s'appelle|se nomme|se prenomme|a pour (pre)?nom)\b|\b(pre)?nom de l'utilisateur\b"),
            re.compile(r"\b(je m'?appelle|mon (pre)?nom (c'est|est)|appelle[- ]moi)\b")),
    "age": (re.compile(r"^l'utilisateur a \d{1,3} ans\b"), re.compile(r"\bj'?ai \d{1,3} ans\b")),
    "ville": (re.compile(r"^l'utilisateur (habite|vit|reside|demeure) (a|au|aux|en|dans)\b"),
              re.compile(r"\b(j'?habite|je vis|je reside|je demeure) (a|au|aux|en|dans)\b|\bje viens de demenager\b")),
}

# Capture : filtre gratuit AVANT tout appel modèle. Il faut une affirmation durable à la 1re personne.
DURABLE = re.compile("|".join([
    r"\bje m'?appelle\b|\bmon (pre)?nom\b|\bj'?ai \d{1,3} ans\b|\bje suis nee?\b|\bmon anniversaire\b|\bje suis (originaire|d'origine)\b",
    r"\bj'?habite\b|\bje vis (a|au|aux|en|dans|avec|seule?)\b|\bje viens de demenager\b",
    r"\bj'?etudie\b|\bje suis (etudiante?|en (m1|m2|l1|l2|l3|master|licence|bachelor|prepa|\w+ annee))\b"
    r"|\bmon (ecole|master|cursus|diplome)\b|\bma (fac|formation|promo|licence)\b|\bmes (etudes|cours|partiels|examens)\b",
    r"\bje (travaille|bosse)\b|\bmon (travail|boulot|job|stage|alternance|entreprise|patron|manager|chef|metier|poste|salaire)\b"
    r"|\bje suis (developpeuse?|ingenieure?|freelance|auto-?entrepreneur|stagiaire|alternante?|salariee?)\b",
    r"\b(mon|ma|mes) (pere|mere|parents|freres?|soeurs?|copain|copine|femme|mari|fils|filles?|enfants?|amie?s?|meilleure? amie?"
    r"|colocs?|colocataires?|chien|chat|grand[- ]?(pere|mere)|oncle|tante|cousine?|compagne|compagnon|fiancee?|famille)\b",
    r"\bj'?(aime|adore|deteste|apprecie|kiffe)\b|\bje n'?aime pas\b|\bje (prefere|suis fan|suis allergique|suis vegetarien|suis vegan"
    r"|ne mange pas|ne bois pas|supporte)\b|\bmon \w+ prefere\b|\bma \w+ preferee\b",
    r"\bje me (leve|couche|reveille)\b|\b(chaque|tous les|toutes les) (matins?|soirs?|jours|semaines?|nuits|lundis?|mardis?|mercredis?"
    r"|jeudis?|vendredis?|samedis?|dimanches?)\b|\bd'?habitude\b|\ben general je\b|\bje fais (du|de la) \w+"
    r"|\bje vais (a la salle|courir|nager)\b|\bje joue (au|a la|du|de la)\b",
    r"\b(appelle|appelez)[- ]moi\b|\b(tutoie|vouvoie)[- ]moi\b|\bje (veux|voudrais|prefere|aimerais) que tu\b"
    r"|\bsois plus (bref|court|concis|direct)\b|\bdesormais\b|\bdorenavant\b|\ba l'avenir\b|\ba partir de maintenant\b"
    r"|\b(arrete|cesse) de\b|\bne (me )?(dis|parle|reponds) plus\b",
]))
EPHEMERAL = re.compile(r"\b(ce soir|ce matin|cet apres-midi|aujourd'?hui|tout a l'heure|demain|hier|en ce moment|tout de suite)\b")
STANDING = re.compile(r"\b(desormais|dorenavant|a l'avenir|a partir de maintenant|chaque|tous les|toutes les|d'?habitude)\b")
NEG = re.compile(r"\b(ne|n'|pas|jamais|plus aucun|plus du tout)\b")
QUESTION = re.compile(r"^\W*(quel|quelle|quels|quelles|qui|que|quoi|combien|comment|pourquoi|quand|ou|est-ce|peux|pouvez|peut|donne|dis"
                      r"|explique|resume|calcule|cherche|trouve|ouvre|mets|lance|joue|souviens|rappelle|retiens|oublie)\b")

EXTRACT = (
    "Tu extrais la mémoire durable d'un assistant personnel à partir du MESSAGE de l'utilisateur, et de lui seul. "
    "Garde uniquement ce qu'il affirme explicitement sur lui-même et qui restera vrai longtemps : identité, ville, études, travail, "
    "proches, goûts, habitudes, préférences sur la façon dont l'assistant doit se comporter. Ignore les questions, les demandes "
    "ponctuelles, les projets de la journée et tout ce qui est incertain. Chaque fait : une phrase courte en français, à la 3e personne, "
    "qui commence par « L'utilisateur » (ou par le proche dont il s'agit), compréhensible seule. Au plus 3 faits. Recopie les noms "
    "propres exactement comme ils sont écrits. Réponds en JSON strict : {\"facts\": [\"…\"]}, ou {\"facts\": []} au moindre doute.")


def _f(t: str) -> str:
    return fold(t.translate(LIGATURES)).replace("’", "'").strip()


def _norm(t: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", _f(t)))


def slot(text: str) -> str | None:
    f = _f(text)
    return next((name for name, (pat, _) in SLOTS.items() if pat.search(f)), None)


def negated(t: str) -> bool:
    return bool(NEG.search(_f(t)))


def similar(a: str, b: str) -> bool:
    """Même fait : texte normalisé égal, mots-clés presque identiques (un mot d'écart) ou texte très proche ; jamais si l'un
    des deux est à la forme négative et pas l'autre."""
    na, nb = _norm(a), _norm(b)
    if na == nb:
        return True
    if negated(a) != negated(b):
        return False
    ta, tb = set(toks(a)), set(toks(b))
    small, big = sorted((ta, tb), key=len)
    if len(small) >= 2 and small <= big and len(big) - len(small) <= 1:
        return True
    return difflib.SequenceMatcher(None, na, nb).ratio() >= 0.9


def contradicts(a: str, b: str) -> bool:
    """« aime le jazz » / « n'aime pas le jazz » : mêmes mots-clés, forme opposée."""
    ta = set(toks(a))
    return bool(ta) and ta == set(toks(b)) and negated(a) != negated(b)


def normalize(text: str) -> str:
    return phrasing.to_third(phrasing.clean(text.replace("’", "'")))[:240]


def add(text: str, status: str = "confirmed", source: str = "user", ts: float | None = None, said: str = "") -> dict[str, Any]:
    """Ajoute un fait, dédoublonné (texte normalisé + similarité). Le plus récent remplace un fait à valeur unique (nom, âge,
    ville) ou contraire ; un fait déduit ne remplace jamais un fait confirmé (sauf identité redite par l'utilisateur : said)
    et n'est jamais réappris s'il a été oublié. said : phrase de l'utilisateur à l'origine d'un fait déduit.
    Renvoie {"id", "text", "new"} (id 0 : fait ignoré)."""
    text = normalize(text)
    if len(text) < 3:
        return {"id": 0, "text": text, "new": False}
    now = ts or time.time()
    sl = slot(text)
    with db.tx():
        rows = db.q("SELECT id, text, status, kind FROM facts ORDER BY id")
        dup = next((r for r in rows if similar(r["text"], text)
                    and not (sl and r["kind"] == sl and _norm(r["text"]) != _norm(text))), None)
        if dup is not None:
            if dup["status"] == "forgotten" and status == "auto":
                return {"id": 0, "text": text, "new": False}
            if dup["status"] == status or (dup["status"] == "confirmed" and status == "auto"):
                db.x("UPDATE facts SET updated=? WHERE id=?", (now, dup["id"]))
                return {"id": int(dup["id"]), "text": str(dup["text"]), "new": False}
        current = [r for r in rows if r["status"] in ACTIVE and (dup is None or r["id"] != dup["id"])
                   and ((sl and r["kind"] == sl) or contradicts(r["text"], text))]
        protected = status == "auto" and not (sl and SLOTS[sl][1].search(_f(said)))
        if protected and any(r["status"] == "confirmed" for r in current):
            return {"id": 0, "text": text, "new": False}
        for r in current:                             # le plus récent l'emporte : l'ancien reste en base, « forgotten »
            db.x("UPDATE facts SET status='forgotten', updated=? WHERE id=?", (now, r["id"]))
        if dup is not None:
            db.x("UPDATE facts SET status=?, text=?, source=?, updated=? WHERE id=?", (status, text, source, now, dup["id"]))
            return {"id": int(dup["id"]), "text": text, "new": False}
        fid = db.x("INSERT INTO facts(ts,text,kind,status,source,updated) VALUES(?,?,?,?,?,?)",
                   (now, text, sl or "fact", status, source, now))
    return {"id": fid, "text": text, "new": True}


def active() -> list[sqlite3.Row]:
    """Faits connus : confirmés d'abord (identité en tête), puis déduits ; chacun par ancienneté."""
    return db.q("SELECT * FROM facts WHERE status IN ('confirmed','auto') ORDER BY status='auto', kind='fact', ts")


def forget(ids: list[int]) -> None:
    now = time.time()
    for i in ids:
        db.x("UPDATE facts SET status='forgotten', updated=? WHERE id=?", (now, i))


def day(ts: float) -> str:
    return datetime.date.fromtimestamp(ts).isoformat()


def render(path: pathlib.Path) -> bool:
    """Réécrit Faits.md s'il a changé. Renvoie vrai si le fichier a été écrit."""
    rows = active()
    conf = [f"- {r['text']} (retenu le {day(r['ts'])})" for r in rows if r["status"] == "confirmed"]
    auto = [f"- {r['text']} (déduit le {day(r['ts'])})" for r in rows if r["status"] == "auto"]
    body = ("# Faits\n\nMémoire de Jarvis, générée automatiquement : ne modifiez pas ce fichier.\n"
            "Pour ajouter ou corriger un fait, dites « souviens-toi que… » ; pour en retirer un, « oublie que… ».\n\n"
            "## Confirmés\n" + ("\n".join(conf) or "- Aucun.") +
            "\n\n## Déduits des conversations (non confirmés)\n" + ("\n".join(auto) or "- Aucun.") + "\n")
    if path.exists() and path.read_text(encoding="utf-8") == body:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)
    return True


# ─────────── capture automatique ───────────
def worth(text: str) -> bool:
    """Affirmation durable à la 1re personne (identité, ville, études, travail, proches, goûts, habitudes, préférences) ?"""
    t = _f(text)
    if len(t) < 8 or "?" in t or QUESTION.match(t) or not DURABLE.search(t):
        return False
    return not (EPHEMERAL.search(t) and not STANDING.search(t))


def extract(user_text: str, known: list[str]) -> list[str]:
    """UN appel modèle (niveau fast, JSON) : 0 à 3 faits courts à la 3e personne."""
    from jarvis import llm
    ctx = "Date du jour : " + datetime.date.today().isoformat()
    if known:
        ctx += "\nDéjà connu (ne pas répéter) :\n" + "\n".join(f"- {k}" for k in known[:12])
    raw = llm.complete([{"role": "system", "content": EXTRACT + "\n\n" + ctx}, {"role": "user", "content": user_text[:1200]}],
                       tier="fast", max_tokens=300, json_mode=True)
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        return []
    items = (data.get("facts") or data.get("items") or []) if isinstance(data, dict) else []
    out = []
    for it in items[:3] if isinstance(items, list) else []:
        t = it.get("text", "") if isinstance(it, dict) else it
        t = " ".join(t.split()) if isinstance(t, str) else ""
        if 8 <= len(t) <= 200 and "?" not in t:
            out.append(t)
    return out


def capture(user_text: str) -> list[int]:
    """Capture silencieuse après un échange : filtre gratuit, puis extraction ; renvoie les ids des faits nouveaux (statut auto)."""
    if not worth(user_text):
        return []
    try:
        found = extract(user_text, [str(r["text"]) for r in active() if r["status"] == "confirmed"])
    except Exception as e:  # noqa: BLE001 — une capture ratée ne doit jamais gêner la conversation
        log("mémoire : capture ignorée :", f"{type(e).__name__}: {str(e)[:120]}")
        return []
    return [r["id"] for r in (add(t, "auto", "capture", said=user_text) for t in found) if r["new"]]
