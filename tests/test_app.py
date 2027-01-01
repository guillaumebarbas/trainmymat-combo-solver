import json
import logging
import re
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as service  # noqa: E402
from solver.bot.processus import Apprentissage, BotOccupe, CoupDuBot  # noqa: E402
from solver.bot.savoir import ACTIONS_MAX  # noqa: E402
from solver.bot.tri import COMBOS_MAX  # noqa: E402
from solver.ocg import VENDOR  # noqa: E402
from solver.simulateur import Choix  # noqa: E402

JETON = {"X-Solver-Token": "secret"}
STRATOS, LIQUID, POLY = 40044918, 59392529, 24094653
HERO = {"deck": [STRATOS, LIQUID, POLY, 50720316, 63060238, 9411399], "extra": [22908820],
        "main": [STRATOS, LIQUID, POLY], "graine": "18446744073709551615"}
MOTEUR_DISPONIBLE = (VENDOR / "cdb" / "cards.cdb").is_file() and any(VENDOR.glob("libocgcore.*"))


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(service, "TOKEN", "secret")
    return TestClient(service.app)


def test_main_hors_deck_renvoie_400(client, monkeypatch):
    monkeypatch.setattr(service, "engine", lambda: None)
    reponse = client.post("/generer", json={"deck": [1, 2], "main": [3]}, headers=JETON)
    assert reponse.status_code == 400


def test_jeton_obligatoire_si_configure(client):
    reponse = client.post("/generer", json={"deck": [1], "main": [1]}, headers={"X-Solver-Token": "faux"})
    assert reponse.status_code == 401


def test_sans_jeton_configure_le_service_refuse_tout_calcul(monkeypatch):
    monkeypatch.setattr(service, "TOKEN", "")
    client = TestClient(service.app)
    assert client.post("/generer", json={"deck": [1], "main": [1]}).status_code == 503
    assert client.post("/simulation/etat", json=HERO).status_code == 503


def test_simulation_refuse_une_main_absente_du_deck(client):
    reponse = client.post("/simulation/etat", json={**HERO, "main": [STRATOS, 1234]}, headers=JETON)
    assert reponse.status_code == 400


@pytest.mark.parametrize("champ, valeur", [
    ("graine", "-1"), ("graine", "18446744073709551616"), ("graine", "abc"),
    ("main", []), ("deck", list(range(1, 62))), ("choix", [{"indices": [0]}] * 1501),
])
def test_simulation_borne_et_valide_ses_entrees(client, champ, valeur):
    reponse = client.post("/simulation/etat", json={**HERO, champ: valeur}, headers=JETON)
    assert reponse.status_code == 422


def test_version_indique_le_depot_public_et_le_commit_deploye(client, monkeypatch):
    monkeypatch.setenv("COMBO_SOLVER_VERSION", "8e2a04fc")

    versions = client.get("/version").json()

    assert versions["source"] == "https://github.com/guillaumebarbas/trainmymat-combo-solver"
    assert versions["service"] == "8e2a04fc"


def test_version_reprend_le_commit_que_la_plateforme_de_deploiement_injecte(client, monkeypatch):
    # Image construite sans argument COMBO_SOLVER_VERSION ; Coolify fournit SOURCE_COMMIT au démarrage.
    monkeypatch.setenv("COMBO_SOLVER_VERSION", "")
    monkeypatch.setenv("SOURCE_COMMIT", "5c9199cf061ea8c43f69e7bfaf9674c5947835ab")

    assert client.get("/version").json()["service"] == "5c9199cf061ea8c43f69e7bfaf9674c5947835ab"


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_simulation_renvoie_la_decision_courante_et_les_versions(client):
    reponse = client.post("/simulation/etat", json={**HERO, "choix": [{"indices": [0]}]}, headers=JETON)

    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps["statut"] == "decision" and corps["choixAppliques"] == 1
    assert corps["decision"]["type"] == "zone" and corps["decision"]["empreinte"]
    assert corps["versions"]["ocgcore"] == client.get("/version").json()["ocgcore"]


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_le_journal_d_une_simulation_donne_sa_duree_et_l_attente_du_moteur(client, caplog):
    caplog.set_level(logging.INFO, logger="combo-solver")

    reponse = client.post("/simulation/etat", json={**HERO, "choix": [{"indices": [0]}]}, headers=JETON)

    assert reponse.status_code == 200
    lignes = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Simulation :")]
    assert len(lignes) == 1
    assert re.fullmatch(r"Simulation : 1 choix, statut decision, \d+ ms \(attente du moteur \d+ ms\)", lignes[0])


