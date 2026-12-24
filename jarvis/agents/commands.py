"""Commandes déterministes (aucun appel modèle) : arrêt d'urgence, accords, mémoire explicite, tâches, politesses seules."""
from __future__ import annotations

import datetime
import json
import random
import re
import time
from typing import Any, Callable
from zoneinfo import ZoneInfo

from jarvis.agents.base import Turn
from jarvis.log import log
from jarvis.text import fold

VOCATIVE = re.compile(r"^\W*(?:(?:ok|hey|dis|eh)\s+)?jarvis\b[\W_]*|[\s,]*\bjarvis\W*$", re.I)

# Sur le texte replié (minuscules, sans accents ni ponctuation).
FORGET_CONV = re.compile(r"^(oublie|efface|reinitialise|vide)\b.{0,20}\b(conversation|discussion|historique|ce qu'on (vient de )?(a )?(dit|dire|discute))")
STOP = re.compile(r"^(stop(pe)?|stoppez|arrete[sz]?)\s+(tout|toutes les taches)( (maintenant|immediatement|de suite|tout de suite))?$"
                  r"|^(urgence stop|stop urgence|arret d'urgence)$")
RESUME = re.compile(r"^(reprends?|reprenez|relance[sz]?)\s+(tout|toutes les taches|les taches|le travail)$")
APPROVAL = re.compile(r"^(?P<verb>valide|approuve|accorde|accepte|refuse|rejette)[sz]?\s+(l'accord |l'action |la demande |le |la |l')?"
                      r"(n(o|°)?\s*|numero\s*)?(?P<id>\d+)$")
WHAT_I_KNOW = re.compile(r"^(dis[- ]moi )?(que sais[- ]tu|qu'est[- ]ce que tu sais|que connais[- ]tu|ce que tu sais|tu sais quoi"
                         r"|que retiens[- ]tu) (de|sur) moi$")
TASK_STATUS = re.compile(r"\b(ou en (sont|est)|etat|point sur)\b.{0,20}\b(taches?|missions?)\b|^qu'est[- ]ce que tu (fais|as en cours)$")
HELLO = re.compile(r"^(salut|bonjour|bonsoir|coucou|hello|hey|hi|yo|re|rebonjour)( a toi| a vous)?$")
HOW = re.compile(r"^((salut|bonjour|bonsoir|coucou|hello|hey) )?(comment (ca va|vas[- ]tu|allez[- ]vous|tu vas|vous allez)|ca va"
                 r"|tu vas bien|vous allez bien|la forme)( bien)?( toi| et toi| et vous| aujourd'hui| ce matin| ce soir)?$")
THANKS = re.compile(r"^((super|parfait|top|genial|nickel|ok) )?(merci|mille mercis|thanks|thank you)"
                    r"( beaucoup| bien| infiniment| mille fois| pour tout)?( c'est (parfait|gentil|top|super))?$")
BYE = re.compile(r"^((merci|ok) )?(au revoir|a plus( tard)?|a bientot|a tout a l'heure|a tout de suite|bonne (nuit|soiree|journee)"
                 r"|a demain|bye|ciao|tchao)$")

# Sur le texte d'origine (accents conservés dans ce qui est retenu).
REMEMBER = re.compile(r"^(?:souviens[- ]toi|rappelle[- ]toi|retiens|n'oublie pas|garde en m[ée]moire)\s+(?:bien\s+)?qu(?:e\b|')"
                      r"\s*[:,]?\s*(?P<x>.+)$", re.I | re.S)
# « Note acheter de la créatine », « note dans mon cahier que … » : écrit pour de vrai dans notes/Cahier.md.
NOTE = re.compile(r"^(?:note|notes|ajoute|inscris|ecris)[sz]?(?:[- ]moi)?\s+(?:(?:dans|sur) (?:mon|le) cahier\s*)?(?:que\s+|qu')?"
                  r"[:,]?\s*(?P<x>.{3,})$", re.I | re.S)
TIME = re.compile(r"^(?:(?:tu peux me dire |dis[- ]moi )?quelle heure (?:est[- ]il|il est)|il est quelle heure|(?:donne[- ]moi )?l'heure)"
                  r"(?: (?:a paris|maintenant|exactement|stp|svp))*$")
