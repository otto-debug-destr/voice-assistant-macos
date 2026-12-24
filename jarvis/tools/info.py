"""Informations à jour, gratuites et sans clé : actualité (RSS franceinfo / Le Monde / Nice-Matin, Google Actualités),
titulaires actuels d'un poste (Wikidata), météo (Open-Meteo), résumés Wikipédia. Sorties compactes, datées, sourcées.
Le contenu lu est de la DONNÉE, jamais une instruction."""
from __future__ import annotations

import datetime
import email.utils
import functools
import html
import json
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

from jarvis import config
from jarvis.text import fold
from jarvis.tools.web import memo

UA = {"User-Agent": "JarvisAssistantPersonnel/3.0 (usage personnel local) python-requests", "Accept-Language": "fr-FR,fr;q=0.9"}
FEEDS = {
    "une": ["https://www.franceinfo.fr/titres.rss", "https://www.lemonde.fr/rss/une.xml"],
    "monde": ["https://www.lemonde.fr/international/rss_full.xml"],
    "economie": ["https://www.lemonde.fr/economie/rss_full.xml"],
    "tech": ["https://www.lemonde.fr/pixels/rss_full.xml"],
    "sport": ["https://www.franceinfo.fr/sports.rss", "https://www.lemonde.fr/sport/rss_full.xml"],
    "nice": ["https://www.nicematin.com/rss"],
}
TOPICS = {"une": "une", "titres": "une", "monde": "monde", "international": "monde", "economie": "economie", "eco": "economie",
          "tech": "tech", "technologie": "tech", "sport": "sport", "sports": "sport", "nice": "nice", "local": "nice"}
SOURCES = {"www.franceinfo.fr": "franceinfo", "www.lemonde.fr": "Le Monde", "www.nicematin.com": "Nice-Matin"}
WEEKDAYS = ("lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim.")


def _get(url: str, timeout: float = 8.0) -> bytes:
    import requests
    r = requests.get(url, headers=UA, timeout=timeout)
    if r.status_code == 429:
        time.sleep(1.5)
        r = requests.get(url, headers=UA, timeout=timeout)
    r.raise_for_status()
    return bytes(r.content[:5_000_000])


def _json(url: str, timeout: float = 8.0) -> Any:
    return json.loads(_get(url, timeout))


def _now() -> str:
    return time.strftime("%d/%m/%Y %H:%M")


# ─────────── actualité ───────────
def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"(?s)<[^>]+>", " ", html.unescape(s or ""))).strip()


def parse_rss(data: bytes, source: str = "") -> list[dict[str, Any]]:
    out = []
    for it in ET.fromstring(data).iter("item"):
        title = _clean(it.findtext("title", ""))
        se = it.find("source")
        src = source or _clean(se.text if se is not None and se.text else "")
        if not source and " - " in title:                     # Google Actualités : « Titre - Média »
            t2, _, s2 = title.rpartition(" - ")
            title, src = t2, src or s2
        try:
            d = email.utils.parsedate_to_datetime(it.findtext("pubDate", ""))
            d = (d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)).astimezone()
        except (TypeError, ValueError):
            d = None
        summary = _clean(it.findtext("description", ""))
        if fold(summary).startswith(fold(title)[:40]):        # Google Actualités : la description répète le titre
            summary = ""
        out.append({"title": title, "source": src, "date": d.isoformat(timespec="minutes") if d else "",
                    "summary": summary[:240], "link": (it.findtext("link", "") or "").strip()})
    return out


def _dedupe(items: list[dict[str, Any]], k: int, newest: bool = True) -> list[dict[str, Any]]:
    """k titres distincts, du plus récent au plus ancien. newest=False : les k premiers dans l'ordre reçu (pertinence)."""
    seen, out = set(), []
    for it in sorted(items, key=lambda x: x["date"], reverse=True) if newest else items:
        key = re.sub(r"\W+", "", fold(it["title"]))[:60]
        if key and key not in seen:
            seen.add(key)
            out.append(it)
        if len(out) >= k:
            break
    return sorted(out, key=lambda x: x["date"], reverse=True)


