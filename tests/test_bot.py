"""Bot du mode vs Bot : il ne voit que ce qu'un joueur verrait, joue son tour et répond pendant celui de l'autre camp."""

import json
import os
import random
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from multiprocessing import get_context
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from outils import mesurer_bot  # noqa: E402
from solver.bot.apprentissage import ELEVE, apprendre  # noqa: E402
from solver.bot.arene import duel_de_bots  # noqa: E402
from solver.bot.niveaux import NIVEAUX, Niveau, prevoir, reflechir  # noqa: E402
from solver.bot.combat import attaque_mortelle  # noqa: E402
from solver.bot.evaluation import noter  # noqa: E402
from solver.bot.lignes import Ligne, traduire  # noqa: E402
from solver.bot.position import CoupPrevu, Deroulement, position_du_bot  # noqa: E402
from solver.bot.processus import PRIORITE, ceder_le_processeur  # noqa: E402
from solver.bot.recherche import Apports, Effort, choisir, coup_simple, coups_du_bot, retenue  # noqa: E402
from solver.bot.savoir import ACTIONS_MAX, Savoir  # noqa: E402
from solver.bot.tri import Combo, trier  # noqa: E402
from solver.ocg import (  # noqa: E402
    LOCATION_DECK, LOCATION_HAND, LOCATION_MZONE, LOCATION_SZONE, POS_FACEDOWN_DEFENSE, POS_FACEUP_ATTACK, VENDOR)
from solver.simulateur import Adversaire, CarteTerrain, Choix, PartieSimulee, Terrain, simuler  # noqa: E402

STRATOS, LIQUID, POLY, SHADOW_MIST, BLAZEMAN, MALICIOUS, MASK_CHANGE, NEOS, HONEST_NEOS = (
    40044918, 59392529, 24094653, 50720316, 63060238, 9411399, 21143940, 89943723, 14124483)
SUNRISE, DARK_LAW, LINKURIBOH, GOBELIN, MARSHMALLON = 22908820, 58481572, 41999284, 70368879, 31305911
ASH, VEILER, NIBIRU, OGRE, TYPHON, IMPERM, AVERTISSEMENT, FORCE_MIROIR = (
    14558127, 97268402, 27204311, 59438930, 5318639, 10045474, 84749824, 44095762)
BARONNE, LITTLE_KNIGHT, FUWALOS = 84815190, 29301450, 42141493
SHATRANGA, REXTERM, UTOPIA_ECLAIR, FUSEE, FRAGRANCE = 42410161, 92798873, 56832966, 79850798, 58921041
TOUR_GUIDE, SANGAN, MO_YE, GARDIEN = 10802915, 26202165, 20001443, 91152256
ONE_FOR_ONE, DOMINUS_PURGE, SKILL_DRAIN = 2295440, 97045737, 82732705
OFFRANDES, DANDYLION, METAION = 19230407, 15341821, 74530899  # Offerings to the Doomed détruit un monstre au choix
LIOS, PONT_EVOLUTIF, BRANDED_OPENING, ALUBER, IRON_HANS, IRON_KNIGHT = (
    15171722, 93504463, 36637374, 62962630, 41916534, 73405179)

HEROS = (STRATOS, LIQUID, POLY, SHADOW_MIST, BLAZEMAN, MALICIOUS, LIQUID, SHADOW_MIST, POLY, MASK_CHANGE, HONEST_NEOS,
         MALICIOUS, BLAZEMAN, MASK_CHANGE, STRATOS)
EXTRA = (DARK_LAW, LINKURIBOH, SUNRISE)
# Cartes de la méta que le bot imagine chez l'autre camp : des monstres, des magies, des pièges et des cartes d'Extra Deck.
RESERVE = (ASH, VEILER, NIBIRU, OGRE, TYPHON, IMPERM, AVERTISSEMENT, FORCE_MIROIR, LINKURIBOH, SUNRISE)

TOUS_LES_APPORTS = Apports(interruptions=8, savoir=1, reponses=0.5, ensemble=3)
# Savoir du deck HERO : invoquer Stratos, chercher Liquid Soldier avec son effet, ne pas finir le tour trop tôt.
APPRIS = Savoir.lire([[0, "invocation-normale", STRATOS, 0, 3], [STRATOS, "carte", LIQUID, 0, 3], [0, "fin-de-tour", 0, 0, -2]])

MOTEUR_DISPONIBLE = (VENDOR / "cdb" / "cards.cdb").is_file() and any(VENDOR.glob("libocgcore.*"))
pytestmark = pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")


@pytest.fixture(scope="module")
def engine():
    from solver.ocg import Engine
    return Engine()


def partie(joueur: tuple[int, ...], bot: tuple[int, ...], graine: int = 3, bot_commence: bool = False) -> PartieSimulee:
    """Duel entre la main d'une personne et celle du bot, chacune complétée par le même genre de deck HERO."""
    camps = [(joueur + HEROS, joueur), (bot + HEROS, bot)]
    (deck, main), (autre_deck, autre_main) = reversed(camps) if bot_commence else camps
    return PartieSimulee(deck=deck, extra=EXTRA, main=main, graine=graine, tours=99,
                         adversaire=Adversaire(autre_deck, EXTRA, autre_main))


def jusqu_a(engine, duel: PartieSimulee, arret, poses: int = 9) -> list[Choix]:
    """Coups d'une partie où chacun pose ses cartes puis finit son tour, jusqu'à la décision que `arret` reconnaît."""
    choix: list[Choix] = []
    while True:
        etat = simuler(engine, duel, choix)
        decision = etat["decision"]
        if arret(etat, decision):
            return choix
        actions = [option["action"] for option in decision["options"]]
        preferees = ["passer", "fin-de-tour"]
        if decision["joueur"] == 0 and poses:
            preferees = ["poser-magie-piege", "poser-monstre", *preferees]
        prefere = next((action for action in preferees if action in actions), actions[0])
        poses -= prefere.startswith("poser")
        choix.append(Choix((actions.index(prefere),)))


def au_tour_du_bot(etat: dict, decision: dict) -> bool:
    return etat["plateau"]["tour"] == 2 and decision["type"] == "commande"


def suite_du_bot(engine, duel: PartieSimulee, choix: list[Choix], camp: int, essais: int = 60) -> list[CoupPrevu]:
    """Coup du bot, tous apports actifs, et suite prévue : plus parlants qu'un seul coup si une carte cachée pèse sur la
    recherche."""
    with position_du_bot(engine, duel, choix, camp, RESERVE) as position:
        return choisir(position, Effort(secondes=60, essais=essais), random.Random(7), TOUS_LES_APPORTS, APPRIS)


@pytest.mark.parametrize("cachees", [
    ((TYPHON, AVERTISSEMENT, MARSHMALLON, VEILER, OGRE), (TYPHON, FORCE_MIROIR, NIBIRU, LIQUID, NEOS)),
    ((POLY, IMPERM, STRATOS, STRATOS, MALICIOUS), (MASK_CHANGE, AVERTISSEMENT, BLAZEMAN, OGRE, ASH)),
])
def test_le_bot_ne_voit_ni_la_main_ni_les_cartes_posees_adverses(engine, cachees):
    """Pendant son tour : deux cartes posées et un monstre face cachée en face, puis deux cartes en main."""
    coups = []
    for main in cachees:
        duel = partie(main, (STRATOS, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS))
        coups.append(suite_du_bot(engine, duel, jusqu_a(engine, duel, au_tour_du_bot), camp=1))

    assert coups[0] == coups[1]


def test_le_bot_repond_sans_voir_la_main_adverse(engine):
    """Pendant le tour adverse : l'effet de Stratos se déclenche, Ash Blossom peut l'arrêter."""
    coups = []
    for reste in ((POLY, MASK_CHANGE, LIQUID, NEOS), (TYPHON, IMPERM, NIBIRU, VEILER)):
        duel = partie((STRATOS, *reste), (ASH, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS))
        choix = fenetre_de_reponse(engine, duel)
        coups.append(suite_du_bot(engine, duel, choix, camp=1))

    assert coups[0] == coups[1]


def test_le_bot_ne_voit_pas_l_ordre_des_decks(engine):
    """Upstart Goblin fait piocher : la carte piochée ne peut pas peser sur la suite prévue."""
    main = (STRATOS, LIQUID, POLY, GOBELIN, HONEST_NEOS)
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), main, bot_commence=True)
    autre_ordre = replace(duel, deck=duel.deck[::-1], adversaire=replace(duel.adversaire, deck=duel.adversaire.deck[::-1]))

    assert suite_du_bot(engine, duel, [], camp=0) == suite_du_bot(engine, autre_ordre, [], camp=0)


def test_une_recherche_dans_le_deck_ne_montre_pas_son_ordre(engine):
    """Les cartes proposées par une recherche suivent l'ordre du deck dans le moteur : le bot les voit rangées par carte."""
    main = (STRATOS, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS)
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), main, bot_commence=True)
    vues = []
    for deck in (duel.deck, duel.deck[::-1]):
        ce_duel = replace(duel, deck=deck)
        choix: list[Choix] = []
        while (decision := simuler(engine, ce_duel, choix)["decision"])["type"] != "cartes":
            voulus = [o["index"] for o in decision["options"]
                      if o["action"] == "passer" or (o["code"], o["action"]) == (STRATOS, "invocation-normale")]
            choix.append(Choix((voulus[0] if voulus else 0,)))
        with position_du_bot(engine, ce_duel, choix, 0, RESERVE) as position:
            vues.append(position.decision.options)

    assert vues[0] == vues[1] and len(vues[0]) > 1


INVOQUER = ("invocation-normale", "zone", "oui")


