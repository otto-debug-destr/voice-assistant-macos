"""Infos à jour : actualité (RSS, Google Actualités), Wikidata, Open-Meteo, Wikipédia — hors ligne (réponses simulées)."""
from __future__ import annotations

import datetime
import email.utils
import json
from typing import Any, Callable

import pytest

from jarvis.tools import info, registry, web


def _rfc(hours_ago: float) -> str:
    return email.utils.format_datetime(datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours_ago))


def rss(items: list[tuple[str, float, str]], source: bool = False) -> bytes:
    body = "".join(f"<item><title>{t}</title><link>https://ex.fr/{i}</link><pubDate>{_rfc(h)}</pubDate>"
                   f"<description>{d}</description>{'<source url=\"https://m.fr\">Média</source>' if source else ''}</item>"
                   for i, (t, h, d) in enumerate(items))
    return f"<?xml version='1.0' encoding='UTF-8'?><rss><channel>{body}</channel></rss>".encode()


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, Any]], list[str]]:
    """Remplace le réseau : {morceau d'URL: bytes | objet JSON}. Renvoie la liste des URL demandées."""
    web.clear_cache()
    calls: list[str] = []

    def install(routes: dict[str, Any]) -> list[str]:
        def get(url: str, timeout: float = 8.0) -> bytes:
            calls.append(url)
            for frag, val in routes.items():
                if frag in url:
                    return val if isinstance(val, bytes) else json.dumps(val).encode()
            raise RuntimeError(f"URL inattendue : {url}")
        monkeypatch.setattr(info, "_get", get)
        return calls
    return install


def test_parse_rss_google_news_format():
    data = rss([("Nice s'impose face à Lille - Nice-Matin", 3, "Nice s'impose face à Lille Nice-Matin"),
                ("Autre titre - L'Équipe", 30, "Un vrai résumé différent")])
    items = info.parse_rss(data)
    assert items[0]["title"] == "Nice s'impose face à Lille" and items[0]["source"] == "Nice-Matin"
    assert items[0]["summary"] == "" and items[1]["summary"] == "Un vrai résumé différent"


def test_news_headlines_sorted_dated_and_local(fake):
    fake({"franceinfo.fr/titres": rss([("Titre ancien", 20, "a"), ("Titre récent", 1, "b")]),
          "lemonde.fr/rss/une": rss([("Titre récent", 2, "doublon"), ("Le Monde exclusif", 5, "c")]),
          "nicematin.com": rss([("Tram de Nice : travaux", 4, "d")])})
    out = info.news()
    assert out.startswith("Titres du moment (franceinfo, Le Monde)")
    assert out.index("Titre récent") < out.index("Le Monde exclusif") < out.index("Titre ancien")
    assert out.count("Titre récent") == 1 and "il y a 1 h" in out
    assert "À Nice (Nice-Matin)" in out and "Tram de Nice" in out


def test_news_topic_and_search(fake):
    calls = fake({"sports.rss": rss([("Mbappé marque", 2, "")]), "lemonde.fr/sport": rss([]),
                  "news.google.com": rss([("Nice bat Lille 2-1 - L'Équipe", 15, "")])})
    assert "Mbappé marque" in info.news("sport")
    out = info.news("OGC Nice")
    assert out.startswith("Actualité « OGC Nice » (Google Actualités, 7 derniers jours)")
    assert "Nice bat Lille 2-1 — L'Équipe — il y a 15 h" in out
    assert any("when%3A7d" in c or "when:7d" in c for c in calls)


def test_news_search_keeps_relevance_then_sorts_by_date(fake):
    fake({"news.google.com": rss([("Pertinent ancien - A", 30, ""), ("Pertinent récent - B", 5, ""), ("Hors sujet très récent - C", 1, "")])})
    items = info.news_items("OGC Nice", 2)
    assert [i["title"] for i in items] == ["Pertinent récent", "Pertinent ancien"]


def test_news_search_widens_to_30_days(fake):
    calls = fake({"when%3A7d": rss([]), "when%3A30d": rss([("Vieux sujet - Média", 300, "")])})
    assert "30 derniers jours" in info.news("sujet rare") and len(calls) == 2


def test_news_all_sources_down(fake):
    fake({})
    with pytest.raises(RuntimeError, match="aucune source"):
        info.news()


WD_PLACE = {"search": [{"id": "Q142", "label": "France"}]}
WD_ENT = {"entities": {"Q142": {"labels": {"fr": {"value": "France"}}, "claims": {
    "P35": [{"rank": "normal", "mainsnak": {"datavalue": {"value": {"id": "Q1"}}}, "qualifiers": {"P582": [{}]}},
            {"rank": "normal", "mainsnak": {"datavalue": {"value": {"id": "Q2"}}},
             "qualifiers": {"P580": [{"datavalue": {"value": {"time": "+2017-05-14T00:00:00Z"}}}]}}]}}}}
