"""Pilotage de l'écran : le navigateur ouvert de l'utilisateur (Chrome ou Safari, avec ses comptes connectés) et n'importe
quelle app via l'accessibilité macOS (boutons, champs, menus, raccourcis clavier).

Garde-fous (demandés par l'utilisateur : rien ne s'exécute sans son accord) :
- lire est libre (L0) ; TOUTE action à l'écran (clic, saisie, touche, menu) est L2 : aperçu exact, puis accord ;
- avant d'agir, l'élément est revérifié : s'il a changé depuis l'accord, rien n'est fait ;
- jamais dans Terminal, Réglages Système, Mots de passe… ; jamais de raccourci destructeur ; jamais de mot de passe ;
- le JavaScript injecté est FIXE (seules des chaînes JSON y sont insérées) ; les valeurs passent à osascript en arguments.
Prérequis (une fois) : « JavaScript depuis les Apple Events » autorisé dans le navigateur ; Accessibilité pour Jarvis."""
from __future__ import annotations

import json
import re
import time
from typing import Any

from jarvis.text import fold
from jarvis.tools import mac
from jarvis.tools.registry import Tool, register as add_tool

MacError = mac.MacError
BROWSERS = ("Google Chrome", "Safari")
HUD = "127.0.0.1:4700"
BLOCKED_APPS = {"Terminal", "iTerm", "iTerm2", "Script Editor", "Automator", "System Settings", "System Preferences",
                "Passwords", "Keychain Access", "Activity Monitor", "Disk Utility", "Migration Assistant", "Console",
                "Boot Camp Assistant", "Time Machine"}
SETTLE_S = 1.0
SENSITIVE = re.compile(
    r"\b(envoyer|envoi|send|acheter|achat|buy|payer|paiement|pay|commander|commande|order|checkout|supprimer|delete|"
    r"effacer|corbeille|trash|confirmer|confirm|publier|publish|poster|post|tweet|virement|transferer|transfer|"
    r"s'abonner|abonner|subscribe|souscrire|resilier|desabonner|unsubscribe|signer|reserver|book)\b")
JS_OFF = {
    "Google Chrome": "Chrome refuse le pilotage : dans Chrome, menu Affichage → Développeur → « Autoriser JavaScript dans "
                     "les événements AppleScript » (une seule fois).",
    "Safari": "Safari refuse le pilotage : dans Safari, Réglages → Avancées → cochez « Afficher les fonctionnalités pour les "
              "développeurs web », puis menu Développement → « Autoriser le JavaScript depuis les Apple Events ».",
}


# ─────────── navigateur : choix et exécution ───────────
FRONT_JS = """function run() {
  const se = Application('System Events');
  const front = se.processes.whose({frontmost: true})[0].name();
  return JSON.stringify({front: front, running: se.processes.name()});
}"""


def browser() -> str:
    """Navigateur visé : celui au premier plan, sinon Chrome ou Safari s'il est ouvert."""
    st = json.loads(mac._osa(FRONT_JS, app="macOS", js=True) or "{}")
    if st.get("front") in BROWSERS:
        return str(st["front"])
    for b in BROWSERS:
        if b in (st.get("running") or []):
            return b
    raise MacError("aucun navigateur ouvert : ouvrez d'abord une page (page_open).")


EXEC = {
    "Google Chrome": 'on run argv\ntell application "Google Chrome" to execute active tab of front window javascript (item 1 of argv)\nend run',
    "Safari": 'on run argv\ntell application "Safari" to do JavaScript (item 1 of argv) in current tab of front window\nend run',
}


def run_js(js: str, app: str | None = None) -> Any:
    b = app or browser()
    try:
        out = mac._osa(EXEC[b], js, app=b, timeout=12)
    except MacError as e:
        low = fold(str(e))
        if "javascript" in low and any(k in low for k in ("desactiv", "turned off", "autoriser", "allow")):
            raise MacError(JS_OFF[b]) from None
        if "window 1" in low or "index non valable" in low or "invalid index" in low:
            raise MacError(f"{b} n'a aucune fenêtre ouverte : ouvrez d'abord une page (page_open).") from None
        raise
    try:
        data = json.loads(out) if out else {}
    except ValueError:
        return out
    if isinstance(data, dict) and data.get("error"):
        raise MacError(str(data["error"]))
    return data


