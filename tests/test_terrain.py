"""Mode Endboard : un terrain posé au départ pour le joueur 1, et l'endboard lu en fin de tour d'une ligne."""

import sys
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from solver.ocg import VENDOR  # noqa: E402
from solver.simulateur import (  # noqa: E402
    Adversaire, CarteTerrain, Choix, LigneNonRejouee, PartieInvalide, PartieSimulee, Terrain, simuler,
    terrain_en_fin_de_tour, valider,
)

STRATOS, LIQUID, POLY, SHADOW_MIST, NEOS = 40044918, 59392529, 24094653, 50720316, 89943723
DARK_HOLE, REBORN, LINKURIBOH, UTOPIA = 53129443, 83764718, 41999284, 84013237
AXE, ENDYMION, POT_OF_GREED = 40619825, 39910367, 55144522
SUMMON_TYPE_NORMAL, SUMMON_TYPE_XYZ, SUMMON_TYPE_LINK = 0x10000000, 0x49000000, 0x4C000000
COMPTEUR_MAGIE = 0x1

# Endboard du joueur 1 : un Lien en zone Extra, Utopia et ses deux matériels équipé d'Axe of Despair, Endymion et ses
# compteurs en zone Terrain, une carte au cimetière et une bannie face verso.
ENDBOARD = Terrain(
    lp=6000,
    monstres=(CarteTerrain(LINKURIBOH, 5), CarteTerrain(UTOPIA, 2, materiaux=(STRATOS, STRATOS))),
    magies_pieges=(CarteTerrain(AXE, 1, equipe=2), CarteTerrain(ENDYMION, 5, compteurs=((COMPTEUR_MAGIE, 3),))),
    cimetiere=(REBORN,),
    bannis=((DARK_HOLE, False),),
)
CASSEUR = (DARK_HOLE, REBORN, *(STRATOS,) * 8)
FACE_A_L_ENDBOARD = PartieSimulee(deck=CASSEUR, extra=(), main=(DARK_HOLE, REBORN), graine=1,
                                  adversaire=Adversaire(deck=(STRATOS,) * 5), terrain=ENDBOARD, tours=2)

HERO_DECK = (STRATOS, LIQUID, POLY, SHADOW_MIST, LIQUID, SHADOW_MIST, POLY, NEOS)
HERO = PartieSimulee(deck=HERO_DECK, extra=(), main=(STRATOS, LIQUID, POLY), graine=1)

MOTEUR_DISPONIBLE = (VENDOR / "cdb" / "cards.cdb").is_file() and any(VENDOR.glob("libocgcore.*"))
moteur = pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")


@pytest.fixture(scope="module")
def engine():
    from solver.ocg import Engine
    return Engine()


def option(etat: dict, action: str, code: int | None = None) -> int:
    for choix in etat["decision"]["options"]:
        if choix["action"] == action and (code is None or choix["code"] == code):
            return choix["index"]
    raise AssertionError(f"Option {action} {code} absente : {etat['decision']}")


@moteur
def test_l_endboard_est_pose_a_sa_place_avec_materiels_equipement_et_compteurs(engine):
    etat = simuler(engine, FACE_A_L_ENDBOARD, [])

    endboard = etat["plateau"]["joueurs"][1]
    assert endboard["lp"] == 6000
    monstres = endboard["monstres"]
    assert (monstres[5]["code"], monstres[5]["lien"]) == (LINKURIBOH, 1)
    # Axe of Despair est bien attachée : Utopia passe de 2500 à 3500 ATK.
    assert (monstres[2]["code"], monstres[2]["materiaux"], monstres[2]["atk"]) == (UTOPIA, [STRATOS, STRATOS], 3500)
    assert [m for i, m in enumerate(monstres) if i not in (2, 5)] == [None] * 5
    magies = endboard["magiesPieges"]
    assert (magies[1]["code"], magies[1]["face"]) == (AXE, "recto")
    assert (magies[5]["code"], magies[5]["compteurs"]) == (ENDYMION, {COMPTEUR_MAGIE: 3})
    assert [c["code"] for c in endboard["cimetiere"]] == [REBORN]
    assert endboard["bannis"] == [{"code": DARK_HOLE, "face": "verso"}]