ASH_BLOSSOM, BLUE_EYES, SUNRISE = 14558127, 89631139, 22908820


def test_simulation_refuse_une_main_adverse_absente_du_deck_adverse(client):
    adversaire = {"deck": [ASH_BLOSSOM], "main": [ASH_BLOSSOM, BLUE_EYES]}

    reponse = client.post("/simulation/etat", json={**HERO, "adversaire": adversaire}, headers=JETON)

    assert reponse.status_code == 400


@pytest.mark.parametrize("adversaire", [
    {"deck": list(range(1, 62))}, {"extra": list(range(1, 17))}, {"deck": [BLUE_EYES] * 7, "main": [BLUE_EYES] * 7},
    {"deck": [0]}, {"main": [1 << 32]}, {"deck": "abc"},
], ids=["deck-61", "extra-16", "main-7", "code-nul", "code-64-bits", "pas-une-liste"])
def test_simulation_borne_et_valide_les_cartes_de_l_adversaire(client, adversaire):
    reponse = client.post("/simulation/etat", json={**HERO, "adversaire": adversaire}, headers=JETON)

    assert reponse.status_code == 422


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
@pytest.mark.parametrize("adversaire", [None, {}, {"deck": [], "extra": [], "main": []}],
                         ids=["null", "objet-vide", "listes-vides"])
def test_simulation_sans_carte_adverse_repond_comme_sans_adversaire(client, adversaire):
    requete = {**HERO, "choix": [{"indices": [0]}]}

    sans = client.post("/simulation/etat", json=requete, headers=JETON)
    avec = client.post("/simulation/etat", json={**requete, "adversaire": adversaire}, headers=JETON)

    assert avec.status_code == 200 and avec.json() == sans.json()


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_simulation_place_les_cartes_de_l_adversaire(client):
    adversaire = {"deck": [ASH_BLOSSOM, BLUE_EYES, BLUE_EYES], "extra": [SUNRISE], "main": [ASH_BLOSSOM]}

    reponse = client.post("/simulation/etat", json={**HERO, "adversaire": adversaire}, headers=JETON)

    assert reponse.status_code == 200
    joueur = reponse.json()["plateau"]["joueurs"][1]
    assert (joueur["main"], joueur["deck"]) == ([{"code": ASH_BLOSSOM}], 2)
    assert [carte["code"] for carte in joueur["extra"]] == [SUNRISE]


# --- Plusieurs tours, graphe d'un arbre de simulation ------------------------------------------------------------

@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_simulation_sur_un_tour_par_defaut_repond_comme_avant(client):
    requete = {**HERO, "choix": [{"indices": [0]}, {"indices": [0]}]}

    sans = client.post("/simulation/etat", json=requete, headers=JETON)
    avec = client.post("/simulation/etat", json={**requete, "tours": 1}, headers=JETON)

    assert avec.status_code == 200 and avec.json() == sans.json()


@pytest.mark.parametrize("tours", [0, 100, -1, "deux", 1.5])
def test_simulation_borne_le_nombre_de_tours(client, tours):
    reponse = client.post("/simulation/etat", json={**HERO, "tours": tours}, headers=JETON)

    assert reponse.status_code == 422


LIGNE = {"nom": "A", "choix": [{"indices": [0]}, {"indices": [0]}]}  # invocation normale de Stratos, puis sa zone
GRAPHE = {**HERO, "titre": "Combo HERO", "lignes": [LIGNE]}


def test_graphe_de_simulation_exige_le_jeton(client, monkeypatch):
    assert client.post("/simulation/graphe", json=GRAPHE, headers={"X-Solver-Token": "faux"}).status_code == 401
    monkeypatch.setattr(service, "TOKEN", "")
    assert client.post("/simulation/graphe", json=GRAPHE).status_code == 503


