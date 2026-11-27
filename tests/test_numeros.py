"""Numéros provisoires : cartes que l'application connaît déjà sous leur vrai numéro, et Project Ignis pas encore."""

import sqlite3
import sys
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solver.numeros import apparier, couverture, numeros_connus  # noqa: E402
from solver.ocg import (  # noqa: E402
    TYPE_MONSTER, TYPE_NORMAL, TYPE_SPELL, TYPE_TOKEN, VENDOR, CardDatabase, Engine, ScriptLibrary, chemins_cdb,
)
from solver.simulateur import Adversaire, Choix, PartieSimulee, simuler  # noqa: E402

MOTEUR_DISPONIBLE = (VENDOR / "cdb" / "cards.cdb").is_file() and any(VENDOR.glob("libocgcore.*"))
moteur_requis = pytest.mark.skipif(not MOTEUR_DISPONIBLE, reason="Moteur non construit : lancer ./build_core.sh")

OUVERTURE_E4, PROBLEME, PROBLEME_DE_FINALE = 80565021, 17782288, 12845564
PROVISOIRE_FINALE = 101402095
SYNCHROS = (81797573, 55393975, 42410161, 28904860)
DRAGON = 89631139


def base_de_cartes(dossier: Path, cartes: list[tuple], numeros=None) -> CardDatabase:
    """Base BabelCDB réduite : (code, nom, type) ou (code, nom, type, alias)."""
    chemin = dossier / "cards.cdb"
    with sqlite3.connect(chemin) as connexion:
        connexion.execute("create table datas (id, ot, alias, setcode, type, atk, def, level, race, attribute, category)")
        connexion.execute("create table texts (id, name, desc, " + ", ".join(f"str{i}" for i in range(1, 17)) + ")")
        for code, nom, type_, *alias in cartes:
            connexion.execute("insert into datas values (?, 3, ?, 0, ?, 0, 0, 0, 0, 0, 0)", (code, (alias or [0])[0], type_))
            connexion.execute("insert into texts (id, name, str1) values (?, ?, ?)", (code, nom, f"Effet de {nom}"))
    return CardDatabase([chemin], numeros)


def carte(code: int, nom: str, type_: str = "Spell Card", provisoire: int | None = None) -> dict:
    """Carte au format de l'API YGOProDeck."""
    return {"id": code, "name": nom, "type": type_, "misc_info": [{"beta_id": provisoire} if provisoire else {}]}


# --- Appariement ------------------------------------------------------------------------------------------------------

def test_une_carte_absente_du_moteur_est_reliee_par_son_identifiant_provisoire_meme_sous_un_autre_nom(tmp_path):
    base = base_de_cartes(tmp_path, [(100458017, "Raise Moon Elegance Carol", TYPE_MONSTER)])

    assert apparier(base, [carte(11333460, "Carol, the Elegance of Raise Moon", "Effect Monster", 100458017)]) == {
        11333460: 100458017}


def test_sans_identifiant_provisoire_la_carte_est_reliee_par_son_nom_exact(tmp_path):
    base = base_de_cartes(tmp_path, [(101402095, "Angelechy Endgame Problem", TYPE_SPELL)])

    assert apparier(base, [carte(12845564, "Angelechy Endgame Problem")]) == {12845564: 101402095}


def test_une_carte_dont_le_nom_est_considere_comme_celui_d_une_autre_est_reliee(tmp_path):
    # « Le nom de cette carte est toujours considéré comme… » : alias lointain, ce n'est pas une illustration alternative.
    base = base_de_cartes(tmp_path, [(101403062, "Salamangreat Shrine", TYPE_SPELL, 1295111)])

    assert apparier(base, [carte(19832229, "Salamangreat Shrine")]) == {19832229: 101403062}


def test_une_illustration_alternative_ne_rend_pas_un_nom_ambigu(tmp_path):
    base = base_de_cartes(tmp_path, [(101402095, "Angelechy Endgame Problem", TYPE_SPELL),
                                     (101402096, "Angelechy Endgame Problem", TYPE_SPELL, 101402095)])

    assert apparier(base, [carte(12845564, "Angelechy Endgame Problem")]) == {12845564: 101402095}


