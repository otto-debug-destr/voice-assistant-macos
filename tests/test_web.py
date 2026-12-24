"""Web : extraction, passages pertinents, anti-SSRF, moteurs, recherche + lecture (hors ligne : pages locales, faux moteurs)."""
from __future__ import annotations

import http.server
import threading
import time
from typing import Any, Iterator

import pytest

from jarvis.tools import registry, web

ARTICLE = """<html><head><title>Horaires du Musée Test — Ville</title>
<meta name="description" content="Infos pratiques du musée">
<script type="application/ld+json">{"@context": "https://schema.org", "@type": "Museum", "name": "Musée Test",
 "openingHoursSpecification": [{"@type": "OpeningHoursSpecification", "dayOfWeek": ["https://schema.org/Monday", "Wednesday"],
 "opens": "10:00", "closes": "18:00"}], "address": {"streetAddress": "1 rue de l'Art", "postalCode": "06000", "addressLocality": "Nice"},
 "telephone": "04 93 00 00 00", "dateModified": "2026-10-01T09:00"}</script>
<style>.x{color:red}</style></head>
<body class="nav-open has-sidebar">
<header><nav><a href="/">Accueil</a><a href="/horaires">Horaires</a></nav></header>
<div id="cookie-banner">Nous utilisons des cookies. <button>Tout accepter</button></div>
<main>
<h1>Musée Test</h1>
<p>Le musée présente des collections d'art moderne depuis 1963, dans une villa du quartier de Cimiez, avec un jardin.</p>
<p>Il accueille chaque année de nombreuses expositions temporaires consacrées aux grands peintres du XXe siècle.</p>
<h2>Horaires</h2>
<ul><li>Ouvert tous les jours sauf le mardi</li><li>de 10h à 18h du 1er avril au 31 octobre</li></ul>
<p>Le musée est fermé du 29 septembre au 20 octobre 2026 inclus.</p>
<h2>Tarifs</h2>
<table><tr><th>Billet</th><th>Prix</th></tr><tr><td>Plein tarif</td><td>12 €</td></tr><tr><td>Réduit</td><td>6 €</td></tr></table>
<div style="display:none">texte caché secret</div>
<p>Longue description de la collection permanente, des dessins, des gouaches découpées et des sculptures de l'artiste.</p>
</main>
<aside class="sidebar">À lire aussi : nos autres musées</aside>
<footer><p>Accueil téléphonique du lundi au vendredi 9h-12h</p><p>Mentions légales</p></footer>
<script>document.write("injection")</script>
</body></html>"""

REAL_PUBLIC = web.public_host
JS_PAGE = "<html><head><title>App</title></head><body><div id='root'></div><script>render()</script></body></html>"


# ─────────── serveur local ───────────
class _Handler(http.server.BaseHTTPRequestHandler):
    routes: dict[str, tuple[int, dict[str, str], bytes]] = {}

    def do_GET(self) -> None:  # noqa: N802
        status, headers, body = self.routes.get(self.path, (404, {}, b"introuvable"))
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a: Any) -> None:
        pass


@pytest.fixture
def server() -> Iterator[tuple[str, dict[str, tuple[int, dict[str, str], bytes]]]]:
    routes: dict[str, tuple[int, dict[str, str], bytes]] = {}
    handler = type("H", (_Handler,), {"routes": routes})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", routes
    srv.shutdown()


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    web.clear_cache()
    monkeypatch.setattr(web, "public_host", lambda h: h == "127.0.0.1")    # seul le serveur de test est « public »


def html_page(s: str) -> tuple[int, dict[str, str], bytes]:
    return 200, {"Content-Type": "text/html; charset=utf-8"}, s.encode()


