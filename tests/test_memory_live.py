"""Mémoire avec les vrais embeddings locaux (Ollama + bge-m3) : pertinence sur les notes fixtures. Lancer avec -m live."""
from __future__ import annotations

import shutil
import urllib.request

import pytest

from jarvis import memory as jmemory

from tests.test_memory import FIXTURES, LEX, OFF_TOPIC

# Paraphrases sans mot commun avec la note attendue : seule la recherche par le sens peut les trouver.
PARA = [
    ("Qui nous rapporte le plus d'argent ?", ["Client Atelier Lumière"]),
    ("Quelqu'un nous doit des sous en retard ?", ["Relances Impayés", "Client Boulangerie Dupont"]),
    ("Combien de temps peut-on tenir avec l'argent en banque ?", ["Trésorerie"]),
    ("Quel revenu vise-t-on sur l'année ?", ["Budget Annuel"]),
    ("Est-ce que nos données sont copiées régulièrement ?", ["Sauvegardes"]),
    ("Comment se passe une vente, de la première prise de contact à la livraison ?", ["Pipeline Commercial"]),
    ("Qui s'occupe de l'esthétique et de l'interface ?", ["Camille Design"]),
    ("Qui appeler si le serveur tombe le week-end ?", ["Yanis Développement", "Support Client"]),
    ("Pourquoi deux clients ont-ils eu la même chambre ?", ["Incident Double Réservation"]),
    ("Quand la nouvelle vitrine web du client principal sera-t-elle prête ?", ["Projet Refonte Site"]),
    ("Quels sont nos buts pour les trois prochains mois ?", ["Objectifs Trimestre"]),
    ("Nos rivaux sont-ils moins chers ?", ["Veille Concurrents"]),
    ("Comment gagner du temps sur la paperasse de facturation ?", ["Idée Automatisation Factures"]),
    ("Avec qui pourrait-on s'associer pour avoir plus de clients ?", ["Idée Partenariat Agence"]),
    ("En combien de temps répond-on aux clients qui écrivent ?", ["Support Client"]),
    ("Quel est le délai de paiement habituel ?", ["Facturation", "Client Boulangerie Dupont"]),
    ("Qu'est-ce qu'on envoie chaque mois par mail aux abonnés ?", ["Idée Newsletter"]),
    ("Le logiciel de commande en ligne du boulanger fonctionne-t-il ?", ["Projet Module Commande", "Client Boulangerie Dupont"]),
    ("Combien de jours faudra-t-il pour vérifier la sécurité chez l'avocat ?", ["Projet Audit Sécurité", "Client Cabinet Moreau"]),
    ("Quelle marge bénéficiaire vise-t-on ?", ["Budget Annuel"]),
    ("Quel acompte demande-t-on avant de commencer ?", ["Devis Type"]),
]


@pytest.mark.live
def test_hybrid_bge_m3_relevance(isolated, monkeypatch):
    try:
        urllib.request.urlopen("http://localhost:11434/api/tags", timeout=2).read()
    except OSError:
        pytest.skip("Ollama absent")
    shutil.copytree(FIXTURES / "notes", isolated["notes"], dirs_exist_ok=True)
    monkeypatch.setattr("jarvis.paths.ROOT", isolated["tmp"])
    m = jmemory.Memory()
    m.wait(300)
    assert len(m.vectors.vecs) == len(list(m.index.docs()))
    found = {q: any(e in m.context_for(q) for e in expect) for q, expect in LEX + PARA}
    assert all(found[q] for q, _ in LEX)
    assert sum(found[q] for q, _ in PARA) >= 0.7 * len(PARA), [q for q, _ in PARA if not found[q]]
    assert [q for q in OFF_TOPIC if m.context_for(q)] == []