def carte_tenue(engine, jouee: int, tenue: int, actions: tuple[str, ...],
                adverse: int = TYPHON) -> tuple[PartieSimulee, list[Choix]]:
    """Partie du bot arrêtée pendant l'effet de `jouee`, qui a pris `tenue` dans le deck sans l'en avoir encore sortie."""
    duel = partie((adverse,) * 5, (jouee, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS), bot_commence=True)
    duel, choix = replace(duel, deck=duel.deck + (tenue,) * 2), []
    for action in actions:
        options = [o for o in simuler(engine, duel, choix)["decision"]["options"] if o["action"] == action]
        choix.append(Choix((next((o["index"] for o in options if o.get("code") in (jouee, tenue)), options[0]["index"]),)))
    return duel, choix


@pytest.mark.parametrize(("jouee", "tenue", "actions", "decision"), [
    pytest.param(LIOS, PONT_EVOLUTIF, (*INVOQUER, "carte"), "zone", id="piege-pose"),
    pytest.param(TOUR_GUIDE, SANGAN, (*INVOQUER, "carte"), "zone", id="monstre-invoque"),
    pytest.param(TOUR_GUIDE, SANGAN, (*INVOQUER, "carte", "zone"), "position", id="position-du-monstre"),
    pytest.param(IRON_HANS, IRON_KNIGHT, INVOQUER, "zone", id="carte-imposee"),
    pytest.param(BRANDED_OPENING, ALUBER, ("activation", "zone", "carte", "carte"), "option", id="main-ou-terrain"),
])
def test_la_carte_qu_un_effet_sort_du_deck_est_la_meme_dans_chaque_essai(engine, jouee, tenue, actions, decision):
    """Elle est encore dans le deck quand le bot choisit où elle va : la changer fausse l'essai, ou arrête le moteur."""
    duel, choix = carte_tenue(engine, jouee, tenue, actions)
    with position_du_bot(engine, duel, choix, 0, RESERVE) as position:
        def finir_l_effet(essai: Deroulement) -> list[int]:
            suivante = position.decision
            while suivante is not None and suivante.type not in ("commande", "chaine"):
                essai.repondre(suivante, range(max(1, suivante.min)))
                suivante = essai.suivante()
            return [code for zone in (LOCATION_HAND, LOCATION_MZONE, LOCATION_SZONE) for code, _ in essai.duel.cartes(0, zone)]

        assert position.decision.type == decision
        arrivees = [position.essayer(finir_l_effet, graine, 20) for graine in range(12)]

    assert all(arrivee and tenue in arrivee for arrivee in arrivees)


def test_une_carte_tenue_par_un_effet_ne_montre_rien_de_cache(engine):
    """La carte choisie garde sa place : la main adverse ne pèse pas sur la suite, et les autres cartes du deck se mélangent."""
    suites = []
    for adverse in (TYPHON, NEOS):
        duel, choix = carte_tenue(engine, TOUR_GUIDE, SANGAN, (*INVOQUER, "carte"), adverse)
        suites.append(suite_du_bot(engine, duel, choix, camp=0))
    with position_du_bot(engine, duel, choix, 0, RESERVE) as position:
        def reste_du_deck(essai: Deroulement) -> tuple[int, ...]:
            return tuple(code for code, _ in essai.duel.cartes(0, LOCATION_DECK) if code != SANGAN)

        decks = [position.essayer(reste_du_deck, graine) for graine in range(6)]

    assert suites[0] == suites[1]
    assert len(set(decks)) > 1 and len({tuple(sorted(deck)) for deck in decks}) == 1


def test_les_cartes_visibles_restent_en_place(engine):
    main = (TYPHON, AVERTISSEMENT, ASH, VEILER, OGRE)
    duel = partie(main, (STRATOS, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS))
    choix = jusqu_a(engine, duel, au_tour_du_bot)
    with position_du_bot(engine, duel, choix, 1, RESERVE) as position:
        vue = position.vue()
        tirages = [position.essayer(lire_l_essai, graine) for graine in range(6)]

    # Le bot sait combien de cartes sont cachées, jamais lesquelles.
    assert len(vue[0][LOCATION_HAND]) == 2 and not any(code for code, _ in vue[0][LOCATION_HAND])
    assert [code for code, _ in vue[0][LOCATION_SZONE] if code] == []
    assert sorted(code for code, _ in vue[1][LOCATION_HAND]) != [0] * len(vue[1][LOCATION_HAND])
    for vue_de_l_essai, cachees, deck_du_bot in tirages:
        assert vue_de_l_essai == vue
        assert set(cachees) <= set(RESERVE)
    # Chaque essai imagine d'autres cartes, et le deck du bot garde les siennes, dans un autre ordre.
    assert len({tuple(cachees) for _, cachees, _ in tirages}) > 1
    assert len({tuple(deck) for *_, deck in tirages}) > 1 and len({tuple(sorted(deck)) for *_, deck in tirages}) == 1


def test_des_essais_menes_ensemble_donnent_ce_qu_ils_donnent_un_par_un(engine):
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), (STRATOS, LIQUID, POLY, GOBELIN, HONEST_NEOS), bot_commence=True)
    with position_du_bot(engine, duel, [], 0, RESERVE) as position:
        ensemble = [position.lancer(lire_l_essai, graine) for graine in range(3)]
        bloque = position.lancer(lambda _: time.sleep(60), 0)

        assert bloque.resultat(0.05) is None
        assert [enfant.resultat(20) for enfant in ensemble] == [position.essayer(lire_l_essai, graine) for graine in range(3)]


def test_le_bot_joue_son_tour_jusqu_au_bout(engine):
    """Chaque coup rendu est accepté par le simulateur, empreinte comprise, jusqu'à la fin de son premier tour."""
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), (STRATOS, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS), bot_commence=True)
    choix: list[Choix] = []
    suite: list[Choix] = []
    demandes = 0
    while (etat := simuler(engine, duel, choix))["plateau"]["tour"] == 1:
        decision = etat["decision"]
        assert "erreur" not in etat
        if decision["joueur"] == 1:  # la personne ne répond pas
            choix.append(Choix((next(o["index"] for o in decision["options"] if o["action"] == "passer"),)))
            continue
        if not suite or suite[0].empreinte != decision["empreinte"]:
            demandes += 1
            with position_du_bot(engine, duel, choix, 0, RESERVE) as position:
                suite = coups_du_bot(position, Effort(secondes=60, essais=80), random.Random(demandes))
            assert suite[0].empreinte == decision["empreinte"]
        choix.append(suite.pop(0))

    # La suite prévue sert tant que la partie la suit : le bot ne réfléchit pas à chaque clic.
    assert demandes < len(choix) / 4
    assert [monstre for monstre in etat["plateau"]["joueurs"][0]["monstres"] if monstre]


def fenetre_de_reponse(engine, duel: PartieSimulee) -> list[Choix]:
    """La personne invoque Stratos ; le bot, qui a Ash Blossom, peut répondre à son effet."""
    etat = simuler(engine, duel, [])
    invoquer = next(o["index"] for o in etat["decision"]["options"]
                    if (o["action"], o["code"]) == ("invocation-normale", STRATOS))
    choix = [Choix((invoquer,)), Choix((0,))]
    while (decision := simuler(engine, duel, choix)["decision"])["joueur"] == 0 or decision["type"] != "chaine":
        choix.append(Choix((0,)))
    return choix


@pytest.mark.parametrize("niveau", NIVEAUX)
def test_le_bot_repond_pendant_le_tour_adverse(engine, niveau):
    duel = partie((STRATOS, POLY, MASK_CHANGE, LIQUID, NEOS), (ASH, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS))
    choix = fenetre_de_reponse(engine, duel)

    reponse = reflechir(engine, duel, choix, 1, RESERVE, rapide(NIVEAUX[niveau]))

    assert len(reponse) == 1 and "erreur" not in simuler(engine, duel, choix + reponse)


STRATOS_ARRIVE, GOBELIN_PART, ONE_FOR_ONE_PART = (
    (0, "invocation-normale", STRATOS), (0, "activation", GOBELIN), (0, "activation", ONE_FOR_ONE))
QUI_REFLECHIT = ("normal", "difficile")


def duel_a_interrompre(*annulations: int, terrain: Terrain | None = None) -> PartieSimulee:
    """La personne a une carte clé (One for One : un monstre arrive du deck), un coup sans suite (Upstart Goblin) et Stratos."""
    duel = partie((STRATOS, ONE_FOR_ONE, GOBELIN, SANGAN, NEOS), (*annulations, HONEST_NEOS, NEOS))
    return replace(duel, deck=duel.deck + (VEILER, VEILER), terrain=terrain)


def fenetre_du_bot(engine, duel: PartieSimulee, *coups: tuple[int, str, int | None], arret=(1, "chaine")) -> list[Choix]:
    """Joue ces coups (camp, action, carte), chacun dès qu'il est permis, jusqu'à la décision suivante du bot, (camp, type).
    Entre-temps, chacun prend la première option."""
    choix, reste = [], list(coups)
    while True:
        decision = simuler(engine, duel, choix)["decision"]
        if not reste and (decision["joueur"], decision["type"]) == arret:
            return choix
        prevu = next((o["index"] for o in decision["options"]
                      if reste and (decision["joueur"], o["action"], o["code"]) == reste[0]), None)
        reste = reste if prevu is None else reste[1:]
        choix.append(Choix((prevu or 0,)))


def reponses(engine, duel: PartieSimulee, choix: list[Choix], niveau: str, essais: int = 40) -> Counter:
    """Ce que le bot répond en dix tirages : la carte qu'il active, ou « passer »."""
    donnees = Counter()
    with position_du_bot(engine, duel, choix, 1, RESERVE) as position:
        for graine in range(10):
            coup = choisir(position, Effort(secondes=60, essais=essais), random.Random(graine), NIVEAUX[niveau].apports)[0]
            action, code = position.decision.options[coup.indices[0]][:2]
            donnees[code or action] += 1
    return donnees