DATE = re.compile(r"^(?:(?:tu peux me dire |dis[- ]moi )?(?:quel jour (?:on est|sommes[- ]nous|est[- ]on)|on est quel jour|"
                  r"quelle (?:est la )?date(?: (?:on est|aujourd'hui|d'aujourd'hui))?|c'est quel jour))(?: aujourd'hui)?$")
PARIS = ZoneInfo("Europe/Paris")
URGENT = re.compile(r"\b(urgent|urgente|urgence|en urgence|important|importante|crucial|imperatif)\b")
# Demande de rappel en tête de phrase : « Rappelle-moi … », « Rappel (important) … », « Fais-moi penser à … ».
REMIND_START = re.compile(r"^(?:(?:est-ce que )?(?:tu peux |peux-tu |pourrais-tu )?(?:me )?rappel(?:le)?[sz]?(?![- ]?toi\b)[- ]?(?:moi|nous)?\b|"
                          r"rappel\b|fais[- ]moi penser|relance[- ]moi|programme[- ]moi un rappel|mets[- ]moi un rappel|"
                          r"(?:mets|ajoute|programme|cree)[- ]?(?:moi )?un rappel)")
NOTE_FIX = re.compile(r"^(?:non\W*)?(?:tu (?:la |le )?renommes?|renomme[- ]?(?:la|le)?|corrige[- ]?(?:la|le)?|remplace[- ]?(?:la|le)?|"
                      r"change[- ]?(?:la|le)?|mets plutot)\b\W*(?:en|par|:)?\s*(?P<x>.{2,})$")
GREETING = re.compile(r"^\W*(?:salut|bonjour|bonsoir|coucou|hey|hello|yo)\b[\s,.!]*(?:jarvis\b[\s,.!]*)?", re.I)
DRAFT_S = 600
REMIND = re.compile(r"\b(rappel\w*|rappelle\w*|relance\w*)\b")
DONE = re.compile(r"^(?:c'est fait|c est fait|cest fait|fait|c'est bon c'est fait|j'ai fait|je l'ai fait|c'est regle|c'est termine|"
                  r"termine|done|c'est fini|fini)(?:\s+(?:pour|le|la|l')?\s*(?:rappel\s*)?(?:n°\s*|numero\s*)?(?P<n>\d+))?"
                  r"(?:\s+(?:pour|de)\s+(?P<x>.+))?(?:\s+monsieur)?$")
LIST_URGENT = re.compile(r"^(?:quels sont |liste |donne[- ]moi |montre[- ]moi )?(?:mes |les )?rappels?(?: urgents?)?(?: en cours| actifs)?$"
                         r"|^(?:qu'est[- ]ce que )?(?:j'ai|il me reste) comme rappels?(?: urgents?)?$")
CANCEL_REMINDER = re.compile(r"^(?:annule|supprime|retire|arrete)[sz]?\s+(?:le\s+)?rappel(?: urgent)?\s*(?:n°\s*|numero\s*)?(?P<n>\d+)$")
# Mots de la commande à retirer pour garder la tâche : « Rappelle-moi … de/d' », « c'est urgent », « rappel urgent : »…
URGENT_NOISE = re.compile(r"(?i)\b(?:rappel(?:le)?s?[- ]moi|rappel(?:le)?[sz]?|relance[- ]moi|fais[- ]moi penser|"
                          r"c'est (?:tr[eè]s )?urgent|(?:tr[eè]s )?urgente?|en urgence|important)\b|[:,;!]")
FORGET = re.compile(r"^(?:oublie|efface)\s+(?:le fait )?qu(?:e\b|')\s*[:,]?\s*(?P<x>.+)$", re.I | re.S)
APP = re.compile(r"^(?:(?:est-ce que tu peux|est-ce que vous pouvez|tu peux|peux-tu|pourrais-tu|tu pourrais|pouvez-vous|"
                 r"vous pouvez|tu veux bien)\s+)?(?P<verb>lance[rz]?|ouvre[rz]?|ouvrir|demarre[rz]?|ferme[rz]?|quitte[rz]?)"
                 r"(?:[- ]moi)?\s+(?P<x>.+?)(?:\s+(?:s'il te plait|s'il vous plait|stp|svp|pour moi|maintenant|tout de suite))?\W*$")
