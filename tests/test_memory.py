"""Mémoire (jarvis.memory) : hors ligne, faux embedder, faux modèle, notes fixtures copiées dans le dossier temporaire."""
from __future__ import annotations

import datetime
import hashlib
import json
import pathlib
import shutil
import time
from typing import Any

import numpy as np
import pytest

from jarvis import db
from jarvis import memory as jmemory
from jarvis.memory import conversations, facts, phrasing
from jarvis.memory.index import toks

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
# Questions sur les notes fixtures et note(s) attendue(s) (reprises de evals/retrieval.jsonl de la v2).
LEX = [
    ("Quel est le plus gros client ?", ["Client Atelier Lumière"]),
    ("Qui est le contact chez Atelier Lumière ?", ["Client Atelier Lumière"]),
    ("Combien doit la Boulangerie Dupont ?", ["Relances Impayés"]),
    ("Quel est le chiffre d'affaires cible ?", ["Budget Annuel"]),
    ("Quelles sont les charges fixes par mois ?", ["Budget Annuel"]),
    ("Quand les factures sont-elles émises ?", ["Facturation"]),
    ("Quel est le montant de la trésorerie ?", ["Trésorerie"]),
    ("À quelle heure sont faites les sauvegardes ?", ["Sauvegardes"]),
    ("Quel est le taux de conversion démo vers signature ?", ["Pipeline Commercial"]),
    ("Quand est la réunion d'équipe ?", ["Réunion Hebdo"]),
    ("Quand Camille est-elle en congés ?", ["Camille Design"]),
    ("Quelle est la date de livraison du projet refonte site ?", ["Projet Refonte Site"]),
    ("Que demande le Cabinet Moreau ?", ["Client Cabinet Moreau"]),
    ("Quel est le prix du forfait maintenance ?", ["Idée Abonnement Maintenance"]),
    ("Combien coûte une journée hors périmètre sur un devis ?", ["Devis Type"]),
    ("Quand a lieu la formation cybersécurité ?", ["Formation Sécurité"]),
    ("Qui est le développeur principal ?", ["Yanis Développement"]),
    ("Quelle est la cause de l'incident de double réservation ?", ["Incident Double Réservation"]),
    ("Quel bug a été corrigé sur le module commande ?", ["Projet Module Commande"]),
    ("Quand le Garage Bernard veut-il une démo ?", ["Prospect Garage Bernard"]),
    ("Flutter ou React Native pour l'application mobile ?", ["Choix Technologique", "Projet Application Mobile"]),
]
OFF_TOPIC = ["Quel temps fait-il demain à Nice ?", "Qui est le président des États-Unis ?", "raconte-moi une blague",
             "mets de la musique", "Quelle heure est-il ?", "Bonjour Jarvis ça va", "rappelle-moi de faire les courses",
             "quelles sont les infos du jour", "quel jour sommes-nous", "envoie un mail à mon prof", "combien font 12 fois 7",
             "ouvre Safari", "baisse le son", "c'est quoi la capitale de l'Australie", "comment faire une pâte à crêpes",
             "je suis fatigué", "merci beaucoup", "lance un minuteur de 10 minutes", "quel est le prix du bitcoin"]
SYN = {"bicyclette": "velo", "dominicale": "dimanche"}


def fake_embed(texts: list[str]) -> list[list[float]]:
    """Sac de mots haché, déterministe ; quelques synonymes pour simuler la recherche « par le sens »."""
    out = []
    for t in texts:
        v = np.zeros(1024, dtype=np.float32)
        for w in toks(t):
            v[int(hashlib.md5(SYN.get(w, w).encode()).hexdigest(), 16) % 1024] += 1
        out.append(v.tolist())
    return out


class FakeLLM:
    def __init__(self, reply: str | Any = '{"facts": []}') -> None:
        self.reply, self.calls = reply, []

    def __call__(self, messages: list[dict[str, Any]], tier: str = "fast", max_tokens: int = 800, json_mode: bool = False) -> str:
        self.calls.append({"messages": messages, "tier": tier, "json_mode": json_mode})
        return self.reply(messages) if callable(self.reply) else self.reply


