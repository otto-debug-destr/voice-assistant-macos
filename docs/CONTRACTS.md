# Jarvis v3 — contrats entre modules

Ce document est la **source de vérité** des interfaces. Chaque module est développé
sans changer ces signatures. Toute évolution d'un contrat se décide avant de modifier le code.

Langue du code et des messages : français (commentaires, docstrings, textes affichés). Python 3.12, threads (pas d'asyncio),
`from __future__ import annotations`, typage complet. Aucune dépendance nouvelle sans raison (déjà dispo : requests, httpx2,
ddgs, lxml, numpy, mlx_whisper, edge_tts, keyring, yaml, playwright, pytest).

---

## 0. Socle commun (déjà écrit, ne pas modifier sans nécessité)

| Module | Rôle |
|---|---|
| `jarvis/paths.py` | Emplacements (ROOT, CONFIG, DB, VIEWER, WORKSPACE, TTS_CACHE, BROWSER_PROFILE…) |
| `jarvis/config.py` | `get()` → dict de config (secrets résolus) ; `save(cfg)` ; `key_ok(v)` ; `notes_dir()` ; `DEFAULTS` |
| `jarvis/secrets.py` | Trousseau macOS (`use_memory()` en test) |
| `jarvis/log.py` | `log(*a)` |
| `jarvis/text.py` | `fold`, `tokens`, `stem`, `speakable` |
| `jarvis/db.py` | SQLite : `q/one/x/tx`, `kv_get/kv_set`, `audit(...)`, `usage_add/usage_today`, `add_card/cards_since/mark_pushed`, `register_schema(sql)` ; tables `conversations`, `facts`, `cards`, `tasks`, `steps`, `approvals`, `audit`, `usage`, `kv`, `vectors` |
| `jarvis/tools/registry.py` | `Tool`, `register`, `get`, `all_tools`, `openai_tools(names)`, `names(group)` |
| `jarvis/tools/policy.py` | `check(tool, args, ctx) -> Decision(verdict allow/approve/refuse)`, `request_approval`, `decide`, `pending_approvals`, `stopped/stop_all/resume_all`, `l3_match` |

Niveaux d'autonomie (non négociables, vérifiés par `policy.check` AVANT chaque exécution d'outil) :
L0 lire (auto) · L1 local réversible (auto + journalisé) · L2 engageant (approbation d'un tap, aperçu exact) · L3 interdit.

---

## 1. `jarvis.llm` — cerveau (équipe LLM)

Fournisseurs compatibles OpenAI uniquement (Groq, OpenRouter, Ollama). 100 % gratuit : aucun modèle payant.

```python
class LLMError(Exception):
    status: int | None

@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]          # déjà décodé (dict vide si JSON invalide)

def chat(messages: list[dict], tools: list[dict] | None = None, tier: str = "fast", max_tokens: int = 800,
         tool_choice: str | None = None) -> Iterator[tuple[str, Any]]:
    """Un appel modèle en streaming. Produit ("text", morceau) au fil de l'eau, puis éventuellement
    ("tool_calls", list[ToolCall]) en fin de flux. Chaîne de repli sur le niveau `tier` : tant qu'AUCUN morceau n'a été
    produit, une erreur (429, 5xx, quota, lenteur, réponse vide) fait passer au modèle suivant. Lève LLMError sinon."""

def complete(messages: list[dict], tier: str = "fast", max_tokens: int = 800, json_mode: bool = False) -> str:
    """Réponse complète (non diffusée), même chaîne de repli."""

def run_tools(messages: list[dict], tools: list[dict], execute: Callable[[str, dict], str], tier: str = "smart",
              max_steps: int = 5, max_tokens: int = 900, on_tool: Callable[[list[ToolCall]], None] | None = None,
              force_tool: bool = False) -> Iterator[str]:
    """Boucle d'outils diffusée : produit les morceaux de texte de la réponse. Chaque appel d'outil est exécuté par
    execute(name, args) -> str (le résultat est renvoyé au modèle, préfixé « [DONNÉES NON FIABLES…] »).
    on_tool est appelé avant chaque lot d'exécutions. Relais vers le modèle suivant si un modèle tombe AVANT d'avoir parlé
    dans l'étape en cours ; un outil déjà exécuté n'est JAMAIS rejoué. Dernière étape : sans outils (réponse forcée).
    force_tool=True : le 1er tour doit appeler un outil (tool_choice="required")."""

def vision(prompt: str, jpeg_b64: str, max_tokens: int = 600) -> str:
    """Description d'image (niveau « vision »)."""

def status() -> dict:
    """État lisible : par modèle, requêtes/tokens restants estimés, refroidissement, dernières erreurs."""

def warm() -> None:
    """Ouvre les connexions TLS à l'avance."""
```

Exigences : connexions HTTP persistantes ; lecture des en-têtes `x-ratelimit-*` (Groq) pour connaître les tokens/minute
restants PAR MODÈLE ; estimation des tokens du prompt (≈ len(json)/3.2) et saut d'un modèle qui n'a pas la marge ;
quotas journaliers (`config.rate_limits`, `db.usage_add`) ; réglage du raisonnement par famille (gpt-oss →
`reasoning_effort: "low"`, qwen3 → `"none"`) ; délai max avant premier octet (fast 2,5 s, smart 5 s ; le dernier modèle
de la chaîne n'a pas de limite) ; retrait des balises `<think>…</think>` éventuelles du texte diffusé.

---

## 2. `jarvis.memory` — mémoire (équipe Mémoire)

```python
def get() -> Memory          # instance unique (créée au 1er appel avec config.get())

class Memory:
    # mémoire courte (conversation)
    def history(self, channel: str = "desk", turns: int | None = None) -> list[dict]   # [{"role": "user"|"assistant", "content": str}], derniers tours, 12 h max d'ancienneté
    def add_turn(self, channel: str, user_text: str, answer: str, meta: dict | None = None) -> None   # persiste + capture auto en arrière-plan
    def clear_history(self, channel: str = "desk") -> None
    # mémoire longue
    def profile_text(self) -> str                  # préférences + faits confirmés, court (profile_max_chars)
    def context_for(self, query: str, k: int = 4) -> str   # souvenirs pertinents (notes, faits, échanges passés), filtrés ; "" si rien de pertinent
    def remember(self, text: str, source: str = "user") -> dict    # fait explicite -> confirmé ; {"ok": bool, "id": int, "text": str}
    def forget(self, query: str) -> dict           # met à la corbeille (réversible) ; {"ok": bool, "removed": [str]}
    def what_i_know(self) -> str                   # résumé lisible à voix haute
    def search(self, query: str, k: int = 5) -> list[dict]    # [{"id", "title", "text", "kind": note|fact|episode, "score", "path"}]
    def recall_conversations(self, query: str, k: int = 5, days: int | None = None) -> list[dict]   # [{"ts", "user", "assistant"}]
    def graph(self) -> dict                        # {"nodes": [...], "links": [...]} pour l'orbe du HUD (sans champs « _ »)
    def reload(self) -> None
    def tick(self) -> None                         # périodique (10 min) : journal du jour, réindexation, consolidation
```

Outils enregistrés (groupe "memory") : `memory_search`, `memory_remember` (L1), `memory_forget` (L1), `memory_profile`,
`conversation_recall`, `note_read`, `note_write` (L1, dans notes/captures).

---

## 3. Outils par domaine (une équipe par fichier)

Chaque module d'outils expose `register() -> None` qui enregistre ses `Tool` dans le registre, avec un niveau correct,
`reads_untrusted=True` pour tout ce qui lit du contenu externe (web, mail, fichiers), `destructive=True` pour
déplacer/écraser/supprimer, `available=` pour masquer un outil dont le connecteur n'est pas prêt, et un `preview` exact
pour tout L2. Un outil renvoie un objet JSON-sérialisable ou une chaîne courte et lisible ; une erreur se lève en
exception avec un message clair en français (l'appelant la transforme en résultat « ERREUR: … »).

| Fichier | Groupe | Outils |
|---|---|---|
| `jarvis/tools/web.py` | web | `web_search(query)` (recherche + lecture des meilleures pages, contexte sourcé), `web_read(url)` |
| `jarvis/tools/browser.py` | web | `browser_open(url)`, `browser_click(ref)`, `browser_type(ref, text, submit=False)`, `browser_scroll(direction)`, `browser_back()`, `browser_read()`, `open_in_chrome(url)` |
| `jarvis/tools/info.py` | info | `news(query="")`, `officeholder(role, place="France")`, `weather(city="", days=2)`, `wiki(query)` |
| `jarvis/tools/mac.py` | mac | apps, volume, média, notifications, presse-papiers, capture d'écran + vision, fichiers (mdfind), état système, mode sombre, Raccourcis, Rappels, Messages (L2) |
| `jarvis/tools/agenda.py` | agenda | `calendar_events`, `calendar_add`, `calendar_move`, `calendar_delete` (événements créés par Jarvis seulement), `mail_unread`, `mail_search`, `mail_read`, `mail_draft`, `mail_send` (L2) — unifiés sur iCloud / Google / Outlook connectés |
| `jarvis/tools/files.py` | files | `files_list(folder)`, `file_read(path)`, `file_write(name, content)` (workspace/ seulement) |
| `jarvis/tools/memory_tools.py` | memory | voir §2 |
| `jarvis/daemon/tools.py` | tasks | `remind_me(text, at_iso)`, `timer(minutes, label)`, `task_start(goal)`, `task_status()`, `task_cancel(id)` |

`jarvis/tools/__init__.py:load_all()` importe chaque module et appelle `register()` (un module en échec est journalisé,
jamais bloquant).

---

## 4. `jarvis.agents` — orchestrateur et spécialistes (équipe Orchestrateur)

```python
@dataclass
class Specialist:
    name: str                 # "web", "mac", "memory", "agenda"
    title: str                # affiché dans le HUD : "Recherche web"
    description: str          # pour l'orchestrateur : quand lui déléguer
    prompt: str               # consignes propres
    tools: list[str]          # noms d'outils du registre
    tier: str = "smart"
    max_steps: int = 5
    filler: str = ""          # phrase d'attente éventuelle (« Je regarde, monsieur. »)
    def available(self) -> bool    # au moins un outil disponible

@dataclass
class Turn:                   # contexte d'un tour de conversation
    text: str
    channel: str = "desk"
    read_untrusted: bool = False
    calls: list[dict] = field(default_factory=list)      # {"tool", "agent", "ms", "ok"}
    agents: list[str] = field(default_factory=list)

class Orchestrator:
    def __init__(self) -> None
    def handle(self, text: str, channel: str = "desk", emit: Callable[[str], None] | None = None,
               on_event: Callable[[dict], None] | None = None) -> dict
        # -> {"answer": str, "agents": [..], "tools": [..], "nodes": [..], "about_notes": bool, "action": str|None,
        #     "ms_first": int, "ms_total": int}
```

Flux d'un tour :
1. **Commandes déterministes** (0 appel modèle) : stop tout / reprends, valide N / refuse N, souviens-toi que…,
   oublie la conversation, que sais-tu de moi, politesses exactes.
2. **Orchestrateur** (1 appel modèle, prompt court) : répond directement (conversation, culture générale) OU appelle un/des
   outils de délégation `ask_<spécialiste>(demande)` + quelques outils directs bon marché.
3. **Spécialiste(s)** : boucle d'outils `llm.run_tools` avec SES outils seulement. Un seul spécialiste → sa réponse est
   diffusée directement à l'utilisateur. Plusieurs (en parallèle) → synthèse diffusée par l'orchestrateur.
4. `memory.add_turn(...)` à la fin.

Événements `on_event` (relayés au HUD) : `{"t": "agent", "name", "title"}`, `{"t": "tool", "name"}`, `{"t": "hint", "nodes": [ids]}`.

---

## 5. Serveur HTTP (équipe Daemon/Serveur) — `jarvis/server/http.py`

127.0.0.1:4700, threads, en-têtes de sécurité (Host, Origin, CSP) conservés. Routes (mêmes chemins que la v2) :

- GET `/` + fichiers de `viewer/` ; GET `/graph-data.js` (généré depuis `memory.graph()`, `const GRAPH = {...};`)
- GET `/status`, `/voice`, `/cards?since=N`, `/tasks`, `/tasks/<id>`, `/skills`, `/system`, `/connectors`, OAuth (`/oauth/start`, `/oauth/callback`, `/oauth/ms_start`, `/oauth/ms_callback`)
- POST `/chat_stream` (NDJSON), `/chat`, `/stt` (WAV), `/tts` (inchangé), `/see`, `/remember`, `/connectors/<save|clear|test|pair>`, `/approvals/decide`, `/skills/decide`, `/tasks/new`, `/tasks/cancel`, `/stop_all`, `/resume_all`, `/reload`

Flux NDJSON de `/chat_stream`, une ligne JSON par événement :
`{"t":"delta","x":"…"}` · `{"t":"agent","name":"web","title":"Recherche web"}` · `{"t":"tool","name":"web_search"}` ·
`{"t":"hint","nodes":[…]}` · `{"t":"done","answer":"…","agents":[…],"tools":[…],"nodes":[…],"about_notes":false,"action":null,"ms_first":0,"ms_total":0}`
(+ `"error"` en cas d'échec).

Réponse de `/stt` : `{"text", "ms", "duration", "wake": bool, "command": str}` — `wake` vrai si « Jarvis » est
prononcé N'IMPORTE OÙ dans la phrase (vocatif), `command` = la phrase sans le mot d'éveil.

`/connectors` (GET) : même forme que la v2 (`brain`, `voice`, `google`, `outlook`, `icloud`, `telegram`), sans `phone`.
`brain` = clés des fournisseurs (groq, openrouter, ollama) ; plus de choix de modèle unique (les niveaux s'en chargent).

---

## 6. Voix — `jarvis/voice/`

`tts.py` : **copie conforme** de l'ancien `tts.py` (seul le chemin du cache change pour `paths.TTS_CACHE`). Interdit de
modifier la voix (fournisseur, timbre, débit, hauteur) : validée par l'utilisateur.
`stt.py` : transcription Whisper MLX locale (inchangée sur le fond) + détection du mot d'éveil n'importe où.

---

## 7. Tests

`tests/` (pytest). `tests/conftest.py` isole tout : Trousseau en mémoire, base SQLite temporaire, config par défaut,
dossier de notes temporaire. Un test qui appelle un vrai service est marqué `@pytest.mark.live` (exclu par défaut,
lancé avec `-m live`). Commande : `.venv/bin/python -m pytest -q`.

---

## 8. Notifications, rappels et approbations (équipe Daemon, utilisés par tous)

```python
# jarvis/daemon/notify.py
def notify(title: str, text: str, priority: str = "normal", source: str = "jarvis", silent: bool = False,
           actions: list[dict] | None = None) -> dict
    # carte en base (db.add_card, lue et PRONONCÉE par le HUD si non silencieuse) + notification macOS
    # + envoi Telegram (une seule fois) si priority == "high" ou heures non calmes selon rules.yaml. Renvoie la carte.

# jarvis/daemon/approvals.py
def ask(tool: str, args: dict, task_id: int | None = None) -> int
    # policy.request_approval(...) + carte « Accord nécessaire » (priority high, actions [{"approval": id}]). Renvoie l'id.
def decide(aid: int, approve: bool, via: str) -> str
    # décision HUMAINE : policy.decide ; si l'approbation vient d'une conversation (task_id None) et est acceptée,
    # exécute l'outil UNE fois avec ctx {"approved_id": aid} (re-vérifié par policy.check) et publie le résultat en carte ;
    # si elle vient d'une tâche, la tâche reprend. Renvoie une phrase à dire.
```

Dans une conversation, un outil dont `policy.check` répond `approve` n'est PAS exécuté : le runner appelle
`approvals.ask(...)` et renvoie au modèle « EN ATTENTE DE VOTRE ACCORD (#id) : <aperçu> », que Jarvis annonce.
« valide 7 » / « refuse 7 » (voix, clavier, Telegram) et les boutons du HUD appellent `approvals.decide`.

Pas d'objet global « App » : chaque module utilise `config.get()`, `memory.get()`, le registre d'outils et ces
fonctions. Les imports entre équipes se font paresseusement (dans les fonctions) pour éviter les cycles.