YES = re.compile(r"^(oui|ouais|vas[- ]y|ok|okay|d'accord|daccord|c'est bon|valide|je valide|fais[- ]le|go|confirme|"
                 r"j'approuve|approuve|accorde|c'est ok)( (oui|vas[- ]y|fais[- ]le|merci|monsieur|jarvis))*$")
NO = re.compile(r"^(non|non merci|annule|refuse|laisse tomber|ne fais rien|surtout pas|pas question)( (non|merci|jarvis))*$")
TASK = re.compile(r"^(?:t[âa]che|mission)\s*:\s*(?P<x>.+)$", re.I | re.S)

STATUS_FR = {"pending": "en attente", "planning": "en préparation", "running": "en cours", "waiting_approval": "attend votre accord",
             "waiting_user": "attend votre réponse", "waiting_children": "attend ses sous-tâches"}


def normalize(text: str) -> str:
    """Apostrophes droites, sans le vocatif « Jarvis » en tête ou en fin."""
    t = (text or "").replace("’", "'").replace("‘", "'").strip()
    return VOCATIVE.sub("", t).strip()


def folded(text: str) -> str:
    """Texte replié pour la détection : sans accents, sans ponctuation, sans le mot « jarvis »."""
    return " ".join(re.sub(r"\bjarvis\b|[^\w'°-]+", " ", fold(text)).split())


def _say(answer: str, action: str, store: bool = True) -> dict[str, Any]:
    return {"answer": answer, "action": action, "store": store}


def _loads(s: str) -> Any:
    try:
        return json.loads(s)
    except ValueError:
        return s


def _failed(res: str) -> str | None:
    return res.split(":", 1)[-1].strip().rstrip(".") if res.startswith(("REFUSÉ", "ERREUR", "EN ATTENTE")) else None


def task_phrase(res: str) -> str:
    """Phrase à dire après task_start (résultat brut de l'outil)."""
    if (why := _failed(res)) is not None:
        return f"Je n'ai pas pu lancer la tâche : {why}."
    obj = _loads(res)
    tid = (obj.get("id") or obj.get("task_id")) if isinstance(obj, dict) else obj if isinstance(obj, int) else None
    if tid:
        return f"Entendu, monsieur : tâche n° {tid} lancée. Je vous préviens à la fin, et avant toute action engageante."
    return obj if isinstance(obj, str) and obj else "Entendu, la tâche est lancée."


def _tasks_phrase(res: str) -> str:
    if (why := _failed(res)) is not None:
        return f"Je n'ai pas pu consulter les tâches : {why}."
    obj = _loads(res)
    if isinstance(obj, dict):
        obj = obj.get("text") or obj.get("summary") or obj.get("tasks", [])
    if isinstance(obj, str):
        return obj
    items = [t for t in obj if isinstance(t, dict)] if isinstance(obj, list) else []
    if not items:
        return "Aucune tâche en cours, monsieur."
    parts = [f"n° {t.get('id')} {STATUS_FR.get(str(t.get('status')), t.get('status') or '')} : {str(t.get('goal') or '')[:60]}"
             for t in items[:4]]
    return f"{len(items)} tâche{'s' if len(items) > 1 else ''} : " + " ; ".join(parts) + "."


def _tool(name: str, args: dict[str, Any], text: str, channel: str) -> str | None:
    from jarvis.agents import runner
    from jarvis.tools import registry
    if registry.get(name) is None:
        return None
    return runner.call_tool(name, args, Turn(text=text, channel=channel), "commandes")


def _app(verb: str, name: str, text: str, channel: str) -> str | None:
    """« Lance ChatGPT » : app installée reconnue → ouverte / fermée sans appel modèle. Sinon None (l'orchestrateur prend la suite)."""
    from jarvis.tools import mac
    try:
        label, _ = mac.resolve_app(name)
    except mac.MacError:
        return None
    res = _tool("mac_quit_app" if verb.startswith(("ferme", "quitte")) else "mac_open_app", {"name": label}, text, channel)
    if res is None:
        return None
    why = _failed(res)
    return f"Je n'ai pas pu, monsieur : {why}." if why else f"{res.rstrip('.')}, monsieur."


JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
MOIS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre")
ACTION_WORDS = re.compile(r"^(un rendez-vous|un rdv|un evenement|un rappel|au calendrier|a l'agenda)\b")   # « ajoute un rendez-vous » : agenda


CAHIER_READ = re.compile(r"\b(dis|dit|cite|lis|lit|montre|affiche|recap\w*|resume|contenu|quoi|qu'est[- ]ce|y a|contient|liste|donne)\b")


def _cahier_read() -> str:
    from jarvis import config
    path = config.notes_dir() / "Cahier.md"
    items = [ln[2:].strip() for ln in (path.read_text(encoding="utf-8").splitlines() if path.exists() else []) if ln.startswith("- ")]
    if not items:
        return "Votre cahier est vide pour l'instant, monsieur."
    shown = items[-30:]
    return "Dans votre cahier :\n" + "\n".join(f"- {i.split(' · ', 1)[-1]}" for i in shown)


_drafts: dict[str, dict[str, Any]] = {}          # rappel demandé sans heure, en attente de l'heure (par canal)
_last_note: dict[str, float] = {}                # dernière note écrite (pour « renomme-la en … »)


def _is_reminder(rs: str, raw: str) -> bool:
    """« Rappelle-moi d'appeler maman » est un rappel ; « rappelle-moi ce que j'ai dit hier » est une question (mémoire)."""
    from jarvis.daemon import when
    rest = REMIND_START.sub("", rs, count=1).strip()
    if re.match(r"(?:ce que|ce qu'|le nom|la date|qui |quand|comment|pourquoi|combien|ou |si )", rest):
        return False
    try:
        when.parse(raw)
        return True
    except when.WhenError:
        pass
    return bool(URGENT.search(rs)) or rs.startswith("rappel ") or \
        re.match(r"(?:de |d'|qu'il faut |que je dois |que je |a |pour |demain |ce soir )", rest) is not None


def _task(text: str, spans: list[tuple[int, int]]) -> str:
    from jarvis.daemon import when
    task = URGENT_NOISE.sub(" ", when.strip(text, spans))
    task = re.sub(r"^\s*(?:a partir de|à partir de|vers|pour)\s*$", "", task.strip(), flags=re.I)
    task = re.sub(r"(?i)\b(?:a|à) partir de\b|\bvers\b(?=\s*$)", " ", task)
    task = re.sub(r"^\s*(?:de|d'|d’|que|qu'|pour|à|a)\s+|^\s*(?:d'|d’|qu')", "", " ".join(task.split())).strip(" .")
    return task[:1].upper() + task[1:] if task else ""


def _reminder(text: str, channel: str, urgent: bool) -> str:
    """Rappel créé SANS modèle : heure lue par jarvis.daemon.when, jamais devinée. Urgent : relance toutes les 2 h
    jusqu'à « c'est fait ». Sans heure : la demande, et garde le brouillon pour la réponse suivante (« à 8 h »)."""
    from jarvis.daemon import scheduler, when
    kind = "Rappel urgent" if urgent else "Rappel"
    try:
        w = when.parse(text)
    except when.WhenError as e:
        if str(e).startswith("à quelle"):
            _drafts[channel] = {"text": text, "urgent": urgent, "ts": time.time()}
            return f"{kind} pas encore créé : à quelle heure exactement, monsieur ?"
        return f"{kind} pas créé : {e}, monsieur."
    task = _task(text, w.spans)
    if len(task) < 2:
        _drafts[channel] = {"text": text, "urgent": urgent, "ts": time.time()}
        return f"Que dois-je vous rappeler {when.say(w.at)}, monsieur ?"
    _drafts.pop(channel, None)
    rid = scheduler.add(task, w.at.timestamp(), channel=channel, urgent=urgent)
    if urgent:
        return (f"Rappel urgent n° {rid} : « {task} », {when.say(w.at)}. Je vous relancerai toutes les 2 heures jusqu'à ce "
                f"que vous me disiez « c'est fait », monsieur.")
    return f"Rappel n° {rid} : « {task} », {when.say(w.at)}, monsieur."