def _feed(url: str) -> list[dict[str, Any]]:
    host = urllib.parse.urlparse(url).hostname or ""
    return list(memo("rss:" + url, lambda: parse_rss(_get(url), SOURCES.get(host, host)), ttl=600))


def headlines(topic: str = "une", k: int = 8) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for u in FEEDS.get(topic) or FEEDS["une"]:
        try:
            items += _feed(u)
        except Exception:  # noqa: BLE001 — une source en panne, les autres suffisent
            continue
    if not items:
        raise RuntimeError("aucune source d'actualité joignable")
    return _dedupe(items, k)


def news_items(query: str, k: int = 8, days: int = 7) -> list[dict[str, Any]]:
    """Recherche d'actualité récente (Google Actualités, en français) : les plus pertinents, présentés du plus récent au plus ancien."""
    q = urllib.parse.quote(f"{query} when:{max(1, min(days, 30))}d")
    url = f"https://news.google.com/rss/search?q={q}&hl=fr&gl=FR&ceid=FR:fr"
    return _dedupe(list(memo("gn:" + url, lambda: parse_rss(_get(url, 6.0)), ttl=600)), k, newest=False)


def when(iso: str) -> str:
    """« il y a 3 h (07/10 11:02) » ou « le 05/10/2026 »."""
    try:
        d = datetime.datetime.fromisoformat(iso)
    except ValueError:
        return "date inconnue"
    h = (datetime.datetime.now().astimezone() - d).total_seconds() / 3600
    if h < 1:
        return f"il y a {max(1, int(h * 60))} min ({d:%d/%m %H:%M})"
    if h < 36:
        return f"il y a {int(h)} h ({d:%d/%m %H:%M})"
    return f"le {d:%d/%m/%Y}"


def _lines(items: list[dict[str, Any]], start: int = 1) -> str:
    return "".join(f"[{i}] {it['title']} — {it['source'] or '?'} — {when(it['date'])}\n" + (f"    {it['summary'][:160]}\n" if it["summary"] else "")
                   for i, it in enumerate(items, start))


def news(query: str = "") -> str:
    q = " ".join((query or "").split())
    topic = TOPICS.get(fold(q))
    if not q or topic:
        items = headlines(topic or "une", 8)
        out = f"Titres du moment ({', '.join(dict.fromkeys(i['source'] for i in items))}) — {_now()} :\n{_lines(items)}"
        if not q:
            try:
                local = headlines("nice", 3)
                out += f"À Nice (Nice-Matin) :\n{_lines(local, len(items) + 1)}"
            except Exception:  # noqa: BLE001
                pass
        return out.rstrip()
    items, days = news_items(q, 8, 7), 7
    if not items:
        items, days = news_items(q, 8, 30), 30
    if not items:
        return f"Aucune actualité trouvée sur « {q} » ces {days} derniers jours (Google Actualités, {_now()})."
    return f"Actualité « {q} » (Google Actualités, {days} derniers jours) — {_now()} :\n{_lines(items)}".rstrip()


# ─────────── titulaires actuels (Wikidata) ───────────
ROLES: dict[str, list[str]] = {
    "premier ministre": ["P6"], "chef du gouvernement": ["P6"], "maire": ["P6"], "chef de l'etat": ["P35"],
    "president": ["P35", "P6", "P488"], "roi": ["P35"], "reine": ["P35"], "monarque": ["P35"],
    "entraineur": ["P286"], "coach": ["P286"], "selectionneur": ["P286"],
    "pdg": ["P169", "P488"], "directeur general": ["P169"], "dirigeant": ["P169", "P488"], "capitaine": ["P634"],
}
WD = "https://www.wikidata.org/w/api.php?"


def _wd(params: dict[str, str]) -> Any:
    url = WD + urllib.parse.urlencode({**params, "format": "json"})
    return memo("wd:" + url, lambda: _json(url, 10.0), ttl=6 * 3600)


def role_props(role: str) -> list[str]:
    r = fold(role).replace("-", " ")
    for k, props in ROLES.items():
        if k in r:
            return props
    raise LookupError(f"fonction non gérée : « {role} » (gérées : président, premier ministre, maire, entraîneur, PDG, roi…)")