@pytest.mark.parametrize("champ, valeur", [
    ("lignes", []), ("lignes", [LIGNE] * 31), ("lignes", [{**LIGNE, "nom": ""}]), ("lignes", [{**LIGNE, "nom": "x" * 21}]),
    ("lignes", [{"choix": []}]), ("lignes", [{**LIGNE, "choix": [{"indices": [0]}] * 1501}]),
    ("tours", 0), ("tours", 100), ("joueur", -1), ("joueur", 2), ("titre", "x" * 161),
    ("limites", {"maxCartes": 0}), ("limites", {"maxLiens": 30_001}), ("graine", "abc"), ("main", []),
], ids=["sans-ligne", "31-lignes", "nom-vide", "nom-21", "sans-nom", "1501-choix", "tours-0", "tours-100", "joueur-moins-1",
        "joueur-2", "titre-161", "max-cartes-0", "max-liens", "graine", "main-vide"])
def test_graphe_de_simulation_borne_et_valide_ses_entrees(client, champ, valeur):
    reponse = client.post("/simulation/graphe", json={**GRAPHE, champ: valeur}, headers=JETON)

    assert reponse.status_code == 422


def test_graphe_de_simulation_refuse_de_suivre_le_joueur_1_sans_adversaire(client, monkeypatch):
    monkeypatch.setattr(service, "engine", lambda: None)

    reponse = client.post("/simulation/graphe", json={**GRAPHE, "joueur": 1}, headers=JETON)

    assert reponse.status_code == 400 and "Le joueur 1 n'a aucune carte" in reponse.json()["detail"]


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_graphe_de_simulation_renvoie_une_branche_par_ligne(client):
    lignes = [LIGNE, {"nom": "B", "choix": LIGNE["choix"] + [{"indices": [0]}]}]

    reponse = client.post("/simulation/graphe", json={**GRAPHE, "lignes": lignes, "limites": {"maxCartes": 50}},
                          headers=JETON)

    assert reponse.status_code == 200
    corps = reponse.json()
    assert set(corps) == {"graphe", "stats"}
    assert corps["graphe"]["titre"] == "Combo HERO"
    assert [branche["nom"] for branche in corps["graphe"]["branches"]] == ["A", "B"]
    assert corps["stats"]["lignes"] == 2 and corps["stats"]["lignesIgnorees"] == []


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_graphe_de_simulation_refuse_une_ligne_qui_ne_se_rejoue_pas(client):
    lignes = [LIGNE, {"nom": "B", "choix": [{"indices": [99]}]}]

    reponse = client.post("/simulation/graphe", json={**GRAPHE, "lignes": lignes}, headers=JETON)

    assert reponse.status_code == 400
    assert reponse.json()["detail"].startswith("Ligne « B », choix n° 1 : ")


# --- Données de cartes tenues à jour depuis Project Ignis -------------------------------------------------------------

from solver.cartes import Donnees, DonneesCartes  # noqa: E402

ANCIENNES = {"scripts": "a" * 40, "cartes": "b" * 40, "chaines": "c" * 40}
NOUVELLES = {"scripts": "d" * 40, "cartes": "e" * 40, "chaines": "f" * 40}


def donnees_de_test(tmp_path, derniers=NOUVELLES, essayer=lambda nouvelles, actives: None) -> DonneesCartes:
    vendor = tmp_path / "vendor"
    vendor.mkdir()
    (vendor / "versions.json").write_text(json.dumps({"ocgcore": "0" * 40, **ANCIENNES}))

    def telecharger(commits, dossier):
        (dossier / "strings.conf").write_text("")

    return DonneesCartes(vendor, tmp_path / "maj", derniers_commits=lambda: derniers, telecharger=telecharger,
                         essayer=essayer)


@pytest.fixture
def donnees(tmp_path, monkeypatch):
    donnees = donnees_de_test(tmp_path)
    monkeypatch.setattr(service, "DONNEES", donnees)
    return donnees


def test_version_donne_les_commits_des_donnees_en_service(client, donnees):
    assert client.get("/version").json()["scripts"] == ANCIENNES["scripts"]

    donnees.mettre_a_jour()

    versions = client.get("/version").json()
    assert {cle: versions[cle] for cle in NOUVELLES} == NOUVELLES
    assert versions["ocgcore"] == "0" * 40


def test_la_mise_a_jour_des_cartes_exige_le_jeton(client, donnees, monkeypatch):
    assert client.post("/cartes/mettre-a-jour", headers={"X-Solver-Token": "faux"}).status_code == 401
    monkeypatch.setattr(service, "TOKEN", "")
    assert client.post("/cartes/mettre-a-jour").status_code == 503
    assert donnees.actives() == donnees.image