# Éléments cliquables visibles, numérotés dans la page (attribut data-jarvis) : le modèle clique ensuite par numéro.
SEL = ("a[href],button,input:not([type=hidden]),textarea,select,summary,[role=button],[role=link],[role=tab],"
       "[role=menuitem],[role=option],[role=checkbox],[role=radio],[role=switch],[role=row],[contenteditable=true]")
LIB = """
const SEL = %s;
const vis = (e) => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
  return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none' && r.bottom > 0 && r.top < innerHeight * 3; };
const norm = (s) => String(s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase().replace(/\\s+/g, ' ').trim();
const label = (e) => String(e.getAttribute('aria-label') || e.innerText || e.value || e.placeholder || e.title || e.alt ||
  e.name || (e.tagName === 'A' ? e.getAttribute('href') : '') || '').replace(/\\s+/g, ' ').trim().slice(0, 100);
const kind = (e) => e.type === 'password' ? 'mot de passe' : (e.getAttribute('role') ||
  ({A: 'lien', BUTTON: 'bouton', INPUT: 'champ', TEXTAREA: 'champ', SELECT: 'liste', SUMMARY: 'bouton'})[e.tagName] ||
  (e.isContentEditable ? 'champ' : e.tagName.toLowerCase()));
const find = (t) => {
  if (/^\\d+$/.test(String(t))) return document.querySelector('[data-jarvis="' + t + '"]');
  const q = norm(t); let best = null;
  for (const e of document.querySelectorAll(SEL)) { if (!vis(e)) continue; const l = norm(label(e));
    if (l === q) return e; if (!best && l.includes(q)) best = e; }
  return best;
};
""" % json.dumps(SEL)
READ_JS = LIB + """(() => {
  if (location.host === %s) return JSON.stringify({error: "la fenêtre active est le HUD de Jarvis : mettez votre page au premier plan."});
  document.querySelectorAll('[data-jarvis]').forEach((e) => e.removeAttribute('data-jarvis'));
  const out = []; let n = 0;
  for (const e of document.querySelectorAll(SEL)) {
    if (!vis(e)) continue; const l = label(e); if (!l && !/champ|mot de passe/.test(kind(e))) continue;
    n++; e.setAttribute('data-jarvis', n); out.push([n, kind(e), kind(e) === 'mot de passe' ? '' : l]);
    if (n >= 120) break;
  }
  const text = (document.body ? document.body.innerText : '').replace(/\\n{3,}/g, '\\n\\n').slice(0, 3500);
  return JSON.stringify({title: document.title, url: location.href, text: text, elements: out});
})()"""
DESCRIBE_JS = LIB + """((t) => { const e = find(t); if (!e) return JSON.stringify({error: "élément introuvable : relis la page (page_read)."});
  return JSON.stringify({label: label(e), kind: kind(e)}); })(%s)"""
CLICK_JS = LIB + """((t) => { const e = find(t); if (!e) return JSON.stringify({error: "élément introuvable : relis la page (page_read)."});
  e.scrollIntoView({block: 'center'}); const o = {bubbles: true, cancelable: true, view: window};
  for (const ty of ['pointerdown', 'mousedown', 'pointerup', 'mouseup']) e.dispatchEvent(new MouseEvent(ty, o));
  e.click(); return JSON.stringify({ok: true}); })(%s)"""
TYPE_JS = LIB + """((t, text, submit) => { const e = find(t); if (!e) return JSON.stringify({error: "champ introuvable : relis la page (page_read)."});
  if (e.type === 'password') return JSON.stringify({error: "mot de passe : à saisir vous-même."});
  e.scrollIntoView({block: 'center'}); e.focus();
  if (e.isContentEditable) { document.execCommand('selectAll', false); document.execCommand('insertText', false, text); }
  else { const p = e.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : e.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(p, 'value').set.call(e, text);
    e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true})); }
  if (submit) { const k = {key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true};
    for (const ty of ['keydown', 'keypress', 'keyup']) e.dispatchEvent(new KeyboardEvent(ty, k));
    if (e.form) { e.form.requestSubmit ? e.form.requestSubmit() : e.form.submit(); } }
  return JSON.stringify({ok: true}); })(%s, %s, %s)"""
