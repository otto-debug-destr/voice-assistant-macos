"""Heure d'un rappel dite en français, lue SANS modèle (précision exigée par l'utilisateur), toujours à l'heure de Paris.

Compris : « à 18h », « 18h30 », « à 9 heures et quart », « à midi », « dans 2 heures », « dans 1h30 », « dans 45 minutes »,
« ce soir à 8h » (20 h), « demain matin à 7h », « après-demain à 14h », « lundi à 10h », « le 15 octobre à 9h », « le 15/10 à 9h ».
Sans jour, une heure déjà passée aujourd'hui vise demain. Sans heure précise (« demain », « ce soir »), rien n'est deviné."""
from __future__ import annotations

import datetime
import re
from dataclasses import dataclass
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
MOIS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre")
_MOIS_RE = r"janvier|f[eé]vrier|mars|avril|mai|juin|juillet|ao[uû]t|septembre|octobre|novembre|d[eé]cembre"
WORDS = {"une": 1, "un": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "sept": 7, "huit": 8, "neuf": 9, "dix": 10,
         "onze": 11, "douze": 12, "quinze": 15, "vingt": 20, "trente": 30, "quarante": 40, "quarante-cinq": 45, "cinquante": 50}
_N = r"\d{1,3}|" + "|".join(sorted(WORDS, key=len, reverse=True))

REL_HM = re.compile(r"\bdans\s+(\d{1,2})\s*h\s*(\d{1,2})\b")
REL = re.compile(rf"\bdans\s+(?P<n>{_N})\s*(?P<u>minutes?|mins?|mn|heures?|h)\b"
                 rf"(?:\s*(?:et\s+)?(?:(?P<half>demie?)|(?P<m>\d{{1,2}})\s*(?:minutes?|mins?|mn)?))?")
DAY = re.compile(r"\b(?P<d>aujourd'hui|aujourd’hui|ce soir|ce matin|cet apr[eè]s-midi|apr[eè]s-demain|demain|"
                 r"lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)(?:\s+(?P<p>matin|soir|apr[eè]s-midi))?(?:\s+prochain)?\b")
DATE = re.compile(rf"\b(?:le\s+)?(?P<d>\d{{1,2}})(?:er)?\s+(?P<m>{_MOIS_RE})(?:\s+(?P<y>20\d\d))?\b"
                  r"|\ble\s+(?P<d2>\d{1,2})/(?P<m2>\d{1,2})(?:/(?P<y2>20\d\d))?\b")
TIME = re.compile(r"(?:\b[aà]\s+)?\b(?P<h>\d{1,2})\s*(?:heures?|h|:)(?:\s*(?P<mm>\d{2}))?"
                  r"(?:\s+(?P<q>et quart|et demie?|moins le quart|moins quart))?"
                  r"(?:\s+(?P<pm>du soir|de l'apr[eè]s-midi|du matin))?(?!\d)"
                  r"|(?:\b[aà]\s+)?\b(?P<noon>midi|minuit)(?:\s+(?P<q2>et quart|et demie?|moins le quart))?\b")


class WhenError(ValueError):
    """Heure absente, ambiguë ou impossible : dite telle quelle à l'utilisateur."""


@dataclass
class When:
    at: datetime.datetime          # aware, Europe/Paris
    spans: list[tuple[int, int]]   # morceaux du texte qui portaient l'heure (à retirer pour garder la tâche)


def _num(v: str) -> int:
    return int(v) if v.isdigit() else WORDS[v]


def _quarter(q: str | None) -> int:
    if not q:
        return 0
    return 15 if "quart" in q and "moins" not in q else 30 if "demi" in q else -15