WD_PERSON = {"entities": {"Q2": {"labels": {"fr": {"value": "Personne Actuelle"}}}}}


def test_officeholder_current_holder(fake):
    fake({"wbsearchentities": WD_PLACE, "ids=Q142": WD_ENT, "ids=Q2": WD_PERSON})
    out = info.officeholder("Président de la République")
    assert "France : Personne Actuelle, en fonction depuis le 14/05/2017" in out and "Wikidata (Q142, P35)" in out


def test_officeholder_fallback_property_and_errors(fake):
    ent = {"entities": {"Q142": {"labels": {"fr": {"value": "Région Sud"}}, "claims": {
        "P6": [{"rank": "preferred", "mainsnak": {"datavalue": {"value": {"id": "Q2"}}}}]}}}}
    fake({"wbsearchentities": WD_PLACE, "ids=Q142": ent, "ids=Q2": WD_PERSON})
    assert "Région Sud : Personne Actuelle" in info.officeholder("président", "Région Sud")     # P35 absent -> P6
    with pytest.raises(LookupError, match="non gérée"):
        info.officeholder("astronaute")
    with pytest.raises(LookupError, match="introuvable"):
        info.officeholder("entraîneur", "France")


METEO = {"current": {"temperature_2m": 21.4, "apparent_temperature": 20.9, "weather_code": 2, "wind_speed_10m": 12, "relative_humidity_2m": 60},
         "hourly": {"time": [f"2026-10-08T{h:02d}:00" for h in range(14, 26) if h < 24] + ["2026-10-09T00:00", "2026-10-09T01:00"],
                    "temperature_2m": [20.0] * 12, "precipitation_probability": [10] * 12, "weather_code": [61] * 12},
         "daily": {"time": [datetime.date.today().isoformat(), (datetime.date.today() + datetime.timedelta(days=1)).isoformat()],
                   "weather_code": [3, 80], "temperature_2m_max": [23.2, 19.6], "temperature_2m_min": [15.1, 14.0],
                   "precipitation_probability_max": [10, 70], "precipitation_sum": [0.0, 6.2], "wind_speed_10m_max": [20.0, 35.4]}}


def test_weather_home(fake):
    calls = fake({"api.open-meteo.com": METEO})
    out = info.weather()
    assert out.startswith("Météo à Nice (Open-Meteo")
    assert "Maintenant : 21.4 °C (ressenti 20.9 °C), partiellement nuageux" in out
    assert "Demain : 14 à 20 °C, averses, pluie 70 % (6.2 mm), vent max 35 km/h." in out
    assert "Prochaines heures : 14 h 20 °C pluie faible" in out
    assert "latitude=48.8566" in calls[0] and "forecast_days=2" in calls[0]


def test_weather_other_city(fake):
    calls = fake({"geocoding-api": {"results": [{"name": "Lyon", "latitude": 45.75, "longitude": 4.85, "admin1": "Auvergne-Rhône-Alpes", "country": "France"}]},
                  "api.open-meteo.com": METEO})
    out = info.weather("Lyon", days=12)
    assert out.startswith("Météo à Lyon (Auvergne-Rhône-Alpes, France)")
    assert "latitude=45.75" in calls[1] and "forecast_days=7" in calls[1]
    fake({"geocoding-api": {}})
    with pytest.raises(LookupError, match="ville inconnue"):
        info.weather("Zzzville")


def test_wiki_skips_disambiguation(fake):
    fake({"search/page": {"pages": [{"key": "Nice_(homonymie)"}, {"key": "Nice"}]},
          "summary/Nice_%28homonymie%29": {"type": "disambiguation", "extract": "Nice peut désigner"},
          "summary/Nice": {"type": "standard", "title": "Nice", "extract": "Nice est une commune française.", "timestamp": "2026-09-30T10:00:00Z",
                           "content_urls": {"desktop": {"page": "https://fr.wikipedia.org/wiki/Nice"}}}})
    out = info.wiki("Nice")
    assert out.startswith("Wikipédia — Nice, version du 30/09/2026") and "commune française" in out and out.endswith("/wiki/Nice")
    fake({"search/page": {"pages": []}})
    with pytest.raises(LookupError):
        info.wiki("xyzzy")


def test_register_tools(fake):
    info.register()
    for name in ("news", "officeholder", "weather", "wiki"):
        t = registry.get(name)
        assert t is not None and t.level == "L0" and t.group == "info"
    assert registry.get("news").reads_untrusted and registry.get("wiki").reads_untrusted
    fake({"api.open-meteo.com": METEO})
    assert registry.get("weather").fn(city="", days=1, unite="C").startswith("Météo à Nice")


@pytest.mark.live
def test_live_info():
    out = info.weather() + "\n" + info.news() + "\n" + info.officeholder("maire", "Nice") + "\n" + info.wiki("Musée Matisse")
    print("\n" + out)
    assert "Météo à Nice" in out and "Titres du moment" in out and "Nice" in out