@pytest.fixture
def mem(isolated, monkeypatch):
    shutil.copytree(FIXTURES / "notes", isolated["notes"], dirs_exist_ok=True)
    monkeypatch.setattr("jarvis.paths.ROOT", isolated["tmp"])           # state.json v2 cherché ici : jamais le vrai
    monkeypatch.setattr(jmemory, "_instance", None)
    isolated["cfg"]["memory"]["hybrid"] = False
    llm = FakeLLM()
    monkeypatch.setattr("jarvis.llm.complete", llm)
    m = jmemory.Memory()
    m.llm = llm  # type: ignore[attr-defined]
    yield m
    m.wait()


def turn(ts: float, user: str, answer: str, channel: str = "desk") -> int:
    uid = db.x("INSERT INTO conversations(ts,channel,role,content,meta) VALUES(?,?,?,?,'{}')", (ts, channel, "user", user))
    db.x("INSERT INTO conversations(ts,channel,role,content,meta) VALUES(?,?,?,?,'{}')", (ts + 0.001, channel, "assistant", answer))
    return uid


def at(days_ago: int, hour: int = 14) -> float:
    d = datetime.date.today() - datetime.timedelta(days=days_ago)
    return datetime.datetime.combine(d, datetime.time(hour)).timestamp()


# ─────────── mémoire courte ───────────
def test_history_turns_cut_and_age(mem):
    for i in range(15):
        mem.add_turn("desk", f"question numéro {i}", f"réponse {i}")
    mem.add_turn("telegram", "autre canal", "ok")
    h = mem.history("desk")
    assert len(h) == 24 and h[0] == {"role": "user", "content": "question numéro 3"} and h[-1]["content"] == "réponse 14"
    assert len(mem.history("desk", 2)) == 4
    turn(time.time() - 13 * 3600, "vieux message", "vieille réponse")
    assert all("vieux" not in m["content"] for m in mem.history("desk"))
    mem.clear_history("desk")
    assert mem.history("desk") == [] and len(mem.history("telegram")) == 2
    assert db.one("SELECT count(*) c FROM conversations WHERE channel='desk'")["c"] == 32     # l'épisodique garde tout
    mem.add_turn("desk", "après la coupure", "oui")
    assert [m["content"] for m in mem.history("desk")] == ["après la coupure", "oui"]


def test_history_budget_and_meta(mem):
    mem.add_turn("desk", "raconte", "x" * 5000, {"agents": ["web"]})
    h = mem.history("desk")
    assert len(h[1]["content"]) <= conversations.ANSWER_CHARS + 1
    assert json.loads(db.one("SELECT meta FROM conversations WHERE role='assistant'")["meta"]) == {"agents": ["web"]}


def test_add_turn_is_fast_and_never_calls_model(mem):
    t0 = time.time()
    mem.add_turn("desk", "quelle heure est-il ?", "Il est midi.")
    assert time.time() - t0 < 0.15 and mem.llm.calls == []


# ─────────── faits ───────────
def test_remember_confirmed_third_person_and_faits_md(mem):
    r = mem.remember("Souviens-toi que j'habite à Nice.")
    assert r["ok"] and r["text"] == "L'utilisateur habite à Nice"
    assert db.one("SELECT status FROM facts WHERE id=?", (r["id"],))["status"] == "confirmed"
    md = (mem.notes_dir / "Mémoire" / "Faits.md").read_text(encoding="utf-8")
    assert f"- L'utilisateur habite à Nice (retenu le {datetime.date.today().isoformat()})" in md
    assert mem.remember("j'habite à Nice")["id"] == r["id"]                       # doublon : même fait
    assert db.one("SELECT count(*) c FROM facts")["c"] == 1


def test_contradiction_and_negation(mem):
    a = mem.remember("j'aime le café")
    b = mem.remember("je n'aime pas le café")
    assert a["id"] != b["id"] and [r["text"] for r in facts.active()] == ["L'utilisateur n'aime pas le café"]
    assert facts.similar("L'utilisateur aime le jazz", "L'utilisateur aime beaucoup le jazz")
    assert not facts.similar("L'utilisateur aime le jazz", "L'utilisateur n'aime pas le jazz")


