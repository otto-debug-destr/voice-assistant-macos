"""Fichiers — groupe d'outils « files ». Lecture limitée à ~/projets, ~/Documents, ~/Desktop, ~/Downloads et workspace/ ;
écriture seulement dans workspace/, jamais d'écrasement (un nom déjà pris reçoit un suffixe numéroté)."""
from __future__ import annotations

import datetime
import importlib
import pathlib
import re
import subprocess
from typing import Any

from jarvis import paths, text
from jarvis.tools.registry import Tool, register as add_tool

ROOTS = ("projets", "Documents", "Desktop", "Downloads")
ALIASES = {"bureau": "Desktop", "desktop": "Desktop", "documents": "Documents", "telechargements": "Downloads",
           "downloads": "Downloads", "assistant": "projets"}
PROTECTED = re.compile(r"^config\.json$|token|secret|password|mots? de passe|\.(db|sqlite|pem|key|p12)$|^id_(rsa|ed25519)", re.I)
TEXTUTIL = (".docx", ".doc", ".rtf", ".odt")
MAX_CHARS, MAX_BYTES, MAX_LIST = 12000, 2_000_000, 200
REFUSED = ("Dossier non autorisé : seuls ~/projets, ~/Documents, ~/Desktop (Bureau), ~/Downloads (Téléchargements) et "
           "workspace/ sont accessibles.")


def _roots() -> list[pathlib.Path]:
    home = pathlib.Path.home()
    return [(home / r).resolve() for r in ROOTS] + [paths.WORKSPACE.resolve()]


def _resolve(raw: str) -> pathlib.Path:
    """Chemin autorisé (alias « Bureau », « Téléchargements », « workspace » acceptés), liens et « .. » résolus AVANT le contrôle."""
    s = str(raw or "").strip().replace("\\", "/")
    if not s:
        raise ValueError("chemin manquant")
    first, _, rest = s.partition("/")
    key = text.fold(first)
    if key == "workspace":
        p = paths.WORKSPACE / rest
    elif key in ALIASES:
        p = pathlib.Path.home() / ALIASES[key] / rest
    else:
        p = pathlib.Path(s).expanduser()
        p = p if p.is_absolute() else pathlib.Path.home() / p
    p = p.resolve()
    root = next((r for r in _roots() if p == r or r in p.parents), None)
    if root is None:
        raise PermissionError(REFUSED)
    parts = p.relative_to(root).parts
    if any(x.startswith(".") for x in parts) or (parts and PROTECTED.search(p.name)):
        raise PermissionError("fichier protégé (caché, secret, jeton ou base de données) : lecture refusée")
    return p


def _size(n: int) -> str:
    v, unit = float(n), "o"
    for u in ("Ko", "Mo", "Go"):
        if v < 1024:
            break
        v, unit = v / 1024, u
    return f"{n} o" if unit == "o" else f"{v:.1f} {unit}".replace(".", ",")


