"""Duel entre deux joueurs : une vue par joueur, sans rien de caché de l'autre."""

import random
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

import app as service  # noqa: E402
from solver import messages as M  # noqa: E402
from solver.duel import etat_du_duel  # noqa: E402
from solver.ocg import (  # noqa: E402
    LOCATION_DECK, LOCATION_EXTRA, LOCATION_GRAVE, LOCATION_HAND, LOCATION_OVERLAY, LOCATION_REMOVED, LOCATION_SZONE, VENDOR,
)
from solver.simulateur import MAX_TOURS, MULTIPLES, Adversaire, Choix, PartieSimulee, journaliser, simuler  # noqa: E402

STRATOS, LIQUID, POLY, SHADOW_MIST, BLAZEMAN, MALICIOUS, MASK_CHANGE, NEOS, HONEST_NEOS = (
    40044918, 59392529, 24094653, 50720316, 63060238, 9411399, 21143940, 89943723, 14124483)
SUNRISE, DARK_LAW, LINKURIBOH = 22908820, 58481572, 41999284
FLORE, DRAGON_BLANC, MAGICIEN_SOMBRE, SERVITEUR, POT, TYPHON = 14558127, 89631139, 46986414, 32274490, 55144522, 5318639
HEROS = (STRATOS, LIQUID, POLY, SHADOW_MIST, BLAZEMAN, MALICIOUS, LIQUID, SHADOW_MIST, POLY, MASK_CHANGE, NEOS, HONEST_NEOS)
EXTRA_HEROS = (DARK_LAW, LINKURIBOH, SUNRISE)
DECK_ADVERSE = (FLORE, DRAGON_BLANC, MAGICIEN_SOMBRE, SERVITEUR, SERVITEUR, SERVITEUR, MAGICIEN_SOMBRE, DRAGON_BLANC)

MOTEUR_DISPONIBLE = (VENDOR / "cdb" / "cards.cdb").is_file() and any(VENDOR.glob("libocgcore.*"))
moteur_requis = pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")


@pytest.fixture(scope="module")
def engine():
    from solver.ocg import Engine
    return Engine()


def partie(main_adverse=(SERVITEUR,), main=(STRATOS, LIQUID, POLY), deck=HEROS, extra=EXTRA_HEROS, deck_adverse=DECK_ADVERSE,
           extra_adverse=(), graine=1) -> PartieSimulee:
    return PartieSimulee(deck=deck, extra=extra, main=main, graine=graine, tours=MAX_TOURS,
                         adversaire=Adversaire(deck_adverse, extra_adverse, main_adverse))


def decision(etat: dict) -> dict:
    return etat["etapes"][-1]["vues"][etat["serveur"]["joueur"]]["decision"]


def trouver(etat: dict, action: str, code: int | None = None, **criteres) -> Choix | None:
    """Choix de l'option voulue dans la vue du joueur qui doit répondre."""
    for option in decision(etat)["options"]:
        lieu = option.get("emplacement") or {}
        if option["action"] == action and code in (None, option.get("code")) and all(
                lieu.get(cle) == valeur for cle, valeur in criteres.items()):
            return Choix((option["index"],))
    return None


def suite_de_vues(etats: list[dict], joueur: int) -> list[dict]:
    """Ce que voit un joueur, dans l'ordre, sans les répétitions : la même vue lue deux fois ne lui apprend rien."""
    vues = []
    for etat in etats:
        for etape in etat["etapes"]:
            vue = etape["vues"][joueur]
            precedente = vues[-1] if vues else None
            if precedente and not vue["evenements"] and {**vue, "evenements": precedente["evenements"]} == precedente:
                continue
            vues.append(vue)
    return vues