def test_identity_slot_newest_wins(mem):
    old = mem.remember("Alexandr est le nom de l'utilisateur")
    new = mem.remember("je m'appelle Alexandre")
    assert new["text"] == "L'utilisateur s'appelle Alexandre"
    assert db.one("SELECT status FROM facts WHERE id=?", (old["id"],))["status"] == "forgotten"
    assert "Alexandre" in mem.profile_text() and "Alexandr est" not in mem.profile_text()
    mem.remember("Son frère s'appelle Karim")                                      # pas l'identité de l'utilisateur
    assert db.one("SELECT status FROM facts WHERE id=?", (new["id"],))["status"] == "confirmed"


def test_capture_heuristic_filters():
    yes = ["Je m'appelle Alexandre", "J'habite à Nice depuis deux ans", "je suis en M1 à l'ESSCA", "ma sœur s'appelle Claire",
           "j'adore le jazz", "je me lève à 7 h tous les jours", "appelle-moi par mon prénom", "je travaille chez Decathlon le samedi"]
    no = ["quel temps fait-il ?", "mets de la musique", "Quelle est la capitale du Pérou", "je vais au cinéma ce soir",
          "ouvre Safari", "merci", "Bonjour Jarvis ça va", "souviens-toi que j'aime le thé"]
    assert [t for t in yes if not facts.worth(t)] == []
    assert [t for t in no if facts.worth(t)] == []


def test_auto_capture_one_call_no_question_dedup(mem):
    mem.llm.reply = '{"facts": ["L\'utilisateur aime le jazz", "L\'utilisateur joue du piano"]}'
    mem.add_turn("desk", "j'adore le jazz, j'en joue au piano le soir", "Très bien.")
    mem.wait()
    assert len(mem.llm.calls) == 1 and mem.llm.calls[0]["tier"] == "fast" and mem.llm.calls[0]["json_mode"]
    rows = facts.active()
    assert {r["text"] for r in rows} == {"L'utilisateur aime le jazz", "L'utilisateur joue du piano"}
    assert {r["status"] for r in rows} == {"auto"} and db.one("SELECT count(*) c FROM cards")["c"] == 0
    assert "(déduit)" in mem.profile_text()
    assert "## Déduits" in (mem.notes_dir / "Mémoire" / "Faits.md").read_text(encoding="utf-8")
    mem.llm.reply = '{"facts": ["L\'utilisateur aime beaucoup le jazz"]}'
    mem.add_turn("desk", "j'aime vraiment le jazz", "Noté.")
    mem.wait()
    assert len(facts.active()) == 2                                                 # quasi-doublon ignoré
    mem.add_turn("desk", "quelle heure est-il ?", "Midi.")
    mem.wait()
    assert len(mem.llm.calls) == 2                                                  # question : aucun appel


def test_auto_never_overrides_confirmed_or_forgotten(mem):
    mem.remember("je m'appelle Alexandre")
    mem.llm.reply = '{"facts": ["L\'utilisateur s\'appelle Karim"]}'
    mem.add_turn("desk", "mon meilleur ami s'appelle Karim et on joue au foot tous les samedis", "Super.")
    mem.wait()
    assert {r["text"] for r in facts.active()} == {"L'utilisateur s'appelle Alexandre"}
    mem.remember("j'aime le café")
    mem.forget("j'aime le café")
    mem.llm.reply = '{"facts": ["L\'utilisateur aime le café"]}'
    mem.add_turn("desk", "j'aime le café le matin", "Bien.")
    mem.wait()
    assert all("café" not in r["text"] for r in facts.active())
    mem.llm.reply = "pas du json"
    mem.add_turn("desk", "j'habite à Antibes maintenant", "D'accord.")
    mem.wait()                                                                       # réponse invalide : rien, sans erreur


def test_capture_corrects_name_when_user_says_it(mem):
    mem.remember("Alexandr est le nom de l'utilisateur")
    mem.llm.reply = '{"facts": ["L\'utilisateur s\'appelle Alexandre"]}'
    mem.add_turn("desk", "non, je m'appelle Alexandre, avec un e", "Pardon, monsieur.")
    mem.wait()
    assert [(r["text"], r["status"]) for r in facts.active()] == [("L'utilisateur s'appelle Alexandre", "auto")]


