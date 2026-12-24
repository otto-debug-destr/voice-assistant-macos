# Voice Assistant for macOS

A personal voice assistant for the Mac, written in Python. It listens for its wake word, "Jarvis", anywhere in a sentence, then answers, searches the web, controls the Mac, or manages calendars, reminders and email.

It is designed to run on free or local language models: Groq and OpenRouter, with Ollama as the local fallback. The assistant speaks French.

## What it can do

| Agent | Example requests (translated) |
|---|---|
| Web | "What's the weather tomorrow?", "Open the train website and look for a Nice-Paris ticket" |
| Mac | "Set the volume to 30", "Open Safari", "Find my CV" |
| Memory | "Remember that...", "What did we talk about yesterday?" |
| Planning | "What do I have tomorrow?", "Remind me at 6 pm...", "Set a 10-minute timer" |
| Background tasks | "Compare mobile plans and prepare a summary" |

## How it works

1. **Speech recognition** runs locally with Whisper (MLX).
2. **An orchestrator** answers directly or passes the request to a specialised agent.
3. **A policy layer** checks each tool call before it runs.
4. **The answer** is spoken and shown in a local web interface. Telegram is also supported.

If a model provider fails or reaches its limit, the router moves on to the next one. Memory search combines keywords (BM25) with embeddings, and data is stored in SQLite.

## Safety

Every action has a level, enforced in code rather than in the prompt:

| Level | Meaning |
|---|---|
| L0 | Read only |
| L1 | Reversible action |
| L2 | Needs explicit approval, with an exact preview (for example, sending an email) |
| L3 | Forbidden |

- API keys are kept in the macOS Keychain, not in project files.
- The server listens on the local machine only.
- Actions are recorded in a chained audit log.

## Getting started

Requires macOS. The local speech model needs a Mac with Apple silicon.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python install.py
```

The installer sets up a background service. The interface is then available at `http://127.0.0.1:4700`, where API keys can be added from the connectors menu.

Check the setup, then run the tests:

```bash
./run.sh doctor
.venv/bin/python -m pytest -q
```

## Documentation

- [`ARCHITECTURE.md`](ARCHITECTURE.md): code map
- [`docs/ADR-001-refonte-v3.md`](docs/ADR-001-refonte-v3.md): main design decision
- [`docs/CONTRACTS.md`](docs/CONTRACTS.md): interfaces between modules

These documents and the code comments are in French.
