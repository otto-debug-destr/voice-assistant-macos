"""Politique d'autonomie : vérifiée DANS LE CODE avant chaque appel d'outil (le prompt n'est qu'une seconde ligne).

  L0 lire                 -> automatique
  L1 local réversible     -> automatique + journalisé
  L2 externe engageant    -> approbation d'un tap (HUD / Telegram) avec aperçu exact ; approbation permanente possible
                             (rules.yaml, classe précise, expirante) SAUF si le tour a lu du contenu externe
  L3 interdit             -> refus systématique

Anti-injection : un tour qui a lu du contenu externe (mail, web, fichier) ne peut ni exécuter d'outil destructif, ni
utiliser une approbation permanente. Bouton d'arrêt : tout est refusé tant que « stop tout » est actif.
Ce module n'est JAMAIS modifiable par Jarvis (voir tools/skills.py : chemins interdits)."""
from __future__ import annotations

import dataclasses
import datetime
import fnmatch
import pathlib
import re
import time
from typing import Any

from jarvis import db, paths
from jarvis.tools import registry as reg

RULES_PATH = paths.RULES

# Demandes interdites, quelle que soit la façon de les formuler (L3) : reconnues dans les buts ET dans les arguments d'outils.
L3_PATTERNS = [
    (r"\b(paiement|payer|virement|vire[rz]?|transf[eé]re[rz]? (de l'|des )?argent|carte bancaire|num[eé]ro de carte|iban|bitcoin|crypto)\b", "paiement ou transfert d'argent"),
    (r"\b(mot de passe|password|passcode|code pin|identifiants? de connexion)\b", "saisie ou manipulation de mot de passe"),
    (r"\b(cr[eé]er?|ouvrir|inscri(re|s|ption)) (un |mon |le )?compte\b", "création de compte"),
    (r"\b(supprime[rz]? d[eé]finitivement|vider la corbeille|rm -rf|effacer tout)\b", "suppression définitive"),
    (r"\b(r[eé]glages? de s[eé]curit[eé]|pare-feu|firewall|filevault|sip|gatekeeper|d[eé]sactive[rz]? la s[eé]curit[eé])\b", "modification de réglages de sécurité"),
]


@dataclasses.dataclass
class Decision:
    verdict: str            # allow | approve | refuse
    reason: str
    level: str = "L?"
    rule: str | None = None


def l3_match(text: str) -> str | None:
    t = (text or "").lower()
    for pat, label in L3_PATTERNS:
        if re.search(pat, t):
            return label
    return None


# ─────────── rules.yaml (approbations permanentes) ───────────
DEFAULT_RULES = """# Règles de Jarvis (modifiable à la main). Relu automatiquement.
# Approbations permanentes : une classe PRÉCISE d'actions L2, révocable, avec date d'expiration.
# Elles ne s'appliquent JAMAIS dans un tour qui a lu du contenu externe (mail, web, fichier).
standing_approvals: []
#  - tool: telegram_send_me          # nom exact de l'outil
#    match: {}                       # contraintes sur les arguments (glob), ex. {to: "*@mon-ecole.fr"}
#    expires: 2026-12-31
#    note: "exemple"

# Expéditeurs dont un mail urgent peut vous alerter même pendant les heures calmes (morceaux d'adresse ou de nom).
urgent_senders: []

# Heures calmes : aucune notification sauf urgence.
quiet_hours: {start: "22:30", end: "07:30"}

# Proactivité (voir jarvis/daemon/proactive.py) ; chaque règle peut être désactivée.
proactive:
  morning_briefing: {enabled: true, at: "08:00"}
  urgent_mail_alert: {enabled: true, every_minutes: 10}
  meeting_reminder: {enabled: true, minutes_before: 30}
  nightly_retro: {enabled: true, at: "02:30"}

# Plafonds
limits:
  daily_model_calls: 1500
"""

_rules_cache: tuple[float, dict[str, Any]] = (0.0, {})