STATE_JS = "JSON.stringify({title: document.title, url: location.href})"


def _arg(v: Any) -> str:
    return json.dumps(str(v).strip(), ensure_ascii=True)


def _after(b: str, what: str) -> dict[str, Any]:
    time.sleep(SETTLE_S)
    try:
        st = run_js(STATE_JS, b)
    except MacError:
        st = {}
    return {"ok": True, "fait": what, "page": st.get("title", "") if isinstance(st, dict) else "",
            "url": st.get("url", "") if isinstance(st, dict) else ""}


def _sensitive(lbl: str) -> bool:
    return bool(SENSITIVE.search(fold(lbl)))


# ─────────── outils navigateur ───────────
def page_read() -> dict[str, Any]:
    b = browser()
    data = run_js(READ_JS % json.dumps(HUD), b)
    if isinstance(data, dict):
        data["navigateur"] = b
        data["elements"] = [f"[{n}] {k} « {lbl} »" for n, k, lbl in data.get("elements") or []]
    return data if isinstance(data, dict) else {"text": str(data)}


def _same(expected: str, current: str) -> bool:
    return not expected or fold(expected)[:40] in fold(current)


def page_click(target: str, label: str = "") -> dict[str, Any]:
    b = browser()
    d = run_js(DESCRIBE_JS % _arg(target), b)
    cur = str(d.get("label", "")) if isinstance(d, dict) else ""
    if not _same(label, cur):
        raise MacError(f"l'élément a changé (« {cur[:60]} » au lieu de « {label[:60]} ») : rien n'a été cliqué. Relis la page.")
    run_js(CLICK_JS % _arg(target), b)
    return _after(b, f"clic sur « {cur or label or target} »")


def page_type(target: str, text: str, label: str = "", submit: bool = False) -> dict[str, Any]:
    b = browser()
    d = run_js(DESCRIBE_JS % _arg(target), b)
    cur = str(d.get("label", "")) if isinstance(d, dict) else ""
    if not _same(label, cur):
        raise MacError(f"le champ a changé (« {cur[:60]} ») : rien n'a été écrit. Relis la page.")
    run_js(TYPE_JS % (_arg(target), json.dumps(str(text), ensure_ascii=True), "true" if mac._flag(submit) else "false"), b)
    return _after(b, f"saisi « {str(text)[:60]} »" + (" puis validé" if mac._flag(submit) else ""))


def page_scroll(direction: str = "down") -> dict[str, Any]:
    up = fold(direction).startswith(("up", "haut", "monte"))
    run_js(f"scrollBy(0, {'-' if up else ''}innerHeight * 0.8); JSON.stringify({{ok: true}})")
    return {"ok": True}


def page_back() -> dict[str, Any]:
    b = browser()
    run_js("history.back(); JSON.stringify({ok: true})", b)
    return _after(b, "retour à la page précédente")


def page_open(url: str, browser_name: str = "") -> dict[str, Any]:
    u = str(url).strip()
    if not re.match(r"^https?://", u, re.I):
        if re.match(r"^[\w.-]+\.[a-z]{2,}(/.*)?$", u, re.I):
            u = "https://" + u
        else:
            raise MacError("adresse invalide : donnez une adresse web (https://…).")
    b = next((x for x in BROWSERS if fold(browser_name) and fold(browser_name) in fold(x)), "")
    if not b:
        try:
            b = browser()
        except MacError:
            b = "Safari"
    r = mac._run(["/usr/bin/open", "-a", b, u], what=b)
    if r.returncode != 0:
        raise MacError(f"impossible d'ouvrir {u} dans {b}")
    time.sleep(1.5)
    return {"ok": True, "navigateur": b, "url": u}


