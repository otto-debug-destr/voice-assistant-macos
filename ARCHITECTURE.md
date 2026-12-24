# Plan du code (v3)

Pourquoi ce découpage : [docs/ADR-001-refonte-v3.md](docs/ADR-001-refonte-v3.md). Interfaces : [docs/CONTRACTS.md](docs/CONTRACTS.md).

```
HUD (viewer/) · Telegram
        │  POST /chat_stream (NDJSON : agent, tool, hint, delta, done)
        ▼
jarvis/server/http.py ──► jarvis/agents/orchestrator.py
                              │ commands.py : stop, valide, souviens-toi… (0 appel modèle)
                              │ 1 appel modèle (niveau fast) : répond OU délègue
                              ├─► web · mac · memory · agenda (specialists.py, runner.py)
                              └─► task_start → jarvis/daemon (planner, tasks, scheduler)
                                       ▼
                     jarvis/tools/policy.py (L0–L3) → jarvis/tools/*.py → audit chaîné (db.py)
```

| Dossier | Rôle |
|---|---|
| `jarvis/llm/` | Appels Groq / OpenRouter / Ollama en streaming, chaînes de repli par niveau, limites de débit lues dans les en-têtes (`router.py`). Le local passe en dernier. |
| `jarvis/agents/` | Orchestrateur, spécialistes (prompt court + 4 à 12 outils), persona (« monsieur », vouvoiement), commandes déterministes. |
| `jarvis/tools/` | Registre (format MCP), politique, outils : `web`, `browser` (Playwright + Chrome dédié), `info`, `mac`, `agenda`, `files`, `memory_tools`, `skills` + `sandbox`. |
| `jarvis/memory/` | Conversations, faits (capture auto), profil, notes, recherche hybride BM25 + bge-m3 (Ollama), migration v2. |
| `jarvis/connectors/` | iCloud (CalDAV), Google, Outlook ; gestion des clés depuis le HUD (`manage.py`). |
| `jarvis/daemon/` | Tâches de fond reprises après plantage, rappels, proactivité (briefing, rendez-vous, mails urgents), approbations, notifications, santé, `doctor`. |
| `jarvis/voice/` | `stt.py` : Whisper MLX local, mot d'éveil n'importe où. `tts.py` : voix figée (Edge Rémy, -6 %, -6 Hz). |
| `jarvis/channels/` | Telegram (texte + accords L2). |
| `viewer/` | HUD : orbe, écoute permanente, cartes, connecteurs. |

Données : `jarvis.db` (SQLite WAL), `config.json` (aucun secret : références Trousseau), `notes/` (Markdown),
`rules.yaml` (règles de politique, jamais modifiables par Jarvis).