def test_sans_mise_a_jour_automatique_le_service_garde_les_donnees_de_l_image(client, donnees, monkeypatch):
    monkeypatch.setenv("COMBO_SOLVER_CARTES_AUTO", "0")

    reponse = client.post("/cartes/mettre-a-jour", headers=JETON)

    assert reponse.status_code == 200
    assert reponse.json()["statut"] == "desactivee"
    assert reponse.json()["versions"]["scripts"] == ANCIENNES["scripts"]
    assert donnees.actives() == donnees.image


def test_la_mise_a_jour_des_cartes_renvoie_les_versions_avant_et_apres(client, donnees, monkeypatch):
    monkeypatch.setenv("COMBO_SOLVER_CARTES_AUTO", "1")

    reponse = client.post("/cartes/mettre-a-jour", headers=JETON)

    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps["statut"] == "mise-a-jour"
    assert corps["avant"]["scripts"] == ANCIENNES["scripts"]
    assert corps["versions"]["scripts"] == NOUVELLES["scripts"]
    assert corps["versions"]["source"] == service.SOURCE
    assert corps["secondes"] >= 0
    assert client.post("/cartes/mettre-a-jour", headers=JETON).json()["statut"] == "a-jour"


def test_une_mise_a_jour_impossible_renvoie_502_et_garde_les_donnees(client, tmp_path, monkeypatch):
    def essayer(nouvelles, actives):
        raise RuntimeError("Duel d'essai raté")

    monkeypatch.setattr(service, "DONNEES", donnees_de_test(tmp_path, essayer=essayer))
    monkeypatch.setenv("COMBO_SOLVER_CARTES_AUTO", "1")

    reponse = client.post("/cartes/mettre-a-jour", headers=JETON)

    assert reponse.status_code == 502 and "Duel d'essai raté" in reponse.json()["detail"]
    assert client.get("/version").json()["scripts"] == ANCIENNES["scripts"]


def test_le_moteur_se_recharge_quand_d_autres_donnees_passent_en_service(donnees, monkeypatch):
    monkeypatch.setattr(service, "_moteur", None)
    monkeypatch.setattr(Donnees, "moteur", lambda self: object())

    premier = service.engine()
    assert service.engine() is premier

    donnees.mettre_a_jour()

    assert service.engine() is not premier


def test_au_demarrage_le_service_met_ses_cartes_a_jour_si_c_est_active(monkeypatch):
    appels = threading.Event()

    class Donnees_:
        def mettre_a_jour(self, verrou_moteur=None):
            appels.set()
            return {"statut": "a-jour"}

    monkeypatch.setattr(service, "DONNEES", Donnees_())
    monkeypatch.setenv("COMBO_SOLVER_CARTES_AUTO", "0")
    with TestClient(service.app):
        pass
    assert not appels.wait(0.2)

    monkeypatch.setenv("COMBO_SOLVER_CARTES_AUTO", "1")
    with TestClient(service.app):
        assert appels.wait(5)


# --- Numéros des cartes ------------------------------------------------------------------------------------------------

FINALE, FINALE_PROVISOIRE = 12845564, 101402095
PARTIE_FINALE = {"deck": [FINALE, *[89631139] * 6], "extra": [], "main": [FINALE], "graine": "3"}


def simuler_finale(client, **champs) -> dict:
    reponse = client.post("/simulation/etat", json={**PARTIE_FINALE, **champs}, headers=JETON)
    assert reponse.status_code == 200
    return reponse.json()


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_une_carte_recente_se_joue_sous_le_numero_de_l_application(client):
    corps = simuler_finale(client)

    assert ("activation", FINALE) in {(o["action"], o["code"]) for o in corps["decision"]["options"]}
    assert corps["cartesInconnues"] == []
    # La version des numéros est enregistrée avec le combo : elle distingue les parties d'avant la correspondance.
    assert corps["versions"]["numeros"] == client.get("/version").json()["numeros"]


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_une_partie_d_avant_la_correspondance_se_joue_aux_anciens_numeros(client):
    corps = simuler_finale(client, anciensNumeros=True)

    assert ("activation", FINALE) not in {(o["action"], o["code"]) for o in corps["decision"]["options"]}
    assert corps["cartesInconnues"] == [FINALE]
    assert "numeros" not in corps["versions"]


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_une_partie_d_avant_est_reconnue_a_ses_choix(client):
    avant = simuler_finale(client, anciensNumeros=True)
    choix = [{"indices": [0], "empreinte": avant["decision"]["empreinte"]}]

    corps = simuler_finale(client, choix=choix)

    assert corps["statut"] != "divergent" and corps["choixAppliques"] == 1
    assert "numeros" not in corps["versions"]