TABS_JS = """function run(argv) {
  const b = argv[0], app = Application(b), out = [];
  app.windows().forEach((w, wi) => { let cur = 0;
    try { cur = b === 'Safari' ? w.currentTab().index() : w.activeTabIndex(); } catch (e) {}
    w.tabs().forEach((t, ti) => { out.push({fenetre: wi + 1, onglet: ti + 1, actif: cur === ti + 1,
      titre: b === 'Safari' ? t.name() : t.title(), url: t.url()}); }); });
  return JSON.stringify(out.filter((t) => String(t.url).indexOf(argv[1]) < 0));
}"""
SWITCH_JS = """function run(argv) {
  const b = argv[0], app = Application(b), w = app.windows[parseInt(argv[1]) - 1], n = parseInt(argv[2]);
  if (b === 'Safari') { w.currentTab = w.tabs[n - 1]; } else { w.activeTabIndex = n; }
  w.index = 1; app.activate(); return 'ok';
}"""


def page_tabs() -> dict[str, Any]:
    b = browser()
    return {"navigateur": b, "onglets": json.loads(mac._osa(TABS_JS, b, HUD, app=b, js=True) or "[]")[:40]}


def page_switch_tab(tab: int, window: int = 1) -> dict[str, Any]:
    b = browser()
    mac._osa(SWITCH_JS, b, int(window), int(tab), app=b, js=True)
    return _after(b, f"onglet {int(tab)} affiché")


# ─────────── n'importe quelle app (accessibilité) ───────────
UI_COMMON = """
const se = Application('System Events');
function proc(name) { if (name) { const p = se.processes.byName(name); try { p.frontmost = true; } catch (e) {} delay(0.3); return p; }
  return se.processes.whose({frontmost: true})[0]; }
function at(p, path) { let el = p.windows[0]; for (const i of String(path).split('.')) el = el.uiElements[parseInt(i) - 1]; return el; }
function nm(k) { let n = ''; try { n = k.name() || ''; } catch (e) {} try { if (!n) n = k.description() || ''; } catch (e) {}
  try { if (!n) n = k.title() || ''; } catch (e) {} return String(n || ''); }
"""
UI_READ_JS = UI_COMMON + """function run(argv) {
  const p = proc(argv[0]); const app = p.name(); const wins = p.windows();
  if (!wins.length) return JSON.stringify({app: app, window: '', elements: []});
  const KEEP = {AXButton: 'bouton', AXTextField: 'champ', AXTextArea: 'zone de texte', AXCheckBox: 'case', AXRadioButton: 'option',
    AXPopUpButton: 'menu', AXMenuButton: 'menu', AXLink: 'lien', AXComboBox: 'liste', AXSearchField: 'recherche',
    AXSecureTextField: 'mot de passe', AXTab: 'onglet', AXRow: 'ligne', AXCell: 'cellule'};
  const out = []; let budget = 600;
  function walk(el, path, depth) {
    if (depth > 9 || budget <= 0 || out.length >= 90) return; let kids = [];
    try { kids = el.uiElements(); } catch (e) { return; }
    for (let i = 0; i < kids.length && out.length < 90; i++) { budget--; const k = kids[i]; let role = '';
      try { role = k.role(); } catch (e) {}
      const pth = path.concat(i + 1);
      if (KEEP[role]) { let n = nm(k);
        if (!n && /Field|Area|Combo/.test(role)) { try { n = String(k.value() || '').slice(0, 40); } catch (e) {} }
        if (n || /Field|Area/.test(role)) out.push([pth.join('.'), KEEP[role], role === 'AXSecureTextField' ? '' : n.slice(0, 80)]); }
      walk(k, pth, depth + 1); } }
  walk(wins[0], [], 0);
  return JSON.stringify({app: app, window: nm(wins[0]), elements: out});
}"""
UI_DESCRIBE_JS = UI_COMMON + """function run(argv) { const p = proc(argv[0]); const el = at(p, argv[1]);
  return JSON.stringify({label: nm(el), role: el.role(), app: p.name()}); }"""
