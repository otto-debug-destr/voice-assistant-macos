"""Tournures des faits : « je » → « l'utilisateur » (stockage, prompt) et « l'utilisateur » → « vous » (lecture à voix haute)."""
from __future__ import annotations

import re

# « souviens-toi que … », « retiens : … », « oublie que … » : la commande n'appartient pas au fait.
COMMAND = re.compile(
    r"^\W*(?:jarvis\W+)?(?:(?:souviens|rappelle)[- ]toi(?:\s+bien)?\s+(?:du fait que\s+|que\s+|qu['’]|de\s+|d['’])"
    r"|(?:retiens|m[ée]morise|note|n['’]oublie pas|oublie|efface|supprime)(?:\s+bien)?\s*(?:que\s+|qu['’]|le fait que\s+|:\s*))\s*",
    re.I)
FORGET = re.compile(r"^\W*(?:jarvis\W+)?(?:oublie|efface|supprime)(?:\s+de ta m[ée]moire)?"
                    r"(?:\s+(?:le fait\s+)?que\s+|\s+qu['’]|\s*:\s*|\s+)", re.I)

_PRO = r"me\s+|m['’]|y\s+|en\s+|le\s+|la\s+|les\s+|l['’]|lui\s+|leur\s+"
_FIRST = re.compile(rf"\b(?:je\s+|j['’])(?P<neg>ne\s+|n['’])?(?P<pro>(?:{_PRO})*)(?P<verb>[^\W\d_]+)", re.I)
_IRREG3 = {"suis": "est", "ai": "a", "vais": "va"}
_POSS3 = {"mon": "son", "ma": "sa", "mes": "ses"}

_SUBJ = re.compile(r"^(?:l['’]utilisateur|il|elle)\s+(?P<neg>ne\s+|n['’])?(?P<pro>se\s+|s['’])?"
                   r"(?P<obj>(?:(?:y|en|le|la|les|lui|leur)\s+|l['’])*)(?P<verb>[^\W\d_]+)", re.I)
_IRREG2 = {
    "est": "êtes", "a": "avez", "va": "allez", "fait": "faites", "dit": "dites", "peut": "pouvez", "veut": "voulez",
    "doit": "devez", "sait": "savez", "vit": "vivez", "prend": "prenez", "apprend": "apprenez", "comprend": "comprenez",
    "boit": "buvez", "vient": "venez", "revient": "revenez", "tient": "tenez", "connait": "connaissez", "connaît": "connaissez",
    "dort": "dormez", "part": "partez", "sort": "sortez", "suit": "suivez", "lit": "lisez", "écrit": "écrivez", "met": "mettez",
    "croit": "croyez", "voit": "voyez", "appelle": "appelez", "rappelle": "rappelez", "jette": "jetez", "achète": "achetez",
    "préfère": "préférez", "espère": "espérez", "lève": "levez", "mène": "menez", "emmène": "emmenez", "nomme": "nommez",
}
_POSS2 = {"son": "votre", "sa": "votre", "ses": "vos"}
_VOWEL = "aeiouyéèêëàâîïôûœh"


def _case(src: str, dst: str) -> str:
    return dst[:1].upper() + dst[1:] if src[:1].isupper() else dst


def _verb3(v: str) -> str:
    low = v.lower()
    if low in _IRREG3:
        return _IRREG3[low]
    if low.endswith(("ds", "ts")):
        return v[:-1]                     # prends -> prend, mets -> met
    if low.endswith(("s", "x")):
        return v[:-1] + "t"               # finis -> finit, peux -> peut
    return v                              # aime, habite (1er groupe : même forme)


def clean(text: str) -> str:
    """Retire la commande éventuelle, les espaces et la ponctuation finale."""
    t = " ".join(COMMAND.sub("", (text or "").strip(), count=1).split()).strip(" .;,")
    return t[:1].upper() + t[1:]


def to_third(text: str) -> str:
    """« je m'appelle Alexandre » -> « L'utilisateur s'appelle Alexandre » ; « mon frère » -> « son frère »."""
    def first(m: re.Match[str]) -> str:
        pro = "".join("se " if p.strip().lower() == "me" else "s'" if p.lower().startswith("m") else p
                      for p in re.findall(_PRO, m["pro"], re.I))
        return "l'utilisateur " + (m["neg"] or "") + pro + _verb3(m["verb"])

    t = _FIRST.sub(first, text)
    t = re.sub(r"\b(mon|ma|mes)\b", lambda m: _case(m[1], _POSS3[m[1].lower()]), t, flags=re.I)
    return t[:1].upper() + t[1:]


def _verb2(v: str) -> str:
    low = v.lower()
    if low in _IRREG2:
        return _IRREG2[low]
    if low.endswith("e"):
        return v[:-1] + "ez"              # habite -> habitez
    if low.endswith("it"):
        return v[:-1] + "ssez"            # finit -> finissez
    return v


def to_vous(text: str) -> str:
    """« L'utilisateur s'appelle Alexandre » -> « vous vous appelez Alexandre » (pour répondre à « que sais-tu de moi ? »)."""
    t = re.sub(r"\b(le|la|les) ([^\W\d_]+) de l['’]utilisateur\b",
               lambda m: ("vos " if m[1].lower() == "les" else "votre ") + m[2], text, flags=re.I)
    m = _SUBJ.match(t)
    if m:
        nxt = ("vous " if m["pro"] else "") + m["obj"]
        verb = _verb2(m["verb"])
        neg = ("n'" if (nxt or verb)[:1].lower() in _VOWEL else "ne ") if m["neg"] else ""
        t = "vous " + neg + nxt + verb + t[m.end():]
    if m or re.match(r"^(son|sa|ses)\b", t, re.I):
        t = re.sub(r"\b(son|sa|ses)\b", lambda x: _POSS2[x[1].lower()], t, flags=re.I)
    return re.sub(r"\bl['’]utilisateur\b", "vous", t, flags=re.I)


def que(items: list[str]) -> str:
    """« que A, que B et qu'C » : énumération parlée."""
    parts = [("qu'" if it[:1].lower() in _VOWEL.replace("h", "") else "que ") + it for it in items]
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " et " + parts[-1]
