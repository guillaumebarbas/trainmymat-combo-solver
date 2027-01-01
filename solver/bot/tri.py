"""Tri des combos publiés pour le deck d'un bot : chacun est rejoué, traduit (`lignes.py`), puis essayé avec les cartes du
bot. Les lignes qui améliorent le plus son terrain sont celles qu'il essaiera en duel."""

import random
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from functools import partial
from statistics import fmean
from typing import NamedTuple

from ..ocg import LOCATION_HAND, Engine
from ..simulateur import Adversaire, Choix, LigneNonRejouee, PartieInvalide, PartieSimulee, valider
from .arene import MAIN_DE_DEPART
from .lignes import Guide, Ligne, traduire
from .niveaux import NIVEAUX
from .position import Position, position_du_bot
from .recherche import Essai, jouer_un_essai

COMBOS_MAX = 40  # combos proposés pour un deck
GARDEES = 12  # lignes rendues : le bot n'essaie en duel que les premières jouables avec sa main (`Apports.lignes`)
SECONDES = 120  # au-delà, il rend ce qu'il a trié : les combos arrivent du plus proche au moins proche du deck
TIRAGES = 4  # mains et decks différents pour chaque ligne : elle ne doit rien à une bonne pioche
DELAI = 5  # secondes pour un essai : un effet qui tourne en rond ne retient pas les autres combos
NE_RIEN_FAIRE = Ligne(())


class Combo(NamedTuple):
    """Combo publié : la partie où il a été enregistré, et chacune de ses lignes depuis le début de cette partie."""
    repere: str  # celui du backend, rendu tel quel
    partie: PartieSimulee
    joueur: int  # joueur du moteur tenu par l'auteur
    lignes: tuple[list[Choix], ...]

    @property
    def main(self) -> tuple[int, ...]:
        return self.partie.adversaire.main if self.joueur and self.partie.adversaire else self.partie.main


class LigneTriee(NamedTuple):
    repere: str
    ligne: Ligne


def trier(engine: Engine, deck: tuple[int, ...], extra: tuple[int, ...], reserve: Iterable[int], combos: Iterable[Combo],
          secondes: float = SECONDES, gardees: int = GARDEES, horloge: Callable[[], float] = time.monotonic) -> list[LigneTriee]:
    """Les lignes qui valent mieux que finir son tour sans rien jouer, la meilleure de chaque combo d'abord : deux variantes
    d'un même combo commencent par les mêmes cartes."""
    reserve, fin = tuple(reserve), horloge() + secondes
    classees: list[tuple[int, float, LigneTriee]] = []
    for combo in combos:
        if horloge() >= fin:
            break
        gains = {ligne: gain for ligne in _traduites(engine, combo) if (depart := _depart(ligne, combo.main, deck))
                 and (gain := _gain(engine, ligne, depart, deck, extra, reserve)) > 0}
        siennes = sorted(gains, key=gains.__getitem__, reverse=True)
        classees += [(rang, -gains[ligne], LigneTriee(combo.repere, ligne)) for rang, ligne in enumerate(siennes)]
    uniques: dict[Ligne, LigneTriee] = {}
    for _, _, triee in sorted(classees, key=lambda classee: classee[:2]):
        uniques.setdefault(triee.ligne, triee)
    return list(uniques.values())[:gardees]


def _traduites(engine: Engine, combo: Combo) -> Iterator[Ligne]:
    for choix in combo.lignes:
        try:
            valider(combo.partie)
            yield traduire(engine, combo.partie, choix, combo.joueur)
        except (PartieInvalide, LigneNonRejouee):
            continue


def _depart(ligne: Ligne, main: tuple[int, ...], deck: tuple[int, ...]) -> list[int]:
    """Cartes de la main de départ de l'auteur que le deck possède ; aucune s'il lui manque toutes celles que la ligne joue."""
    possedees = list((Counter(main) & Counter(deck)).elements())
    jouees = {choisie.code for etape in ligne.etapes for choisie in etape.choisies
              if not choisie.camp and choisie.zone == LOCATION_HAND}
    return possedees[:MAIN_DE_DEPART] if jouees.intersection(possedees) else []


def _gain(engine: Engine, ligne: Ligne, depart: list[int], deck: tuple[int, ...], extra: tuple[int, ...],
          reserve: tuple[int, ...]) -> float:
    """Ce que la ligne ajoute au terrain final, en moyenne, avec ce départ complété par d'autres cartes du deck."""
    gains = []
    for tirage in range(TIRAGES):
        alea = random.Random(tirage)
        reste = list((Counter(deck) - Counter(depart)).elements())
        main = (*depart, *alea.sample(reste, MAIN_DE_DEPART - len(depart)))
        # Sans carte en main, l'autre camp ne répond à rien : seule la ligne est jugée.
        partie = PartieSimulee(deck, extra, main, alea.getrandbits(32), Adversaire(deck, extra, ()), tours=99)
        with position_du_bot(engine, partie, [], 0, reserve) as position:
            suivie, rien = (_note(position, Guide(essayee, stricte=True), tirage) for essayee in (ligne, NE_RIEN_FAIRE))
        if suivie is not None and rien is not None:
            gains.append(suivie - rien)
    return fmean(gains) if gains else 0


def _note(position: Position, guide: Guide, graine: int) -> float | None:
    """Note du terrain quand le bot, en Difficile, ne joue que cette ligne."""
    essai, apports = Essai((), graine, guide=guide), NIVEAUX["difficile"].apports
    jouer = partial(jouer_un_essai, position.decision, essai, random.Random(graine), apports, None, ())
    suite = position.essayer(jouer, graine, DELAI)
    return suite and suite.note