@moteur
def test_face_a_l_endboard_le_joueur_0_pioche_et_peut_attaquer_des_son_premier_tour(engine):
    etat = simuler(engine, FACE_A_L_ENDBOARD, [])

    assert etat["decision"]["type"] == "commande" and etat["decision"]["joueur"] == 0
    assert len(etat["plateau"]["joueurs"][0]["main"]) == 3  # 2 cartes de départ + la pioche
    assert {"type": "pioche", "joueur": 0, "codes": [STRATOS], "apresChoix": 0} in etat["evenements"]
    assert "phase-de-combat" in {o["action"] for o in etat["decision"]["options"]}


def detruire_puis_reanimer(engine, partie: PartieSimulee) -> dict:
    """Dark Hole détruit l'endboard, puis Monster Reborn vise Linkuriboh dans le cimetière adverse s'il le peut."""
    choix: list[Choix] = []
    for _ in range(12):
        etat = simuler(engine, partie, choix)
        decision = etat["decision"]
        cimetiere = [c["code"] for c in etat["plateau"]["joueurs"][1]["cimetiere"]]
        if decision["type"] == "commande":
            if REBORN in {c["code"] for c in etat["plateau"]["joueurs"][0]["cimetiere"]} or LINKURIBOH not in cimetiere:
                if DARK_HOLE not in {c["code"] for c in etat["plateau"]["joueurs"][0]["cimetiere"]}:
                    choix.append(Choix((option(etat, "activation", DARK_HOLE),)))
                    continue
                return etat
            try:
                choix.append(Choix((option(etat, "activation", REBORN),)))
            except AssertionError:
                return etat
        elif decision["type"] == "cartes":
            choix.append(Choix((option(etat, "carte", LINKURIBOH),)))
        else:
            choix.append(Choix((decision["options"][0]["index"],)))
    raise AssertionError("Séquence Dark Hole puis Monster Reborn trop longue.")


@moteur
def test_un_lien_pose_invoque_correctement_detruit_puis_reanime_revient(engine):
    partie = replace(FACE_A_L_ENDBOARD, terrain=Terrain(monstres=(CarteTerrain(LINKURIBOH, 5),)))

    etat = detruire_puis_reanimer(engine, partie)

    assert LINKURIBOH in {m["code"] for m in etat["plateau"]["joueurs"][0]["monstres"] if m}


@moteur
def test_un_lien_pose_sans_invocation_correcte_ne_peut_pas_etre_reanime(engine):
    partie = replace(FACE_A_L_ENDBOARD, terrain=Terrain(monstres=(CarteTerrain(LINKURIBOH, 5, correcte=False),)))

    etat = detruire_puis_reanimer(engine, partie)

    assert LINKURIBOH not in {m["code"] for m in etat["plateau"]["joueurs"][0]["monstres"] if m}
    assert LINKURIBOH in {c["code"] for c in etat["plateau"]["joueurs"][1]["cimetiere"]}


@moteur
def test_l_endboard_pose_se_relit_a_l_identique(engine):
    lu = terrain_en_fin_de_tour(engine, FACE_A_L_ENDBOARD, [], joueur=1)

    terrain = lu["terrain"]
    assert terrain["lp"] == 6000
    assert terrain["monstres"] == [
        {"sequence": 2, "code": UTOPIA, "position": "attaque", "face": "recto", "invocation": SUMMON_TYPE_XYZ,
         "correcte": True, "depuis": "extra", "materiaux": [STRATOS, STRATOS]},
        {"sequence": 5, "code": LINKURIBOH, "position": "attaque", "face": "recto", "invocation": SUMMON_TYPE_LINK,
         "correcte": True, "depuis": "extra"},
    ]
    assert terrain["magiesPieges"] == [
        {"sequence": 1, "code": AXE, "face": "recto", "equipe": 2},
        {"sequence": 5, "code": ENDYMION, "face": "recto", "compteurs": [{"type": COMPTEUR_MAGIE, "nombre": 3}]},
    ]
    assert terrain["cimetiere"] == [REBORN] and terrain["bannis"] == [{"code": DARK_HOLE, "face": "verso"}]
    assert lu["camp"] == {"deck": [STRATOS] * 5, "extra": [], "main": []}