def test_une_carte_deja_connue_du_moteur_garde_son_numero(tmp_path):
    base = base_de_cartes(tmp_path, [(12845564, "Angelechy Endgame Problem", TYPE_SPELL),
                                     (101402095, "Angelechy Endgame Problem", TYPE_SPELL)])

    assert apparier(base, [carte(12845564, "Angelechy Endgame Problem", provisoire=101402095)]) == {}


def test_un_nom_partage_par_deux_cartes_du_moteur_ne_relie_rien(tmp_path):
    base = base_de_cartes(tmp_path, [(100000001, "Bingo Card", TYPE_SPELL), (100000002, "Bingo Card", TYPE_SPELL)])

    assert apparier(base, [carte(99505609, "Bingo Card")]) == {}


def test_une_carte_d_une_autre_famille_n_est_pas_reliee(tmp_path):
    # Project Ignis réutilise ses numéros provisoires : un ancien identifiant peut désigner une autre carte.
    base = base_de_cartes(tmp_path, [(100200293, "Assault Lion", TYPE_MONSTER)])

    assert apparier(base, [carte(67676619, "Power Connection", "Spell Card", 100200293)]) == {}


# --- Base de cartes ---------------------------------------------------------------------------------------------------

def test_la_base_lit_une_carte_reliee_sous_le_numero_de_l_application(tmp_path):
    base = base_de_cartes(tmp_path, [(101402095, "Angelechy Endgame Problem", TYPE_SPELL)], {12845564: 101402095})

    assert base.existe(12845564)
    assert base.type(12845564) == TYPE_SPELL
    assert base.nom(12845564) == "Angelechy Endgame Problem"
    assert base.texte_effet(12845564 << 20) == "Effet de Angelechy Endgame Problem"


def test_un_jeton_suit_le_numero_de_la_carte_qui_le_cree(tmp_path):
    # Les scripts numérotent leur Jeton juste après la carte (id+1).
    base = base_de_cartes(tmp_path, [(101402010, "Goat Herder", TYPE_SPELL), (101402011, "Goat Token", TYPE_TOKEN)],
                          {55555550: 101402010})

    assert base.nom(55555551) == "Goat Token"
    assert not base.existe(55555552)


def test_un_numero_relie_a_une_carte_disparue_reste_inconnu(tmp_path):
    base = base_de_cartes(tmp_path, [(1, "Autre", TYPE_SPELL)], {12845564: 101402095})

    assert not base.existe(12845564)


# --- Parties ----------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def engine():
    return Engine(CardDatabase(numeros=numeros_connus()))


def partie_e4(*terrains: int, **options) -> PartieSimulee:
    """Le joueur 1 tient Opening to e4, activable depuis la main au premier tour adverse."""
    adversaire = Adversaire(deck=(OUVERTURE_E4, *terrains, *(DRAGON,) * 10), extra=SYNCHROS, main=(OUVERTURE_E4,))
    return PartieSimulee(deck=(DRAGON,) * 10, extra=(), main=(DRAGON,), graine=1, adversaire=adversaire, tours=2, **options)


def terrains_proposes(engine, partie) -> list[int] | None:
    """Terrains que e4 propose de placer ; None si e4 ne peut pas être activée avant la Main Phase."""
    choix: list[Choix] = []
    activee = False
    for _ in range(40):
        etat = simuler(engine, partie, choix)
        decision = etat["decision"]
        options = decision["options"]
        if decision["type"] == "commande":
            return None
        if activee and decision["type"] == "cartes":
            return sorted(o["code"] for o in options)
        e4 = next((o["index"] for o in options if o["code"] == OUVERTURE_E4), None)
        passer = next((o["index"] for o in options if o["action"] == "passer"), 0)
        activer = not activee and decision["joueur"] == 1 and e4 is not None
        activee = activee or activer
        choix.append(Choix((e4 if activer else passer,)))
    raise AssertionError("Décision attendue introuvable.")


