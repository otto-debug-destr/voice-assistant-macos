"""Point d'entrée.
  python -m jarvis           lance Jarvis (serveur du HUD + daemon)
  python -m jarvis doctor    diagnostic lisible (clés, cerveau, Ollama, écoute, navigateur, comptes, outils, service)"""
from __future__ import annotations

import sys


def main(argv: list[str]) -> int:
    if argv[:1] == ["doctor"]:
        from jarvis import config
        from jarvis.daemon import doctor
        config.load()
        return doctor.main()
    if argv:
        print(__doc__)
        return 2
    from jarvis import app
    return app.main()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