def jouer(engine, partie: PartieSimulee, coups: list[tuple]) -> list[dict]:
    """Joue les coups (joueur, action, code, critères) dans l'ordre ; toute autre réponse proposée est passée."""
    choix, etats = [], [etat_du_duel(engine, partie, [])]

    def repondre(reponse: Choix | None):
        assert reponse, f"Coup impossible : {decision(etats[-1])}"
        choix.append(reponse)
        etats.append(etat_du_duel(engine, partie, choix))

    for joueur, action, code, criteres in coups:
        while etats[-1]["serveur"]["joueur"] != joueur or not trouver(etats[-1], action, code, **criteres):
            repondre(trouver(etats[-1], "passer"))
        repondre(trouver(etats[-1], action, code, **criteres))
    while etats[-1]["statut"] == "decision" and trouver(etats[-1], "passer"):
        repondre(trouver(etats[-1], "passer"))
    return etats


# Stratos cherche Shadow Mist à son arrivée.
RECHERCHE = [(0, "invocation-normale", STRATOS, {}), (0, "zone", None, {"sequence": 2}), (0, "oui", None, {}),
             (0, "option", None, {}), (0, "carte", SHADOW_MIST, {})]


def evenements(etats: list[dict], joueur: int, type_: str) -> list[dict]:
    return [e for etat in etats for etape in etat["etapes"] for e in etape["vues"][joueur]["evenements"] if e["type"] == type_]


@moteur_requis
def test_deux_mains_adverses_differentes_donnent_la_meme_vue(engine):
    # Flore de Cendres peut répondre à la recherche de Stratos, Dragon Blanc aux Yeux Bleus jamais.
    avec, sans = (jouer(engine, partie(main), RECHERCHE) for main in ((FLORE, SERVITEUR), (DRAGON_BLANC, SERVITEUR)))

    assert len(avec) > len(sans), "la main avec Flore doit avoir une vraie fenêtre de réponse"
    assert suite_de_vues(avec, 0) == suite_de_vues(sans, 0)


@moteur_requis
def test_une_carte_revelee_est_montree_aux_deux(engine):
    etats = jouer(engine, partie(), [*RECHERCHE, (0, "fin-de-tour", None, {})])

    arrivee = evenements(etats, 1, "deplacement")[-1]
    assert (arrivee["code"], arrivee["vers"]) == (0, {"controleur": 0, "zone": "main"})
    [revelation] = evenements(etats, 1, "revelation")
    assert [carte["code"] for carte in revelation["cartes"]] == [SHADOW_MIST]
    assert evenements(etats, 0, "revelation")[0]["cartes"][0]["code"] == SHADOW_MIST
    # La main qu'il voit ensuite reste en dos, et une pioche ne donne que son nombre.
    assert {carte["code"] for carte in etats[-1]["etapes"][-1]["vues"][1]["plateau"]["joueurs"][0]["main"]} == {0}
    assert evenements(etats, 0, "pioche")[-1] == {"type": "pioche", "joueur": 1, "nombre": 1}
    assert len(evenements(etats, 1, "pioche")[-1]["codes"]) == 1


@moteur_requis
def test_les_options_cachent_les_cartes_posees_de_l_autre(engine):
    etats = jouer(engine, partie(deck=(TYPHON, *HEROS), main=(TYPHON, LIQUID), deck_adverse=(POT, *DECK_ADVERSE),
                                 main_adverse=(POT, SERVITEUR)), [
        (0, "fin-de-tour", None, {}), (1, "poser-magie-piege", POT, {}), (1, "zone", None, {"sequence": 1}),
        (1, "fin-de-tour", None, {}), (0, "activation", TYPHON, {}), (0, "zone", None, {"sequence": 0})])

    etat = etats[-1]
    [option] = decision(etat)["options"]
    assert option == {"index": 0, "action": "carte", "code": 0,
                      "emplacement": {"controleur": 1, "zone": "magie-piege", "sequence": 1}}
    # L'empreinte tient compte du code : elle trahirait la carte, l'arbitre seul la reçoit.
    assert etat["serveur"]["empreinte"] and "empreinte" not in decision(etat)