@moteur_requis
def test_opening_to_e4_propose_endgame_problem_sous_le_numero_de_l_application(engine):
    assert terrains_proposes(engine, partie_e4(PROBLEME_DE_FINALE)) == [PROBLEME_DE_FINALE]
    assert terrains_proposes(engine, partie_e4(PROBLEME, PROBLEME_DE_FINALE)) == [PROBLEME_DE_FINALE, PROBLEME]


@moteur_requis
def test_une_partie_dont_le_deck_porte_encore_le_numero_provisoire_se_joue_comme_avant(engine):
    assert terrains_proposes(engine, partie_e4(PROVISOIRE_FINALE)) == [PROVISOIRE_FINALE]


@moteur_requis
def test_une_partie_aux_anciens_numeros_laisse_la_carte_sans_effet(engine):
    partie = partie_e4(PROBLEME_DE_FINALE, anciens_numeros=True)

    assert terrains_proposes(engine, partie) is None
    assert simuler(engine, partie, [])["cartesInconnues"] == [PROBLEME_DE_FINALE]


@moteur_requis
def test_les_cartes_que_le_moteur_ne_connait_pas_sont_signalees(engine):
    inconnue = 4_000_000_000
    partie = replace(partie_e4(PROBLEME_DE_FINALE), deck=(DRAGON, inconnue, inconnue))

    assert simuler(engine, partie, [])["cartesInconnues"] == [inconnue]
    assert simuler(engine, partie_e4(PROBLEME_DE_FINALE), [])["cartesInconnues"] == []


def jouer_anciens_numeros(engine, partie: PartieSimulee, coups: int) -> list[Choix]:
    """Premiers choix d'une partie enregistrée avant la correspondance, avec leurs empreintes."""
    choix: list[Choix] = []
    for _ in range(coups):
        decision = simuler(engine, replace(partie, anciens_numeros=True), choix)["decision"]
        choix.append(Choix((0,), empreinte=decision["empreinte"]))
    return choix


@moteur_requis
def test_une_partie_enregistree_avant_la_correspondance_se_rejoue_comme_elle_a_ete_jouee(engine):
    # Finale en main : le Terrain, sans effet à l'époque, est aujourd'hui activable et la décision n'est plus la même.
    partie = PartieSimulee(deck=(PROBLEME_DE_FINALE, *(DRAGON,) * 10), extra=SYNCHROS, main=(PROBLEME_DE_FINALE,), graine=3)
    choix = jouer_anciens_numeros(engine, partie, 1)

    etat = simuler(engine, partie, choix)

    assert etat["statut"] in ("decision", "fin") and etat["choixAppliques"] == 1
    assert etat["anciensNumeros"] is True
    assert etat["cartesInconnues"] == [PROBLEME_DE_FINALE]


@moteur_requis
def test_une_partie_nouvelle_connait_la_carte(engine):
    partie = PartieSimulee(deck=(PROBLEME_DE_FINALE, *(DRAGON,) * 10), extra=SYNCHROS, main=(PROBLEME_DE_FINALE,), graine=3)

    etat = simuler(engine, partie, [])

    assert etat["anciensNumeros"] is False
    assert ("activation", PROBLEME_DE_FINALE) in {(o["action"], o["code"]) for o in etat["decision"]["options"]}


@moteur_requis
def test_un_choix_perime_reste_divergent(engine):
    partie = PartieSimulee(deck=(PROBLEME_DE_FINALE, *(DRAGON,) * 10), extra=(), main=(PROBLEME_DE_FINALE,), graine=3)

    etat = simuler(engine, partie, [Choix((0,), empreinte="0" * 16)])

    assert etat["statut"] == "divergent" and etat["anciensNumeros"] is False


