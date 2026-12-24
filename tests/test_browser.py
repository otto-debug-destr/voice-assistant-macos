"""Navigateur : garde-fous, anti-SSRF, et vrai Chrome (Playwright) sur des pages servies en local (aucun accès internet)."""
from __future__ import annotations

import http.server
import os
import threading
import urllib.parse
from typing import Any, Iterator

import pytest

from jarvis.tools import browser, registry, web

REAL_PUBLIC = web.public_host
HOME = """<html><head><title>Accueil test</title></head><body>
<h1>Bienvenue sur le site de test</h1><p>Ce site sert à vérifier la navigation de Jarvis, avec des liens et des formulaires.</p>
<a href="/page2">Voir la page 2</a> <a href="/page2" target="_blank">Nouvel onglet</a>
<form action="/search" method="get"><input type="search" name="q" placeholder="Rechercher"><button type="submit">Rechercher</button></form>
<button onclick="document.title='payé'">Payer maintenant</button>
<form action="/login" method="post"><input type="email" name="user" placeholder="Adresse e-mail">
<input type="password" name="pw" placeholder="Mot de passe"><button type="submit">Se connecter</button></form>
<form action="/send" method="get"><input name="msg" placeholder="Votre message"><button type="submit">Envoyer</button></form>
</body></html>"""
PAGE2 = "<html><head><title>Page deux</title></head><body><main><h1>Deuxième page</h1>" + "".join(
    f"<p>Paragraphe numéro {i} de la deuxième page, assez long pour remplir l'écran et obliger à défiler.</p>" for i in range(150)) + \
    "<p>FIN DE LA PAGE</p><a href='/'>Retour accueil bas</a></main></body></html>"
JS = """<html><head><title>Appli</title></head><body><div id="root"></div><script>
document.getElementById('root').innerHTML = '<main><h1>Contenu rendu par JavaScript</h1>' + '<p>Texte généré côté client pour le test.</p>'.repeat(30) + '</main>';
</script></body></html>"""
LEAK = """<html><head><title>Fuite</title></head><body><p id="r">en cours</p><script>
fetch('http://localhost:%d/secret').then(() => document.getElementById('r').textContent = 'FUITE')
  .catch(() => document.getElementById('r').textContent = 'BLOQUE');
</script></body></html>"""


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        u = urllib.parse.urlparse(self.path)
        port = self.server.server_address[1]
        pages = {"/": HOME, "/page2": PAGE2, "/js": JS, "/leak": LEAK % port, "/secret": "secret"}
        if u.path == "/search":
            q = urllib.parse.parse_qs(u.query).get("q", [""])[0]
            body = f"<html><head><title>Résultats</title></head><body><h1>Résultats pour {q}</h1><p>Trois résultats trouvés pour la requête.</p></body></html>"
        else:
            body = pages.get(u.path, "")
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *a: Any) -> None:
        pass


# ─────────── sans navigateur ───────────
@pytest.mark.parametrize("label", ["Payer maintenant", "Acheter", "Confirmer la commande", "S'abonner", "S'inscrire", "Envoyer",
                                   "Publier", "Supprimer le fichier", "Passer commande", "Checkout", "Sign up"])
def test_risky_labels(label: str):
    assert browser.RISKY.search(browser.fold(label))


@pytest.mark.parametrize("label", ["Rechercher", "Voir la page 2", "Horaires", "Accueil", "Lire l'article"])
def test_harmless_labels(label: str):
    assert not browser.RISKY.search(browser.fold(label))


@pytest.mark.parametrize("field,bad", [("password pw", True), ("numéro de carte", True), ("cc-number", True), ("Identifiant", True),
                                       ("Cryptogramme visuel", True), ("search q Rechercher", False), ("Chercher une ville sur la carte", False)])
def test_sensitive_fields(field: str, bad: bool):
    assert bool(browser.SENSITIVE.search(browser.fold(field))) is bad


def test_card_numbers_detected():
    assert browser._luhn_card("4111 1111 1111 1111") and browser._luhn_card("ma carte 4012-8888-8888-1881")
    assert not browser._luhn_card("06 12 34 56 78") and not browser._luhn_card("musée Matisse 1963")
    with pytest.raises(PermissionError, match="vous-même"):
        browser.browser_type(1, "4111111111111111")


def test_ssrf_refused_without_launching():
    for url in ("http://127.0.0.1:4700/status", "file:///etc/passwd", "http://192.168.1.1/"):
        with pytest.raises(PermissionError):
            browser.browser_open(url)
        with pytest.raises(PermissionError):
            browser.open_in_chrome(url)