UI_CLICK_JS = UI_COMMON + """function run(argv) { const p = proc(argv[0]); const el = at(p, argv[1]);
  try { el.actions.byName('AXPress').perform(); } catch (e) { se.click(el); } return 'ok'; }"""
UI_TYPE_JS = UI_COMMON + """function run(argv) {
  const p = proc(argv[0]);
  if (argv[1]) { const el = at(p, argv[1]); if (el.role() === 'AXSecureTextField') return 'password';
    try { el.focused = true; } catch (e) { try { se.click(el); } catch (e2) {} } }
  const sa = Application.currentApplication(); sa.includeStandardAdditions = true;
  let old = ''; try { old = sa.theClipboard(); } catch (e) {}
  sa.setTheClipboardTo(argv[2]); delay(0.1); se.keystroke('v', {using: 'command down'}); delay(0.3);
  if (argv[3] === 'true') se.keyCode(36);
  try { sa.setTheClipboardTo(old); } catch (e) {} return 'ok'; }"""
UI_KEY_JS = UI_COMMON + """function run(argv) {
  proc(argv[0]); const parts = argv[1].toLowerCase().split('+').map((s) => s.trim());
  const MOD = {cmd: 'command down', commande: 'command down', command: 'command down', ctrl: 'control down', control: 'control down',
    alt: 'option down', option: 'option down', shift: 'shift down', maj: 'shift down'};
  const CODE = {enter: 36, entree: 36, return: 36, tab: 48, escape: 53, esc: 53, echap: 53, delete: 51, effacer: 51, space: 49,
    espace: 49, left: 123, gauche: 123, right: 124, droite: 124, down: 125, bas: 125, up: 126, haut: 126};
  const using = parts.filter((x) => MOD[x]).map((x) => MOD[x]); const key = parts.filter((x) => !MOD[x]).pop() || '';
  if (CODE[key] !== undefined) se.keyCode(CODE[key], {using: using}); else se.keystroke(key, {using: using});
  return 'ok'; }"""
UI_MENU_JS = UI_COMMON + """function run(argv) {
  const p = proc(argv[0]); const names = argv[1].split('>').map((s) => s.trim()).filter(Boolean);
  let item = p.menuBars[0].menuBarItems.byName(names[0]);
  for (let i = 1; i < names.length; i++) item = item.menus[0].menuItems.byName(names[i]);
  item.click(); return 'ok'; }"""


def _ax(script: str, *args: object, app: str = "") -> str:
    return mac._osa(script, *args, app=app or "macOS", js=True, timeout=20)


def _app_name(app: str) -> str:
    """App visée, ouverte et mise au premier plan par `open -a` (aucune autorisation propre à l'app n'est nécessaire).
    Sans app : celle au premier plan. Les apps sensibles (Terminal, Réglages, Mots de passe…) sont refusées."""
    if str(app or "").strip():
        label, path = mac.resolve_app(app)
    else:
        label, path = str(json.loads(mac._osa(FRONT_JS, app="macOS", js=True) or "{}").get("front", "")), None
    if label in BLOCKED_APPS:
        raise MacError(f"par sécurité, Jarvis n'agit jamais dans {label} : faites-le vous-même.")
    if path is not None:
        mac._run(["/usr/bin/open", "-a", str(path)], what=label)
        time.sleep(0.5)
        return label
    return ""


# ─────────── autorisations macOS (vérifiées DANS le service : c'est lui que macOS autorise) ───────────
def permissions() -> dict[str, str]:
    """État des autorisations ; le premier appel fait apparaître les demandes de macOS à l'écran."""
    out: dict[str, str] = {}

    def probe(key: str, fn: Any) -> None:
        try:
            fn()
            out[key] = "ok"
        except MacError as e:
            out[key] = str(e)

    probe("system_events", lambda: mac._osa("Application('System Events').processes.length", app="System Events", js=True))
    probe("accessibilite", lambda: _ax("Application('System Events').processes.whose({frontmost: true})[0].windows.length"))
    st = json.loads(mac._osa(FRONT_JS, app="macOS", js=True) or "{}") if out["system_events"] == "ok" else {}
    for b in BROWSERS:
        if b in (st.get("running") or []):
            probe(b, lambda b=b: run_js("JSON.stringify({ok: true})", b))
        else:
            out[b] = "fermé (ouvrez-le puis revérifiez)"
    return out