def test_la_couverture_des_cartes_exige_le_jeton(client):
    assert client.post("/cartes/couverture", json={"codes": [FINALE]}, headers={"X-Solver-Token": "faux"}).status_code == 401


@pytest.mark.parametrize("codes", [[], [0], [-1], [1 << 32], list(range(1, 40_002))])
def test_la_couverture_des_cartes_borne_ses_entrees(client, codes):
    assert client.post("/cartes/couverture", json={"codes": codes}, headers=JETON).status_code == 422


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_la_couverture_des_cartes_dit_ce_que_le_moteur_relie_et_ce_qui_lui_manque(client):
    reponse = client.post("/cartes/couverture", json={"codes": [FINALE, STRATOS, 4_000_000_000]}, headers=JETON)

    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps["reliees"] == [{"code": FINALE, "moteur": FINALE_PROVISOIRE}]
    assert corps["inconnues"] == [4_000_000_000]
    assert corps["sansScript"] == [] and corps["scriptsEnErreur"] == []
    assert corps["versions"]["numeros"] == client.get("/version").json()["numeros"]


def test_l_etat_des_depots_d_origine_exige_le_jeton(client):
    assert client.get("/amont", headers={"X-Solver-Token": "faux"}).status_code == 401


def test_l_etat_des_depots_d_origine_compare_les_versions_en_service(client, monkeypatch):
    en_service = service.versions()
    monkeypatch.setattr(service, "dernier_commit", lambda depot: en_service["ocgcore"] if "ygopro-core" in depot
                        else en_service["scripts"] if "CardScripts" in depot else en_service["cartes"]
                        if "BabelCDB" in depot else en_service["chaines"])
    monkeypatch.setattr(service.amont, "github", lambda chemin: [] if chemin.endswith("per_page=30") else {})

    corps = client.get("/amont", headers=JETON).json()

    assert [c["cle"] for c in corps["composants"]] == ["ocgcore", "scripts", "cartes", "chaines"]
    assert {c["statut"] for c in corps["composants"]} == {"a-jour"}
    assert corps["moteurEdopro"]["statut"] == "inconnu"


# --- Mode Endboard : terrain posé au départ, endboard d'une ligne --------------------------------------------------

LINKURIBOH, UTOPIA, AXE = 41999284, 84013237, 40619825
ENDBOARD = {
    "lp": 7000,
    "monstres": [{"sequence": 5, "code": LINKURIBOH},
                 {"sequence": 2, "code": UTOPIA, "materiaux": [STRATOS, STRATOS]}],
    "magiesPieges": [{"sequence": 1, "code": AXE, "equipe": 2}, {"sequence": 3, "code": POLY, "face": "verso"}],
    "cimetiere": [LIQUID],
    "bannis": [{"code": STRATOS, "face": "verso"}],
}
FACE_A_L_ENDBOARD = {**HERO, "main": [STRATOS, LIQUID], "adversaire": {"deck": [LIQUID, LIQUID], "main": [LIQUID]},
                     "terrain": ENDBOARD}


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_simulation_pose_l_endboard_du_joueur_1(client):
    reponse = client.post("/simulation/etat", json=FACE_A_L_ENDBOARD, headers=JETON)

    assert reponse.status_code == 200
    endboard = reponse.json()["plateau"]["joueurs"][1]
    assert endboard["lp"] == 7000
    assert (endboard["monstres"][2]["code"], endboard["monstres"][2]["atk"]) == (UTOPIA, 3500)
    assert (endboard["magiesPieges"][3]["code"], endboard["magiesPieges"][3]["face"]) == (POLY, "verso")
    assert [c["code"] for c in endboard["cimetiere"]] == [LIQUID]


@pytest.mark.parametrize("terrain", [
    {"monstres": [{"sequence": 7, "code": STRATOS}]},
    {"monstres": [{"sequence": 2, "code": STRATOS}, {"sequence": 2, "code": LIQUID}]},
    {"magiesPieges": [{"sequence": 1, "code": AXE, "equipe": 4}]},
    {"monstres": [{"sequence": 2, "code": STRATOS, "position": "couchee"}]},
    {"lp": 0, "monstres": [{"sequence": 2, "code": STRATOS}]},
    {"cimetiere": [0]},
])
def test_simulation_refuse_un_endboard_impossible(client, terrain):
    reponse = client.post("/simulation/etat", json={**FACE_A_L_ENDBOARD, "terrain": terrain}, headers=JETON)

    assert reponse.status_code in (400, 422)


