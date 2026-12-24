"""Bac à sable pour le code écrit PAR Jarvis (outils créés, tests) : processus séparé sous `sandbox-exec` (macOS).

Profil par liste blanche :
  - lecture : interpréteur Python et ses bibliothèques, bibliothèques système, dossier de travail — RIEN d'autre du dossier
    utilisateur (ni notes, ni config, ni Trousseau, ni documents) ;
  - écriture : dossier de travail temporaire uniquement ;
  - réseau : refusé ; exécution de programmes : l'interpréteur Python seulement.
Plus : délai maximal, mémoire plafonnée (RLIMIT), environnement vidé (aucune clé), sorties tronquées.
`sandbox-exec` est déprécié par Apple mais fonctionne ; aucune isolation n'est parfaite : un outil créé par Jarvis n'est de
toute façon JAMAIS activé sans votre approbation (skills.py)."""
from __future__ import annotations

import dataclasses
import os
import pathlib
import resource
import shutil
import subprocess
import sys
import tempfile
import time

from jarvis import paths

PY = pathlib.Path(sys.executable)


@dataclasses.dataclass
class Result:
    ok: bool
    code: int
    stdout: str
    stderr: str
    seconds: float
    killed: bool = False


def _read_roots() -> list[str]:
    real_py = pathlib.Path(os.path.realpath(PY))
    roots = {str(paths.ROOT / ".venv"), str(real_py.parent.parent), sys.prefix, sys.base_prefix,
             "/System", "/usr/lib", "/usr/share", "/Library/Frameworks", "/Library/Preferences", "/private/etc", "/private/var/db/timezone",
             "/dev", "/opt/homebrew/lib", "/opt/homebrew/opt", "/opt/homebrew/Cellar"}
    return sorted(os.path.realpath(r) for r in roots if r and os.path.exists(r))


def profile(work: pathlib.Path) -> str:
    w = os.path.realpath(work)
    reads = " ".join(f'(subpath "{r}")' for r in _read_roots() + [w])
    return f"""(version 1)
(deny default)
(allow process-fork)
(allow process-exec (literal "{os.path.realpath(PY)}") (literal "{PY}"))
(allow file-read-metadata)
(allow file-read* {reads} (literal "/") (literal "/private") (literal "/private/var") (literal "/private/tmp") (literal "/tmp"))
(allow file-write* (subpath "{w}"))
(allow file-write-data (literal "/dev/null"))
(allow sysctl-read)
(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo"))
(deny network*)
"""


def _limits(mem_mb: int) -> None:
    try:
        resource.setrlimit(resource.RLIMIT_AS, (mem_mb * 1024 * 1024, mem_mb * 1024 * 1024))
    except (ValueError, OSError):
        pass                                        # macOS ignore parfois RLIMIT_AS : le délai reste la barrière principale
    resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
    resource.setrlimit(resource.RLIMIT_FSIZE, (50 * 1024 * 1024, 50 * 1024 * 1024))
    os.setsid()


def available() -> bool:
    return shutil.which("sandbox-exec") is not None


def run_python(code: str, files: dict[str, str] | None = None, timeout: float = 30, mem_mb: int = 1024) -> Result:
    """Exécute un script Python dans le bac à sable. `files` : fichiers copiés dans le dossier de travail (nom -> contenu)."""
    if not available():
        return Result(False, -1, "", "sandbox-exec indisponible : exécution refusée", 0.0)
    base = paths.SKILLS / ".work"
    base.mkdir(parents=True, exist_ok=True)
    work = pathlib.Path(tempfile.mkdtemp(dir=base))
    try:
        for name, content in (files or {}).items():
            p = (work / name).resolve()
            if work.resolve() not in p.parents:
                return Result(False, -1, "", f"nom de fichier refusé : {name}", 0.0)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        main = work / "_main.py"
        main.write_text(code, encoding="utf-8")
        prof = work / ".profile.sb"
        prof.write_text(profile(work))
        env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
               "LANG": "fr_FR.UTF-8", "PYTHONPATH": str(work)}
        t0 = time.time()
        proc = subprocess.Popen(["sandbox-exec", "-f", str(prof), str(PY), "-E", "-s", "-S", str(main)], cwd=work, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, preexec_fn=lambda: _limits(mem_mb))
        try:
            out, err = proc.communicate(timeout=timeout)
            killed = False
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, 9)
            out, err = proc.communicate()
            killed = True
        return Result(proc.returncode == 0 and not killed, -9 if killed else proc.returncode,
                      out.decode("utf-8", "replace")[-8000:], err.decode("utf-8", "replace")[-8000:], round(time.time() - t0, 2), killed)
    finally:
        shutil.rmtree(work, ignore_errors=True)