@moteur_requis
def test_une_fenetre_de_reponse_vide_est_signalee_au_serveur_seul(engine):
    [etat] = [e for e in jouer(engine, partie(main_adverse=(DRAGON_BLANC,)), RECHERCHE[:4]) if len(e["etapes"]) > 1][-1:]

    vide, suite = etat["etapes"]
    assert (vide["fenetreVide"], vide["joueur"]) == (True, 1)
    assert "fenetreVide" not in suite
    # Les deux joueurs voient l'effet en attente de résolution ; rien ne leur dit pourquoi.
    for vue in vide["vues"]:
        assert set(vue) == {"tour", "phase", "plateau", "evenements", "attente"}
        assert [maillon["code"] for maillon in vue["plateau"]["chaine"]] == [STRATOS]
    assert suite["vues"][1]["evenements"][0] == {"type": "resolution", "maillon": 1}


@moteur_requis
def test_le_serveur_sait_quand_un_joueur_peut_repondre_a_l_autre(engine):
    etats = jouer(engine, partie(main_adverse=(FLORE,)), RECHERCHE)

    # Le backend donne à cette réponse les mêmes secondes hors chrono qu'à une fenêtre vide.
    [reponse] = [etat for etat in etats if etat["serveur"].get("joueur") == 1 and trouver(etat, "activation", FLORE)][:1]
    assert reponse["serveur"]["reponse"] is True
    assert etats[0]["serveur"]["reponse"] is False


# --- Duels au hasard : aucune carte jamais montrée n'apparaît chez l'autre ----------------

def decks_au_hasard(tirage: random.Random) -> list[tuple[tuple[int, ...], tuple[int, ...]]]:
    """Deux decks de cartes uniques, sans carte commune : un code lu dans une vue dit à qui est la carte."""
    base = sqlite3.connect(VENDOR / "cdb" / "cards.cdb")

    def codes(filtre: str, nombre: int) -> list[int]:
        lignes = [code for (code,) in base.execute(f"SELECT id FROM datas WHERE alias = 0 AND id > 1000000 AND {filtre} ORDER BY id")]
        return tirage.sample(lignes, nombre)

    hors_deck = "type & (0x40 | 0x80 | 0x2000 | 0x4000 | 0x800000 | 0x4000000) = 0"
    monstres = codes(f"type & 0x21 = 0x21 AND {hors_deck} AND level & 0xff <= 4", 48)
    autres = codes(f"type & 6 AND {hors_deck}", 36)
    extra = codes("type & 0x2800000", 20)
    return [(tuple(monstres[i::2] + autres[i::2]), tuple(extra[i::2])) for i in (0, 1)]


def choix_au_hasard(attendue: dict, tirage: random.Random) -> Choix:
    if attendue["type"] == "annonce-carte":
        return Choix(valeur=DRAGON_BLANC)
    options = range(len(attendue["options"]))
    nombre = tirage.randint(attendue["min"], min(attendue["max"], len(options))) if attendue["type"] in MULTIPLES else 1
    return Choix(tuple(tirage.sample(options, nombre)))


def duel_au_hasard(engine, graine: int, longueur: int) -> tuple[PartieSimulee, list[Choix], list[dict]]:
    tirage = random.Random(graine)
    (deck, extra), (deck_adverse, extra_adverse) = decks_au_hasard(tirage)
    p = partie(deck=deck, extra=extra, main=deck[:5], deck_adverse=deck_adverse, extra_adverse=extra_adverse,
               main_adverse=deck_adverse[:5], graine=graine)
    choix, etats, refus = [], [etat_du_duel(engine, p, [])], 0
    while etats[-1]["statut"] == "decision" and len(choix) < longueur and refus < 50:
        essai = [*choix, choix_au_hasard(decision(etats[-1]), tirage)]
        etat = etat_du_duel(engine, p, essai)
        if etat["statut"] == "invalide":
            refus += 1
            continue
        choix, refus = essai, 0
        etats.append(etat)
    return p, choix, etats


def nombres(valeur) -> set[int]:
    """Tous les nombres d'une vue, quel que soit le champ : un code y est reconnu même là où on ne l'attend pas."""
    if isinstance(valeur, dict):
        valeur = list(valeur.values())
    if isinstance(valeur, list):
        return set().union(*map(nombres, valeur))
    return {valeur} if isinstance(valeur, int) else set()


