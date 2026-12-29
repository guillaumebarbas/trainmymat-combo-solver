"""Mesure l'écart entre deux façons de jouer du bot : duels bot contre bot, à decks et à mains identiques.

Usage : .venv/bin/python -m outils.mesurer_bot <decks.json> --paire difficile facile --duels 100 --graine 1

`decks.json` : liste de decks {"name", "main": [codes], "extra": [codes]}, avec "savoir" s'ils ont été appris
(`outils/apprendre_decks.py`). Chaque tirage (deux decks, deux mains, une graine) se joue deux fois en échangeant les
niveaux : la chance du tirage profite autant à l'un qu'à l'autre. Garder des graines pour régler les niveaux et d'autres
pour la mesure finale. Les données de cartes sont celles du service (`COMBO_SOLVER_CARTES_DOSSIER`), à défaut celles de
`vendor/`.

Une paire nomme des niveaux du bot, ou l'une de ces références, au temps de réflexion de Difficile :
- `avant` : le bot sans apport ;
- `actuel` : Difficile quand il posait encore ses handtraps au premier tour et ne comptait pas les verrous. Il joue avec
  `ancien_savoir`, ce que le deck avait appris alors, s'il est dans le fichier.
`avant+savoir` n'ajoute que cet apport, réglé comme en Difficile ; `difficile+verrous=2` essaie un autre réglage. L'API
ne connaît pas ces noms.
"""

import argparse
import json
import math
import random
import statistics
from collections import Counter
from dataclasses import dataclass, replace
from multiprocessing import get_context
from pathlib import Path

from solver.bot.arene import MAIN_DE_DEPART, Bilan, duel_de_bots
from solver.bot.niveaux import NIVEAUX, Niveau
from solver.bot.recherche import Apports, Effort
from solver.bot.savoir import Savoir
from solver.cartes import donnees_du_service
from solver.simulateur import MAX_TOURS, Adversaire, PartieSimulee

AVANT = Niveau("avant", tour=Effort(secondes=3.5, essais=2000), reponse=Effort(secondes=1.2, essais=200),
               apports=Apports(garder_handtraps=False))
ACTUEL = replace(AVANT, nom="actuel", apports=replace(NIVEAUX["difficile"].apports, verrous=0, garder_handtraps=False))
REFERENCES = {reference.nom: reference for reference in (AVANT, ACTUEL)}
APPORTS = tuple(Apports.__dataclass_fields__)


@dataclass(frozen=True)
class Duel:
    partie: PartieSimulee
    decks: tuple[str, str]
    niveaux: tuple[str, str]  # celui qui commence, puis l'autre
    reserve: tuple[int, ...]
    temps: float  # part du temps de réflexion
    savoirs: tuple[list, list] = ([], [])  # ce que le bot a appris de chaque deck ; ne sert qu'aux niveaux qui ont cet apport


def niveau(nom: str, temps: float = 1) -> Niveau:
    """Niveau du bot ou référence, avec les apports nommés après des `+`."""
    base, *ajouts = nom.split("+")
    connus = NIVEAUX | REFERENCES
    reglages = dict(ajout.partition("=")[::2] for ajout in ajouts)
    if base not in connus or not set(reglages) <= set(APPORTS):
        raise argparse.ArgumentTypeError(f"{nom} : attendu {', '.join(connus)}, puis [+{'][+'.join(APPORTS)}]")
    lu = connus[base]
    apports = replace(lu.apports, **{apport: float(valeur) if valeur else getattr(NIVEAUX["difficile"].apports, apport)
                                     for apport, valeur in reglages.items()})
    return replace(lu, nom=nom, apports=apports, tour=_au_prorata(lu.tour, temps), reponse=_au_prorata(lu.reponse, temps))


def _au_prorata(effort: Effort, temps: float) -> Effort:
    return replace(effort, secondes=effort.secondes * temps)


def reserve_des(decks: list[dict]) -> tuple[int, ...]:
    """Cartes jouées par ces decks : ce que le bot imagine dans les zones cachées."""
    return tuple(sorted({code for deck in decks for code in deck["main"] + deck["extra"]}))


def tirer(decks: list[dict], paire: tuple[str, str], duels: int, graine: int, temps: float = 1) -> list[Duel]:
    reserve, tirages = reserve_des(decks), []
    for numero in range(math.ceil(duels / 2)):
        alea = random.Random(f"{graine} {numero}")
        premier, second = alea.sample(decks, 2)
        mains = [tuple(alea.sample(deck["main"], MAIN_DE_DEPART)) for deck in (premier, second)]
        partie = PartieSimulee(
            deck=tuple(premier["main"]), extra=tuple(premier["extra"]), main=mains[0], graine=alea.getrandbits(32),
            tours=MAX_TOURS, adversaire=Adversaire(tuple(second["main"]), tuple(second["extra"]), mains[1]))
        tirages += [Duel(partie, (premier["name"], second["name"]), niveaux, reserve, temps,
                         tuple(_savoir(deck, nom) for deck, nom in zip((premier, second), niveaux)))
                    for niveaux in (paire, paire[::-1])]
    return tirages[:duels]