def test_simulation_face_a_un_endboard_refuse_une_main_de_plus_de_5_cartes(client):
    requete = {**FACE_A_L_ENDBOARD, "deck": [STRATOS] * 10, "main": [STRATOS] * 6}

    reponse = client.post("/simulation/etat", json=requete, headers=JETON)

    assert reponse.status_code == 400 and "5 cartes" in reponse.json()["detail"]


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_l_endboard_relu_d_une_partie_se_repose_tel_quel(client):
    lu = client.post("/simulation/terrain", json={**FACE_A_L_ENDBOARD, "joueur": 1}, headers=JETON)

    assert lu.status_code == 200
    corps = lu.json()
    assert corps["terrain"]["lp"] == 7000 and corps["camp"]["main"] == [LIQUID]
    reposee = client.post("/simulation/etat", json={**FACE_A_L_ENDBOARD, "terrain": corps["terrain"]}, headers=JETON)
    assert reposee.json()["plateau"] == client.post("/simulation/etat", json=FACE_A_L_ENDBOARD, headers=JETON).json()["plateau"]


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_l_endboard_d_une_ligne_qui_ne_se_rejoue_plus_renvoie_400(client):
    requete = {**HERO, "choix": [{"indices": [0], "empreinte": "0" * 16}]}

    reponse = client.post("/simulation/terrain", json=requete, headers=JETON)

    assert reponse.status_code == 400


ASH = 14558127
DEFENSES = [ASH, 97268402, 10045474, 84749824, 22908820]  # Ash, Veiler, Impermanence, Avertissement, Sunrise
DUEL_CONTRE_LE_BOT = {
    **HERO, "deck": HERO["deck"] + HERO["deck"], "tours": 99, "camp": 0, "niveau": "facile", "reserve": DEFENSES,
    "adversaire": {"deck": HERO["deck"] + HERO["deck"], "extra": HERO["extra"], "main": HERO["main"]}}


def test_simulation_bot_exige_le_jeton_et_borne_la_demande(client):
    assert client.post("/simulation/bot", json=DUEL_CONTRE_LE_BOT).status_code == 401
    for champs in ({"niveau": "imbattable"}, {"camp": 2}, {"reserve": []}, {"reserve": [ASH] * 3001},
                   {"choix": [{"indices": [0]}] * 1501}, {"adversaire": None}):
        reponse = client.post("/simulation/bot", json={**DUEL_CONTRE_LE_BOT, **champs}, headers=JETON)
        assert reponse.status_code == 422, champs


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_simulation_bot_refuse_la_decision_de_l_autre_joueur(client):
    reponse = client.post("/simulation/bot", json={**DUEL_CONTRE_LE_BOT, "camp": 1}, headers=JETON)
    assert reponse.status_code == 400


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_simulation_bot_rend_un_coup_que_la_partie_accepte(client, caplog):
    with caplog.at_level(logging.INFO, "combo-solver"):
        reponse = client.post("/simulation/bot", json=DUEL_CONTRE_LE_BOT, headers=JETON)
    assert reponse.status_code == 200
    choix = reponse.json()["choix"]
    partie = {cle: DUEL_CONTRE_LE_BOT[cle] for cle in ("deck", "extra", "main", "graine", "tours", "adversaire")}
    etat = client.post("/simulation/etat", json={**partie, "choix": choix[:1]}, headers=JETON).json()
    assert (etat["choixAppliques"], etat["statut"]) == (1, "decision")
    assert not any(str(code) in caplog.text for code in (*HERO["deck"], *DEFENSES)), "aucune carte dans les journaux"


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_une_reflexion_ne_prend_pas_le_verrou_des_parties(client):
    with service._verrou:  # une autre partie occupe le moteur de ce processus
        reponse = client.post("/simulation/bot", json=DUEL_CONTRE_LE_BOT, headers=JETON)
    assert reponse.status_code == 200


def test_un_bot_occupe_le_dit_sans_faire_attendre(client, monkeypatch):
    def occupe(*_args):
        raise BotOccupe()
    monkeypatch.setattr(service.BOT, "demander", occupe)
    assert client.post("/simulation/bot", json=DUEL_CONTRE_LE_BOT, headers=JETON).status_code == 503