def cartes_montrees(engine, partie: PartieSimulee, choix: list[Choix], lecteur: int) -> dict[int, int]:
    """Code → premier choix après lequel ce joueur a pu voir la carte, lu dans le journal brut du moteur."""
    montrees: dict[int, int] = {}
    for appliques, message in journaliser(engine, partie, choix).evenements:
        for carte in getattr(message, "cartes", []):
            loc = carte.loc
            recto = loc.position & 5 and not loc.location & (LOCATION_HAND | LOCATION_DECK)
            if (loc.controleur == lecteur or recto or loc.location & (LOCATION_GRAVE | LOCATION_OVERLAY)
                    or message.type in (M.MSG_CHAINING, M.MSG_CONFIRM_DECKTOP, M.MSG_CONFIRM_EXTRATOP)
                    or (message.type == M.MSG_CONFIRM_CARDS and message.joueur == lecteur)):
                montrees.setdefault(carte.code, appliques)
    return montrees


@moteur_requis
@pytest.mark.parametrize("graine", range(1, 5))
def test_la_vue_ne_contient_aucune_carte_cachee_de_l_autre(engine, graine):
    p, choix, etats = duel_au_hasard(engine, graine, 150)
    decks = ({*p.deck, *p.extra}, {*p.adversaire.deck, *p.adversaire.extra})
    for lecteur in (0, 1):
        montrees = cartes_montrees(engine, p, choix, lecteur)
        noms = {engine.base.nom(code): code for code in decks[1 - lecteur]}
        for numero, etat in enumerate(etats):
            jamais_vues = {code for code in decks[1 - lecteur] if montrees.get(code, len(choix) + 1) > numero}
            for etape in etat["etapes"]:
                vue = etape["vues"][lecteur]
                question = vue.get("decision", {}).get("texte", "")
                fuites = jamais_vues & {*nombres(vue), *(code for nom, code in noms.items() if f'"{nom}"' in question)}
                assert not fuites, f"après {numero} choix, le joueur {lecteur} voit {fuites} : {vue}"


# --- Route -------------------------------------------------------------------------------

JETON = {"X-Solver-Token": "secret"}
HEROS_CONTRE_CREATURES = {
    "joueurs": [{"deck": [*HEROS], "extra": [*EXTRA_HEROS], "main": [STRATOS, LIQUID]},
                {"deck": [*DECK_ADVERSE], "main": [SERVITEUR]}],
    "graine": "18446744073709551615"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(service, "TOKEN", "secret")
    return TestClient(service.app)


def test_le_duel_exige_le_jeton_et_borne_ses_entrees(client, monkeypatch):
    def statut(champs: dict = {}, jeton: dict = JETON) -> int:
        return client.post("/duel/etat", json={**HEROS_CONTRE_CREATURES, **champs}, headers=jeton).status_code

    camp = HEROS_CONTRE_CREATURES["joueurs"][0]
    assert statut(jeton={"X-Solver-Token": "faux"}) == 401
    assert statut({"joueurs": [camp]}) == 422
    assert statut({"joueurs": [camp, {"deck": [], "main": []}]}) == 422
    assert statut({"joueurs": [camp, {"deck": [STRATOS] * 61, "main": [STRATOS]}]}) == 422
    assert statut({"graine": "18446744073709551616"}) == 422
    assert statut({"choix": [{"indices": [0]}] * (service.MAX_CHOIX_DUEL + 1)}) == 422
    assert statut({"joueurs": [camp, {"deck": [SERVITEUR], "main": [STRATOS]}]}) == 400
    monkeypatch.setattr(service, "TOKEN", "")
    assert statut() == 503


@moteur_requis
def test_la_route_rend_une_vue_par_joueur_sans_journaliser_les_cartes(client, caplog):
    caplog.set_level("INFO", logger="combo-solver")
    reponse = client.post("/duel/etat", json=HEROS_CONTRE_CREATURES, headers=JETON).json()

    assert (reponse["statut"], reponse["serveur"]["joueur"], reponse["serveur"]["choixAppliques"]) == ("decision", 0, 0)
    hote, invite = reponse["etapes"][-1]["vues"]
    assert "decision" in hote and invite["attente"] is True
    assert reponse["versions"]["service"]
    assert "Duel" in caplog.text and str(STRATOS) not in caplog.text