@pytest.mark.parametrize("niveau", QUI_REFLECHIT)
def test_le_bot_n_empile_pas_ses_handtraps(engine, niveau):
    """Ash Blossom arrête déjà l'effet de Stratos : les deux Effect Veiler restent en main. L'effet d'une autre carte peut
    de nouveau en recevoir une."""
    duel = duel_a_interrompre(ASH, VEILER, VEILER)
    choix = fenetre_du_bot(engine, duel, STRATOS_ARRIVE, (1, "activation", ASH))
    assert reponses(engine, duel, choix, niveau) == {"passer": 10}

    choix = fenetre_du_bot(engine, duel, STRATOS_ARRIVE, (1, "activation", VEILER), ONE_FOR_ONE_PART)
    assert reponses(engine, duel, choix, niveau) == {ASH: 10}


@pytest.mark.parametrize("niveau", QUI_REFLECHIT)
def test_le_bot_annule_la_carte_cle(engine, niveau):
    duel = duel_a_interrompre(ASH, VEILER, VEILER)

    assert reponses(engine, duel, fenetre_du_bot(engine, duel, ONE_FOR_ONE_PART), niveau) == {ASH: 10}


@pytest.mark.parametrize("niveau", QUI_REFLECHIT)
def test_le_bot_garde_sa_handtrap_sur_une_carte_sans_suite(engine, niveau):
    """Même main, mais Upstart Goblin ne fait que piocher une carte : l'écart est mince, il se voit avec plus d'essais (un
    vrai coup en joue 200)."""
    duel = duel_a_interrompre(ASH, VEILER, VEILER)

    assert reponses(engine, duel, fenetre_du_bot(engine, duel, GOBELIN_PART), niveau, essais=150) == {"passer": 10}


@pytest.mark.parametrize("niveau", QUI_REFLECHIT)
def test_le_bot_ne_vise_pas_une_carte_deja_annulee(engine, niveau):
    """Skill Drain annule déjà la recherche de Stratos : Dominus Purge n'y ajouterait rien. Sans lui, elle est permise."""
    drain = Terrain(magies_pieges=(CarteTerrain(SKILL_DRAIN, 0),))
    for terrain, sans_effet in ((drain, True), (None, False)):
        duel = duel_a_interrompre(DOMINUS_PURGE, VEILER, VEILER, terrain=terrain)
        choix = fenetre_du_bot(engine, duel, STRATOS_ARRIVE)
        with position_du_bot(engine, duel, choix, 1, RESERVE) as position:
            assert DOMINUS_PURGE in {option[1] for option in position.decision.options}
            assert [maillon.sans_effet for maillon in position.chaine()] == [sans_effet]
        if sans_effet:
            assert reponses(engine, duel, choix, niveau) == {"passer": 10}


@pytest.mark.parametrize("niveau", QUI_REFLECHIT)
def test_la_reponse_du_bot_ne_depend_pas_de_ce_qui_est_cache(engine, niveau):
    """La main et le deck d'en face changent, la carte activée est la même : la réponse aussi, essai par essai."""
    donnees = []
    for reste in ((POLY, STRATOS, LIQUID, SANGAN), (TYPHON, IMPERM, NIBIRU, VEILER)):
        duel = partie((GOBELIN, *reste), (ASH, VEILER, VEILER, HONEST_NEOS, NEOS))
        with position_du_bot(engine, duel, fenetre_du_bot(engine, duel, GOBELIN_PART), 1, RESERVE) as position:
            donnees.append([choisir(position, Effort(secondes=60, essais=12), random.Random(graine), NIVEAUX[niveau].apports)
                            for graine in range(10)])

    assert donnees[0] == donnees[1]


def test_en_repondant_le_bot_ne_retire_pas_une_carte_qu_il_vient_de_choisir(engine):
    """S:P Little Knight bannit deux monstres, choisis un par un : revenir sur le premier ferait tourner le bot en rond."""
    duel = PartieSimulee(deck=HEROS, extra=EXTRA, main=HEROS[:5], graine=3, tours=99, adversaire=Adversaire(HEROS),
                         terrain=Terrain(monstres=(CarteTerrain(LITTLE_KNIGHT, 0), CarteTerrain(NEOS, 1))))
    choix = []
    for action in ("invocation-normale", "zone", "oui", "option", "activation", "carte"):
        choix.append(Choix((next(o["index"] for o in simuler(engine, duel, choix)["decision"]["options"] if o["action"] == action),)))
    actions = set()
    with position_du_bot(engine, duel, choix, 1, RESERVE) as position:
        assert "retirer" in {option[0] for option in position.decision.options}
        for graine in range(40):
            coup = choisir(position, Effort(secondes=60, essais=6), random.Random(graine), TOUS_LES_APPORTS)[0]
            actions.add(position.decision.options[coup.indices[0]][0])

    assert actions == {"carte"}


@pytest.mark.parametrize("niveau", NIVEAUX)
def test_le_bot_joue_un_deck_hors_liste_jusqu_a_la_fin(engine, niveau):
    """Un deck choisi par le joueur : aucun savoir, et des cartes que la réserve de la méta ne connaît pas."""
    assert not set(HEROS) <= set(RESERVE)
    duel = partie((ASH, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS), (STRATOS, POLY, ASH, LIQUID, NEOS), graine=7)

    bilan = duel_de_bots(engine, duel, (rapide(NIVEAUX["facile"]), rapide(NIVEAUX[niveau])), RESERVE)

    assert bilan.gagnant in (0, 1)
    assert bilan.refus == 0


def test_un_duel_bot_contre_bot_a_un_gagnant(engine):
    duel = partie((STRATOS, POLY, ASH, LIQUID, NEOS), (ASH, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS))
    bilan = duel_de_bots(engine, duel, (rapide(NIVEAUX["difficile"]), rapide(NIVEAUX["facile"])), RESERVE)

    assert bilan.gagnant in (0, 1)
    assert bilan.refus == 0


@pytest.mark.parametrize("niveau", NIVEAUX)
@pytest.mark.parametrize("tour_du_bot", [True, False])
def test_chaque_niveau_respecte_son_budget(engine, niveau, tour_du_bot):
    """Horloge simulée où chaque lecture coûte un dixième de seconde : la recherche s'arrête et rend un coup permis."""
    lectures = iter(range(10_000))
    maintenant = 0.0

    def horloge() -> float:
        nonlocal maintenant
        maintenant = next(lectures) / 10
        return maintenant

    duel = partie((STRATOS, POLY, MASK_CHANGE, LIQUID, NEOS), (ASH, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS))
    choix = [] if tour_du_bot else fenetre_de_reponse(engine, duel)
    camp = 0 if tour_du_bot else 1

    coups = reflechir(engine, duel, choix, camp, RESERVE, NIVEAUX[niveau], APPRIS, horloge=horloge)

    assert coups and "erreur" not in simuler(engine, duel, choix + coups[:1])
    assert maintenant <= 5


@pytest.mark.parametrize("tour_du_bot", [True, False])
def test_une_echeance_deja_passee_rend_un_coup_permis(engine, tour_du_bot):
    duel = partie((STRATOS, POLY, MASK_CHANGE, LIQUID, NEOS), (ASH, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS))
    choix = [] if tour_du_bot else fenetre_de_reponse(engine, duel)
    debut = time.monotonic()

    coups = reflechir(engine, duel, choix, 0 if tour_du_bot else 1, RESERVE, NIVEAUX["difficile"], echeance=debut)

    assert coups and "erreur" not in simuler(engine, duel, choix + coups[:1])
    assert time.monotonic() - debut < 1


def test_une_reflexion_ne_prend_que_le_processeur_libre():
    """Sous Linux, une partie qui se réveille reprend aussitôt son cœur ; ailleurs, la priorité basse suffit au développement."""
    with ProcessPoolExecutor(1, get_context("spawn"), initializer=ceder_le_processeur) as processus:
        assert processus.submit(os.nice, 0).result(20) == os.nice(0) + PRIORITE
        if hasattr(os, "SCHED_IDLE"):
            assert processus.submit(os.sched_getscheduler, 0).result(20) == os.SCHED_IDLE


def terrain(engine, *cartes: tuple[int, int, int, int], camp: int = 0) -> Deroulement:
    """Terrain posé à la main, vu par `camp` : (camp, carte, zone, position) pour chaque carte."""
    duel, rangs = engine.creer_duel(), Counter()
    for joueur, code, zone, position in cartes:
        duel.ajouter_carte(code, joueur, zone, rangs[joueur, zone], position)
        rangs[joueur, zone] += 1
    return Deroulement(duel, camp)


@pytest.mark.parametrize(("qui_interrompt", "sans_reponse", "zone", "position"), [
    (BARONNE, SUNRISE, LOCATION_MZONE, POS_FACEUP_ATTACK),
    (AVERTISSEMENT, TYPHON, LOCATION_SZONE, POS_FACEDOWN_DEFENSE),
    (ASH, STRATOS, LOCATION_HAND, POS_FACEDOWN_DEFENSE),
])
def test_a_cartes_egales_le_terrain_qui_interrompt_est_prefere(engine, qui_interrompt, sans_reponse, zone, position):
    """Un effet rapide qui annule compte là où il se joue : sur le terrain, posé ou depuis la main."""
    def note(code: int, points: float) -> float:
        return noter(terrain(engine, (0, code, zone, position)), points)

    assert note(qui_interrompt, 5) > note(sans_reponse, 5)
    assert note(qui_interrompt, 0) == note(sans_reponse, 0)