def ligne_stratos_puis_fin_de_tour(engine, partie: PartieSimulee) -> list[Choix]:
    """Stratos invoqué en zone 2, sa recherche refusée, puis fin du tour."""
    choix: list[Choix] = []
    for _ in range(10):
        etat = simuler(engine, partie, choix)
        if etat["statut"] != "decision" or etat["decision"]["joueur"] != 0:
            return choix
        decision = etat["decision"]
        if decision["type"] == "commande":
            stratos = any(m and m["code"] == STRATOS for m in etat["plateau"]["joueurs"][0]["monstres"])
            choix.append(Choix((option(etat, "fin-de-tour" if stratos else "invocation-normale", None if stratos else STRATOS),)))
        elif decision["type"] == "zone":
            choix.append(Choix((next(o["index"] for o in decision["options"] if o["emplacement"]["sequence"] == 2),)))
        elif decision["type"] == "oui-non":
            choix.append(Choix((option(etat, "non"),)))
        else:
            choix.append(Choix((decision["options"][0]["index"],)))
    return choix


@moteur
def test_l_endboard_d_une_ligne_est_le_terrain_de_l_auteur_en_fin_de_son_premier_tour(engine):
    partie = replace(HERO, tours=2, adversaire=Adversaire(deck=(POT_OF_GREED,) * 3, main=(POT_OF_GREED,)))
    choix = ligne_stratos_puis_fin_de_tour(engine, partie)

    lu = terrain_en_fin_de_tour(engine, partie, choix, joueur=0)

    assert lu["statut"] == "fin" and lu["tour"] == 2
    # Une Invocation Normale n'a pas le statut « invoqué correctement » du moteur (réservé aux monstres qui l'exigent).
    assert lu["terrain"]["monstres"] == [{"sequence": 2, "code": STRATOS, "position": "attaque", "face": "recto",
                                          "invocation": SUMMON_TYPE_NORMAL, "correcte": False, "depuis": "main"}]
    assert lu["terrain"]["magiesPieges"] == [] and lu["terrain"]["lp"] == 8000
    assert sorted(lu["camp"]["main"]) == sorted((LIQUID, POLY))
    # Deck restant et main : tout le deck sauf Stratos, sur le terrain.
    assert sorted(lu["camp"]["deck"]) == sorted(c for c in HERO_DECK if c != STRATOS)
    # Les cartes de l'adversaire de la partie d'origine n'en font pas partie.
    assert POT_OF_GREED not in lu["camp"]["deck"] + lu["terrain"]["cimetiere"]


@moteur
def test_l_endboard_relu_se_pose_dans_une_nouvelle_partie(engine):
    partie = replace(HERO, tours=2)
    lu = terrain_en_fin_de_tour(engine, partie, ligne_stratos_puis_fin_de_tour(engine, partie), joueur=0)
    stratos = lu["terrain"]["monstres"][0]
    camp = lu["camp"]
    nouvelle = PartieSimulee(
        deck=CASSEUR, extra=(), main=(DARK_HOLE, REBORN), graine=7,
        adversaire=Adversaire(tuple(camp["deck"]), tuple(camp["extra"]), tuple(camp["main"])),
        terrain=Terrain(monstres=(CarteTerrain(stratos["code"], stratos["sequence"], invocation=stratos["invocation"]),)),
    )

    etat = simuler(engine, nouvelle, [])

    assert etat["plateau"]["joueurs"][1]["monstres"][2]["code"] == STRATOS
    assert sorted(c["code"] for c in etat["plateau"]["joueurs"][1]["main"]) == sorted(camp["main"])


@moteur
def test_une_ligne_qui_ne_se_rejoue_plus_n_a_pas_d_endboard(engine):
    with pytest.raises(LigneNonRejouee):
        terrain_en_fin_de_tour(engine, HERO, [Choix((0,), empreinte="0" * 16)], joueur=0)


@moteur
def test_sans_terrain_ou_avec_un_terrain_vide_la_partie_se_joue_comme_avant(engine):
    choix = [Choix((0,)), Choix((0,))]
    avant = simuler(engine, HERO, choix)

    assert simuler(engine, replace(HERO, terrain=None), choix) == avant
    assert simuler(engine, replace(HERO, terrain=Terrain()), choix) == avant