def test_profile_text_preferences_facts_and_limit(mem, isolated):
    mem.remember("j'habite à Nice")
    p = mem.profile_text()
    assert p.startswith("Préférences de fonctionnement") and "Faits connus sur l'utilisateur :\n- L'utilisateur habite à Nice" in p
    assert "Faits.md" not in p and "##" not in p and "<!--" not in p
    for i in range(80):
        facts.add(f"L'utilisateur possède l'objet numéro {i} de sa collection personnelle")
    assert len(mem.profile_text()) <= 1500
    isolated["cfg"]["memory"]["enabled"] = False
    assert mem.profile_text() == "" and mem.context_for("Camille") == ""


def test_what_i_know(mem):
    assert "aucun fait" in mem.what_i_know()
    mem.remember("je m'appelle Alexandre")
    mem.remember("j'habite à Nice")
    facts.add("L'utilisateur aime le jazz", "auto", "capture")
    w = mem.what_i_know()
    assert w.startswith("Je sais que vous vous appelez Alexandre et que vous habitez à Nice.")
    assert "vous aimez le jazz" in w and "utilisateur" not in w and len(w) < 400


def test_phrasing():
    assert phrasing.to_third(phrasing.clean("Retiens que je ne bois pas d'alcool.")) == "L'utilisateur ne boit pas d'alcool"
    assert phrasing.to_third("je me lève à 7 h") == "L'utilisateur se lève à 7 h"
    assert phrasing.to_third("mes parents vivent à Rabat") == "Ses parents vivent à Rabat"
    assert phrasing.clean("Note de frais à rendre") == "Note de frais à rendre"
    assert phrasing.to_vous("L'utilisateur est en M1 à l'ESSCA") == "vous êtes en M1 à l'ESSCA"
    assert phrasing.to_vous("Alexandr est le nom de l'utilisateur") == "Alexandr est votre nom"


# ─────────── pertinence ───────────
def test_context_for_lexical_evals_and_no_off_topic(mem):
    misses = [q for q, expect in LEX if not any(e in mem.context_for(q) for e in expect)]
    assert misses == []
    assert [q for q in OFF_TOPIC if mem.context_for(q)] == []


def test_context_for_format_and_budget(mem):
    mem.remember("je travaille sur le projet refonte site le mardi")
    ctx = mem.context_for("Quelle est la date de livraison du projet refonte site ?")
    assert ctx.startswith("Souvenirs") and "[note · " in ctx and "Projet Refonte Site" in ctx and len(ctx) <= 1500
    assert "[fait" not in ctx                                                       # déjà dans le profil


def test_context_excludes_retro_consolidation_and_profile(mem):
    j = mem.notes_dir / "Journal"
    j.mkdir()
    (j / "2026-10-06-retro.md").write_text("# Rétrospective du 2026-10-06\n\n- Sauvegardes : 0 erreur, quotas groq.\n", encoding="utf-8")
    (j / "2026-10-07.md").write_text("# Journal du 2026-10-07\n\n## 02:30 · Propositions de consolidation de la mémoire\n"
                                     "- [merge] Sauvegardes / Facturation : fusionner ?\n", encoding="utf-8")
    mem.reload()
    ctx = mem.context_for("À quelle heure sont faites les sauvegardes ?")
    assert "Sauvegardes" in ctx and "Rétrospective" not in ctx and "merge" not in ctx and "retro" not in ctx
    assert all("Mémoire/" not in r["path"] or r["kind"] == "fact" for r in mem.search("préférences langue ton format"))


def test_stale_answers_only_on_past_cue(mem):
    turn(at(1), "quel temps fera-t-il à Nice demain ?", "Demain à Nice : 19 degrés et couvert.")
    turn(at(1, 15), "ma copine s'appelle Léa et elle adore la voile", "C'est noté, monsieur.")
    mem.reload()
    mem.clear_history("desk")                                                       # hors de la mémoire courte, quelle que soit l'heure
    assert mem.context_for("quel temps fait-il à Nice demain ?") == ""             # jamais une météo périmée
    assert "19 degrés" in mem.context_for("tu te souviens de la météo à Nice que tu m'as donnée hier ?")
    assert "Léa" in mem.context_for("Que sais-tu de Léa ?")                         # ce que l'utilisateur a dit


def test_context_skips_turns_already_in_history(mem):
    mem.add_turn("desk", "ma sœur Claire habite à Lyon", "Noté.")
    assert mem.context_for("Claire habite où ?") == ""
    db.x("UPDATE conversations SET ts=ts-86400")
    assert "Claire" in mem.context_for("Claire habite où ?")