def test_une_carte_posee_adverse_ne_change_pas_la_note(engine):
    """Le moteur en connaît le numéro, pas le bot : sous un dos ou en main, une interruption ne se devine pas."""
    for zone, interruption, autre in ((LOCATION_SZONE, AVERTISSEMENT, TYPHON), (LOCATION_HAND, ASH, STRATOS)):
        notes = [noter(terrain(engine, (1, code, zone, POS_FACEDOWN_DEFENSE)), 5) for code in (interruption, autre)]
        assert notes[0] == notes[1]
    assert (noter(terrain(engine, (1, BARONNE, LOCATION_MZONE, POS_FACEUP_ATTACK)), 5)
            < noter(terrain(engine, (1, SUNRISE, LOCATION_MZONE, POS_FACEUP_ATTACK)), 5))


def test_une_interruption_gardee_ne_vaut_rien_a_la_fin_du_tour_adverse(engine):
    """Elle sert pendant ce tour : la garder ne doit pas passer pour un gain."""
    notes = []
    for code in (ASH, STRATOS):
        essai = terrain(engine, (0, code, LOCATION_HAND, POS_FACEDOWN_DEFENSE))
        essai.tour = 1  # le tour du bot commence
        notes.append(noter(essai, 5))

    assert notes[0] == notes[1]


def valeur_du_verrou(engine, *carte: int) -> float:
    """Ce que les verrous ajoutent à la note d'un terrain d'une carte : (camp, carte, zone, position)."""
    pose = terrain(engine, carte)
    return noter(pose, verrou=5) - noter(pose)


@pytest.mark.parametrize(("limite", "sans_effet", "zone"), [
    (SHATRANGA, LITTLE_KNIGHT, LOCATION_SZONE),
    (REXTERM, SUNRISE, LOCATION_MZONE),
])
def test_a_cartes_egales_le_terrain_qui_limite_les_effets_adverses_est_prefere(engine, limite, sans_effet, zone):
    """Shatranga borne les effets de monstre adverses en Magie Continue ; Rexterm en interdit depuis le terrain."""
    def note(code: int, points: float) -> float:
        return noter(terrain(engine, (0, code, zone, POS_FACEUP_ATTACK)), verrou=points)

    assert note(limite, 5) > note(sans_effet, 5)
    assert note(limite, 0) == note(sans_effet, 0)
    assert {nom for nom, niveau in NIVEAUX.items() if niveau.apports.verrous} == {"normal", "difficile"}


@pytest.mark.parametrize(("code", "zone", "position"), [
    pytest.param(SHATRANGA, LOCATION_MZONE, POS_FACEUP_ATTACK, id="hors-de-sa-zone"),
    pytest.param(FRAGRANCE, LOCATION_SZONE, POS_FACEDOWN_DEFENSE, id="posee"),
    pytest.param(UTOPIA_ECLAIR, LOCATION_MZONE, POS_FACEUP_ATTACK, id="pendant-son-combat-seulement"),
    pytest.param(FUSEE, LOCATION_MZONE, POS_FACEUP_ATTACK, id="contre-son-propre-camp"),
])
def test_un_verrou_ne_compte_que_dans_sa_zone_et_contre_l_autre_camp(engine, code, zone, position):
    assert [valeur_du_verrou(engine, camp, code, zone, position) for camp in (0, 1)] == [0, 0]


def test_un_verrou_adverse_coute_et_un_verrou_partage_vaut_moins(engine):
    """Anti-Spell Fragrance limite les deux camps, Shatranga l'autre camp seul."""
    adverse, partage, sien = (valeur_du_verrou(engine, camp, code, LOCATION_SZONE, POS_FACEUP_ATTACK)
                              for camp, code in ((1, SHATRANGA), (0, FRAGRANCE), (0, SHATRANGA)))

    assert adverse < 0 < partage < sien


def test_apprendre_rend_des_preferences_relues_dans_un_autre_processus(engine):
    """Le savoir voyage en JSON entre le back et le moteur : il ne dépend ni du processus ni du duel où il est né."""
    savoir, duels = apprendre(engine, HEROS, EXTRA, RESERVE, secondes=0.01, eleve=rapide(ELEVE))
    appris = json.loads(json.dumps(savoir.ecrire()))
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), (STRATOS, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS), bot_commence=True)

    ici = _coup_appris(duel, appris)
    with ProcessPoolExecutor(1, get_context("spawn")) as processus:
        ailleurs = processus.submit(_coup_appris, duel, appris).result(60)

    assert duels == 1 and 0 < len(appris) <= ACTIONS_MAX
    assert ici == ailleurs and "erreur" not in simuler(engine, duel, ici)


def test_reapprendre_un_deck_part_de_ce_qui_en_etait_su(engine):
    """Quand le bot change, quelques minutes de duels ne valent pas ce qu'il savait déjà : il le corrige, sans repartir de zéro."""
    su = [[0, "attaque", STRATOS, 0, 2.5], [STRATOS, "poser-monstre", LIQUID, 0, -1.2]]
    avant = Savoir.lire(su)

    inchange, duels = apprendre(engine, HEROS, EXTRA, RESERVE, secondes=0, su=avant)
    enrichi, _ = apprendre(engine, HEROS, EXTRA, RESERVE, secondes=0.01, eleve=rapide(ELEVE), su=avant)

    assert (inchange.ecrire(), duels) == (su, 0)
    assert len(enrichi.ecrire()) > len(su) and avant.ecrire() == su


def _coup_appris(duel: PartieSimulee, appris: list) -> list[Choix]:
    from solver.ocg import Engine
    niveau = replace(rapide(NIVEAUX["difficile"]), apports=TOUS_LES_APPORTS)
    return reflechir(Engine(), duel, [], 0, RESERVE, niveau, Savoir.lire(appris))


def test_un_tour_appris_donne_plus_de_chances_a_ses_actions(engine):
    """Presque sans essai, le bot joue ce qu'il a appris : l'invocation de Stratos plutôt qu'une autre."""
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), (STRATOS, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS), bot_commence=True)
    savoir = Savoir.lire([[0, "invocation-normale", STRATOS, 0, 5]])
    premiers = []
    with position_du_bot(engine, duel, [], 0, RESERVE) as position:
        for graine in range(20):
            coup = choisir(position, Effort(secondes=60, essais=2), random.Random(graine), Apports(savoir=1), savoir)[0]
            premiers.append(position.decision.options[coup.indices[0]][:2])

    assert premiers.count(("invocation-normale", STRATOS)) > 15


HANDTRAPS = (ASH, VEILER, OGRE, FUWALOS)  # Fuwalos n'annule rien : elle se joue de la main, cela suffit


def debut_du_tour(engine, duel: PartieSimulee, tour: int = 1) -> list[Choix]:
    """Coups d'une partie où personne ne joue rien, jusqu'à la première phase de ce tour."""
    return jusqu_a(engine, duel, lambda etat, decision: etat["plateau"]["tour"] == tour and decision["type"] == "commande", poses=0)


def poses_de_monstre(engine, duel: PartieSimulee, choix: list[Choix], camp: int, niveau: Niveau) -> Counter[int]:
    """Handtraps que le bot pose d'emblée, en 20 essais, quand il a appris à les poser."""
    savoir = Savoir.lire([[0, "poser-monstre", code, 0, 5] for code in HANDTRAPS])
    posees = Counter()
    with position_du_bot(engine, duel, choix, camp, RESERVE) as position:
        assert {("poser-monstre", code) for code in HANDTRAPS} <= {option[:2] for option in position.decision.options}
        for graine in range(20):
            coup = prevoir(position, replace(rapide(niveau), reponses_ratees=0), random.Random(graine), savoir)[0]
            action, code = position.decision.options[coup.indices[0]][:2]
            posees[code] += action == "poser-monstre" and code in HANDTRAPS
    return +posees


@pytest.mark.parametrize("niveau", [*NIVEAUX.values(), ELEVE], ids=lambda niveau: niveau.nom)
def test_au_premier_tour_le_bot_ne_pose_aucune_handtrap(engine, niveau):
    """Posée, elle ne sert plus pendant le tour adverse : elle reste en main, même si le bot avait appris à la poser."""
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), HANDTRAPS, bot_commence=True)

    assert poses_de_monstre(engine, duel, debut_du_tour(engine, duel), 0, niveau) == {}


@pytest.mark.parametrize("interruption", [0, 8])
@pytest.mark.parametrize("code", [ASH, OGRE, FUWALOS])
def test_une_handtrap_gardee_vaut_plus_en_main_que_sur_le_terrain(engine, code, interruption):
    """Même avec un second exemplaire en main, dont l'interruption compte déjà."""
    def note(zone: int, garder: bool) -> float:
        position = POS_FACEDOWN_DEFENSE if zone == LOCATION_HAND else POS_FACEUP_ATTACK
        cartes = (0, code, LOCATION_HAND, POS_FACEDOWN_DEFENSE), (0, code, zone, position)
        return noter(terrain(engine, *cartes), interruption, garder_handtraps=garder)

    assert note(LOCATION_HAND, True) > note(LOCATION_MZONE, True)
    assert note(LOCATION_HAND, False) < note(LOCATION_MZONE, False)


@pytest.mark.parametrize("code", [NIBIRU, STRATOS], ids=["s-invoque-depuis-la-main", "sans-effet-en-main"])
def test_un_autre_monstre_garde_sa_valeur_sur_le_terrain(engine, code):
    pose = terrain(engine, (0, code, LOCATION_MZONE, POS_FACEUP_ATTACK))

    assert noter(pose, 8, garder_handtraps=True) == noter(pose, 8)