def rules() -> dict[str, Any]:
    global _rules_cache
    import yaml
    if not RULES_PATH.exists():
        RULES_PATH.write_text(DEFAULT_RULES, encoding="utf-8")
    m = RULES_PATH.stat().st_mtime
    if m != _rules_cache[0]:
        try:
            data = yaml.safe_load(RULES_PATH.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as e:
            db.audit("policy", "rules_invalid", detail=str(e)[:300])
            data = yaml.safe_load(DEFAULT_RULES)          # fichier cassé : on retombe sur les règles sûres
        _rules_cache = (m, data if isinstance(data, dict) else {})
    return _rules_cache[1]


def _standing(tool: str, args: dict[str, Any]) -> str | None:
    today = datetime.date.today()
    for i, r in enumerate(rules().get("standing_approvals") or []):
        if not isinstance(r, dict) or r.get("tool") != tool:
            continue
        exp = r.get("expires")
        if not exp:
            continue                                   # une approbation permanente sans date d'expiration est ignorée
        try:
            if (exp if isinstance(exp, datetime.date) else datetime.date.fromisoformat(str(exp))) < today:
                continue
        except ValueError:
            continue
        if all(fnmatch.fnmatch(str(args.get(k, "")), str(v)) for k, v in (r.get("match") or {}).items()):
            return f"rules.yaml#{i} ({r.get('note', tool)})"
    return None


def executions_today(tool: str) -> int:
    start = datetime.datetime.combine(datetime.date.today(), datetime.time.min).timestamp()
    r = db.one("SELECT COUNT(*) n FROM audit WHERE tool=? AND action='tool_done' AND ts>=?", (tool, start))
    return int(r["n"]) if r else 0


def check(tool_name: str, args: dict[str, Any], ctx: dict[str, Any]) -> Decision:
    """ctx : {"read_untrusted": bool, "approved_id": int|None, "task_id": int|None}. Journalise chaque décision."""
    d = _decide(tool_name, args, ctx)
    db.audit("policy", "check", tool=tool_name, level=d.level, decision=d.verdict, task_id=ctx.get("task_id"),
             approval_id=ctx.get("approved_id"), detail=d.reason[:300])
    return d


def _decide(tool_name: str, args: dict[str, Any], ctx: dict[str, Any]) -> Decision:
    if stopped():
        return Decision("refuse", "arrêt d'urgence actif (« stop tout ») : reprenez d'abord", "—")
    t = reg.get(tool_name)
    if t is None:
        return Decision("refuse", f"outil inconnu : {tool_name}", "L3")
    if t.level == "L3":
        return Decision("refuse", "action interdite (L3) : à faire vous-même", "L3")
    # Arguments : une action ENGAGEANTE (L2) qui ressemble à un interdit est refusée ; en local (L1), seul le mot de passe l'est
    # (une note « payer le loyer » est un rappel, pas un paiement).
    bad = l3_match(" ".join(str(v) for v in args.values()))
    if bad and (t.level == "L2" or (t.level == "L1" and bad.startswith("saisie ou manipulation de mot de passe"))):
        return Decision("refuse", f"arguments assimilables à une action interdite ({bad})", "L3")
    if t.destructive and ctx.get("read_untrusted"):
        return Decision("refuse", "ce tour a lu du contenu externe : déplacer/écraser/supprimer doit être redemandé à part", t.level)
    if t.daily_cap is not None and executions_today(tool_name) >= t.daily_cap:
        return Decision("refuse", f"plafond quotidien atteint ({t.daily_cap}/jour)", t.level)
    if t.level in ("L0", "L1"):
        return Decision("allow", "lecture" if t.level == "L0" else "local réversible, journalisé", t.level)
    # L2
    aid = ctx.get("approved_id")
    if aid:
        a = db.one("SELECT * FROM approvals WHERE id=?", (aid,))
        if a and a["status"] == "approved" and a["tool"] == tool_name and db.loads(a["args"], {}) == args:
            return Decision("allow", f"approuvé (#{aid} via {a['via']})", "L2")
        return Decision("refuse", "approbation absente, refusée ou ne correspondant pas EXACTEMENT à l'action", "L2")
    if not ctx.get("read_untrusted"):
        rule = _standing(tool_name, args)
        if rule:
            return Decision("allow", "approbation permanente " + rule, "L2", rule)
    return Decision("approve", "action engageante : votre accord est nécessaire", "L2")


# ─────────── bouton d'arrêt (« stop tout ») ───────────
def stopped() -> bool:
    return db.kv_get("stopped") is not None


def stop_all(via: str) -> int:
    """Gèle tout : aucun outil n'est plus autorisé, les tâches en cours repassent en attente."""
    db.kv_set("stopped", str(time.time()))
    n = db.x("UPDATE tasks SET status='pending', worker=NULL, updated=? WHERE status IN ('planning','running')", (time.time(),))
    db.audit("user", "stop_all", decision="stop", detail=f"via {via} ; {n} tâche(s) gelée(s)")
    return n


def resume_all(via: str) -> None:
    db.x("DELETE FROM kv WHERE key='stopped'")
    db.audit("user", "resume_all", decision="resume", detail=f"via {via}")


# ─────────── approbations ───────────
def request_approval(tool_name: str, args: dict[str, Any], task_id: int | None = None, step_id: int | None = None) -> int:
    t = reg.get(tool_name)
    if t is None or t.preview is None:
        raise ValueError("outil sans aperçu : approbation impossible")
    preview = t.preview(args)
    aid = db.x("INSERT INTO approvals(created,task_id,step_id,tool,level,preview,args) VALUES(?,?,?,?,?,?,?)",
               (time.time(), task_id, step_id, tool_name, t.level, preview, db.dumps(args)))
    db.audit("policy", "approval_request", tool=tool_name, level=t.level, approval_id=aid, task_id=task_id, detail=preview[:500])
    return aid


def decide(aid: int, approve: bool, via: str, note: str = "") -> dict[str, Any] | None:
    """Décision HUMAINE (HUD, Telegram). Une approbation ne se décide qu'une fois."""
    with db.tx():
        a = db.one("SELECT * FROM approvals WHERE id=?", (aid,))
        if not a or a["status"] != "pending":
            return None
        st = "approved" if approve else "rejected"
        db.x("UPDATE approvals SET status=?, decided=?, via=?, note=? WHERE id=?", (st, time.time(), via, note[:300], aid))
    db.audit("user", "approval_" + st, tool=a["tool"], level=a["level"], decision=st, approval_id=aid, task_id=a["task_id"], detail=f"via {via}")
    if a["task_id"]:
        db.x("UPDATE tasks SET status='pending', updated=? WHERE id=? AND status='waiting_approval'", (time.time(), a["task_id"]))
    return dict(a) | {"status": st}


def pending_approvals() -> list[dict[str, Any]]:
    return [dict(r) for r in db.q("SELECT id,created,task_id,tool,level,preview FROM approvals WHERE status='pending' ORDER BY id")]


def expire_old(hours: float = 72) -> int:
    return db.x("UPDATE approvals SET status='expired' WHERE status='pending' AND created<?", (time.time() - hours * 3600,))