def _urgent(text: str, channel: str) -> str:
    return _reminder(text, channel, urgent=True)


def _cahier_fix(new: str, channel: str) -> str:
    """« Renomme-la en … » juste après une note : remplace la dernière ligne du Cahier."""
    from jarvis import config
    path = config.notes_dir() / "Cahier.md"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    idx = max((i for i, ln in enumerate(lines) if ln.startswith("- ")), default=None)
    if idx is None:
        return "Votre cahier est vide : rien à corriger, monsieur."
    new = re.sub(r"(?i)[\s.,!]*\b(voil[aà]|merci|stp|svp)\W*$", "", new.strip()).strip().strip(".« »\"")
    old = lines[idx].split(" · ", 1)[-1]
    lines[idx] = f"{lines[idx].split(' · ', 1)[0]} · {new[:1].upper()}{new[1:]}"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _last_note[channel] = time.time()
    return f"Corrigé dans votre cahier : « {old} » devient « {new} », monsieur."


def done_phrase(rid: int) -> str:
    from jarvis.daemon import scheduler
    r = scheduler.get(rid)
    if r is None or not r.get("urgent"):
        return f"Aucun rappel urgent n° {rid}, monsieur."
    if scheduler.ack(rid):
        return f"Parfait : « {r['text']} » est fait, plus de relance, monsieur."
    return f"« {r['text']} » était déjà {'fait' if r['status'] == 'done' else 'annulé'}, monsieur."


def _done(n: str | None, what: str | None) -> str:
    """« C'est fait » : le rappel urgent visé (numéro, mots, ou le seul en cours). Jamais au hasard s'il y en a plusieurs."""
    from jarvis.daemon import scheduler
    if n:
        return done_phrase(int(n))
    live = scheduler.active_urgent()
    if what:
        words = {w for w in folded(what).split() if len(w) > 2}
        hits = [r for r in live if words & set(folded(r["text"]).split())]
        if len(hits) == 1:
            return done_phrase(int(hits[0]["id"]))
        live = hits or live
    fired = [r for r in live if int(r.get("nags") or 0) > 0]
    pool = fired if len(fired) == 1 else live
    if not pool:
        return "Aucun rappel urgent en cours, monsieur."
    if len(pool) == 1:
        return done_phrase(int(pool[0]["id"]))
    lst = "\n".join(f"- n° {r['id']} : {r['text']}" for r in pool[:8])
    return f"Lequel est fait ? Dites « c'est fait » suivi du numéro :\n{lst}"


def _list_reminders() -> str:
    from jarvis.daemon import scheduler, when
    rows = scheduler.upcoming(20)
    if not rows:
        return "Aucun rappel en attente, monsieur."
    lines = [f"- n° {r['id']}{' URGENT' if r.get('urgent') else ''} : {r['text'] or 'minuteur'} — "
             f"{'prochaine relance ' if r.get('nags') else ''}{when.say(datetime.datetime.fromtimestamp(float(r['due']), PARIS))}"
             for r in rows]
    return "Vos rappels :\n" + "\n".join(lines)


def _jour(d: datetime.datetime) -> str:
    return f"{JOURS[d.weekday()]} {d.day} {MOIS[d.month - 1]} {d.year}"


def _cahier(item: str) -> str:
    """Ajoute une ligne datée au Cahier (notes/Cahier.md, indexé par la mémoire) et confirme d'après l'écriture réelle."""
    from jarvis import config
    path = config.notes_dir() / "Cahier.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with open(path, "a", encoding="utf-8") as f:
        if new:
            f.write("# Cahier\n\n")
        f.write(f"- {datetime.datetime.now(PARIS):%d/%m} · {item[:1].upper()}{item[1:]}\n")
    try:
        _memory().reload()
    except Exception:  # noqa: BLE001 — la note est écrite ; l'index se mettra à jour au prochain passage
        pass
    return f"C'est noté dans votre cahier : « {item} », monsieur."


def _original(raw: str, folded_tail: str) -> str:
    """Retrouve dans le texte d'origine (accents, majuscules) la fin repérée sur le texte replié."""
    words = content(raw).split()
    n = len(folded_tail.split())
    return " ".join(words[-n:]) if n and len(words) >= n else folded_tail