def _savoir(deck: dict, nom: str) -> list:
    """Ce que ce niveau a appris du deck : l'ancien savoir pour `actuel`."""
    ancien = nom.split("+")[0] == ACTUEL.nom
    return deck.get("ancien_savoir" if ancien else "savoir") or []


def jouer(duel: Duel) -> Bilan:
    premier, second = (niveau(nom, duel.temps) for nom in duel.niveaux)
    return duel_de_bots(donnees_du_service().actives().moteur(), duel.partie, (premier, second), duel.reserve,
                         tuple(Savoir.lire(savoir) for savoir in duel.savoirs))


def incertitude(victoires: int, total: int) -> tuple[float, float]:
    """Intervalle de Wilson à 95 %, en pourcentage."""
    z, part = 1.96, victoires / total
    centre, marge = part + z * z / (2 * total), z * math.sqrt(part * (1 - part) / total + z * z / (4 * total * total))
    return tuple(100 * borne / (1 + z * z / total) for borne in (centre - marge, centre + marge))


def resumer(paire: tuple[str, str], joues: list[tuple[Duel, Bilan]]) -> str:
    fort, faible = paire
    vainqueurs = Counter(_vainqueur(duel, bilan) for duel, bilan in joues)
    bas, haut = incertitude(vainqueurs[fort], len(joues))
    lignes = [f"{fort} contre {faible} : {vainqueurs[fort]} victoires sur {len(joues)} (95 % : {bas:.0f} à {haut:.0f} %), "
              f"{vainqueurs[faible]} défaites, {vainqueurs['sans gagnant']} sans gagnant",
              f"  premier joueur vainqueur {sum(bilan.gagnant == 0 for _, bilan in joues)} fois ; tours : médiane "
              f"{statistics.median(b.tours for _, b in joues)}, max {max(b.tours for _, b in joues)} ; choix : médiane "
              f"{statistics.median(b.choix for _, b in joues)}, max {max(b.choix for _, b in joues)} ; "
              f"coups refusés {sum(b.refus for _, b in joues)}"]
    for nom in paire:
        reflexions = [secondes for duel, bilan in joues for camp in (0, 1) if duel.niveaux[camp] == nom
                      for secondes in bilan.reflexions[camp]]
        lignes.append(f"  {nom} : {len(reflexions) / len(joues):.0f} réflexions par duel, "
                      f"moyenne {statistics.fmean(reflexions):.2f} s, max {max(reflexions):.2f} s")
    return "\n".join(lignes + _par_deck(fort, joues))


def _vainqueur(duel: Duel, bilan: Bilan) -> str:
    return duel.niveaux[bilan.gagnant] if bilan.gagnant in (0, 1) else "sans gagnant"


def _par_deck(fort: str, joues: list[tuple[Duel, Bilan]]) -> list[str]:
    """Victoires de `fort` quand il joue ce deck : un gain porté par un seul deck se voit."""
    joues_par_fort = [(duel.decks[duel.niveaux.index(fort)], _vainqueur(duel, bilan) == fort) for duel, bilan in joues]
    duels, victoires = Counter(nom for nom, _ in joues_par_fort), Counter(nom for nom, gagne in joues_par_fort if gagne)
    return [f"  {len(duels)} decks joués par {fort} : "
            + ", ".join(f"{nom} {victoires[nom]}/{nombre}" for nom, nombre in duels.most_common())]


def main():
    options = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    options.add_argument("decks", type=Path)
    options.add_argument("--paire", nargs=2, type=lambda nom: niveau(nom).nom, default=("difficile", "facile"),
                         metavar=("FORT", "FAIBLE"))
    options.add_argument("--duels", type=int, default=100)
    options.add_argument("--graine", type=int, default=1)
    options.add_argument("--processus", type=int, default=4)
    options.add_argument("--temps", type=float, default=1, help="part du temps de réflexion, pour régler plus vite")
    lues = options.parse_args()
    paire = tuple(lues.paire)
    duels = tirer(json.loads(lues.decks.read_text()), paire, lues.duels, lues.graine, lues.temps)
    with get_context("spawn").Pool(lues.processus) as processus:
        joues = list(zip(duels, processus.imap(jouer, duels, chunksize=1)))
    print(resumer(paire, joues))


if __name__ == "__main__":
    main()