def test_un_coup_sans_ligne_reste_celui_d_avant(client, monkeypatch):
    """Le bot ne reçoit de combos que si le backend en envoie ; une ligne d'un autre format est ignorée."""
    recues = []

    def demander(*args):
        recues.append(args[-1])
        return CoupDuBot([Choix((0,))], 0)
    monkeypatch.setattr(service.BOT, "demander", demander)
    ligne = [["commande", STRATOS, 0, [["invocation-normale", STRATOS, 0, 0, 2, 0]], None]]

    reponses = [client.post("/simulation/bot", json={**DUEL_CONTRE_LE_BOT, **champs}, headers=JETON)
                for champs in ({}, {"lignes": []}, {"lignes": [[["autre", "format"]]]}, {"lignes": [ligne]})]

    assert [len(lignes) for lignes in recues] == [0, 0, 0, 1]
    assert {reponse.status_code for reponse in reponses} == {200} and len({reponse.text for reponse in reponses}) == 1
    for trop in ([ligne] * 21, [ligne * 201], [[[*ligne[0][:3], ligne[0][3] * 16, None]]], [[["a" * 200]]]):
        assert client.post("/simulation/bot", json={**DUEL_CONTRE_LE_BOT, "lignes": trop}, headers=JETON).status_code == 422


DECK_A_APPRENDRE = {"deck": HERO["deck"] * 7, "extra": HERO["extra"], "reserve": DEFENSES}
COMBO = {**HERO, "repere": "12", "lignes": [{"nom": "A", "choix": [{"indices": [0]}]}]}


def test_la_route_des_combos_est_bornee(client, monkeypatch, caplog):
    route, demande = "/simulation/bot/combos", {**DECK_A_APPRENDRE, "combos": [COMBO]}
    monkeypatch.setattr(service.APPRENTISSAGE, "trier", lambda *_: [])
    assert client.post(route, json=demande).status_code == 401
    for champs in ({"deck": HERO["deck"]}, {"reserve": []}, {"combos": []}, {"combos": [COMBO] * (COMBOS_MAX + 1)},
                   *({"combos": [{**COMBO, **combo}]} for combo in (
                       {"repere": "1" * 41}, {"joueur": 2}, {"lignes": []}, {"lignes": COMBO["lignes"] * 31},
                       {"lignes": [{"nom": "A", "choix": [{"indices": [0]}] * 1501}]}))):
        assert client.post(route, json={**demande, **champs}, headers=JETON).status_code == 422, list(champs)

    with caplog.at_level(logging.INFO, "combo-solver"):
        reponse = client.post(route, json=demande, headers=JETON)
    assert (reponse.status_code, reponse.json()) == (200, {"lignes": []})
    assert not any(str(code) in caplog.text for code in (*HERO["deck"], *DEFENSES)), "aucune carte dans les journaux"


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_les_lignes_d_un_deck_se_renvoient_avec_ses_coups(client, monkeypatch):
    """Rendues avec le repère de leur combo, elles partent telles quelles avec un coup. Un seul travail de nuit à la fois."""
    etat = client.post("/simulation/etat", json=HERO, headers=JETON).json()
    stratos = next(option["index"] for option in etat["decision"]["options"]
                   if (option["action"], option["code"]) == ("invocation-normale", STRATOS))
    combo = {**COMBO, "lignes": [{"nom": "A", "choix": [{"indices": [stratos]}]}]}
    demande = {**DECK_A_APPRENDRE, "combos": [combo]}

    lignes = client.post("/simulation/bot/combos", json=demande, headers=JETON).json()["lignes"]

    assert [ligne["combo"] for ligne in lignes] == ["12"]
    coup = client.post("/simulation/bot", json={**DUEL_CONTRE_LE_BOT, "lignes": [ligne["ligne"] for ligne in lignes]}, headers=JETON)
    assert coup.status_code == 200 and coup.json()["choix"]
    with service.APPRENTISSAGE._verrou:
        assert client.post("/simulation/bot/combos", json=demande, headers=JETON).status_code == 503