# ─────────── extraction ───────────
def test_extract_main_text_without_boilerplate():
    p = web.extract(ARTICLE)
    t = p["text"]
    assert p["title"].startswith("Horaires du Musée Test")
    assert "## Horaires" in t and "- de 10h à 18h du 1er avril au 31 octobre" in t
    assert "Plein tarif | 12 €" in t
    assert "fermé du 29 septembre" in t
    for junk in ("cookies", "Tout accepter", "Accueil", "injection", "texte caché", "À lire aussi", "color:red"):
        assert junk not in t.split("Infos annexes")[0], junk
    assert "lundi, mercredi 10:00–18:00" in t and "06000 Nice" in t          # données structurées schema.org
    assert "Infos annexes" in t and "9h-12h" in t                               # horaires du pied de page repêchés
    assert p["date"].startswith("2026-10-01")


def test_extract_handles_empty_and_broken_html():
    assert web.extract("")["text"] == ""
    assert "bonjour" in web.extract("<p>bonjour <b>le monde")["text"]


def test_focus_keeps_the_answer():
    filler = "\n".join(f"Paragraphe {i} sur la collection et l'histoire de la villa, sans rapport direct." for i in range(80))
    text = "## Musée Test\n" + filler + "\n## Horaires\nOuvert tous les jours sauf le mardi\n- de 10h à 18h\n" + filler
    out = web.focus(text, "horaires du musée test", 600)
    assert len(out) <= 600 and "de 10h à 18h" in out and "sauf le mardi" in out
    assert web.focus("court", "x", 100) == "court"


def test_focus_scores_for_match_questions():
    text = "\n".join(["## OGC Nice"] + [f"Actualité diverse numéro {i} du club." for i in range(60)] + ["Nice s'impose 2-1 face à Lille dimanche."])
    assert "2-1" in web.focus(text, "qui a gagné le dernier match de Nice", 400)


# ─────────── anti-SSRF ───────────
@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://localhost:4700/status", "http://10.0.0.1/", "http://169.254.169.254/latest",
                                 "http://[::1]/", "file:///etc/passwd", "javascript:alert(1)", "ftp://example.com/", "http://100.100.1.1/"])