def test_hybrid_fake_embedder_and_down_fallback(mem, isolated):
    (mem.notes_dir / "Process" / "Vélo.md").write_text("# Vélo\n\nSortie vélo le dimanche matin.\n", encoding="utf-8")
    isolated["cfg"]["memory"]["hybrid"] = True
    m = jmemory.Memory(embed=fake_embed)
    m.wait()
    assert len(m.vectors.vecs) == len(list(m.index.docs()))
    calls = []
    m.vectors.embed_docs = lambda ts: calls.append(len(ts)) or fake_embed(ts)
    m.reload()
    m.vectors.embed_docs = lambda ts: calls.append(len(ts)) or fake_embed(ts)
    m.wait()
    assert calls == []                                                              # cache en base : rien n'est ré-encodé
    assert "Sortie vélo" in m.context_for("bicyclette dominicale")                  # aucun mot commun : trouvé par le sens
    assert [q for q in OFF_TOPIC if m.context_for(q)] == []

    def down(ts: list[str]) -> list[list[float]]:
        raise OSError("connexion refusée")
    m.vectors.embed_query, m.vectors.qcache = down, {}
    t0 = time.time()
    assert "Sauvegardes" in m.context_for("À quelle heure sont faites les sauvegardes ?")
    assert time.time() - t0 < 1.5 and not m.vectors.available()


# ─────────── recherche, rappel, oubli ───────────
def test_search_shape(mem):
    mem.remember("j'habite à Nice")
    r = mem.search("Camille congés")
    assert r and r[0]["kind"] == "note" and r[0]["title"] == "Camille Design" and isinstance(r[0]["id"], int)
    assert set(r[0]) >= {"id", "title", "text", "kind", "score", "path"}
    f = mem.search("habite Nice")
    assert f[0]["kind"] == "fact" and f[0]["id"].startswith("fact:")
    assert mem.search("président des États-Unis") == []


def test_recall_conversations_dated(mem):
    turn(at(1, 10), "mon stage chez Amadeus commence en janvier", "Très bien.")
    turn(at(1, 11), "le stage sera à Sophia Antipolis", "Noté.")
    turn(at(3), "je pense changer de stage pour la finance", "Pourquoi pas.")
    turn(at(0, 0) + 60, "parlons du stage encore", "Volontiers.")
    turn(at(1, 12), "quel temps fait-il à Nice ?", "Beau.")
    mem.reload()
    r = mem.recall_conversations("qu'est-ce que je t'ai dit hier sur le stage ?")
    assert [x["user"] for x in r] == ["mon stage chez Amadeus commence en janvier", "le stage sera à Sophia Antipolis"]
    assert set(r[0]) == {"ts", "user", "assistant"}
    week = [x["user"] for x in mem.recall_conversations("stage finance", days=7)]
    assert "je pense changer de stage pour la finance" in week and "quel temps fait-il à Nice ?" not in week
    assert "je pense changer de stage pour la finance" not in [x["user"] for x in mem.recall_conversations("stage finance", days=2)]
    assert [x["user"] for x in mem.recall_conversations("de quoi a-t-on parlé avant-hier ?")] == []
    assert len(mem.recall_conversations("de quoi a-t-on parlé hier ?")) == 3


def test_forget_reversible(mem):
    mem.remember("j'aime le jazz")
    mem.remember("j'habite à Nice")
    cap = mem.write_note("Code du portail", "Le code du portail est 4521")
    turn(at(2), "j'aime le jazz manouche", "Noté.")
    mem.reload()
    r = mem.forget("oublie que j'aime le jazz")
    assert r["ok"] and "fait : L'utilisateur aime le jazz" in r["removed"] and any(x.startswith("échange du") for x in r["removed"])
    assert db.one("SELECT status FROM facts WHERE text LIKE '%jazz%'")["status"] == "forgotten"     # gardé en base
    assert "jazz" not in mem.profile_text() and mem.context_for("jazz manouche") == ""
    assert db.one("SELECT count(*) c FROM conversations WHERE content LIKE '%jazz%'")["c"] == 1
    r2 = mem.forget("le code du portail")
    assert r2["removed"] == [f"note : {cap['path']}"]
    assert not (mem.notes_dir / cap["path"]).exists() and list((mem.notes_dir / ".corbeille").glob("*Code du portail.md"))
    assert "4521" not in mem.context_for("code du portail")
    assert mem.forget("Camille Design")["ok"] is False                             # une note de l'utilisateur n'est jamais touchée
    assert (mem.notes_dir / "Équipe" / "Camille Design.md").exists()
    assert mem.forget("rien du tout de connu") == {"ok": False, "removed": []}
    assert mem.remember("j'aime le jazz")["ok"] and "jazz" in mem.profile_text()   # réapprendre : explicite seulement