def handtraps_invoquees(engine, main: tuple[int, ...], niveau: Niveau, tour: int = 1) -> Counter[int]:
    """Handtraps que le bot invoque d'emblée à ce tour du duel, en 10 essais. Il n'en pioche que d'autres."""
    duel = replace(partie((ASH, OGRE, POLY, TYPHON, IMPERM), main, bot_commence=True), deck=main * 8)
    patient = replace(niveau, tour=Effort(secondes=60, essais=40))
    with position_du_bot(engine, duel, debut_du_tour(engine, duel, tour), 0, RESERVE) as position:
        premiers = [prevoir(position, patient, random.Random(graine))[0].indices[0] for graine in range(10)]
        options = [position.decision.options[rang][:2] for rang in premiers]
    return Counter(code for action, code in options if action == "invocation-normale" and code in HANDTRAPS)


@pytest.mark.parametrize("niveau", [*NIVEAUX.values(), ELEVE], ids=lambda niveau: niveau.nom)
def test_au_premier_tour_le_bot_n_invoque_pas_une_handtrap_pour_rien(engine, niveau):
    assert handtraps_invoquees(engine, (ASH, OGRE), niveau) == {}


def test_au_premier_tour_une_handtrap_sert_encore_de_materiel(engine):
    """Effect Veiler devient Linkuriboh : une carte de l'extra deck contre une carte de la main."""
    assert handtraps_invoquees(engine, HANDTRAPS, NIVEAUX["difficile"]).keys() == {VEILER}


@pytest.mark.parametrize("niveau", [*NIVEAUX.values(), ELEVE], ids=lambda niveau: niveau.nom)
def test_apres_le_premier_tour_le_bot_ne_sort_pas_une_handtrap_pour_rien(engine, niveau):
    """Au tour 3, rien ne s'en sert ensuite et rien ne menace : posée ou invoquée, elle serait perdue."""
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), HANDTRAPS, bot_commence=True)

    assert poses_de_monstre(engine, duel, debut_du_tour(engine, duel, 3), 0, niveau) == {}
    assert handtraps_invoquees(engine, (ASH, OGRE), niveau, tour=3) == {}


@pytest.mark.parametrize("tour", [1, 3])
def test_un_bon_tour_ne_fait_pas_accepter_une_handtrap_perdue(engine, tour):
    """Presque tous ses essais en invoquent une, comme son savoir l'y pousse : le tour qu'il retient n'en laisse aucune."""
    duel = partie(MAIN_SANS_REPONSE, (POLY, HONEST_NEOS, LIQUID, FUWALOS, FUWALOS), bot_commence=True)

    assert not any(FUWALOS in terrain for terrain in terrains_malgre_son_savoir(engine, duel, tour, essais=40))


@pytest.mark.parametrize("tour", [1, 3])
def test_le_bot_garde_une_handtrap_que_tous_ses_essais_sortent(engine, tour):
    """Facile, quand tout le pousse à l'invoquer : il n'a pas vu en trois essais qu'il pouvait s'en passer, il le cherche alors."""
    duel = partie(MAIN_SANS_REPONSE, (POLY, HONEST_NEOS, LIQUID, FUWALOS, FUWALOS), bot_commence=True)
    facile = replace(NIVEAUX["facile"].apports, savoir=1)

    assert not any(FUWALOS in terrain for terrain in terrains_malgre_son_savoir(engine, duel, tour, essais=3, apports=facile))


@pytest.mark.parametrize("tour", [1, 3])
def test_un_tour_gagnant_ne_sort_pas_une_handtrap_pour_rien(engine, tour):
    """Sunrise (2500 ATK) suffit face à 1500 LP : même si ses 12 essais gagnent presque tous avec Mulcharmy Fuwalos, elle reste
    en main."""
    duel = replace(partie(MAIN_SANS_REPONSE, (POLY, HONEST_NEOS, LIQUID, FUWALOS, FUWALOS), bot_commence=True),
                   terrain=Terrain(lp=1500, cimetiere=(LIQUID,)))

    terrains = terrains_malgre_son_savoir(engine, duel, tour, essais=12)

    assert all(terrain - {FUWALOS} for terrain in terrains)
    assert not any(FUWALOS in terrain for terrain in terrains)


@pytest.mark.parametrize("niveau", ["normal", "difficile"])
def test_le_bot_voit_qu_il_gagne_en_attaquant_tout_de_suite(engine, niveau):
    """Shadow Mist (1000 ATK) est seul face à 1000 LP : même si son savoir préfère ses autres cartes, trois essais suffisent."""
    duel = replace(partie(MAIN_SANS_REPONSE, (POLY, HONEST_NEOS, LIQUID, SHADOW_MIST, FUWALOS), bot_commence=True),
                   terrain=Terrain(lp=1000, cimetiere=(LIQUID,)))
    savoir = Savoir.lire([[0, "phase-de-combat", 0, 0, -5], [0, "activation", POLY, 0, 5]])
    choix = invoquer(engine, duel, SHADOW_MIST)

    for alea in map(random.Random, range(10)):
        with position_du_bot(engine, duel, choix, 0, RESERVE) as position:
            suite = coups_du_bot(position, Effort(secondes=60, essais=4), alea, NIVEAUX[niveau].apports, savoir)
        assert simuler(engine, duel, choix + suite).get("decision") is None


def invoquer(engine, duel: PartieSimulee, code: int) -> list[Choix]:
    """Le bot invoque ce monstre d'emblée, puis reprend la main."""
    choix, invoque = [], False
    while True:
        decision = simuler(engine, duel, choix)["decision"]
        if invoque and decision["type"] == "commande":
            return choix
        voulue = [rang for rang, option in enumerate(decision["options"])
                  if (option["action"], option.get("code")) == ("invocation-normale", code)]
        choix.append(Choix((voulue[0] if voulue else 0,)))
        invoque = invoque or bool(voulue)


def terrains_malgre_son_savoir(engine, duel: PartieSimulee, tour: int, essais: int,
                               apports: Apports = NIVEAUX["normal"].apports) -> list[set[int]]:
    """Monstres du bot à la fin de ce tour, en dix tirages, quand il a appris à invoquer Mulcharmy Fuwalos."""
    terrains, savoir = [], Savoir.lire([[0, "invocation-normale", FUWALOS, 0, 5]])
    for alea in map(random.Random, range(10)):
        choix = debut_du_tour(engine, duel, tour)
        while tour_en_cours(simuler(engine, duel, choix), tour):
            with position_du_bot(engine, duel, choix, 0, RESERVE) as position:
                choix += coups_du_bot(position, Effort(secondes=60, essais=essais), alea, apports, savoir)
        terrains.append(monstres_du_bot(engine, duel, choix))
    return terrains


def tour_en_cours(etat, tour):
    """Le bot (joueur 0) a encore un choix à faire pendant ce tour ; le duel peut aussi s'y finir."""
    return bool(etat.get("decision")) and etat["plateau"]["tour"] == tour and etat["decision"]["joueur"] == 0


def test_apres_le_premier_tour_une_handtrap_sert_encore_de_materiel(engine):
    assert handtraps_invoquees(engine, HANDTRAPS, NIVEAUX["difficile"], tour=3).keys() == {VEILER}


@pytest.mark.parametrize("niveau", [*NIVEAUX.values(), ELEVE], ids=lambda niveau: niveau.nom)
@pytest.mark.parametrize(("attaquants", "actions"), [(5, {"poser-monstre"}), (4, {"fin-de-tour"})], ids=["mortelle", "supportable"])
def test_le_bot_sort_une_handtrap_pour_ne_pas_perdre(engine, niveau, attaquants, actions):
    """Terrain vide face à des Stratos (1800 ATK) : cinq le font perdre, quatre non."""
    en_face = Terrain(monstres=tuple(CarteTerrain(STRATOS, rang) for rang in range(attaquants)))
    duel = PartieSimulee(deck=(ASH, OGRE) * 8, extra=(), main=(ASH, OGRE), graine=3, tours=99,
                         adversaire=Adversaire(HEROS), terrain=en_face)
    patient = replace(niveau, tour=Effort(secondes=60, essais=40))
    with position_du_bot(engine, duel, [], 0, RESERVE) as position:
        coups = [prevoir(position, patient, random.Random(graine)) for graine in range(5)]
        # Entrer en combat sans monstre ne change rien : seule compte la dernière action avant la fin du tour.
        jouees = {position.decision.options[suite[0].indices[0]][0] for suite in coups} - {"phase-de-combat"}

    assert jouees == actions


@pytest.mark.parametrize("code", [STRATOS, SANGAN])
def test_apres_le_premier_tour_poser_un_monstre_reste_permis(engine, code):
    """Un monstre ordinaire peut protéger les points de vie du bot : seules les handtraps se retiennent."""
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), (code, *HANDTRAPS), bot_commence=True)
    with position_du_bot(engine, duel, debut_du_tour(engine, duel, 3), 0, RESERVE) as position:
        def tirees(essai: Deroulement) -> list[tuple]:
            retenues = retenue(position.decision, essai, Apports())
            return [option[:2] for rang, option in enumerate(position.decision.options) if retenues.get(rang) != 0]

        permises = position.essayer(tirees, 0)

    assert ("poser-monstre", code) in permises
    assert not {("poser-monstre", handtrap) for handtrap in HANDTRAPS} & set(permises)


def test_le_coup_de_secours_garde_les_handtraps(engine):
    """Sans temps de recherche et sans fin de tour possible, il joue une autre carte."""
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), (ASH, OGRE, FUWALOS, VEILER, STRATOS), bot_commence=True)
    with position_du_bot(engine, duel, debut_du_tour(engine, duel, 3), 0, RESERVE) as position:
        decision = position.decision
        jouables = [rang for rang, option in enumerate(decision.options) if option[0] in ("poser-monstre", "invocation-normale")]
        decision.rangs = [decision.rangs[rang] for rang in jouables]
        decision.options = tuple(decision.options[rang] for rang in jouables)
        coup = coup_simple(position)

    assert decision.options[coup.indices[0]][1] not in HANDTRAPS


