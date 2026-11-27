"""Dépôts d'origine du moteur et de ses données : ce qui est en service, comparé à leurs derniers commits.

Le moteur de règles (ocgcore) vient de edo9300/ygopro-core et n'avance qu'avec l'image ; scripts, base de cartes et
textes viennent de Project Ignis et sont repris chaque nuit (`cartes.py`). ProjectIgnis/bin publie le moteur que
reçoivent les joueurs d'EDOPro (« Update core to <commit> ») : les scripts sont écrits pour lui, le moteur du service
ne doit pas être plus ancien.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

logger = logging.getLogger("combo-solver")

DEPOTS = (
    ("ocgcore", "edo9300/ygopro-core"),
    ("scripts", "ProjectIgnis/CardScripts"),
    ("cartes", "ProjectIgnis/BabelCDB"),
    ("chaines", "ProjectIgnis/Distribution"),
)
DEPOT_EDOPRO = "ProjectIgnis/bin"
MISE_A_JOUR_MOTEUR_EDOPRO = re.compile(r"Update core to ([0-9a-f]{7,40})")
# Des données en retard de moins d'un jour et demi seront reprises par la mise à jour de la nuit suivante.
DELAI_REPRISE_DONNEES = timedelta(hours=36)
API_GITHUB = "https://api.github.com/"


def github(chemin: str) -> Any:
    """Appel anonyme à l'API GitHub (60 par heure et par adresse) : n'appeler que ce qui a changé."""
    requete = urllib.request.Request(API_GITHUB + chemin, headers={
        "User-Agent": "combo-solver", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(requete, timeout=30) as reponse:
        return json.load(reponse)


def etat_amont(versions: dict[str, str], dernier_commit: Callable[[str], str], github: Callable[[str], Any],
               derniere_erreur: dict | None = None, maintenant: datetime | None = None) -> dict:
    """Chaque composant en service face à son dépôt d'origine, le moteur d'EDOPro, et l'état d'ensemble.

    `etat` : `a-jour`, `mise-a-jour-disponible` (moteur en retard sur son dépôt, pas sur EDOPro), `action-requise`
    (moteur plus ancien que celui d'EDOPro, données que la nuit n'a pas reprises, dernière mise à jour refusée) ou
    `inconnu` (dépôt ou API GitHub injoignable).
    """
    maintenant = maintenant or datetime.now(timezone.utc)
    composants = [_composant(cle, depot, versions.get(cle), dernier_commit, github, maintenant) for cle, depot in DEPOTS]
    edopro = _moteur_edopro(versions.get("ocgcore"), github)
    return {"etat": _etat(composants, edopro, derniere_erreur), "composants": composants, "moteurEdopro": edopro,
            "derniereErreur": derniere_erreur, "verifieLe": maintenant.isoformat(timespec="seconds")}


def _composant(cle: str, depot: str, en_service: str | None, dernier_commit: Callable[[str], str],
               github: Callable[[str], Any], maintenant: datetime) -> dict:
    etat = {"cle": cle, "depot": f"https://github.com/{depot}", "enService": en_service, "dernier": None,
            "retard": None, "statut": "inconnu"}
    try:
        dernier = dernier_commit(f"https://github.com/{depot}.git")
        etat["dernier"] = dernier
        if dernier == en_service:
            return {**etat, "retard": 0, "statut": "a-jour"}
        comparaison = github(f"repos/{depot}/compare/{en_service}...{dernier}")
        retard = int(comparaison["ahead_by"])
        if retard == 0:
            return {**etat, "retard": 0, "statut": "a-jour"}
        manquants = comparaison.get("commits") or []
        depuis = datetime.fromisoformat(manquants[0]["commit"]["committer"]["date"]) if manquants else None
        en_attente = cle != "ocgcore" and depuis is not None and maintenant - depuis < DELAI_REPRISE_DONNEES
        return {**etat, "retard": retard, "statut": "en-attente" if en_attente else "en-retard"}
    except Exception as erreur:  # dépôt injoignable, quota de l'API dépassé, réponse inattendue
        logger.warning("Dépôt d'origine %s : état inconnu (%s)", depot, type(erreur).__name__)
        return etat


def _moteur_edopro(en_service: str | None, github: Callable[[str], Any]) -> dict:
    etat = {"depot": f"https://github.com/{DEPOT_EDOPRO}", "commit": None, "statut": "inconnu"}
    try:
        messages = (commit["commit"]["message"] for commit in github(f"repos/{DEPOT_EDOPRO}/commits?per_page=30"))
        commit = next((trouve[1] for message in messages if (trouve := MISE_A_JOUR_MOTEUR_EDOPRO.search(message))), None)
        if commit is None:
            return etat
        # Le moteur du service contient-il celui d'EDOPro ? « behind » ou « diverged » : il lui manque des commits.
        comparaison = github(f"repos/edo9300/ygopro-core/compare/{commit}...{en_service}")
        statut = "plus-ancien" if comparaison["status"] in ("behind", "diverged") else "a-jour"
        return {**etat, "commit": commit, "statut": statut}
    except Exception as erreur:
        logger.warning("Moteur d'EDOPro : état inconnu (%s)", type(erreur).__name__)
        return etat


def _etat(composants: list[dict], edopro: dict, derniere_erreur: dict | None) -> str:
    donnees = [c for c in composants if c["cle"] != "ocgcore"]
    moteur = next(c for c in composants if c["cle"] == "ocgcore")
    if derniere_erreur or edopro["statut"] == "plus-ancien" or any(c["statut"] == "en-retard" for c in donnees):
        return "action-requise"
    if edopro["statut"] == "inconnu" or any(c["statut"] == "inconnu" for c in composants):
        return "inconnu"
    return "mise-a-jour-disponible" if moteur["statut"] == "en-retard" else "a-jour"