def test_apprendre_demande_le_jeton_et_borne_ses_entrees(client):
    route = "/simulation/bot/apprentissage"
    assert client.post(route, json=DECK_A_APPRENDRE).status_code == 401
    for champs in ({"deck": HERO["deck"]}, {"deck": [STRATOS] * 61}, {"extra": [22908820] * 16}, {"reserve": []},
                   {"reserve": [ASH] * 3001}):
        assert client.post(route, json={**DECK_A_APPRENDRE, **champs}, headers=JETON).status_code == 422, champs
    for savoir in ([[0, "attaque", STRATOS, 0, 1]] * (ACTIONS_MAX + 1), [[0] * 9], [[0, "a" * 200, STRATOS, 0, 1]]):
        for chemin, corps in (("/simulation/bot", DUEL_CONTRE_LE_BOT), (route, DECK_A_APPRENDRE)):
            assert client.post(chemin, json={**corps, "savoir": savoir}, headers=JETON).status_code == 422, chemin


def test_la_version_du_jeu_du_bot_est_annoncee(client, monkeypatch):
    """Le backend réapprend un deck quand ce numéro n'est plus celui de son savoir."""
    monkeypatch.setattr(service.APPRENTISSAGE, "apprendre", lambda *_: ([[0, "attaque", STRATOS, 0, 1]], 3))
    annoncee = client.get("/version").json()["versionBot"]
    assert annoncee >= 1
    assert client.post("/simulation/bot/apprentissage", json=DECK_A_APPRENDRE, headers=JETON).json()["versionBot"] == annoncee
    # Hors des versions gardées avec un replay : un bot qui change ne demande pas de les revérifier.
    assert "versionBot" not in service.versions()


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_un_deck_appris_se_joue_avec_son_savoir(client, monkeypatch, caplog):
    monkeypatch.setattr(service, "APPRENTISSAGE", Apprentissage(secondes=0.1))
    with caplog.at_level(logging.INFO, "combo-solver"):
        reponse = client.post("/simulation/bot/apprentissage", json=DECK_A_APPRENDRE, headers=JETON)
    assert reponse.status_code == 200 and reponse.json()["savoir"]
    assert not any(str(code) in caplog.text for code in (*HERO["deck"], *DEFENSES)), "aucune carte dans les journaux"

    # Le savoir d'une autre version du moteur ne gêne pas : le deck se joue comme s'il n'était pas appris.
    for savoir in (reponse.json()["savoir"], [["format", "disparu"], [1, 2, 3, 4, 5]]):
        coup = client.post("/simulation/bot", json={**DUEL_CONTRE_LE_BOT, "savoir": savoir}, headers=JETON)
        assert coup.status_code == 200 and coup.json()["choix"]


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_un_deck_se_reapprend_a_partir_de_ce_qui_en_etait_su(client, monkeypatch):
    monkeypatch.setattr(service, "APPRENTISSAGE", Apprentissage(secondes=0))
    su = [[0, "attaque", STRATOS, 0, 2.5]]
    reponse = client.post("/simulation/bot/apprentissage", json={**DECK_A_APPRENDRE, "savoir": su}, headers=JETON)
    assert (reponse.json()["savoir"], reponse.json()["duels"]) == (su, 0)


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_un_apprentissage_ne_prend_pas_la_place_d_un_coup(client, monkeypatch):
    """Deux decks ne s'apprennent pas ensemble, mais une personne reçoit toujours le coup du bot."""
    monkeypatch.setattr(service, "APPRENTISSAGE", Apprentissage(secondes=6))
    reponses = []
    apprendre = threading.Thread(target=lambda: reponses.append(
        client.post("/simulation/bot/apprentissage", json=DECK_A_APPRENDRE, headers=JETON).status_code))
    apprendre.start()
    while not service.APPRENTISSAGE.en_cours:
        time.sleep(0.01)

    assert client.post("/simulation/bot/apprentissage", json=DECK_A_APPRENDRE, headers=JETON).status_code == 503
    assert client.post("/simulation/bot", json=DUEL_CONTRE_LE_BOT, headers=JETON).status_code == 200
    assert not reponses, "le coup n'a pas attendu la fin de l'apprentissage"
    apprendre.join()
    assert reponses == [200]


@pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")
def test_un_apprentissage_trop_long_est_arrete(client, monkeypatch):
    """Le back n'attend pas au-delà de son délai : un deck qui n'en finit pas est abandonné, le suivant peut commencer."""
    monkeypatch.setattr(service, "APPRENTISSAGE", Apprentissage(secondes=60, arret=0.5))
    assert client.post("/simulation/bot/apprentissage", json=DECK_A_APPRENDRE, headers=JETON).status_code == 503
    assert not service.APPRENTISSAGE.en_cours