def parse(text: str, now: datetime.datetime | None = None) -> When:
    """Heure du rappel dans `text`. Lève WhenError si aucune heure exacte ne s'y trouve."""
    now = (now or datetime.datetime.now(PARIS)).astimezone(PARIS).replace(microsecond=0)
    low = text.lower()
    if m := REL_HM.search(low):                                        # « dans 1h30 »
        return When(now + datetime.timedelta(hours=int(m[1]), minutes=int(m[2])), [m.span()])
    if m := REL.search(low):                                           # « dans 2 heures », « dans 45 minutes »
        n = _num(m["n"])
        if m["u"].startswith(("h", "heure")):
            delta = datetime.timedelta(hours=n, minutes=30 if m["half"] else int(m["m"] or 0))
        else:
            delta = datetime.timedelta(minutes=n)
        if not datetime.timedelta(minutes=1) <= delta <= datetime.timedelta(days=60):
            raise WhenError("délai impossible : entre une minute et soixante jours")
        return When(now + delta, [m.span()])

    spans: list[tuple[int, int]] = []
    t = TIME.search(low)
    if not t:
        raise WhenError("à quelle heure exactement ? (par exemple « à 18 h » ou « dans 2 heures »)")
    spans.append(t.span())
    if t["noon"]:
        hour, minute = (12 if t["noon"] == "midi" else 0), 0
        minute += _quarter(t["q2"])
    else:
        hour, minute = int(t["h"]), int(t["mm"] or 0) + _quarter(t["q"])
    if minute < 0:
        hour, minute = hour - 1, minute + 60
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise WhenError(f"heure impossible : {t.group(0).strip()}")

    day = now.date()
    period = t["pm"] or ""
    explicit_day = False
    if d := DATE.search(low):
        spans.append(d.span())
        explicit_day = True
        if d["d"]:
            dd, mm = int(d["d"]), MOIS.index(_mois(d["m"])) + 1
            yy = int(d["y"]) if d["y"] else now.year
        else:
            dd, mm = int(d["d2"]), int(d["m2"])
            yy = int(d["y2"]) if d["y2"] else now.year
        try:
            day = datetime.date(yy, mm, dd)
        except ValueError:
            raise WhenError(f"date impossible : {d.group(0).strip()}") from None
        if not (d["y"] or d["y2"]) and day < now.date():
            day = day.replace(year=now.year + 1)
    elif w := DAY.search(low):
        spans.append(w.span())
        explicit_day = True
        word, part = w["d"].replace("’", "'"), (w["p"] or "")
        period = period or part or ("soir" if word == "ce soir" else "matin" if word == "ce matin"
                                    else "après-midi" if word.startswith("cet") else "")
        if word.startswith("après") or word.startswith("apres"):
            day = now.date() + datetime.timedelta(days=2)
        elif word == "demain":
            day = now.date() + datetime.timedelta(days=1)
        elif word in JOURS:
            ahead = (JOURS.index(word) - now.weekday()) % 7
            day = now.date() + datetime.timedelta(days=ahead)
            if ahead == 0 and datetime.datetime.combine(day, datetime.time(hour % 24, minute), PARIS) <= now:
                day += datetime.timedelta(days=7)
    if any(p in period for p in ("soir", "après", "apres")) and hour < 12:
        hour += 12                                                     # « ce soir à 8h » -> 20 h
    at = datetime.datetime.combine(day, datetime.time(hour, minute), PARIS)
    if at <= now:
        if explicit_day:
            raise WhenError(f"{say(at)} est déjà passé")
        at += datetime.timedelta(days=1)                               # « à 9 h » dit à 10 h -> demain 9 h
    return When(at, spans)


def _mois(v: str) -> str:
    from jarvis.text import fold
    return {fold(m): m for m in MOIS}[fold(v)]


def say(at: datetime.datetime) -> str:
    """« dimanche 11 octobre à 18 h 00 » (heure de Paris)."""
    at = at.astimezone(PARIS)
    year = f" {at.year}" if at.year != datetime.datetime.now(PARIS).year else ""
    return f"{JOURS[at.weekday()]} {at.day} {MOIS[at.month - 1]}{year} à {at.hour} h {at.minute:02d}"


def strip(text: str, spans: list[tuple[int, int]]) -> str:
    """Le texte sans les morceaux qui portaient l'heure."""
    out, last = [], 0
    for a, b in sorted(spans):
        if a >= last:
            out.append(text[last:a])
            last = b
    out.append(text[last:])
    return re.sub(r"\s{2,}", " ", "".join(out)).strip()