def test_une_lecon_du_premier_tour_ne_compte_pas_les_poses_evitees(engine, monkeypatch):
    """Une action que le bot ne tire jamais n'est ni renforcée ni affaiblie par ce qu'il joue à la place."""
    monkeypatch.setattr("solver.bot.apprentissage.TOURS", 1)
    savoir, _ = apprendre(engine, HANDTRAPS * 8, EXTRA, RESERVE, secondes=0.01, eleve=rapide(ELEVE))

    assert not [ligne for ligne in savoir.ecrire() if ligne[1] == "poser-monstre"]


def test_un_tour_au_hasard_dure_plus_quand_finir_a_moins_de_chances(engine):
    """Un tour coupé trop tôt ne montre pas ce que le deck sait faire."""
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), (STRATOS, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS), bot_commence=True)

    def coups_joues(apports: Apports) -> int:
        with position_du_bot(engine, duel, [], 0, RESERVE) as position:
            return sum(len(choisir(position, Effort(secondes=60, essais=2), random.Random(graine), apports)) for graine in range(20))

    assert coups_joues(Apports(finir=0.05)) > coups_joues(Apports()) > coups_joues(Apports(finir=20))


def test_un_savoir_qui_ne_correspond_plus_est_ignore(engine):
    """Cartes absentes du deck, actions inconnues : le bot joue comme un deck non appris, sans erreur."""
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), (STRATOS, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS), bot_commence=True)
    perime = Savoir.lire([[1, "action-disparue", 2, 3, 5], [NIBIRU, "invocation-speciale", BARONNE, 0, -5]])
    niveau = replace(rapide(NIVEAUX["difficile"]), apports=TOUS_LES_APPORTS)
    for savoir in (perime, Savoir(), None):
        coups = reflechir(engine, duel, [], 0, RESERVE, niveau, savoir)
        assert coups and "erreur" not in simuler(engine, duel, coups)


def test_a_terrain_egal_la_suite_qui_resiste_est_preferee(engine):
    """Deux façons d'avoir deux monstres : l'un vient du deck, une réponse l'arrête ; l'autre est un jeton, rien ne l'arrête."""
    main = (TOUR_GUIDE, MO_YE, MO_YE)
    duel = PartieSimulee(deck=main + (SANGAN,) * 3 + (GARDIEN,) * 12, extra=(), main=main, graine=3, tours=99,
                         adversaire=Adversaire(HEROS, EXTRA, HEROS[:5]))
    reserve = (ASH, TYPHON, LINKURIBOH)  # seule réponse imaginable : Ash Blossom, contre une invocation depuis le deck

    def invoques(apports: Apports) -> set[int]:
        with position_du_bot(engine, duel, [], 0, reserve) as position:
            suites = [choisir(position, Effort(secondes=60, essais=100), random.Random(graine), apports) for graine in range(4)]
            return {position.decision.options[suite[0].indices[0]][1] for suite in suites}

    assert invoques(Apports()) == {TOUR_GUIDE, MO_YE}  # sans réponse, les deux se valent
    assert invoques(Apports(reponses=0.5)) == {MO_YE}


ATTAQUE = POS_FACEUP_ATTACK


@pytest.mark.parametrize(("en_face", "siens", "mortelle"), [
    pytest.param([STRATOS] * 4, [], False, id="7200-sur-8000"),
    pytest.param([STRATOS] * 5, [], True, id="9000-sur-8000"),
    pytest.param([STRATOS] * 5, [(SANGAN, POS_FACEDOWN_DEFENSE)], False, id="un-defenseur-retient-un-attaquant"),
    pytest.param([STRATOS] * 5, [(ASH, ATTAQUE)], True, id="en-attaque-il-laisse-passer-les-dommages"),
    pytest.param([STRATOS] * 5, [(SUNRISE, ATTAQUE)], False, id="aucun-ne-bat-le-defenseur"),
])
def test_l_attaque_visible_suffit_a_faire_perdre(engine, en_face, siens, mortelle):
    """Stratos a 1800 ATK, Ash Blossom 0, Sangan 600 DEF ; Sunrise résiste à tous."""
    pose = terrain(engine, *((1, code, LOCATION_MZONE, ATTAQUE) for code in en_face),
                   *((0, code, LOCATION_MZONE, position) for code, position in siens))
    cachee = terrain(engine, *((1, code, LOCATION_MZONE, POS_FACEDOWN_DEFENSE) for code in [SUNRISE] * 5))

    assert attaque_mortelle(pose, 0) == mortelle
    assert not attaque_mortelle(cachee, 0)


@pytest.mark.parametrize(("monstres_adverses", "visees"), [
    ((SUNRISE, SANGAN), {SANGAN}),
    ((SUNRISE,), set()),
])
def test_au_combat_le_bot_ne_vise_pas_un_monstre_plus_fort_que_le_sien(engine, monstres_adverses, visees):
    """Stratos (1800 ATK) et Liquid Soldier (1400) battent Sangan (1000) et perdent contre Sunrise (2500)."""
    terrain_adverse = Terrain(monstres=tuple(CarteTerrain(code, rang) for rang, code in enumerate(monstres_adverses)))
    duel = PartieSimulee(deck=(STRATOS, LIQUID, SHADOW_MIST) * 5, extra=(), main=(STRATOS, LIQUID), graine=3, tours=99,
                         adversaire=Adversaire(HEROS), terrain=terrain_adverse)
    attaquees = set()
    with position_du_bot(engine, duel, [], 0, RESERVE) as position:
        for graine in range(20):
            suite = choisir(position, Effort(secondes=60, essais=2), random.Random(graine), Apports(combat=1, finir=0.1))
            evenements = simuler(engine, duel, position.realiser(suite))["evenements"]
            attaquees |= {monstres_adverses[e["vers"]["sequence"]] for e in evenements if e["type"] == "attaque"}

    assert attaquees == visees


def face_a(engine, main: tuple[int, ...], *en_face: int) -> PartieSimulee:
    """Le bot commence, avec cette main ; ces monstres visibles sont déjà en face."""
    return PartieSimulee(deck=main + (LIQUID, SHADOW_MIST) * 6, extra=(), main=main, graine=3, tours=99, adversaire=Adversaire(HEROS),
                         terrain=Terrain(monstres=tuple(CarteTerrain(code, rang) for rang, code in enumerate(en_face))))


@pytest.mark.parametrize("niveau", QUI_REFLECHIT)
def test_le_bot_n_attaque_jamais_un_monstre_visible_plus_fort_pour_rien(engine, niveau):
    """Stratos (1800 ATK) n'a que Sunrise (2500) devant lui : même un seul essai au hasard n'y va pas."""
    duel = face_a(engine, (STRATOS, POLY), SUNRISE)
    apports = replace(NIVEAUX[niveau].apports, finir=0.01)
    with position_du_bot(engine, duel, [], 0, RESERVE) as position:
        for graine in range(20):
            suite = choisir(position, Effort(secondes=60, essais=1), random.Random(graine), apports)
            evenements = simuler(engine, duel, position.realiser(suite))["evenements"]
            assert "attaque" not in {evenement["type"] for evenement in evenements}


@pytest.mark.parametrize("niveau", QUI_REFLECHIT)
def test_le_bot_attaque_un_monstre_plus_fort_quand_il_y_gagne(engine, niveau):
    """Honest Neos, défaussée de la main pendant l'attaque, donne 2500 ATK à Stratos : Sunrise est battue."""
    duel = face_a(engine, (STRATOS, HONEST_NEOS), SUNRISE)
    with position_du_bot(engine, duel, [], 0, RESERVE) as position:
        suite = choisir(position, Effort(secondes=60, essais=600), random.Random(1), NIVEAUX[niveau].apports)
        plateau = simuler(engine, duel, position.realiser(suite))["plateau"]

    assert plateau["joueurs"][1]["cimetiere"] == [{"code": SUNRISE}]


def cibles_du_bot(engine, niveau: str, essais: int, *en_face: int) -> Counter:
    """Dandylion est sur le terrain du bot, qui vient de jouer Offerings to the Doomed : ce qu'il détruit en vingt tirages."""
    duel = face_a(engine, (DANDYLION, OFFRANDES), *en_face)
    choix, coups, cibles = [], [("invocation-normale", DANDYLION), ("activation", OFFRANDES)], Counter()
    while (decision := simuler(engine, duel, choix)["decision"])["type"] != "cartes":
        actions = [(option["action"], option["code"]) for option in decision["options"]]
        suivant = coups.pop(0) if coups and coups[0] in actions else ("passer", None)
        choix.append(Choix((actions.index(suivant) if suivant in actions else 0,)))
    with position_du_bot(engine, duel, choix, 0, RESERVE) as position:
        for graine in range(20):
            coup = choisir(position, Effort(secondes=60, essais=essais), random.Random(graine), NIVEAUX[niveau].apports)[0]
            cibles[position.decision.options[coup.indices[0]][1]] += 1
    return cibles


@pytest.mark.parametrize("niveau", QUI_REFLECHIT)
def test_le_bot_vise_la_carte_de_l_autre_plutot_que_la_sienne(engine, niveau):
    """Même avec deux essais, une destruction au choix part en face."""
    assert cibles_du_bot(engine, niveau, 2, STRATOS) == {STRATOS: 20}


