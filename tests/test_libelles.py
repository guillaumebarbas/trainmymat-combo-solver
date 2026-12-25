"""Libellés d'effets : un script qui en ajoute ou en renumérote un ne change pas la partie enregistrée avant lui."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from solver.ocg import VENDOR, Engine, ScriptLibrary  # noqa: E402
from solver.simulateur import Choix, PartieSimulee, simuler  # noqa: E402

MOTEUR_DISPONIBLE = (VENDOR / "cdb" / "cards.cdb").is_file() and any(VENDOR.glob("libocgcore.*"))
pytestmark = pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")

CARTE, AUTRE_CARTE, NEOS = 40044918, 59392529, 89943723


def effet(libelle: int | None, *mains: int) -> str:
    """Effet « piochez 1 carte » activable de la main, sans limite, quand elle compte l'un de ces nombres de cartes."""
    description = "" if libelle is None else f"e:SetDescription(aux.Stringid(id,{libelle}))"
    condition = " or ".join(f"n=={n}" for n in mains)
    return f"""
    do
        local e=Effect.CreateEffect(c)
        {description}
        e:SetType(EFFECT_TYPE_IGNITION)
        e:SetRange(LOCATION_HAND)
        e:SetCondition(function(e,tp) local n=Duel.GetFieldGroupCount(tp,LOCATION_HAND,0) return {condition} end)
        e:SetOperation(function(e,tp) Duel.Draw(tp,1,REASON_EFFECT) end)
        c:RegisterEffect(e)
    end"""


class Scripts(ScriptLibrary):
    """Scripts du moteur, sauf ceux des cartes données, réduits aux effets de `effet`."""

    def __init__(self, cartes: dict[int, list[str]]):
        super().__init__()
        self._cache = {f"c{code}.lua": f"local s,id=GetID()\nfunction s.initial_effect(c){''.join(effets)}\nend\n".encode()
                       for code, effets in cartes.items()}


def moteur(*effets: str, autre: list[str] | None = None) -> Engine:
    return Engine(scripts=Scripts({CARTE: list(effets), AUTRE_CARTE: autre or []}))


def partie(*main: int) -> PartieSimulee:
    return PartieSimulee(deck=(*main, *(NEOS,) * 10), extra=(), main=main, graine=1)


def enregistrer(engine: Engine, jouee: PartieSimulee, rangs: list[int], debut: list[Choix] | None = None) -> list[Choix]:
    """Active à chaque décision l'effet du rang donné, comme l'enregistre l'application : avec l'empreinte."""
    choix = list(debut or [])
    for rang in rangs:
        decision = simuler(engine, jouee, choix)["decision"]
        activations = [o["index"] for o in decision["options"] if o["action"] == "activation"]
        choix.append(Choix((activations[rang],), empreinte=decision["empreinte"]))
    return choix


def rejouer(engine: Engine, jouee: PartieSimulee, choix: list[Choix]) -> tuple[str, int, int]:
    etat = simuler(engine, jouee, choix)
    return etat["statut"], etat["choixAppliques"], sum(e["type"] == "pioche" for e in etat["evenements"])


def test_un_libelle_ajoute_a_un_effet_ne_fait_pas_diverger_la_partie():
    # Cas de Witchcrafter Holiday, décembre 2026 : l'effet sans libellé reçoit le premier, l'autre passe au suivant.
    avant = moteur(effet(None, 1, 2), effet(0, 1, 2))
    choix = enregistrer(avant, partie(CARTE), [0, 1])

    apres = moteur(effet(0, 1, 2), effet(1, 1, 2))

    assert rejouer(apres, partie(CARTE), choix) == rejouer(avant, partie(CARTE), choix)
    assert rejouer(apres, partie(CARTE), choix)[:2] == ("decision", 2)


def test_des_libelles_renumerotes_restent_reconnus_a_chaque_decision():
    avant = moteur(effet(0, 1, 2, 3), effet(1, 2, 3))
    choix = enregistrer(avant, partie(CARTE), [0, 1, 0])

    apres = moteur(effet(1, 1, 2, 3), effet(2, 2, 3))

    assert rejouer(apres, partie(CARTE), choix) == ("decision", 3, 3)


def test_un_effet_en_moins_fait_toujours_diverger_la_partie():
    choix = enregistrer(moteur(effet(0, 1, 2), effet(1, 1, 2)), partie(CARTE), [0, 1])

    apres = moteur(effet(0, 1, 2), effet(1, 1))

    assert rejouer(apres, partie(CARTE), choix)[:2] == ("divergent", 1)


def test_deux_effets_echanges_font_diverger_la_partie():
    # Même rang, autre effet : rejouer le choix activerait celui que l'auteur n'a pas pris.
    choix = enregistrer(moteur(effet(0, 1), effet(1, 1)), partie(CARTE), [0])

    apres = moteur(effet(1, 1), effet(0, 1))

    assert rejouer(apres, partie(CARTE), choix)[:2] == ("divergent", 0)


def test_un_libelle_ne_peut_pas_avoir_eu_deux_anciens_numeros():
    # Première décision : l'effet 0 est resté l'effet 0. La seconde n'est donc pas le même effet renuméroté.
    choix = enregistrer(moteur(effet(0, 1), effet(1, 2)), partie(CARTE), [0, 0])

    apres = moteur(effet(0, 1, 2))

    assert rejouer(apres, partie(CARTE), choix)[:2] == ("divergent", 1)


def test_une_partie_reconnue_se_poursuit_avec_les_libelles_actuels():
    avant, apres = moteur(effet(None, 1, 2, 3)), moteur(effet(0, 1, 2, 3))
    debut = enregistrer(avant, partie(CARTE), [0])

    choix = enregistrer(apres, partie(CARTE), [0, 0], debut)

    assert rejouer(apres, partie(CARTE), choix) == ("decision", 3, 3)


def test_une_autre_carte_garde_ses_libelles():
    avant = moteur(effet(None, 2, 3), autre=[effet(0, 2, 3)])
    choix = enregistrer(avant, partie(CARTE, AUTRE_CARTE), [0, 1])

    apres = moteur(effet(0, 2, 3), autre=[effet(0, 2, 3)])

    assert rejouer(apres, partie(CARTE, AUTRE_CARTE), choix) == ("decision", 2, 2)