@pytest.mark.parametrize("terrain, main", [
    (Terrain(monstres=(CarteTerrain(STRATOS, 2), CarteTerrain(LIQUID, 2))), (DARK_HOLE,)),
    (Terrain(monstres=(CarteTerrain(STRATOS, 7),)), (DARK_HOLE,)),
    (Terrain(magies_pieges=(CarteTerrain(AXE, 6),)), (DARK_HOLE,)),
    (Terrain(magies_pieges=(CarteTerrain(AXE, 1, equipe=3),)), (DARK_HOLE,)),
    (Terrain(magies_pieges=(CarteTerrain(AXE, 1, materiaux=(STRATOS,)),)), (DARK_HOLE,)),
    (Terrain(lp=0, monstres=(CarteTerrain(STRATOS, 2),)), (DARK_HOLE,)),
    (Terrain(monstres=(CarteTerrain(STRATOS, 2),)), (DARK_HOLE, REBORN, STRATOS, STRATOS, STRATOS, STRATOS)),
])
def test_un_endboard_impossible_est_refuse(terrain, main):
    with pytest.raises(PartieInvalide):
        valider(replace(FACE_A_L_ENDBOARD, main=main, terrain=terrain))


@moteur
def test_un_piege_pose_dans_l_endboard_s_active_pendant_le_tour_du_joueur_0(engine):
    impermanence = 10045474
    partie = replace(FACE_A_L_ENDBOARD, deck=(STRATOS,) * 10, main=(STRATOS,),
                     terrain=Terrain(magies_pieges=(CarteTerrain(impermanence, 2, position=0x8),)))
    invoquer = option(simuler(engine, partie, []), "invocation-normale", STRATOS)
    choix = [Choix((invoquer,))]
    choix.append(Choix((simuler(engine, partie, choix)["decision"]["options"][0]["index"],)))  # zone

    etat = simuler(engine, partie, choix)
    while etat["decision"]["joueur"] == 0:  # déclencheur de Stratos refusé
        choix.append(Choix((option(etat, "non"),)))
        etat = simuler(engine, partie, choix)

    assert etat["decision"]["type"] == "chaine" and etat["decision"]["joueur"] == 1
    assert any(o["action"] == "activation" and o["code"] == impermanence for o in etat["decision"]["options"])


@moteur
def test_la_fenetre_de_l_endboard_dit_ce_que_l_autre_camp_vient_de_faire(engine):
    fallen, albaz, mirrorjade = 30271097, 68468459, 44146295
    timing_standby, timing_summon = 0x2, 0x40  # TIMING_* de constant.lua
    # Le coût de Fallen envoie un monstre de l'Extra Deck qui cite Albaz : sans Mirrorjade, aucune fenêtre.
    partie = replace(FACE_A_L_ENDBOARD, deck=(STRATOS,) * 10, main=(STRATOS,),
                     adversaire=Adversaire(deck=(STRATOS,) * 5, extra=(mirrorjade,)),
                     terrain=Terrain(monstres=(CarteTerrain(albaz, 2),),
                                     magies_pieges=(CarteTerrain(fallen, 2, position=0x8),)))
    choix: list[Choix] = []
    etat = simuler(engine, partie, choix)
    while etat["plateau"]["phase"] == "pioche":
        choix.append(Choix((option(etat, "passer"),)))
        etat = simuler(engine, partie, choix)
    standby = etat["decision"]
    choix.append(Choix((option(etat, "passer"),)))
    choix.append(Choix((option(simuler(engine, partie, choix), "invocation-normale", STRATOS),)))
    choix.append(Choix((simuler(engine, partie, choix)["decision"]["options"][0]["index"],)))  # zone
    etat = simuler(engine, partie, choix)
    while etat["decision"]["joueur"] == 0:  # déclencheur de Stratos refusé
        choix.append(Choix((option(etat, "non"),)))
        etat = simuler(engine, partie, choix)
    apres_l_invocation = etat["decision"]

    assert (standby["type"], standby["joueur"], standby["momentsAutreCamp"]) == ("chaine", 1, timing_standby)
    assert apres_l_invocation["type"] == "chaine" and apres_l_invocation["momentsAutreCamp"] & timing_summon
    # Hors empreinte, comme `speciaux` : mêmes options, même empreinte, et les replays enregistrés restent valides.
    assert apres_l_invocation["empreinte"] == standby["empreinte"]