def test_open_in_chrome(monkeypatch: pytest.MonkeyPatch):
    calls: list[list[str]] = []
    monkeypatch.setattr(web, "public_host", lambda h: True)
    monkeypatch.setattr(browser.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    assert browser.open_in_chrome("example.com") == "Ouvert dans Chrome : https://example.com"
    assert calls == [["open", "-a", "Google Chrome", "https://example.com"]]


def test_no_page_yet(monkeypatch: pytest.MonkeyPatch):
    w = browser._Worker()
    monkeypatch.setattr(browser, "_worker", w)
    with pytest.raises(RuntimeError, match="browser_open"):
        browser.browser_read()
    w.shutdown()


def test_register_tools():
    browser.register()
    levels = {n: registry.get(n).level for n in registry.names("web")}
    assert levels == {"browser_open": "L0", "browser_read": "L0", "browser_scroll": "L0", "browser_back": "L0",
                      "browser_click": "L1", "browser_type": "L1", "open_in_chrome": "L1"}
    assert all(registry.get(n).reads_untrusted for n in levels if n != "open_in_chrome")


# ─────────── vrai Chrome, pages locales ───────────
chrome = pytest.mark.skipif(not os.path.exists(browser.CHROME_PLIST), reason="Google Chrome absent")


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("jarvis.paths.BROWSER_PROFILE", tmp_path_factory.mktemp("profil"))
        mp.setattr(web, "public_host", lambda h: h == "127.0.0.1")
        yield f"http://127.0.0.1:{srv.server_address[1]}"
        browser.shutdown()
    srv.shutdown()


def _ref(snapshot: str, text: str) -> int:
    for line in snapshot.splitlines():
        if line.startswith("[") and text in line:
            return int(line[1:line.index("]")])
    raise AssertionError(f"« {text} » absent de l'instantané :\n{snapshot}")


@chrome
def test_open_snapshot(site: str):
    snap = browser.browser_open(site + "/")
    assert "Titre : Accueil test" in snap and f"URL : {site}/" in snap
    assert "Bienvenue sur le site de test" in snap
    assert "lien « Voir la page 2 »" in snap and "champ « Rechercher » (search)" in snap and "bouton « Payer maintenant »" in snap


@chrome
def test_type_and_submit_search(site: str):
    snap = browser.browser_open(site + "/")
    snap = browser.browser_type(_ref(snap, "« Rechercher » (search)"), "musée Matisse", submit=True)
    assert "Résultats pour musée Matisse" in snap and "/search?q=mus" in snap


@chrome
def test_guards_in_page(site: str):
    snap = browser.browser_open(site + "/")
    with pytest.raises(PermissionError, match="vous-même, monsieur"):
        browser.browser_click(_ref(snap, "Payer maintenant"))
    with pytest.raises(PermissionError, match="mot de passe"):
        browser.browser_type(_ref(snap, "Mot de passe"), "secret")
    with pytest.raises(PermissionError):
        browser.browser_type(_ref(snap, "Adresse e-mail"), "moi@exemple.fr")          # identifiant d'un formulaire de connexion
    with pytest.raises(PermissionError):
        browser.browser_click(_ref(snap, "Se connecter"))
    with pytest.raises(PermissionError, match="formulaire"):
        browser.browser_type(_ref(snap, "Votre message"), "bonjour", submit=True)
    assert "Titre : Accueil test" in browser.browser_read()                          # rien n'a été cliqué


@chrome
def test_click_scroll_back_and_new_tab(site: str):
    snap = browser.browser_open(site + "/")
    snap = browser.browser_click(_ref(snap, "Voir la page 2"))
    assert "Titre : Page deux" in snap and "(suite : browser_scroll)" in snap
    for _ in range(12):
        snap = browser.browser_scroll("bas")
    assert "FIN DE LA PAGE" in snap and "à partir de" in snap and "Retour accueil bas" in snap
    assert "Titre : Accueil test" in browser.browser_back()
    snap = browser.browser_read()
    assert "Titre : Page deux" in browser.browser_click(_ref(snap, "Nouvel onglet"))
    with pytest.raises(LookupError, match="introuvable"):
        browser.browser_click(999)


@chrome
def test_render_and_web_read_js_page(site: str):
    web.clear_cache()
    assert "Contenu rendu par JavaScript" in browser.render_html(site + "/js")
    out = web.read_page(site + "/js")
    assert "rendu JavaScript" in out and "Texte généré côté client" in out


@chrome
def test_page_requests_to_private_hosts_blocked(site: str):
    snap = browser.browser_open(site + "/leak")
    assert "BLOQUE" in snap or "BLOQUE" in browser.browser_read()


@pytest.mark.live
def test_live_example_com(tmp_path: Any, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("jarvis.paths.BROWSER_PROFILE", tmp_path / "profil")
    monkeypatch.setattr(web, "public_host", REAL_PUBLIC)
    try:
        snap = browser.browser_open("https://example.com")
        print("\n" + snap)
        assert "Example Domain" in snap and "example.com" in snap
        assert "Example Domain" in browser.browser_read()
    finally:
        browser.shutdown()
