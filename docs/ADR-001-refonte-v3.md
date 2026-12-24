# ADR-001 : Refonte v3 — orchestrateur + agents spécialisés

**Statut :** Accepté · **Date :** 2026-10-07 · **Décideur :** l'auteur

## Contexte

Retours d'usage réels (journaux du 29/09 au 07/10 et demandes de l'utilisateur) :

| Symptôme constaté | Cause trouvée dans le code |
|---|---|
| Lent, « se perd », répond à côté | Groq gratuit = **8 000 tokens/minute par modèle**. Chaque question envoyait persona + profil + notes + **28 schémas d'outils** (≈ 4 à 6 k tokens) : 1 à 2 questions/minute saturaient le modèle, d'où des bascules vers OpenRouter (50/jour) puis Ollama local, plus lents et moins bons. |
| « Salut Jarvis, ça va ? » ignoré | Le mot d'éveil n'était reconnu qu'en **début** de phrase (`stt.WAKE` ancré par `^`). |
| Coupé en pleine phrase, réponses à « que tu », « quand tu » | Fin de parole détectée après 700 ms de silence ; chaque fragment partait seul au modèle. |
| Hallucinations (maire de Nice, président des USA, « suppression effectuée ») | Deux chemins de réponse (`core.Brain.chat` sans outils, `talk.py` avec outils) ; le repli sans outils inventait. |
| Aucune navigation réelle, recherche faible | Lecture HTML simple uniquement ; aucun navigateur pilotable. |
| Aucun contrôle du Mac | Aucun outil macOS hormis notification et capture. |
| Mémoire faible | Historique de 8 messages dans `state.json`, faits soumis à un « oui » à chaque fois, pas de rappel des conversations passées. |
| Code mort | Téléphonie Retell jamais configurée, hotline/tunnel, scénarios d'appel fictifs, ancien fournisseur payant, choix de modèle à la voix, démo, `core.py` (1 100 lignes) et `server.py` mélangeant tout. |

Contraintes : 100 % gratuit (Groq, OpenRouter, Ollama) ; voix de sortie inchangée ; politique L0–L3 conservée ;
Mac M4 16 Go ; un seul utilisateur.

## Décision

Paquet Python `jarvis/` découpé par responsabilité, et un **orchestrateur qui délègue à des agents spécialisés**,
chacun avec un prompt court et 5 à 12 outils seulement.

```
HUD (voix/clavier) · Telegram
        │  /chat_stream (NDJSON)
        ▼
  Orchestrateur ── commandes déterministes (stop, valide, souviens-toi…) : 0 appel modèle
        │  1 appel modèle : répond seul OU délègue (ask_web / ask_mac / ask_memory / ask_agenda / task_start)
        ├──► Agent Web      : recherche, lecture, navigateur Chrome dédié (Playwright), actualité, météo
        ├──► Agent Mac      : apps, son, musique, presse-papiers, fichiers, Raccourcis, Rappels, écran
        ├──► Agent Mémoire  : souvenirs, profil, faits, conversations passées, notes
        ├──► Agent Agenda   : iCloud / Google / Outlook, mails (envoi = accord L2)
        └──► Tâches de fond : planifier → agir → vérifier (daemon, reprise après plantage)
        ▼
  Politique L0–L3 (vérifiée dans le code avant CHAQUE outil) · audit chaîné · arrêt d'urgence
```

Un seul spécialiste appelé → sa réponse est diffusée directement (pas d'appel de synthèse). Plusieurs → exécution en
parallèle puis synthèse.

## Options étudiées

### A. Garder un seul agent avec tous les outils (v2)
| Complexité | Faible | Coût tokens | ≈ 5 k par question → saturation Groq |
|---|---|---|---|

Pour : un seul appel quand ça marche. Contre : prompt énorme, choix d'outil peu fiable sur modèles gratuits, saturation.

### B. Orchestrateur + spécialistes (retenue)
| Complexité | Moyenne | Coût tokens | ≈ 1,2 k (orchestrateur) + ≈ 2 k (spécialiste) |
|---|---|---|---|

Pour : prompts courts (moins de saturation, meilleur choix d'outil), domaines testables séparément, ajout d'un domaine =
un fichier. Contre : un appel modèle de plus pour les demandes outillées (compensé : la réponse du spécialiste est
diffusée directement).

### C. Serveurs MCP séparés par domaine
Contre : dix processus pour un seul utilisateur, aucun gain. Le registre interne garde le **format** MCP.

## Conséquences

- Plus facile : ajouter une capacité (un module d'outils + une ligne de spécialiste) ; tester par domaine ; répartir la
  charge sur les 3 modèles Groq (limites par modèle) grâce à la lecture des en-têtes `x-ratelimit-*`.
- Plus difficile : le contrat entre modules doit être tenu (docs/CONTRACTS.md).
- À revoir : si un modèle payant est accepté plus tard, seul `jarvis/llm` change.

## Retraits (code mort ou corrigé)

Téléphonie Retell (`phone.py`, `setup_phone.py`, hotline, tunnel cloudflared, scénarios d'appel fictifs, `orders.py`),
ancien fournisseur de modèles, choix de modèle à la voix, `BUTLER_PERSONA`, chemin de réponse sans outils,
`state.json` (remplacé par SQLite), démo (`demo/` → `tests/fixtures/`), `live_check.py`/`preflight.py` (→ `python -m jarvis doctor`),
`bench_voice.py`, anciens `tests_*.py` (→ `tests/`).