@pytest.mark.parametrize("niveau", QUI_REFLECHIT)
def test_le_bot_detruit_sa_carte_quand_il_y_gagne(engine, niveau):
    """Rien ne détruit Metaion ; Dandylion détruite laisse deux Jetons. Autant d'essais que le bot en Normal."""
    assert cibles_du_bot(engine, niveau, 100, METAION) == {DANDYLION: 20}


# Ligne écrite pour ces tests, avec cette main : Dark Law et Sunrise restent sur le terrain.
MAIN_DE_LA_LIGNE = (SHADOW_MIST, MASK_CHANGE, POLY, HONEST_NEOS, NEOS)
LIGNE = (("invocation-normale", SHADOW_MIST), ("activation", MASK_CHANGE), ("carte", SHADOW_MIST), ("carte", DARK_LAW),
         ("oui", None), ("carte", STRATOS), ("activation", POLY), ("carte", SUNRISE), ("carte", STRATOS), ("carte", HONEST_NEOS),
         ("fin-de-tour", None))
MAIN_SANS_REPONSE = (NEOS, NEOS, POLY, POLY, NEOS)


def choix_de(engine, duel: PartieSimulee, joueur: int, *coups: tuple[str, int | None]) -> list[Choix]:
    """Partie enregistrée où ce joueur joue ces coups (action, carte), chacun dès qu'il est permis. Il passe sinon, ou prend la
    première option ; l'autre ne joue rien."""
    choix, reste = [], list(coups)
    while reste:
        decision = simuler(engine, duel, choix)["decision"]
        options = [(option["action"], option["code"]) for option in decision["options"]]
        sien = decision["joueur"] == joueur
        if sien and reste[0] in options:
            voulu = reste.pop(0)
        else:
            voulu = next((option for option in options if option[0] == "passer" or not sien and option[0] == "fin-de-tour"), options[0])
        choix.append(Choix((options.index(voulu),), empreinte=decision["empreinte"]))
    return choix


@pytest.mark.parametrize("en_premier", [True, False], ids=["en-premier", "en-second"])
def test_un_combo_se_traduit_en_actions(engine, en_premier):
    """Les actions de son auteur seulement, dans l'ordre, avec la carte qui les amène ; ni passer, ni finir son tour."""
    duel = partie(MAIN_SANS_REPONSE, MAIN_DE_LA_LIGNE, bot_commence=en_premier)
    auteur = 0 if en_premier else 1

    ligne = traduire(engine, duel, choix_de(engine, duel, auteur, *LIGNE), auteur)

    choisies = [(etape.carte, choisie.action, choisie.code) for etape in ligne.etapes for choisie in etape.choisies if choisie.code]
    assert [choisie for choisie in choisies if not choisie[1].startswith("position")] == [
        (SHADOW_MIST, "invocation-normale", SHADOW_MIST),
        (MASK_CHANGE, "activation", MASK_CHANGE), (MASK_CHANGE, "carte", SHADOW_MIST), (MASK_CHANGE, "carte", DARK_LAW),
        (SHADOW_MIST, "activation", SHADOW_MIST), (SHADOW_MIST, "carte", STRATOS),
        (POLY, "activation", POLY), (POLY, "carte", SUNRISE), (POLY, "carte", STRATOS), (POLY, "carte", HONEST_NEOS)]


@pytest.fixture(scope="module")
def ligne(engine):
    duel = partie(MAIN_SANS_REPONSE, MAIN_DE_LA_LIGNE, graine=11, bot_commence=True)
    return traduire(engine, duel, choix_de(engine, duel, 0, *LIGNE))


def monstres_du_bot(engine, duel: PartieSimulee, choix: list[Choix], camp: int = 0) -> set[int]:
    return {monstre["code"] for monstre in simuler(engine, duel, choix)["plateau"]["joueurs"][camp]["monstres"] if monstre}


def monstres_en_finissant(engine, duel: PartieSimulee, niveau: Niveau, *lignes: Ligne) -> set[int]:
    """Monstres du bot quand il finit le premier tour, en réfléchissant autant de fois qu'il le faut."""
    monstres: list[int] = []

    def suivre(deroulement, decision, coup):
        if decision.joueur == 0 and decision.options[coup.indices[0]][0] == "fin-de-tour":
            monstres.extend(code for code, _ in deroulement.duel.cartes(0, LOCATION_MZONE) if code)

    duel_de_bots(engine, duel, (niveau, niveau), RESERVE, tours=1, suivre=suivre, lignes=(lignes, ()))
    return set(monstres)


def terrains_du_bot(engine, duel: PartieSimulee, apports: Apports, essais: int, *lignes, depuis=()) -> list[set[int]]:
    """Monstres du bot quand il finit le premier tour, en cinq tirages, en réfléchissant autant de fois qu'il le faut.
    `depuis` : les choix déjà joués."""
    terrains = []
    for alea in map(random.Random, range(5)):
        choix = [*depuis]
        while tour_en_cours(simuler(engine, duel, choix), 1):
            with position_du_bot(engine, duel, choix, 0, RESERVE) as position:
                choix += coups_du_bot(position, Effort(secondes=60, essais=essais), alea, apports, lignes=lignes)
        terrains.append(monstres_du_bot(engine, duel, choix))
    return terrains


@pytest.mark.parametrize("niveau", QUI_REFLECHIT)
def test_le_bot_suit_une_ligne_connue(engine, ligne, niveau):
    """Dès ses deux premiers essais, avec un autre tirage et une main dans un autre ordre : il finit sur le terrain de la
    ligne. Sans elle, non."""
    duel, apports = partie(MAIN_SANS_REPONSE, MAIN_DE_LA_LIGNE[::-1], bot_commence=True), NIVEAUX[niveau].apports

    assert all(terrain >= {DARK_LAW, SUNRISE} for terrain in terrains_du_bot(engine, duel, apports, 2, ligne))
    assert not any(terrain >= {DARK_LAW, SUNRISE} for terrain in terrains_du_bot(engine, duel, apports, 2))


@pytest.mark.parametrize("niveau", QUI_REFLECHIT)
def test_apres_une_recherche_dans_le_deck_le_bot_revoit_son_plan(engine, ligne, niveau):
    """Shadow Mist ajoute Stratos à la main : le bot s'arrête là, pour réfléchir de nouveau avec la carte qu'il a cherchée."""
    duel = partie(MAIN_SANS_REPONSE, MAIN_DE_LA_LIGNE, bot_commence=True)
    with position_du_bot(engine, duel, [], 0, RESERVE) as position:
        choix = coups_du_bot(position, Effort(secondes=60, essais=2), random.Random(0), NIVEAUX[niveau].apports, lignes=[ligne])

    assert simuler(engine, duel, choix)["decision"]["joueur"] == 0, "son tour n'est pas fini"
    assert monstres_du_bot(engine, duel, choix) == {DARK_LAW}


def test_le_bot_prefere_sa_propre_idee_quand_elle_est_meilleure(engine):
    """Une ligne qui ne fait que poser un monstre est essayée, pas suivie."""
    duel, apports = partie(MAIN_SANS_REPONSE, MAIN_DE_LA_LIGNE, bot_commence=True), NIVEAUX["difficile"].apports
    mediocre = traduire(engine, duel, choix_de(engine, duel, 0, ("poser-monstre", SHADOW_MIST), ("fin-de-tour", None)))

    assert [etape.choisies[0].action for etape in mediocre.etapes if etape.ouvre] == ["poser-monstre"]
    assert not any(terrain == {SHADOW_MIST} for terrain in terrains_du_bot(engine, duel, apports, 40, mediocre))


@pytest.mark.parametrize("niveau", QUI_REFLECHIT)
def test_une_ligne_coupee_continue(engine, niveau):
    """Ash Blossom annule la recherche de Stratos : la carte cherchée manque à la suite, le bot fusionne avec les autres."""
    duel = partie((ASH, *MAIN_SANS_REPONSE[1:]), (STRATOS, POLY, LIQUID, HONEST_NEOS, NEOS), bot_commence=True)
    ligne = traduire(engine, duel, choix_de(
        engine, duel, 0, ("invocation-normale", STRATOS), ("oui", None), ("carte", SHADOW_MIST), ("activation", POLY),
        ("carte", SUNRISE), ("carte", SHADOW_MIST), ("carte", HONEST_NEOS), ("fin-de-tour", None)))
    coupee = fenetre_du_bot(engine, duel, (0, "invocation-normale", STRATOS), (0, "oui", None), (1, "activation", ASH),
                            arret=(0, "commande"))

    assert monstres_du_bot(engine, duel, coupee) == {STRATOS}
    assert all(SUNRISE in terrain for terrain in terrains_du_bot(engine, duel, NIVEAUX[niveau].apports, 2, ligne, depuis=coupee))


@pytest.mark.parametrize("niveau", QUI_REFLECHIT)
def test_le_bot_ne_finit_pas_son_tour_avec_une_suite_jouable(engine, ligne, niveau):
    """Il n'a eu le temps d'essayer que la première ligne : avant de finir son tour, il essaie celle qui est encore jouable.
    Sans elle, il n'arrive pas au même terrain."""
    fusion = next(rang for rang, etape in enumerate(ligne.etapes) if etape.carte == POLY)
    debut, suite = Ligne(ligne.etapes[:fusion]), Ligne(ligne.etapes[fusion:])
    presse = replace(NIVEAUX[niveau], tour=Effort(secondes=60, essais=2))
    duel = partie(MAIN_SANS_REPONSE, MAIN_DE_LA_LIGNE, bot_commence=True)

    assert monstres_en_finissant(engine, duel, presse, debut) != {DARK_LAW, SUNRISE}
    assert monstres_en_finissant(engine, duel, presse, debut, suite) == {DARK_LAW, SUNRISE}


