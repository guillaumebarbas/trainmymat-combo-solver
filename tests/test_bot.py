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

from solver.bot.apprentissage import ELEVE, apprendre  # noqa: E402
from solver.bot.arene import duel_de_bots  # noqa: E402
from solver.bot.niveaux import NIVEAUX, Niveau, prevoir, reflechir  # noqa: E402
from solver.bot.evaluation import noter  # noqa: E402
from solver.bot.position import Deroulement, position_du_bot  # noqa: E402
from solver.bot.processus import PRIORITE, ceder_le_processeur  # noqa: E402
from solver.bot.recherche import Apports, CoupPrevu, Effort, choisir, coups_du_bot  # noqa: E402
from solver.bot.savoir import ACTIONS_MAX, Savoir  # noqa: E402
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
    duel = engine.creer_duel()
    for rang, (joueur, code, zone, position) in enumerate(cartes):
        duel.ajouter_carte(code, joueur, zone, rang, position)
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


def poses_de_monstre(engine, duel: PartieSimulee, choix: list[Choix], camp: int, niveau: Niveau) -> Counter[int]:
    """Handtraps que le bot pose d'emblée, en 20 essais, quand il a appris à les poser."""
    savoir = Savoir.lire([[0, "poser-monstre", code, 0, 5] for code in HANDTRAPS])
    posees = Counter()
    with position_du_bot(engine, duel, choix, camp, RESERVE) as position:
        assert {("poser-monstre", code) for code in HANDTRAPS} <= {option[:2] for option in position.decision.options}
        for graine in range(20):
            coup = prevoir(position, replace(rapide(niveau), reponses_ratees=0), random.Random(graine), savoir)[0]
            action, code = position.decision.options[coup.indices[0]][:2]
            posees[code] += action == "poser-monstre"
    return +posees


@pytest.mark.parametrize("niveau", [*NIVEAUX.values(), ELEVE], ids=lambda niveau: niveau.nom)
def test_au_premier_tour_le_bot_ne_pose_aucune_handtrap(engine, niveau):
    """Posée, elle ne sert plus pendant le tour adverse : elle reste en main, même si le bot avait appris à la poser."""
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), HANDTRAPS, bot_commence=True)

    premiere_phase = jusqu_a(engine, duel, lambda _, decision: decision["type"] == "commande", poses=0)

    assert poses_de_monstre(engine, duel, premiere_phase, 0, niveau) == {}


@pytest.mark.parametrize("interruption", [0, 8])
@pytest.mark.parametrize("code", [ASH, OGRE, FUWALOS])
def test_au_premier_tour_une_handtrap_vaut_plus_en_main_que_sur_le_terrain(engine, code, interruption):
    """Même avec un second exemplaire en main, dont l'interruption compte déjà."""
    def note(zone: int, premier_tour: bool) -> float:
        position = POS_FACEDOWN_DEFENSE if zone == LOCATION_HAND else POS_FACEUP_ATTACK
        cartes = (0, code, LOCATION_HAND, POS_FACEDOWN_DEFENSE), (0, code, zone, position)
        return noter(terrain(engine, *cartes), interruption, premier_tour=premier_tour)

    assert note(LOCATION_HAND, True) > note(LOCATION_MZONE, True)
    assert note(LOCATION_HAND, False) < note(LOCATION_MZONE, False)


@pytest.mark.parametrize("code", [NIBIRU, STRATOS], ids=["s-invoque-depuis-la-main", "sans-effet-en-main"])
def test_au_premier_tour_un_autre_monstre_garde_sa_valeur(engine, code):
    pose = terrain(engine, (0, code, LOCATION_MZONE, POS_FACEUP_ATTACK))

    assert noter(pose, 8, premier_tour=True) == noter(pose, 8)


def handtraps_invoquees(engine, main: tuple[int, ...], niveau: Niveau) -> Counter[int]:
    """Handtraps que le bot invoque d'emblée au premier tour du duel, en 10 essais."""
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), main, bot_commence=True)
    premiere_phase = jusqu_a(engine, duel, lambda _, decision: decision["type"] == "commande", poses=0)
    patient = replace(niveau, tour=Effort(secondes=60, essais=40))
    with position_du_bot(engine, duel, premiere_phase, 0, RESERVE) as position:
        premiers = [prevoir(position, patient, random.Random(graine))[0].indices[0] for graine in range(10)]
        options = [position.decision.options[rang][:2] for rang in premiers]
    return Counter(code for action, code in options if action == "invocation-normale")


@pytest.mark.parametrize("niveau", [*NIVEAUX.values(), ELEVE], ids=lambda niveau: niveau.nom)
def test_au_premier_tour_le_bot_n_invoque_pas_une_handtrap_pour_rien(engine, niveau):
    assert handtraps_invoquees(engine, (ASH, OGRE), niveau) == {}


def test_au_premier_tour_une_handtrap_sert_encore_de_materiel(engine):
    """Effect Veiler devient Linkuriboh : une carte de l'extra deck contre une carte de la main."""
    assert handtraps_invoquees(engine, HANDTRAPS, NIVEAUX["difficile"]).keys() == {VEILER}


def test_apres_le_premier_tour_poser_un_monstre_reste_permis(engine):
    """Il peut protéger les points de vie du bot."""
    duel = partie((ASH, OGRE, POLY, TYPHON, IMPERM), HANDTRAPS)

    assert poses_de_monstre(engine, duel, jusqu_a(engine, duel, au_tour_du_bot, poses=0), 1, NIVEAUX["difficile"])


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