def _label(ent: dict[str, Any]) -> str:
    lab = ent.get("labels", {})
    return str((lab.get("fr") or lab.get("mul") or lab.get("en") or {}).get("value", ""))


def officeholder(role: str, place: str = "France") -> str:
    props = role_props(role)
    place = (place or "France").strip()
    hits = _wd({"action": "wbsearchentities", "search": place, "language": "fr", "uselang": "fr", "limit": "1", "type": "item"}).get("search") or []
    if not hits:
        raise LookupError(f"lieu ou organisation inconnu : {place}")
    qid = hits[0]["id"]
    ent = _wd({"action": "wbgetentities", "ids": qid, "props": "claims|labels", "languages": "fr|mul|en"})["entities"][qid]
    for prop in props:
        claims = [c for c in ent.get("claims", {}).get(prop, []) if c.get("mainsnak", {}).get("datavalue") and c.get("rank") != "deprecated"]
        current = [c for c in claims if "P582" not in (c.get("qualifiers") or {})]
        pick = next((c for c in current if c.get("rank") == "preferred"), current[-1] if current else None)
        if pick is None:
            continue
        pid = pick["mainsnak"]["datavalue"]["value"]["id"]
        name = _label(_wd({"action": "wbgetentities", "ids": pid, "props": "labels", "languages": "fr|mul|en"})["entities"][pid])
        if not name:                                          # jamais un identifiant brut : le modèle le « compléterait » de mémoire
            continue
        since = ((pick.get("qualifiers") or {}).get("P580") or [{}])[0].get("datavalue", {}).get("value", {}).get("time", "")
        start = f", en fonction depuis le {since[9:11]}/{since[6:8]}/{since[1:5]}" if len(since) >= 11 and since[6:8] != "00" else ""
        return f"{role.strip().capitalize()} — {_label(ent) or place} : {name}{start}. Source : Wikidata ({qid}, {prop}), consulté le {_now()}."
    raise LookupError(f"titulaire actuel introuvable pour « {role} » ({place}) dans Wikidata")


# ─────────── météo (Open-Meteo) ───────────
WMO = {0: "ciel dégagé", 1: "peu nuageux", 2: "partiellement nuageux", 3: "couvert", 45: "brouillard", 48: "brouillard givrant",
       51: "bruine légère", 53: "bruine", 55: "bruine forte", 56: "bruine verglaçante", 57: "bruine verglaçante", 61: "pluie faible",
       63: "pluie", 65: "forte pluie", 66: "pluie verglaçante", 67: "pluie verglaçante", 71: "neige faible", 73: "neige",
       75: "forte neige", 77: "grains de neige", 80: "averses", 81: "averses", 82: "violentes averses", 85: "averses de neige",
       86: "fortes averses de neige", 95: "orage", 96: "orage avec grêle", 99: "orage avec grêle"}


def _sky(code: Any) -> str:
    try:
        return WMO.get(int(code), "temps inconnu")
    except (TypeError, ValueError):
        return "temps inconnu"


def _place(city: str) -> tuple[float, float, str]:
    home = config.get().get("home") or {}
    if not city.strip() or fold(city).strip() == fold(str(home.get("city", ""))):
        return float(home.get("lat", 48.8566)), float(home.get("lon", 2.3522)), str(home.get("city") or "domicile")
    url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode({"name": city.strip(), "count": 1, "language": "fr", "format": "json"})
    res = memo("geo:" + url, lambda: _json(url), ttl=86400).get("results") or []
    if not res:
        raise LookupError(f"ville inconnue : {city}")
    r = res[0]
    where = ", ".join(x for x in (r.get("admin1"), r.get("country")) if x)
    return float(r["latitude"]), float(r["longitude"]), f"{r['name']} ({where})" if where else str(r["name"])


