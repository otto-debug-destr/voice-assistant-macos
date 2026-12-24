"""Notes markdown de l'utilisateur : lecture du dossier (graphe de l'orbe), texte cherchable, captures, corbeille réversible."""
from __future__ import annotations

import datetime
import os
import pathlib
import re
import shutil
import time
from typing import Any

WIKI = re.compile(r"\[\[([^\]|#]+)")
DYNAMIC = ("captures", "Journal", "Mémoire")      # dossiers écrits par Jarvis
EXTRA = "Mémoire externe"
# Sections internes de Jarvis (rétrospectives, propositions de consolidation) : jamais injectées dans une réponse.
NOISE = re.compile(r"consolidation|r[ée]trospective|propositions?\b", re.I)
DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def scan(notes_dir: pathlib.Path, extras: list[str] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, int]]]:
    """Nœuds et liens du graphe, même forme que la v2. Les notes écrites par Jarvis viennent en dernier, triées par date
    de création : en ajouter une ne change jamais l'id des autres."""
    entries = []
    for base, label in [(notes_dir, None)] + [(pathlib.Path(x).expanduser(), EXTRA) for x in (extras or [])]:
        if not base.is_dir():
            continue
        for p in base.rglob("*.md"):
            rel = p.relative_to(base)
            if any(part.startswith(".") for part in rel.parts):
                continue                                  # .corbeille, .obsidian… : jamais lus
            dyn = label is None and rel.parts[0] in DYNAMIC
            st = p.stat()
            born = int(getattr(st, "st_birthtime", 0) * 1e9) or st.st_ctime_ns
            entries.append((2 if dyn else (0 if label is None else 1), born if dyn else 0, str(p), p, rel, label, st.st_mtime))
    entries.sort(key=lambda e: e[:3])
    nodes = []
    for i, (_, _, _, p, rel, label, mtime) in enumerate(entries):
        text = p.read_text(encoding="utf-8", errors="replace")
        nodes.append({"id": i, "label": p.stem, "group": label or rel.parent.name or "racine", "excerpt": text.strip()[:700],
                      "path": (label + "/" if label else "") + rel.as_posix(), "_text": text, "_mtime": mtime})
    return nodes, links(nodes)


def links(nodes: list[dict[str, Any]]) -> list[dict[str, int]]:
    by_title = {n["label"].lower(): n["id"] for n in nodes}
    seen: set[tuple[int, int]] = set()
    out = []

    def add(a: int, b: int) -> None:
        if a != b and (min(a, b), max(a, b)) not in seen:
            seen.add((min(a, b), max(a, b)))
            out.append({"source": a, "target": b})

    for n in nodes:
        low = n["_text"].lower()
        for w in WIKI.findall(n["_text"]):
            t = by_title.get(w.strip().lower())
            if t is not None:
                add(n["id"], t)
        for title, tid in by_title.items():
            if len(title) > 3 and title in low:
                add(n["id"], tid)
    return out


def signature(notes_dir: pathlib.Path, extras: list[str] | None = None) -> tuple[tuple[str, int, int], ...]:
    """Empreinte du dossier (chemins, tailles, dates) : détecte une note ajoutée ou modifiée à la main."""
    out = []
    for base in [notes_dir] + [pathlib.Path(x).expanduser() for x in (extras or [])]:
        if base.is_dir():
            for root, dirs, files in os.walk(base):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for f in files:
                    if f.endswith(".md"):
                        st = os.stat(os.path.join(root, f))
                        out.append((os.path.join(root, f), st.st_size, st.st_mtime_ns))
    return tuple(sorted(out))


def searchable(n: dict[str, Any]) -> str | None:
    """Texte cherchable d'une note ; None si elle ne doit jamais servir de souvenir (profil et faits, injectés à part ;
    rétrospectives ; propositions de consolidation)."""
    path, text = n["path"], n["_text"]
    if path.startswith("Mémoire/") or path.endswith("-retro.md"):
        return None
    if path.startswith("Journal/"):
        if NOISE.search(text.split("\n", 1)[0]):
            return None
        kept, skip = [], False
        for line in text.splitlines():
            if line.startswith("## "):
                skip = bool(NOISE.search(line))
            if not skip:
                kept.append(line)
        text = "\n".join(kept)
        if not [ln for ln in kept if ln.strip() and not ln.startswith("# ")]:
            return None
    return str(text)


def date_of(n: dict[str, Any]) -> float:
    """Date d'une note : ligne « Date : AAAA-MM-JJ », sinon date dans le nom, sinon dernière modification."""
    m = re.search(r"^Date\s*:\s*(\d{4}-\d{2}-\d{2})", n["_text"], re.M) or DATE.search(n["label"])
    if m:
        try:
            return datetime.datetime.fromisoformat(m.group(1)).timestamp()
        except ValueError:
            pass
    return float(n["_mtime"])


def write_capture(notes_dir: pathlib.Path, title: str, text: str) -> pathlib.Path:
    """Nouvelle note dans captures/ ; un fichier existant n'est jamais écrasé."""
    safe = re.sub(r"[^\w\- ]", "", " ".join(title.split()), flags=re.U).strip()[:60] or "note"
    cap = notes_dir / "captures"
    cap.mkdir(parents=True, exist_ok=True)
    path, i = cap / f"{safe}.md", 2
    while path.exists():
        path, i = cap / f"{safe} {i}.md", i + 1
    path.write_text(f"# {path.stem}\n\nDate : {datetime.date.today().isoformat()}\n\n{text.strip()}\n", encoding="utf-8")
    return path


def to_trash(notes_dir: pathlib.Path, rel: str) -> pathlib.Path | None:
    """Déplace une note dans notes/.corbeille (récupérable à la main). Jamais de suppression définitive."""
    src = (notes_dir / rel).resolve()
    if not src.is_file() or not src.is_relative_to(notes_dir.resolve()):
        return None
    trash = notes_dir / ".corbeille"
    trash.mkdir(exist_ok=True)
    dst = trash / f"{int(time.time())}-{src.name}"
    shutil.move(str(src), str(dst))
    return dst