def test_notes_read_write_graph(mem):
    w = mem.write_note("Idée cadeau", "Offrir un vinyle de jazz à Léa")
    assert w["ok"] and w["path"] == "captures/Idée cadeau.md"
    assert mem.write_note("Idée cadeau", "autre")["path"] == "captures/Idée cadeau 2.md"        # jamais d'écrasement
    assert mem.read_note("idee cadeau")["text"].endswith("Offrir un vinyle de jazz à Léa\n")
    assert mem.read_note("Équipe/Camille Design.md")["title"] == "Camille Design"
    with pytest.raises(LookupError):
        mem.read_note("inexistante")
    g = mem.graph()
    assert len(g["nodes"]) == len(mem.nodes) and g["links"]
    assert all(not k.startswith("_") for n in g["nodes"] for k in n) and {"id", "label", "group", "excerpt", "path"} <= set(g["nodes"][0])
    assert g["nodes"][-1]["path"].startswith(("captures/", "Mémoire/"))
    (mem.notes_dir / "Process" / "Nouvelle.md").write_text("# Nouvelle\n\nAstreinte le dimanche.\n", encoding="utf-8")
    assert any(n["label"] == "Nouvelle" for n in mem.graph()["nodes"])                # modifiée à la main : relue


def test_tick_journal_once_per_day(mem):
    for h in (9, 10, 11):
        turn(at(1, h), f"on prépare l'examen de finance numéro {h}", "Très bien.")
    mem.llm.reply = "# Journal\n\n## Sujets\n- Révision de l'examen de finance\n\n## Décisions\n- aucune\n\n## À faire\n- rien"
    mem.tick()
    day = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    p = mem.notes_dir / "Journal" / f"{day}.md"
    assert p.read_text(encoding="utf-8").startswith(f"# Journal du {day}\n\n## Sujets")
    assert len(mem.llm.calls) == 1 and "examen de finance numéro 9" in mem.llm.calls[0]["messages"][1]["content"]
    mem.tick()
    assert len(mem.llm.calls) == 1
    assert "Révision de l'examen" in mem.context_for("qu'est-ce qu'on a fait hier ?")
    assert "Révision" not in mem.context_for("examen de finance")                   # journal : seulement si on parle du passé


def test_tick_journal_failure_retried(mem):
    for h in (9, 10, 11):
        turn(at(1, h), f"réunion de travail sur le mémoire {h}", "Bien.")

    def boom(messages: list[dict[str, Any]]) -> str:
        raise RuntimeError("quota")
    mem.llm.reply = boom
    mem.tick()
    day = datetime.date.today() - datetime.timedelta(days=1)
    assert db.kv_get(f"memory.journal:{day}") is None and not (mem.notes_dir / "Journal" / f"{day}.md").exists()


def test_local_search_under_150ms(mem):
    words = "client projet facture budget réunion design serveur sauvegarde contrat devis stage examen voyage sport".split()
    d = mem.notes_dir / "Masse"
    d.mkdir()
    for i in range(400):
        body = " ".join(words[(i * 7 + j) % len(words)] + str(j % 13) for j in range(120))
        (d / f"Note {i}.md").write_text(f"# Note {i}\n\n{body}\n", encoding="utf-8")
    for i in range(600):
        turn(time.time() - 86400 * (i % 30) - 3600 * 13, f"je parle du {words[i % len(words)]} numéro {i}", "D'accord.")
    mem.reload()
    t0 = time.perf_counter()
    for q in ["Quand Camille est-elle en congés ?", "budget du projet client", "sauvegarde serveur", "rien à voir"]:
        mem.context_for(q)
        mem.search(q)
    assert (time.perf_counter() - t0) / 8 < 0.15


def test_get_singleton(mem):
    assert jmemory.get() is jmemory.get()
