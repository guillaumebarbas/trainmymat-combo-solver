"""Numéros provisoires : relie le numéro d'une carte dans l'application à celui sous lequel le moteur la connaît.

À la sortie d'un set, l'application a le vrai numéro de la carte (passcode, repris de YGOProDeck) avant Project Ignis,
qui garde des semaines un numéro provisoire (101402095 pour 12845564). Sans lien, le moteur jouerait une carte vide :
ni type, ni archétype, ni effet. YGOProDeck donne l'ancien numéro provisoire de ses cartes (`beta_id`) ; à défaut, le
nom anglais exact les relie.

`numeros_connus.json` est le point de départ d'un conteneur neuf, et la liste des cartes jouées sans effet par les
parties enregistrées avant cette correspondance : n'en retirer aucune entrée. Le compléter : `python -m solver.numeros`.
"""

from __future__ import annotations

import json
import re
import unicodedata
import urllib.request
from collections.abc import Iterable
from pathlib import Path

from .ocg import TYPE_MONSTER, TYPE_NORMAL, TYPE_PENDULUM, TYPE_SPELL, TYPE_TOKEN, TYPE_TRAP, CardDatabase, ScriptLibrary

FICHIER_CONNUS = Path(__file__).with_name("numeros_connus.json")
# Dernières cartes ajoutées, les seules que Project Ignis peut ne pas avoir encore renumérotées (environ 2 Mo).
URL_CARTES_RECENTES = "https://db.ygoprodeck.com/api/v7/cardinfo.php?misc=yes&sort=new&num=1200&offset=0"
DELAI = 60  # secondes


def numeros_connus(fichier: Path = FICHIER_CONNUS) -> dict[int, int]:
    """Numéros de l'application → numéros du moteur, tels qu'enregistrés ; vide sans fichier."""
    if not fichier.is_file():
        return {}
    return {int(code): moteur for code, moteur in json.loads(fichier.read_text()).items()}


def ecrire_numeros(fichier: Path, numeros: dict[int, int]):
    """Remplace le fichier d'un bloc : un autre worker lit l'ancien ou le nouveau, jamais un mélange."""
    provisoire = fichier.with_suffix(".tmp")
    provisoire.write_text(json.dumps({str(code): numeros[code] for code in sorted(numeros)}, indent=0) + "\n")
    provisoire.replace(fichier)


def cartes_recentes_ygoprodeck() -> list[dict]:
    requete = urllib.request.Request(URL_CARTES_RECENTES, headers={"User-Agent": "combo-solver"})
    with urllib.request.urlopen(requete, timeout=DELAI) as reponse:
        return json.load(reponse)["data"]


def apparier(base: CardDatabase, cartes: Iterable[dict]) -> dict[int, int]:
    """Numéros des cartes (format YGOProDeck) que les bases du moteur ne connaissent que sous un autre numéro."""
    types: dict[int, int] = {}
    codes_par_nom: dict[str, list[int]] = {}
    for code, nom, type_ in base.cartes():
        types[code] = type_
        codes_par_nom.setdefault(_cle(nom), []).append(code)
    numeros = {}
    for carte in cartes:
        code, famille = carte["id"], _famille(carte["type"])
        if not isinstance(code, int) or code in types or not famille:
            continue
        provisoire = (carte.get("misc_info") or [{}])[0].get("beta_id")
        homonymes = codes_par_nom.get(_cle(carte["name"]), [])
        candidat = provisoire if provisoire in types else homonymes[0] if len(homonymes) == 1 else None
        if candidat is not None and types[candidat] & famille:
            numeros[code] = candidat
    return numeros


def couverture(base: CardDatabase, scripts: ScriptLibrary, codes: Iterable[int]) -> dict:
    """Ce que le moteur fait des cartes de l'application : reliées à un numéro provisoire, inconnues, sans script.

    Une carte inconnue ou sans script se joue sans effet. Un monstre Normal (hors Pendule) et un Jeton n'ont pas de
    script ; une illustration alternative prend celui de l'originale.
    """
    reliees, inconnues, sans_script = [], [], []
    for code in sorted(set(codes)):
        if not base.existe(code):
            inconnues.append(code)
            continue
        moteur = base.code_moteur(code)
        if moteur != code:
            reliees.append({"code": code, "moteur": moteur})
        type_ = base.type(code)
        sans_effet_a_jouer = type_ & TYPE_TOKEN or (type_ & TYPE_NORMAL and not type_ & TYPE_PENDULUM)
        if not sans_effet_a_jouer and scripts.lire(f"c{base.code_script(code)}.lua") is None:
            sans_script.append(code)
    return {"reliees": reliees, "inconnues": inconnues, "sansScript": sans_script}


def _cle(nom: str) -> str:
    """Nom sans casse, accents ni ponctuation."""
    ascii_ = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", ascii_.lower())


def _famille(type_ygoprodeck: str) -> int:
    """Famille de la carte dans les bases du moteur ; 0 pour une Compétence, qui ne se joue pas dans un duel."""
    if "Skill" in type_ygoprodeck:
        return 0
    if "Spell" in type_ygoprodeck:
        return TYPE_SPELL
    return TYPE_TRAP if "Trap" in type_ygoprodeck else TYPE_MONSTER


if __name__ == "__main__":
    connus = numeros_connus()
    nouveaux = {**connus, **apparier(CardDatabase(), cartes_recentes_ygoprodeck())}
    ecrire_numeros(FICHIER_CONNUS, nouveaux)
    print(f"{FICHIER_CONNUS.name} : {len(connus)} → {len(nouveaux)} cartes")
