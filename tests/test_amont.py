"""Dépôts d'origine : ce que le service a en service, comparé à leurs derniers commits."""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from solver.amont import etat_amont  # noqa: E402

PIN, HEAD, EDOPRO = "a" * 40, "b" * 40, "c" * 7
EN_SERVICE = {"ocgcore": PIN, "scripts": "s" * 40, "cartes": "d" * 40, "chaines": "t" * 40}
MAINTENANT = datetime(2026, 11, 26, 15, 0, tzinfo=timezone.utc)


def date(heures: float) -> str:
    return (MAINTENANT - timedelta(hours=heures)).isoformat()


class GitHub:
    """Réponses de l'API GitHub, par chemin ; un chemin absent répond une erreur (quota dépassé, réseau)."""

    def __init__(self, reponses: dict):
        self.reponses, self.appels = reponses, []

    def __call__(self, chemin: str):
        self.appels.append(chemin)
        if chemin not in self.reponses:
            raise OSError(f"403 {chemin}")
        return self.reponses[chemin]


def comparaison(statut: str, en_avance: int, plus_ancien_manquant: float | None = None) -> dict:
    commits = [{"commit": {"committer": {"date": date(plus_ancien_manquant)}}}] if plus_ancien_manquant is not None else []
    return {"status": statut, "ahead_by": en_avance, "commits": commits}


def derniers(**commits):
    """`git ls-remote` simulé : dernier commit de chaque dépôt (les données sont au dernier par défaut)."""
    tous = {"edo9300/ygopro-core": HEAD, "ProjectIgnis/CardScripts": EN_SERVICE["scripts"],
            "ProjectIgnis/BabelCDB": EN_SERVICE["cartes"], "ProjectIgnis/Distribution": EN_SERVICE["chaines"], **commits}
    return lambda url: tous[url.removeprefix("https://github.com/").removesuffix(".git")]


BIN = {"repos/ProjectIgnis/bin/commits?per_page=30": [
    {"commit": {"message": "Update assets"}}, {"commit": {"message": f"Update core to {EDOPRO}"}}]}


def etat(github, dernier=None, derniere_erreur=None):
    return etat_amont(EN_SERVICE, dernier or derniers(), github, derniere_erreur, maintenant=MAINTENANT)


def composant(resultat, cle):
    return next(c for c in resultat["composants"] if c["cle"] == cle)


def test_un_moteur_en_retard_sur_son_depot_d_origine_est_une_mise_a_jour_disponible():
    github = GitHub({**BIN, f"repos/edo9300/ygopro-core/compare/{PIN}...{HEAD}": comparaison("ahead", 9, 200),
                     f"repos/edo9300/ygopro-core/compare/{EDOPRO}...{PIN}": comparaison("ahead", 2)})

    resultat = etat(github)

    assert composant(resultat, "ocgcore") == {
        "cle": "ocgcore", "depot": "https://github.com/edo9300/ygopro-core", "enService": PIN, "dernier": HEAD,
        "retard": 9, "statut": "en-retard"}
    assert resultat["moteurEdopro"] == {"depot": "https://github.com/ProjectIgnis/bin", "commit": EDOPRO, "statut": "a-jour"}
    assert resultat["etat"] == "mise-a-jour-disponible"
    # Les données au dernier commit ne coûtent aucun appel à l'API (quota de 60 par heure).
    assert not any("ProjectIgnis/CardScripts" in appel for appel in github.appels)


def test_un_moteur_plus_ancien_que_celui_d_edopro_demande_une_action():
    github = GitHub({**BIN, f"repos/edo9300/ygopro-core/compare/{PIN}...{HEAD}": comparaison("ahead", 9, 200),
                     f"repos/edo9300/ygopro-core/compare/{EDOPRO}...{PIN}": comparaison("behind", 0)})

    resultat = etat(github)

    assert resultat["moteurEdopro"]["statut"] == "plus-ancien"
    assert resultat["etat"] == "action-requise"


def test_des_donnees_juste_en_retard_seront_reprises_la_nuit_suivante():
    scripts = "n" * 40
    github = GitHub({**BIN, f"repos/ProjectIgnis/CardScripts/compare/{EN_SERVICE['scripts']}...{scripts}": comparaison("ahead", 4, 10),
                     f"repos/edo9300/ygopro-core/compare/{EDOPRO}...{PIN}": comparaison("ahead", 2)})

    resultat = etat(github, derniers(**{"edo9300/ygopro-core": PIN, "ProjectIgnis/CardScripts": scripts}))

    assert composant(resultat, "scripts")["statut"] == "en-attente" and composant(resultat, "scripts")["retard"] == 4
    assert composant(resultat, "ocgcore")["statut"] == "a-jour"
    assert resultat["etat"] == "a-jour"


def test_des_donnees_que_la_nuit_n_a_pas_reprises_demandent_une_action():
    scripts = "n" * 40
    github = GitHub({**BIN, f"repos/ProjectIgnis/CardScripts/compare/{EN_SERVICE['scripts']}...{scripts}": comparaison("ahead", 40, 60),
                     f"repos/edo9300/ygopro-core/compare/{EDOPRO}...{PIN}": comparaison("identical", 0)})

    resultat = etat(github, derniers(**{"edo9300/ygopro-core": PIN, "ProjectIgnis/CardScripts": scripts}))

    assert composant(resultat, "scripts")["statut"] == "en-retard"
    assert resultat["etat"] == "action-requise"


def test_une_mise_a_jour_des_cartes_refusee_demande_une_action():
    github = GitHub({**BIN, f"repos/edo9300/ygopro-core/compare/{EDOPRO}...{PIN}": comparaison("identical", 0)})
    erreur = {"date": "2026-11-26T02:30:05+00:00", "message": "1 script(s) ne se chargent plus"}

    resultat = etat(github, derniers(**{"edo9300/ygopro-core": PIN}), derniere_erreur=erreur)

    assert resultat["derniereErreur"] == erreur
    assert resultat["etat"] == "action-requise"


def test_github_injoignable_laisse_l_etat_inconnu_sans_erreur():
    resultat = etat(GitHub({}), derniers())

    assert composant(resultat, "ocgcore")["statut"] == "inconnu"
    assert composant(resultat, "scripts")["statut"] == "a-jour"
    assert resultat["moteurEdopro"]["statut"] == "inconnu"
    assert resultat["etat"] == "inconnu"