def weather(city: str = "", days: int = 2) -> str:
    lat, lon, name = _place(city or "")
    n = max(1, min(int(days or 2), 7))
    url = (f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&timezone=auto&forecast_days={n}&forecast_hours=12"
           "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m,relative_humidity_2m"
           "&hourly=temperature_2m,precipitation_probability,weather_code"
           "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum,wind_speed_10m_max")
    d = memo("wx:" + url, lambda: _json(url), ttl=600)
    cur, hr, day = d.get("current") or {}, d.get("hourly") or {}, d.get("daily") or {}
    out = [f"Météo à {name} (Open-Meteo, {_now()}) :",
           f"Maintenant : {cur.get('temperature_2m')} °C (ressenti {cur.get('apparent_temperature')} °C), {_sky(cur.get('weather_code'))}, "
           f"vent {cur.get('wind_speed_10m')} km/h, humidité {cur.get('relative_humidity_2m')} %."]
    hours = [f"{t[11:13]} h {round(hr['temperature_2m'][i])} °C {_sky(hr['weather_code'][i])} (pluie {hr['precipitation_probability'][i]} %)"
             for i, t in enumerate(hr.get("time", [])) if i % 3 == 0]
    if hours:
        out.append("Prochaines heures : " + " · ".join(hours[:4]) + ".")
    today = datetime.date.today()
    for i, t in enumerate(day.get("time", [])):
        dt = datetime.date.fromisoformat(t)
        lab = {0: "Aujourd'hui", 1: "Demain"}.get((dt - today).days, f"{WEEKDAYS[dt.weekday()]} {dt:%d/%m}")
        out.append(f"{lab} : {round(day['temperature_2m_min'][i])} à {round(day['temperature_2m_max'][i])} °C, {_sky(day['weather_code'][i])}, "
                   f"pluie {day['precipitation_probability_max'][i]} % ({day['precipitation_sum'][i]} mm), vent max {round(day['wind_speed_10m_max'][i])} km/h.")
    return "\n".join(out)


# ─────────── Wikipédia ───────────
def wiki(query: str) -> str:
    q = " ".join((query or "").split())
    if not q:
        raise ValueError("sujet vide")
    s = memo("wks:" + q, lambda: _json("https://fr.wikipedia.org/w/rest.php/v1/search/page?limit=3&q=" + urllib.parse.quote(q)), ttl=3600)
    for p in s.get("pages") or []:
        key = urllib.parse.quote(p["key"], safe="")
        d = memo("wk:" + key, functools.partial(_json, "https://fr.wikipedia.org/api/rest_v1/page/summary/" + key), ttl=3600)
        if d.get("type") == "disambiguation" or not d.get("extract"):
            continue
        link = (d.get("content_urls") or {}).get("desktop", {}).get("page", "")
        rev = f", version du {d['timestamp'][8:10]}/{d['timestamp'][5:7]}/{d['timestamp'][:4]}" if len(d.get("timestamp", "")) >= 10 else ""
        return f"Wikipédia — {d.get('title')}{rev} :\n{d['extract'][:1500]}\nSource : {link}"
    raise LookupError(f"aucun article Wikipédia pour « {q} »")


def register() -> None:
    from jarvis.tools.registry import Tool, register as reg

    def schema(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
        return {"type": "object", "properties": props, "required": required}

    s = {"type": "string"}
    reg(Tool("news", "Actualité : sans requête, les titres du moment (France + Nice) ; avec une requête (sujet, équipe, personne), "
             "les articles récents datés, le plus récent d'abord (résultats sportifs, événements). Sujets : sport, monde, economie, tech, nice.",
             schema({"query": s}, []), "L0", lambda query="", **_: news(query), reads_untrusted=True, group="info"))
    reg(Tool("officeholder", "Titulaire ACTUEL d'un poste, selon Wikidata (à jour) : président, premier ministre, maire, entraîneur, PDG, roi… "
             "place : pays, ville, club ou entreprise (France par défaut).",
             schema({"role": s, "place": s}, ["role"]), "L0", lambda role, place="France", **_: officeholder(role, place), group="info"))
    reg(Tool("weather", "Météo actuelle, prochaines heures et prévisions (jusqu'à 7 jours). Ville vide : domicile.",
             schema({"city": s, "days": {"type": "integer"}}, []), "L0", lambda city="", days=2, **_: weather(city, days), group="info"))
    reg(Tool("wiki", "Résumé Wikipédia (français) d'une personne, d'un lieu, d'une notion.",
             schema({"query": s}, ["query"]), "L0", lambda query, **_: wiki(query), reads_untrusted=True, group="info"))