def _approvals() -> Any:
    from jarvis.daemon import approvals
    return approvals


def _memory() -> Any:
    from jarvis import memory
    return memory.get()


def _hello(s: str, hour: int) -> str:
    b = "Bonsoir" if hour >= 18 or hour < 5 else "Bonjour"
    return random.choice([f"{b}, monsieur.", f"{b}. Je vous écoute.", f"{b}. Que puis-je pour vous ?"])


def _bye(s: str, hour: int) -> str:
    if "nuit" in s:
        return random.choice(["Bonne nuit, monsieur.", "Bonne nuit. Reposez-vous bien."])
    return random.choice(["Bonne soirée, monsieur.", "À bientôt."] if hour >= 18 else ["À bientôt, monsieur.", "Bonne journée."])


def _smalltalk(s: str) -> dict[str, Any] | None:
    hour = datetime.datetime.now().hour
    replies: list[tuple[re.Pattern[str], Callable[[str, int], str]]] = [
        (HOW, lambda s, h: random.choice(["Très bien, merci. Et vous ?", "Parfaitement, monsieur. Que puis-je pour vous ?",
                                          "Tout fonctionne, merci. Je vous écoute."])),
        (HELLO, _hello),
        (THANKS, lambda s, h: random.choice(["Je vous en prie.", "À votre service, monsieur.", "Avec plaisir."])),
        (BYE, _bye),
    ]
    for pat, reply in replies:
        if pat.match(s):
            return _say(reply(s, hour), "smalltalk", store=False)
    return None


def handle(text: str, channel: str = "desk") -> dict[str, Any] | None:
    """Commande reconnue → {"answer", "action", "store"} (store : à garder dans l'historique) ; sinon None."""
    t = normalize(text)
    s = folded(t)
    if not s:
        return _say("Oui, monsieur ?", "smalltalk", store=False) if (text or "").strip() else None
    try:
        return _dispatch(t, s, channel, content(text))
    except Exception as e:  # noqa: BLE001 — une commande en échec se dit, elle ne fait pas tomber Jarvis
        log(f"commande en échec ({type(e).__name__}: {str(e)[:150]})")
        return _say(f"Cela n'a pas fonctionné, monsieur : {str(e)[:120] or type(e).__name__}.", "error", store=False)


def content(text: str) -> str:
    """Texte à garder (note, rappel) : « Jarvis » retiré en tête, et en fin seulement après une virgule
    (« note le test de Jarvis » garde « Jarvis » ; « note le test, Jarvis » le retire)."""
    t = (text or "").replace("’", "'").strip()
    t = GREETING.sub("", t)
    t = re.sub(r"^\W*(?:(?:ok|hey|dis|eh)\s+)?jarvis\b[\W_]*", "", t, flags=re.I)
    return re.sub(r"\s*,\s*jarvis\W*$", "", t, flags=re.I).strip()