DECK_DU_BOT = (MAIN_DE_LA_LIGNE + HEROS) * 2 + (GOBELIN,)
INVOQUER_STRATOS = (("invocation-normale", STRATOS), ("fin-de-tour", None))


def combo(engine, repere: str, duel: PartieSimulee, *lignes: tuple, joueur: int = 0) -> Combo:
    """Combo publié par une personne : sa partie, et une ligne par suite de coups."""
    return Combo(repere, duel, joueur, tuple(choix_de(engine, duel, joueur, *coups) for coups in lignes))


def reperes(engine, *combos: Combo, **reglages) -> list[str]:
    return [triee.repere for triee in trier(engine, DECK_DU_BOT, EXTRA, RESERVE, combos, **reglages)]


def test_trier_les_combos_garde_les_meilleurs_terrains(engine):
    """Le meilleur terrain d'abord, et le meilleur de chaque combo avant les autres lignes du même."""
    duel, simple = partie(MAIN_DE_LA_LIGNE, MAIN_SANS_REPONSE), partie((STRATOS, NEOS, NEOS, POLY, POLY), MAIN_SANS_REPONSE)
    invoquer = combo(engine, "stratos", simple, INVOQUER_STRATOS)
    entier = combo(engine, "deux-heros", duel, LIGNE[:4] + (("fin-de-tour", None),), LIGNE)
    moyen = combo(engine, "dark-law", duel, LIGNE[:4] + (("fin-de-tour", None),))

    triees = trier(engine, DECK_DU_BOT, EXTRA, RESERVE, [invoquer, moyen, entier])

    assert [triee.repere for triee in triees] == ["deux-heros", "dark-law", "stratos"], "une ligne en double ne sert qu'une fois"
    assert triees[0].ligne == traduire(engine, duel, entier.lignes[1])
    assert reperes(engine, invoquer, moyen, entier, gardees=2) == ["deux-heros", "dark-law"]


@pytest.mark.parametrize("genre", ["sans-adversaire", "en-second", "endboard", "anciens-numeros"])
def test_trier_les_combos_rejoue_chacun_avec_sa_partie(engine, genre):
    duel = partie(MAIN_DE_LA_LIGNE, MAIN_SANS_REPONSE)
    duel, joueur = {"sans-adversaire": (replace(duel, adversaire=None, tours=1), 0),
                    "en-second": (partie(MAIN_SANS_REPONSE, MAIN_DE_LA_LIGNE), 1),
                    "endboard": (replace(duel, terrain=Terrain(monstres=(CarteTerrain(MARSHMALLON, 0),))), 0),
                    "anciens-numeros": (replace(duel, anciens_numeros=True), 0)}[genre]

    assert reperes(engine, combo(engine, genre, duel, LIGNE, joueur=joueur)) == [genre]


def test_trier_les_combos_se_joue_sans_reponse_adverse(engine):
    """Le deck commence par une carte que l'autre camp pourrait jouer dès la pioche : elle ne prend pas la première décision."""
    entier = combo(engine, "deux-heros", partie(MAIN_DE_LA_LIGNE, MAIN_SANS_REPONSE), LIGNE)

    assert [triee.repere for triee in trier(engine, (FUWALOS,) * 3 + DECK_DU_BOT, EXTRA, RESERVE, [entier])] == ["deux-heros"]


def test_trier_les_combos_ecarte_l_injouable(engine):
    """Départ absent du deck, partie qui ne se rejoue plus, combo qui n'apporte rien ou vide : les autres restent."""
    duel = partie(MAIN_DE_LA_LIGNE, MAIN_SANS_REPONSE)
    ailleurs = partie((TOUR_GUIDE, SANGAN, NEOS, NEOS, POLY), MAIN_SANS_REPONSE)
    absent = combo(engine, "absent", ailleurs, (("invocation-normale", TOUR_GUIDE), ("fin-de-tour", None)))
    casse = Combo("casse", duel, 0, ([Choix((0,), empreinte="0" * 16)],))
    invalide = Combo("invalide", replace(duel, main=(TOUR_GUIDE,)), 0, ([Choix((0,))],))
    inutile = combo(engine, "inutile", partie((GOBELIN, NEOS), MAIN_SANS_REPONSE), (("activation", GOBELIN), ("fin-de-tour", None)))
    vide = combo(engine, "vide", duel, (("fin-de-tour", None),))
    bon = combo(engine, "bon", duel, LIGNE)

    assert reperes(engine, absent, casse, invalide, inutile, vide, bon) == ["bon"]


def test_trier_les_combos_tient_dans_son_temps(engine):
    """Les combos arrivent du plus proche au moins proche du deck : à l'heure dite, il rend ce qu'il a déjà trié."""
    duel, heures = partie(MAIN_DE_LA_LIGNE, MAIN_SANS_REPONSE), iter([0, 1, 99])
    combos = [combo(engine, nom, duel, LIGNE) for nom in ("premier", "second")]

    assert reperes(engine, *combos, secondes=60, horloge=lambda: next(heures)) == ["premier"]


def test_une_ligne_traverse_le_json(engine, ligne):
    """Le backend la garde et la renvoie telle quelle ; celle d'un autre format est ignorée."""
    ecrite = json.loads(json.dumps(ligne.ecrire()))

    assert Ligne.lire(ecrite) == ligne
    assert Ligne.lire([["commande", 1]]) is Ligne.lire([["commande", 1, 0, [["activation"]], None]]) is Ligne.lire([]) is None


def test_facile_ne_suit_aucune_ligne(engine, ligne):
    """Il garde sa force d'avant : une ligne connue ne change pas ses coups."""
    duel, facile = partie(MAIN_SANS_REPONSE, MAIN_DE_LA_LIGNE, bot_commence=True), NIVEAUX["facile"].apports

    assert terrains_du_bot(engine, duel, facile, 6, ligne) == terrains_du_bot(engine, duel, facile, 6)


def test_la_reference_des_mesures_est_le_difficile_du_2026_12_31(engine):
    """`actuel` ne profite d'aucune règle ajoutée depuis : il garde ses handtraps au premier tour, les sort ensuite."""
    premier_tour = partie((ASH, OGRE, POLY, TYPHON, IMPERM), HANDTRAPS, bot_commence=True)
    ensuite = partie((ASH, OGRE, POLY, TYPHON, IMPERM), HANDTRAPS)
    actuel, difficile = mesurer_bot.niveau("actuel"), mesurer_bot.niveau("difficile")

    assert (actuel.tour.essais, actuel.reponse.essais) == (209, 90)
    assert (difficile.tour.essais, difficile.reponse.essais) == (192, 90), "ses essais vont 8 % moins vite pendant son tour"
    assert poses_de_monstre(engine, premier_tour, debut_du_tour(engine, premier_tour), 0, actuel) == {}
    assert poses_de_monstre(engine, ensuite, jusqu_a(engine, ensuite, au_tour_du_bot, poses=0), 1, actuel)


def test_la_reference_des_mesures_rejoue_le_meme_coup(engine):
    """À graine égale, avec un nombre d'essais fixe : l'écart mesuré ne vient que de l'autre bot."""
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), (STRATOS, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS), bot_commence=True)
    actuel = replace(mesurer_bot.niveau("actuel"), tour=Effort(secondes=60, essais=40))

    coups = [reflechir(engine, duel, [], 0, RESERVE, actuel, APPRIS) for _ in range(2)]

    assert coups[0] == coups[1]


def test_une_variante_mesuree_peut_changer_un_reglage_entier(engine):
    """« lignes=0 » coupe les combos : la recherche compte ce réglage, elle ne sait rien faire d'un nombre à virgule."""
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), (STRATOS, LIQUID, POLY, SHADOW_MIST, HONEST_NEOS), bot_commence=True)
    sans_combo = replace(mesurer_bot.niveau("difficile+lignes=0+marge=0.5"), tour=Effort(secondes=60, essais=5))

    assert reflechir(engine, duel, [], 0, RESERVE, sans_combo, APPRIS)
    assert sans_combo.apports.marge == 0.5


def test_les_mesures_donnent_a_chaque_camp_les_combos_de_son_deck():
    ligne = [["commande", STRATOS, 0, [["invocation-normale", STRATOS, 0, 0, 2, -1]], None]]
    decks = [{"name": nom, "main": list(DECK_DU_BOT), "extra": [], "lignes": lignes} for nom, lignes in (("a", [ligne]), ("b", []))]

    for duel in mesurer_bot.tirer(decks, ("difficile", "actuel"), 4, 1):
        assert duel.lignes == tuple(((Ligne.lire(ligne),) if nom == "a" else ()) for nom in duel.decks)


def test_facile_ne_recoit_aucun_apport():
    """Il garde sa force d'avant, pour découvrir un deck ; la référence des mesures n'est pas un niveau de l'API."""
    assert NIVEAUX["facile"] == Niveau("facile", tour=Effort(secondes=0.3, essais=12), reponse=Effort(secondes=0.3, essais=8),
                                       reponses_ratees=0.5)
    assert NIVEAUX["facile"].apports == Apports(interruptions=0)
    assert list(NIVEAUX) == ["facile", "normal", "difficile"]


def rapide(niveau: Niveau) -> Niveau:
    """Même façon de jouer, avec très peu d'essais."""
    return replace(niveau, tour=Effort(secondes=60, essais=8), reponse=Effort(secondes=60, essais=8))


def lire_l_essai(essai) -> tuple:
    duel = essai.duel
    zones = (LOCATION_HAND, LOCATION_DECK, LOCATION_MZONE, LOCATION_SZONE)
    cachees = [code for zone in zones for code, _ in duel.cartes(0, zone) if code]
    return essai.vue(), cachees, [code for code, _ in duel.cartes(1, LOCATION_DECK)]