@moteur_requis
def test_les_anciennes_parties_restent_jouables_quand_project_ignis_prend_le_vrai_numero(tmp_path):
    # Le vrai numéro devient natif : une partie d'avant doit toujours voir la carte sans effet.
    cdb = tmp_path / "cdb"
    cdb.mkdir()
    for fichier in (VENDOR / "cdb").glob("*.cdb"):
        (cdb / fichier.name).write_bytes(fichier.read_bytes()) if "betb-en" in fichier.name else (
            cdb / fichier.name).symlink_to(fichier)
    with sqlite3.connect(cdb / "prerelease-betb-en.cdb") as connexion:
        for table in ("datas", "texts"):
            connexion.execute(f"update {table} set id = ? where id = ?", (PROBLEME_DE_FINALE, PROVISOIRE_FINALE))
    officiel = Engine(CardDatabase(chemins_cdb(cdb), numeros_connus()), ScriptLibrary())

    assert simuler(officiel, partie_e4(PROBLEME_DE_FINALE), [])["cartesInconnues"] == []
    assert simuler(officiel, partie_e4(PROBLEME_DE_FINALE, anciens_numeros=True), [])["cartesInconnues"] == [
        PROBLEME_DE_FINALE]


# --- Couverture du catalogue de l'application -------------------------------------------------------------------------

def scripts_de(dossier: Path, *codes: int) -> ScriptLibrary:
    (dossier / "scripts").mkdir()
    for code in codes:
        (dossier / "scripts" / f"c{code}.lua").write_text("-- carte")
    return ScriptLibrary(dossier / "scripts")


def test_la_couverture_classe_chaque_carte_de_l_application(tmp_path):
    base = base_de_cartes(tmp_path, [
        (83764718, "Monster Reborn", TYPE_SPELL),
        (83764719, "Monster Reborn", TYPE_SPELL, 83764718),  # illustration alternative : script de l'originale
        (101402095, "Angelechy Endgame Problem", TYPE_SPELL),
        (89631139, "Blue-Eyes White Dragon", TYPE_MONSTER | TYPE_NORMAL),  # sans script, sans effet à jouer
        (55555555, "Carte sans script", TYPE_SPELL),
    ], {12845564: 101402095})
    scripts = scripts_de(tmp_path, 83764718, 101402095)

    assert couverture(base, scripts, [83764718, 83764719, 12845564, 89631139, 55555555, 4000000000]) == {
        "reliees": [{"code": 12845564, "moteur": 101402095}],
        "inconnues": [4000000000],
        "sansScript": [55555555],
    }


@moteur_requis
def test_le_moteur_dit_quels_scripts_ne_se_chargent_pas(tmp_path):
    from test_cartes import ASH, scripts_avec_un_script_casse
    moteur = Engine(CardDatabase(numeros=numeros_connus()), ScriptLibrary(scripts_avec_un_script_casse(tmp_path / "scripts", ASH)))

    erreurs = moteur.erreurs_de_chargement([ASH, DRAGON, OUVERTURE_E4, PROBLEME_DE_FINALE])

    assert list(erreurs) == [ASH]
    assert "FonctionDUnMoteurPlusRecent" in erreurs[ASH]


@moteur_requis
def test_une_erreur_de_script_pendant_une_partie_est_journalisee_une_fois(tmp_path, caplog):
    from test_cartes import ASH, scripts_avec_un_script_casse
    moteur = Engine(CardDatabase(numeros=numeros_connus()), ScriptLibrary(scripts_avec_un_script_casse(tmp_path / "scripts", ASH)))
    partie = PartieSimulee(deck=(ASH, *(DRAGON,) * 9), extra=(), main=(ASH,), graine=1)

    with caplog.at_level("WARNING", logger="combo-solver"):
        simuler(moteur, partie, [])
        simuler(moteur, partie, [])

    erreurs = [r.getMessage() for r in caplog.records if "FonctionDUnMoteurPlusRecent" in r.getMessage()]
    assert len(erreurs) == 1 and f"c{ASH}" in erreurs[0]
