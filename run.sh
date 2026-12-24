#!/bin/sh
# Lance Jarvis au premier plan (le service permanent passe par launchd : python install.py).
# « ./run.sh doctor » : diagnostic.
cd "$(dirname "$0")" && exec .venv/bin/python -m jarvis "$@"
