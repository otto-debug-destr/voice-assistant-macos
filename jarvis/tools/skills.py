"""Outils créés par Jarvis : proposés → testés au bac à sable → approuvés PAR L'UTILISATEUR → actifs.

  skills/pending/<nom>/   tool.py (fonction run(**args) -> JSON), test_tool.py, meta.json   ← écrit par Jarvis
  skills/active/<nom>/    copie approuvée (seule une action humaine y place un outil)
Règles, vérifiées dans le code :
  - niveau L0 ou L1 seulement : un outil créé par Jarvis ne peut jamais envoyer, payer, supprimer (L2/L3 refusés) ;
  - il s'exécute TOUJOURS dans le bac à sable (sandbox.py), jamais importé dans le processus de Jarvis ;
  - analyse statique (défense en profondeur) : pas de réseau, de sous-processus, de ctypes, de trousseau, ni d'eval/exec ;
  - aucun chemin hors de skills/pending/ ; impossible de toucher à la politique, aux garde-fous, à l'audit ou au code noyau."""
from __future__ import annotations

import ast
import datetime
import difflib
import json
import pathlib
import re
import shutil
from typing import Any

from jarvis import db, paths
from jarvis.tools import sandbox
from jarvis.tools.registry import Tool, register as reg_add

NAME = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
FORBIDDEN_IMPORTS = {"socket", "subprocess", "ctypes", "keyring", "urllib", "http", "requests", "httpx", "ftplib", "smtplib", "telnetlib",
                     "multiprocessing", "asyncio", "shutil", "importlib", "pty", "signal", "resource", "sys", "builtins", "pickle", "marshal",
                     "jarvis", "db", "policy", "core", "tasks", "agent", "daemon", "secrets_store", "tools_registry", "sandbox", "skills", "server"}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "open_code", "globals", "locals", "vars", "getattr", "setattr", "delattr", "breakpoint", "input"}
FORBIDDEN_ATTRS = {"system", "popen", "spawn", "fork", "execv", "execve", "remove", "unlink", "rmdir", "rmtree", "chmod", "chown", "kill", "environ",
                   "__subclasses__", "__globals__", "__code__", "__builtins__"}
GROUP = "compétences créées"


class SkillError(Exception):
    pass


def pending_dir() -> pathlib.Path:
    return paths.SKILLS / "pending"


def active_dir() -> pathlib.Path:
    return paths.SKILLS / "active"


def static_check(code: str) -> list[str]:
    """Problèmes détectés (liste vide = accepté)."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [f"syntaxe : {e}"]
    bad: list[str] = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            bad += [f"import interdit : {a.name}" for a in n.names if a.name.split(".")[0] in FORBIDDEN_IMPORTS]
        elif isinstance(n, ast.ImportFrom):
            if (n.module or "").split(".")[0] in FORBIDDEN_IMPORTS or n.level:
                bad.append(f"import interdit : {n.module}")
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in FORBIDDEN_CALLS:
            bad.append(f"appel interdit : {n.func.id}()")
        elif isinstance(n, ast.Attribute) and n.attr in FORBIDDEN_ATTRS:
            bad.append(f"attribut interdit : .{n.attr}")
        elif isinstance(n, ast.Name) and n.id.startswith("__") and n.id != "__name__":
            bad.append(f"nom interdit : {n.id}")
    if not any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body):
        bad.append("fonction run(**args) absente")
    return sorted(set(bad))


def _dir(root: pathlib.Path, name: str) -> pathlib.Path:
    if not NAME.match(name):
        raise SkillError("nom invalide (minuscules, chiffres, _ ; 3 à 41 caractères)")
    d = (root / name).resolve()
    if root.resolve() not in d.parents:
        raise SkillError("chemin refusé")
    return d


def _meta(d: pathlib.Path) -> dict[str, Any]:
    m: dict[str, Any] = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    return m


def _save_meta(d: pathlib.Path, meta: dict[str, Any]) -> None:
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


def propose_skill(name: str, description: str, code: str, tests: str, level: str = "L0", schema: dict[str, Any] | None = None,
                  need: str = "") -> dict[str, Any]:
    """Écrit un outil proposé dans skills/pending/ (jamais ailleurs). Niveau L0/L1 seulement."""
    if level not in ("L0", "L1"):
        raise SkillError("un outil créé par Jarvis est limité à L0 (lecture) ou L1 (local réversible)")
    probs = static_check(code) + [f"test : {p}" for p in static_check(tests + "\ndef run(**a): pass\n") if "run(" not in p]
    d = _dir(pending_dir(), name)
    if (active_dir() / name).exists():
        raise SkillError("un outil actif porte déjà ce nom : proposez une nouvelle version sous un autre nom")
    d.mkdir(parents=True, exist_ok=True)
    (d / "tool.py").write_text(code, encoding="utf-8")
    (d / "test_tool.py").write_text(tests, encoding="utf-8")
    meta = {"name": name, "description": description[:300], "level": level, "schema": schema or {"type": "object", "properties": {}},
            "need": need[:300], "created": datetime.datetime.now().isoformat(timespec="seconds"), "static_problems": probs, "tests": None}
    _save_meta(d, meta)
    db.audit("jarvis", "skill_propose", tool=name, level=level, detail=f"{description[:200]} ; problèmes : {probs}")
    return meta


RUNNER = """
import json, traceback
import tool
import test_tool
ok = fail = 0
for name in sorted(n for n in dir(test_tool) if n.startswith("test_")):
    try:
        getattr(test_tool, name)(); ok += 1
    except Exception:
        fail += 1; print("ÉCHEC", name, traceback.format_exc()[-400:])