def files_list(folder: str = "") -> dict[str, Any]:
    if not str(folder or "").strip():
        return {"folders": [str(r) for r in _roots() if r.is_dir()], "note": "Dossiers accessibles."}
    p = _resolve(folder)
    if not p.is_dir():
        raise NotADirectoryError(f"pas un dossier : {p}")
    items = sorted((x for x in p.iterdir() if not x.name.startswith(".") and not PROTECTED.search(x.name)),
                   key=lambda x: (not x.is_dir(), x.name.lower()))
    entries = []
    for x in items[:MAX_LIST]:
        try:
            st = x.stat()
        except OSError:
            continue
        e = {"name": x.name + ("/" if x.is_dir() else ""), "modified": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")}
        if not x.is_dir():
            e["size"] = _size(st.st_size)
        entries.append(e)
    out: dict[str, Any] = {"folder": str(p), "count": len(items), "entries": entries}
    if len(items) > MAX_LIST:
        out["truncated"] = True
    return out


def _pdf(p: pathlib.Path) -> str:
    try:
        pypdf = importlib.import_module("pypdf")
    except ImportError:
        raise RuntimeError("Lecture des PDF indisponible : le module pypdf n'est pas installé.") from None
    out, n = [], 0
    for page in pypdf.PdfReader(str(p)).pages:
        t = page.extract_text() or ""
        out.append(t)
        n += len(t)
        if n > MAX_CHARS:
            break
    txt = "\n".join(out).strip()
    if not txt:
        raise ValueError("PDF sans texte (document scanné ?) : lecture impossible")
    return txt


def file_read(path: str) -> dict[str, Any]:
    p = _resolve(path)
    if p.is_dir():
        raise IsADirectoryError("c'est un dossier : utilisez files_list")
    if not p.is_file():
        raise FileNotFoundError(f"fichier introuvable : {p}")
    ext = p.suffix.lower()
    if ext == ".pdf":
        content = _pdf(p)
    elif ext in TEXTUTIL:
        r = subprocess.run(["/usr/bin/textutil", "-convert", "txt", "-stdout", str(p)], capture_output=True, text=True, timeout=20)
        if r.returncode != 0:
            raise ValueError(f"document illisible : {r.stderr.strip()[:160]}")
        content = r.stdout
    else:
        with p.open("rb") as f:
            raw = f.read(MAX_BYTES)
        if b"\x00" in raw[:4096]:
            raise ValueError(f"fichier binaire ({ext or 'sans extension'}) : lecture impossible")
        content = raw.decode("utf-8", "replace")
    cut = len(content) > MAX_CHARS
    return {"path": str(p), "content": content[:MAX_CHARS] + ("\n[… tronqué]" if cut else ""), "truncated": cut}


def _clean_name(name: str) -> str:
    n = str(name or "").replace("\\", "/").split("/")[-1]
    n = re.sub(r"\s+", " ", re.sub(r"[^\w\-. ()]", "_", n)).strip(" .")[:120].strip(" .")
    n = n or "note"
    return n if pathlib.Path(n).suffix else n + ".txt"


def file_write(name: str, content: str) -> dict[str, Any]:
    data = str(content or "")
    size = len(data.encode())
    if size > MAX_BYTES:
        raise ValueError("contenu trop long (2 Mo au plus)")
    base = _clean_name(name)
    stem, suffix = pathlib.Path(base).stem, pathlib.Path(base).suffix
    paths.WORKSPACE.mkdir(parents=True, exist_ok=True)
    for i in range(1, 1000):
        p = paths.WORKSPACE / (base if i == 1 else f"{stem} ({i}){suffix}")
        try:
            with p.open("x", encoding="utf-8") as f:            # « x » : jamais d'écrasement, même en concurrence
                f.write(data)
        except FileExistsError:
            continue
        return {"written": str(p), "name": p.name, "bytes": size, **({"renamed": True} if i > 1 else {})}
    raise FileExistsError("trop de fichiers portant ce nom dans workspace/")


def register() -> None:
    def obj(**props: str) -> dict[str, Any]:
        return {"type": "object", "properties": {k: {"type": "string", "description": d} for k, d in props.items()},
                "required": list(props)}

    add_tool(Tool("files_list", "Liste un dossier autorisé (~/projets, Documents, Bureau, Téléchargements, workspace) ; "
                  "vide : les dossiers accessibles.", obj(folder="chemin ou alias, ex. « Téléchargements/cours »"), "L0", files_list,
                  group="files"))
    add_tool(Tool("file_read", "Lit un fichier (texte, markdown, PDF, DOCX) d'un dossier autorisé ; long : tronqué.",
                  obj(path="chemin du fichier"), "L0", file_read, reads_untrusted=True, group="files"))
    add_tool(Tool("file_write", "Écrit un NOUVEAU fichier texte dans workspace/ (nom déjà pris : suffixe numéroté, rien n'est écrasé).",
                  obj(name="nom du fichier, ex. « plan.md »", content="contenu"), "L1", file_write, group="files"))