def ui_read(app: str = "") -> dict[str, Any]:
    data: dict[str, Any] = json.loads(_ax(UI_READ_JS, _app_name(app), app=app) or "{}")
    if data.get("app") in BLOCKED_APPS:
        raise MacError(f"par sécurité, Jarvis ne lit pas {data['app']}.")
    data["elements"] = [f"[{p}] {k} « {n} »" for p, k, n in data.get("elements") or []]
    return data


def ui_click(target: str, label: str = "", app: str = "") -> dict[str, Any]:
    name = _app_name(app)
    cur = str(json.loads(_ax(UI_DESCRIBE_JS, name, target, app=app) or "{}").get("label", ""))
    if not _same(label, cur):
        raise MacError(f"l'élément a changé (« {cur[:60]} » au lieu de « {label[:60]} ») : rien n'a été cliqué.")
    _ax(UI_CLICK_JS, name, target, app=app)
    return {"ok": True, "fait": f"clic sur « {cur or label or target} »"}


def ui_type(text: str, target: str = "", app: str = "", submit: bool = False) -> dict[str, Any]:
    if _ax(UI_TYPE_JS, _app_name(app), target, str(text), "true" if mac._flag(submit) else "false", app=app) == "password":
        raise MacError("mot de passe : à saisir vous-même.")
    return {"ok": True, "fait": f"saisi « {str(text)[:60]} »"}


MODS = {"cmd": "cmd", "commande": "cmd", "command": "cmd", "ctrl": "ctrl", "control": "ctrl", "alt": "option",
        "option": "option", "shift": "shift", "maj": "shift"}


def forbidden_keys(keys: str) -> bool:
    """Raccourcis destructeurs ou système : corbeille, forcer à quitter, verrouiller, fermer la session."""
    parts = [x.strip() for x in fold(keys).split("+") if x.strip()]
    mods = {MODS[x] for x in parts if x in MODS}
    key = next((x for x in reversed(parts) if x not in MODS), "")
    return ("cmd" in mods and key in ("delete", "backspace", "effacer", "suppr")
            or {"cmd", "option"} <= mods and key in ("escape", "esc", "echap")
            or "cmd" in mods and key == "q" and bool(mods & {"ctrl", "shift"}))


def ui_key(keys: str, app: str = "") -> dict[str, Any]:
    if not re.fullmatch(r"[\w+ ]{1,40}", str(keys)):
        raise MacError("raccourci invalide (ex. « cmd+n », « enter », « cmd+shift+t »).")
    if forbidden_keys(keys):
        raise MacError(f"raccourci {keys} interdit par sécurité (corbeille, forcer à quitter, session) : faites-le vous-même.")
    _ax(UI_KEY_JS, _app_name(app), keys, app=app)
    return {"ok": True, "fait": f"touches {keys}"}


def ui_menu(path: str, app: str = "") -> dict[str, Any]:
    if ">" not in str(path):
        raise MacError("chemin de menu attendu : « Fichier > Nouvelle fenêtre ».")
    _ax(UI_MENU_JS, _app_name(app), path, app=app)
    return {"ok": True, "fait": f"menu {path}"}


# ─────────── aperçus exacts (montrés avant l'accord) ───────────
def _warn(lbl: Any) -> str:
    return "⚠ ACTION ENGAGEANTE. " if _sensitive(str(lbl or "")) else ""


def _in(a: dict[str, Any]) -> str:
    return f" dans {a['app']}" if a.get("app") else " dans l'app au premier plan"


def _what(a: dict[str, Any]) -> str:
    return str(a.get("label") or f"élément n° {a.get('target', '?')}")