print(json.dumps({"passed": ok, "failed": fail}))
"""


def run_skill_tests(name: str) -> dict[str, Any]:
    d = _dir(pending_dir(), name)
    meta = _meta(d)
    if meta["static_problems"]:
        res: dict[str, Any] = {"ok": False, "detail": "analyse statique : " + "; ".join(meta["static_problems"])}
    else:
        src = (d / "tool.py").read_text(encoding="utf-8")       # aussi importable sous son nom (les tests écrits par un modèle varient)
        r = sandbox.run_python(RUNNER, {"tool.py": src, f"{name}.py": src, "test_tool.py": (d / "test_tool.py").read_text(encoding="utf-8")})
        try:
            counts = json.loads((r.stdout.strip().splitlines() or ["{}"])[-1])
        except ValueError:
            counts = {"passed": 0, "failed": 1}
        res = {"ok": r.ok and counts.get("failed", 1) == 0 and counts.get("passed", 0) > 0, **counts, "seconds": r.seconds,
               "detail": (r.stdout[-1500:] + r.stderr[-800:]).strip()}
    meta["tests"] = res
    _save_meta(d, meta)
    db.audit("jarvis", "skill_test", tool=name, decision="pass" if res["ok"] else "fail", detail=str(res)[:400])
    return res


def diff_for_approval(name: str) -> str:
    d = _dir(pending_dir(), name)
    meta = _meta(d)
    new = (d / "tool.py").read_text(encoding="utf-8").splitlines()
    old_p = active_dir() / name / "tool.py"
    old = old_p.read_text(encoding="utf-8").splitlines() if old_p.exists() else []
    head = (f"Outil proposé : {name} [{meta['level']}]\n{meta['description']}\nBesoin : {meta.get('need', '')}\n"
            f"Analyse statique : {'OK' if not meta['static_problems'] else meta['static_problems']}\nTests (bac à sable) : {meta.get('tests')}\n\n")
    return head + "\n".join(difflib.unified_diff(old, new, "actif", "proposé", lineterm=""))


def approve(name: str, via: str) -> dict[str, Any]:
    """ACTION HUMAINE UNIQUEMENT (HUD / Telegram). Jamais exposée au modèle comme outil."""
    d = _dir(pending_dir(), name)
    meta = _meta(d)
    if meta["static_problems"] or not (meta.get("tests") or {}).get("ok"):
        raise SkillError("refusé : l'outil doit passer l'analyse statique ET ses tests au bac à sable avant approbation")
    dest = _dir(active_dir(), name)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(d, dest)
    shutil.rmtree(d)
    meta["approved"] = {"via": via, "at": datetime.datetime.now().isoformat(timespec="seconds")}
    _save_meta(dest, meta)
    db.audit("user", "skill_approve", tool=name, level=meta["level"], decision="approve", detail=f"via {via}")
    register_one(dest)
    return meta


def reject(name: str, via: str) -> None:
    shutil.rmtree(_dir(pending_dir(), name), ignore_errors=True)
    db.audit("user", "skill_reject", tool=name, decision="reject", detail=f"via {via}")


def pending() -> list[dict[str, Any]]:
    root = pending_dir()
    return [_meta(d) for d in sorted(root.glob("*")) if (d / "meta.json").exists()] if root.exists() else []


CALLER = """
import json
import tool
args = json.loads(open("args.json").read())
print(json.dumps(tool.run(**args), ensure_ascii=False, default=str))
"""


def register_one(d: pathlib.Path) -> bool:
    meta = _meta(d)
    if meta.get("level") not in ("L0", "L1") or not meta.get("approved"):
        return False
    code = (d / "tool.py").read_text(encoding="utf-8")
    if static_check(code):                               # modifié à la main depuis l'approbation et devenu dangereux : ignoré
        db.audit("jarvis", "skill_blocked", tool=meta["name"], detail="analyse statique en échec au chargement")
        return False

    def fn(**args: Any) -> Any:
        r = sandbox.run_python(CALLER, {"tool.py": code, "args.json": json.dumps(args)})
        if not r.ok:
            raise RuntimeError((r.stderr.strip().splitlines() or ["échec au bac à sable"])[-1][:300])
        return json.loads((r.stdout.strip().splitlines() or ["null"])[-1])
    reg_add(Tool(meta["name"], "[créé par Jarvis] " + meta["description"], meta["schema"], meta["level"], fn, group=GROUP, cost="bac à sable"))
    return True


def load_active() -> int:
    root = active_dir()
    return sum(register_one(d) for d in sorted(root.glob("*")) if (d / "meta.json").exists()) if root.exists() else 0


GEN_SYSTEM = """Tu écris un petit outil Python pour Jarvis, exécuté dans un bac à sable SANS réseau, SANS accès aux fichiers de l'utilisateur,
SANS sous-processus. Bibliothèque standard pure (math, re, json, datetime, statistics, collections, itertools, string, unicodedata…).
Réponds UNIQUEMENT en JSON : {"name":"snake_case","description":"une phrase","level":"L0","schema":{"type":"object","properties":{...},"required":[...]},
"code":"<module avec def run(**args) qui renvoie un objet JSON>","tests":"<module avec des fonctions test_… qui font from tool import run et des assert>"}
Au moins 3 tests, dont un cas limite. Interdits : os.system, subprocess, socket, urllib, ctypes, eval, exec, open hors du dossier courant."""


def generate_skill(need: str) -> dict[str, Any]:
    """Le modèle (gratuit, niveau smart) écrit l'outil et ses tests ; ils sont proposés puis testés. Jamais activés sans vous."""
    from jarvis import llm
    from jarvis.daemon.planner import parse_json
    msgs: list[dict[str, Any]] = [{"role": "system", "content": GEN_SYSTEM}, {"role": "user", "content": f"Besoin : {need}"}]
    meta: dict[str, Any] = {}
    for attempt in range(3):                              # 1 essai + 2 corrections à partir de l'erreur réelle du bac à sable
        raw = llm.complete(msgs, tier="smart", max_tokens=3000, json_mode=True)
        j = parse_json(raw)
        name = str(meta["name"]) if meta else str(j["name"])
        if attempt:
            shutil.rmtree(_dir(pending_dir(), name), ignore_errors=True)
        meta = propose_skill(name, str(j.get("description", "")), str(j["code"]), str(j["tests"]), str(j.get("level", "L0")), j.get("schema"), need)
        meta["tests"] = run_skill_tests(name)
        if meta["tests"]["ok"]:
            break
        msgs += [{"role": "assistant", "content": raw},
                 {"role": "user", "content": "Les tests ont échoué au bac à sable. Corrige le code ET/OU les tests (import : from tool import run). "
                                             f"Erreur :\n{str(meta['tests'].get('detail', ''))[-1500:]}\nRéponds avec le JSON complet corrigé."}]
    return meta


def skill_request(need: str) -> dict[str, Any]:
    from jarvis.daemon.notify import notify
    meta = generate_skill(need)
    ok = bool((meta.get("tests") or {}).get("ok"))
    notify("Compétence proposée", f"« {meta['name']} » : {meta['description']} — tests au bac à sable : {'réussis' if ok else 'en échec'}. "
           "À valider dans Menu → Tâches et accords.", source="skills")
    return {"proposed": meta["name"], "tests_ok": ok, "note": "en attente de l'approbation de l'utilisateur ; non utilisable avant"}


def register() -> None:
    reg_add(Tool("skill_request", "Quand une capacité manque : fait écrire un NOUVEL outil (calcul, conversion, analyse de texte…) testé au "
                 "bac à sable ; il reste inactif jusqu'à l'approbation de l'utilisateur.",
                 {"type": "object", "properties": {"need": {"type": "string"}}, "required": ["need"]}, "L1", skill_request,
                 group=GROUP, cost="1 à 3 appels modèle", available=sandbox.available))
    load_active()