def _dispatch(t: str, s: str, channel: str, raw: str = "") -> dict[str, Any] | None:
    raw = raw or t
    from jarvis.tools import policy
    if FORGET_CONV.match(s):
        _memory().clear_history(channel)
        return _say("Conversation effacée, monsieur. Vos souvenirs et vos notes sont intacts.", "forget_conversation", store=False)
    if STOP.match(s):
        n = policy.stop_all(channel)
        return _say(f"Tout est arrêté, monsieur. {n} tâche{'s' if n > 1 else ''} gelée{'s' if n > 1 else ''} ; rien ne repartira "
                    "sans votre ordre : dites « reprends tout ».", "stop", store=False)
    if RESUME.match(s):
        policy.resume_all(channel)
        return _say("Reprise, monsieur. Les tâches peuvent repartir.", "resume", store=False)
    if (YES.match(s) or NO.match(s)) and (aid := _approvals().latest()) is not None:   # « oui » juste après une demande
        return _say(_approvals().decide(aid, YES.match(s) is not None, channel), "approval", store=False)
    if NO.match(s):                                          # « non » sans demande en attente : rien à faire
        return _say("Entendu, monsieur.", "smalltalk", store=False)
    if m := APPROVAL.match(s):
        from jarvis.daemon import approvals
        ok = m["verb"] not in ("refuse", "rejette")
        return _say(approvals.decide(int(m["id"]), ok, channel), "approval", store=False)
    if (m := DONE.match(s)) is not None:
        return _say(_done(m["n"], m["x"]), "reminder", store=False)
    if LIST_URGENT.match(s):
        return _say(_list_reminders(), "reminder", store=False)
    if m := CANCEL_REMINDER.match(s):
        from jarvis.daemon import scheduler
        n = int(m["n"])
        return _say(f"Rappel n° {n} annulé, monsieur." if scheduler.cancel(n) else
                    f"Aucun rappel n° {n} en attente, monsieur.", "reminder", store=False)
    rs = folded(raw)
    if ((URGENT.search(rs) and REMIND.search(rs)) or REMIND_START.match(rs)) and _is_reminder(rs, raw):
        return _say(_reminder(raw, channel, urgent=bool(URGENT.search(rs))), "reminder")
    if (d := _drafts.get(channel)) and time.time() - d["ts"] < DRAFT_S and len(rs.split()) <= 8:
        from jarvis.daemon import when
        try:
            when.parse(raw)
        except when.WhenError:
            pass
        else:                                                       # « à partir de 8 h » : complète le rappel en attente
            _drafts.pop(channel, None)
            return _say(_reminder(f"{d['text']} {raw}", channel, urgent=d["urgent"]), "reminder")
    if (m := NOTE_FIX.match(rs)) and (last := _last_note.get(channel)) and time.time() - last < DRAFT_S:
        return _say(_cahier_fix(_original(raw, m["x"]), channel), "note")
    if TIME.match(s):
        now = datetime.datetime.now(PARIS)
        return _say(f"Il est {now.hour} h {now.minute:02d}, monsieur.", "time", store=False)
    if DATE.match(s):
        return _say(f"Nous sommes le {_jour(datetime.datetime.now(PARIS))}, monsieur.", "time", store=False)
    if "cahier" in s and CAHIER_READ.search(s) and not NOTE.match(t):
        return _say(_cahier_read(), "note", store=False)
    if (m := NOTE.match(raw)) and not ACTION_WORDS.match(folded(m["x"])):
        _last_note[channel] = time.time()
        return _say(_cahier(m["x"].strip().rstrip(".")), "note")
    if m := REMEMBER.match(t):
        r = _memory().remember(m["x"].strip().rstrip("."), source="user")
        return _say(random.choice(["C'est noté, monsieur.", "Noté.", "Je m'en souviendrai."]) if r.get("ok")
                    else "Je n'ai pas pu l'enregistrer, monsieur.", "remember")
    if m := FORGET.match(t):
        removed = _memory().forget(m["x"].strip().rstrip(".")).get("removed") or []
        n = len(removed)
        return _say(f"C'est oublié, monsieur : {n} souvenir{'s' if n > 1 else ''} mis à la corbeille." if n
                    else "Je ne trouve rien de tel dans ma mémoire.", "forget")
    if WHAT_I_KNOW.match(s):
        return _say(_memory().what_i_know() or "Je ne sais encore presque rien de vous, monsieur.", "memory")
    for seg in reversed(re.split(r"[.!?]+\s*", t)):           # « Bonjour. Lance ChatGPT. » : la commande est dans une phrase
        seg = re.sub(r"^(lance|ouvre)(?=\d)", r"\1 ", folded(seg))   # « lance4jpt »
        if (m := APP.match(seg)) and (said := _app(m["verb"], m["x"], t, channel)):
            return _say(said, "mac")
    if TASK_STATUS.search(s):
        res = _tool("task_status", {}, t, channel)
        return _say("Le gestionnaire de tâches n'est pas disponible pour le moment." if res is None else _tasks_phrase(res), "task")
    if m := TASK.match(t):
        res = _tool("task_start", {"goal": m["x"].strip()}, t, channel)
        return _say("Le gestionnaire de tâches n'est pas disponible pour le moment." if res is None else task_phrase(res), "task")
    return _smalltalk(s)