PREVIEWS: dict[str, Any] = {
    "page_click": lambda a: f"{_warn(a.get('label'))}Cliquer sur « {_what(a)} » dans la page ouverte du navigateur.",
    "page_type": lambda a: f"Écrire « {a.get('text', '')} » dans le champ « {_what(a)} » de la page"
                           f"{' puis valider (Entrée)' if mac._flag(a.get('submit', False)) else ''}.",
    "ui_click": lambda a: f"{_warn(a.get('label'))}Cliquer sur « {_what(a)} »{_in(a)}.",
    "ui_type": lambda a: f"Écrire « {a.get('text', '')} »{_in(a)}{' puis Entrée' if mac._flag(a.get('submit', False)) else ''}.",
    "ui_key": lambda a: f"Appuyer sur {a.get('keys', '')}{_in(a)}.",
    "ui_menu": lambda a: f"{_warn(str(a.get('path', '')).split('>')[-1])}Choisir le menu « {a.get('path', '')} »{_in(a)}.",
}


# ─────────── enregistrement ───────────
def register() -> None:
    s: dict[str, Any] = {"type": "string"}
    common: dict[str, Any] = {"group": "pilotage", "available": mac.available}

    def add(name: str, desc: str, level: str, fn: Any, props: dict[str, Any] | None = None, req: list[str] | None = None,
            **kw: Any) -> None:
        add_tool(Tool(name, desc, {"type": "object", "properties": props or {}, "required": req or []}, level, fn,
                      **{**common, **kw}))

    add("page_read", "Lit la page ouverte dans le navigateur de l'utilisateur (Chrome ou Safari, ses comptes connectés) : "
        "titre, texte et éléments cliquables NUMÉROTÉS.", "L0", page_read, reads_untrusted=True)
    add("page_click", "Clique dans la page ouverte (demande l'accord) : target = numéro donné par page_read, label = son "
        "libellé exact.", "L2", page_click, {"target": s, "label": s}, ["target", "label"], preview=PREVIEWS["page_click"])
    add("page_type", "Écrit dans un champ de la page (demande l'accord) : target = numéro de page_read, label = libellé du "
        "champ ; submit=true valide (Entrée).", "L2", page_type,
        {"target": s, "label": s, "text": s, "submit": {"type": "boolean"}}, ["target", "label", "text"], preview=PREVIEWS["page_type"])
    add("page_scroll", "Fait défiler la page : down ou up.", "L1", page_scroll, {"direction": s})
    add("page_back", "Revient à la page précédente.", "L1", page_back)
    add("page_open", "Ouvre une adresse web dans le navigateur de l'utilisateur (browser_name : chrome ou safari, facultatif).",
        "L1", page_open, {"url": s, "browser_name": s}, ["url"])
    add("page_tabs", "Liste les onglets ouverts du navigateur.", "L0", page_tabs)
    add("page_switch_tab", "Affiche un onglet (numéros donnés par page_tabs).", "L1", page_switch_tab,
        {"tab": {"type": "integer"}, "window": {"type": "integer"}}, ["tab"])
    add("ui_read", "Liste les boutons, champs et éléments NUMÉROTÉS de la fenêtre d'une app (app : « Notes », « Finder »… ; "
        "sans app : celle au premier plan).", "L0", ui_read, {"app": s}, reads_untrusted=True)
    add("ui_click", "Clique sur un élément d'une app (demande l'accord) : target = numéro de ui_read, label = son libellé.",
        "L2", ui_click, {"target": s, "label": s, "app": s}, ["target", "label"], preview=PREVIEWS["ui_click"])
    add("ui_type", "Écrit du texte dans une app (demande l'accord), dans le champ target de ui_read sinon au curseur ; "
        "submit=true appuie sur Entrée.", "L2", ui_type, {"text": s, "target": s, "app": s, "submit": {"type": "boolean"}},
        ["text"], preview=PREVIEWS["ui_type"])
    add("ui_key", "Raccourci clavier dans une app (demande l'accord) : « cmd+n », « cmd+shift+t », « enter », « escape ».",
        "L2", ui_key, {"keys": s, "app": s}, ["keys"], preview=PREVIEWS["ui_key"])
    add("ui_menu", "Choisit un menu d'une app (demande l'accord) : « Fichier > Nouvelle note ».", "L2", ui_menu,
        {"path": s, "app": s}, ["path"], preview=PREVIEWS["ui_menu"])