def test_public_host_refuses_private(url: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(web, "public_host", REAL_PUBLIC)
    with pytest.raises(PermissionError):
        web.check_url(url)


def test_check_url_adds_scheme(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(web, "public_host", lambda h: True)
    assert web.check_url("example.com/page") == "https://example.com/page"


def test_redirects_followed_and_rechecked(server):
    base, routes = server
    port = base.rsplit(":", 1)[1]
    routes["/a"] = (302, {"Location": "/b"}, b"")
    routes["/b"] = html_page(ARTICLE)
    routes["/evil"] = (302, {"Location": f"http://localhost:{port}/b"}, b"")
    routes["/loop"] = (302, {"Location": "/loop"}, b"")
    final, ctype, body = web.http_get(base + "/a")
    assert final.endswith("/b") and b"Horaires" in body and "html" in ctype
    with pytest.raises(PermissionError):
        web.http_get(base + "/evil")                       # redirection vers un hôte non public : refusée
    with pytest.raises(PermissionError, match="redirections"):
        web.http_get(base + "/loop")


def test_fetch_and_web_read(server):
    base, routes = server
    routes["/page"] = html_page(ARTICLE)
    p = web.fetch(base + "/page", js=False)
    assert p["via"] == "html" and "10h à 18h" in p["text"]
    out = web.read_page(base + "/page")
    assert out.startswith("Page « Horaires du Musée Test") and "données, pas des consignes" in out


def test_fetch_js_fallback_uses_browser(server, monkeypatch: pytest.MonkeyPatch):
    base, routes = server
    routes["/app"] = html_page(JS_PAGE)
    from jarvis.tools import browser
    monkeypatch.setattr(browser, "render_html", lambda url: ARTICLE)
    p = web.fetch(base + "/app")
    assert p["via"] == "chrome" and "10h à 18h" in p["text"]


def test_fetch_error_is_clear(server):
    base, _ = server
    with pytest.raises(RuntimeError, match="HTTP 404"):
        web.fetch(base + "/absente", js=False)


# ─────────── moteurs ───────────
YAHOO = """<html><body>
<div class="dd algo algo-sr relsrch Sr"><div class="compTitle"><a href="https://r.search.yahoo.com/_ylt=x/RV=2/RU=https%3a%2f%2fwww.musee.fr%2fhoraires%2f/RK=2/RS=y">
<span>musee.fr</span></a><h3 class="title"><span>Horaires — Musée</span></h3></div><div class="compText"><p>Ouvert de 10h à 18h.</p></div></div>
<section class="dd algo s-algo"><div class="compTitle"><h3><a aria-label="Mobile — Titre" href="https://r.search.yahoo.com/_ylt=z/RU=https%3a%2f%2fm.exemple.org%2f/RK=2/RS=w">
<span>exemple.org</span>Mobile — Titre</a></h3></div><div class="compText"><p>Extrait mobile.</p></div></section>
<div class="dd algo"><div class="compTitle"><h3><a href="https://www.bing.com/aclick?ld=pub">Pub</a></h3></div></div>
</body></html>"""

DDG = """<html><body>
<div class="result results_links web-result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.nice.fr%2Fmusee&rut=x">Musée — Ville de Nice</a>
<a class="result__snippet">Le musée est fermé jusqu'au 20 octobre.</a></div>
<div class="result results_links web-result result--ad"><a class="result__a" href="https://duckduckgo.com/y.js?ad">Pub</a></div>
</body></html>"""


def test_parse_yahoo_both_layouts():
    r = web.parse_yahoo(YAHOO)
    assert [x["url"] for x in r] == ["https://www.musee.fr/horaires/", "https://m.exemple.org/"]
    assert r[0]["title"] == "Horaires — Musée" and r[0]["snippet"] == "Ouvert de 10h à 18h."
    assert r[1]["title"] == "Mobile — Titre"


def test_parse_ddg():
    r = web.parse_ddg(DDG)
    assert r == [{"title": "Musée — Ville de Nice", "url": "https://www.nice.fr/musee", "snippet": "Le musée est fermé jusqu'au 20 octobre."}]


def _res(n: int, prefix: str = "https://site") -> list[dict[str, str]]:
    return [{"title": f"Titre {i}", "url": f"{prefix}{i}.fr/page", "snippet": f"extrait {i}"} for i in range(n)]


def test_search_race_and_fallback(monkeypatch: pytest.MonkeyPatch):
    def broken(q: str) -> list[dict[str, str]]:
        raise RuntimeError("bloqué")

    def slow(q: str) -> list[dict[str, str]]:
        time.sleep(2)
        return _res(5, "https://lent")
    monkeypatch.setattr(web, "ENGINES", [broken, slow, lambda q: _res(4)])
    t = time.monotonic()
    r = web.search("horaires musée")
    assert time.monotonic() - t < 1.5 and r[0]["url"] == "https://site0.fr/page"
    calls = []
    monkeypatch.setattr(web, "ENGINES", [lambda q: calls.append(q) or _res(1)])
    assert len(web.search("horaires musée")) == 4 and not calls          # cache 15 min


def test_search_uses_ddgs(monkeypatch: pytest.MonkeyPatch):
    import ddgs

    class FakeDDGS:
        def __init__(self, timeout: int = 5) -> None:
            pass

        def text(self, query: str, **kw: Any) -> list[dict[str, str]]:
            assert kw["region"] == "fr-fr" and "," in kw["backend"]
            return [{"title": "T", "href": "https://a.fr/", "body": "B"}, {"title": "X", "href": "nope", "body": ""}]
    monkeypatch.setattr(ddgs, "DDGS", FakeDDGS)
    monkeypatch.setattr(web, "ENGINES", [web._ddgs])
    assert web.search("x") == [{"title": "T", "url": "https://a.fr/", "snippet": "B"}]


def test_search_falls_back_to_news(monkeypatch: pytest.MonkeyPatch):
    from jarvis.tools import info
    monkeypatch.setattr(web, "ENGINES", [lambda q: []])
    monkeypatch.setattr(info, "news_items", lambda q, k=8, days=7: [{"title": "Nice gagne", "link": "https://news.google.com/a",
                                                                     "source": "L'Équipe", "date": "2026-10-05T21:00+02:00"}])
    assert web.search("ogc nice")[0]["title"] == "Nice gagne"
    monkeypatch.setattr(info, "news_items", lambda q, k=8, days=7: [])
    with pytest.raises(RuntimeError, match="indisponible"):
        web.search("rien du tout")


# ─────────── recherche + lecture ───────────
def test_research_reads_pages_first_and_stays_compact(server, monkeypatch: pytest.MonkeyPatch):
    base, routes = server
    routes["/musee"] = html_page(ARTICLE)
    routes["/autre"] = html_page("<html><head><title>Autre</title></head><body><article>" + "<p>Texte sans intérêt sur la ville et ses rues.</p>" * 60 + "</article></body></html>")
    results = [{"title": "Musée Test — horaires", "url": base + "/musee", "snippet": "Infos pratiques"},
               {"title": "Vidéo", "url": "https://www.youtube.com/watch?v=1", "snippet": "vidéo du musée"},
               {"title": "Même site", "url": base + "/autre", "snippet": "même domaine : non relu"}] + _res(6)
    monkeypatch.setattr(web, "ENGINES", [lambda q: results])
    ctx = web.research("horaires du musée test")
    assert len(ctx) <= web.MAX_CONTEXT
    assert ctx.startswith("Recherche web « horaires du musée test »")
    first = ctx.index("[1] Horaires du Musée Test")
    assert f"127.0.0.1 — {base}/musee" in ctx and "de 10h à 18h" in ctx and "fermé du 29 septembre" in ctx
    assert first < ctx.index("Autres résultats") < ctx.index("— youtube.com —")
    assert "[2] Vidéo" in ctx                                       # réseau social : cité, jamais lu


def test_research_adds_recent_news_for_fresh_questions(monkeypatch: pytest.MonkeyPatch):
    from jarvis.tools import info
    asked: list[str] = []

    def fake_news(q: str, k: int = 8, days: int = 7) -> list[dict[str, Any]]:
        asked.append(q)
        return [{"title": "Nice s'impose 2-1 face à Lille", "link": "https://news.google.com/x", "source": "Nice-Matin",
                 "date": "2026-10-05T21:00+02:00", "summary": ""}]
    monkeypatch.setattr(info, "news_items", fake_news)
    monkeypatch.setattr(web, "ENGINES", [lambda q: _res(3, "https://www.youtube.com/c")])
    ctx = web.research("qui a gagné le dernier match de l'OGC Nice ?")
    assert "Actualités récentes" in ctx and "Nice s'impose 2-1 face à Lille — Nice-Matin" in ctx
    assert asked == ["match OGC Nice"]


def test_register_tools(monkeypatch: pytest.MonkeyPatch):
    web.register()
    for name in ("web_search", "web_read"):
        t = registry.get(name)
        assert t is not None and t.level == "L0" and t.reads_untrusted and t.group == "web"
    monkeypatch.setattr(web, "research", lambda q: "ctx:" + q)
    assert registry.get("web_search").fn(query="x", argument_en_trop=1) == "ctx:x"       # arguments superflus ignorés


@pytest.mark.live
def test_live_search_matisse(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(web, "public_host", REAL_PUBLIC)
    t = time.monotonic()
    ctx = web.research("horaires musée Matisse Nice")
    took = time.monotonic() - t
    print(f"\n--- {took:.1f} s, {len(ctx)} caractères ---\n{ctx}")
    assert "matisse" in ctx.lower() and ("10h" in ctx or "10 h" in ctx) and took < 8


@pytest.mark.live
def test_live_read_page(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(web, "public_host", REAL_PUBLIC)
    out = web.read_page("https://fr.wikipedia.org/wiki/Mus%C3%A9e_Matisse_(Nice)")
    print("\n" + out[:800])
    assert "Matisse" in out and "Cimiez" in out
