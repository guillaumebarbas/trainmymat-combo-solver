"""Duel entre deux bots, pour les tests et pour mesurer l'écart entre les niveaux (`outils/mesurer_bot.py`)."""

import random
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from ..ocg import Engine
from ..simulateur import MAX_TOURS, DecisionNonSupportee, PartieSimulee, _duel
from .lignes import Ligne
from .niveaux import Niveau, prevoir
from .position import CoupPrevu, CoupRefuse, Decision, Deroulement, Position, Reserve
from .recherche import coup_simple
from .savoir import Savoir

LIMITE_CHOIX = 1500  # celle de l'API
MAIN_DE_DEPART = 5


@dataclass
class Bilan:
    gagnant: int | None = None  # None : partie arrêtée par une limite
    tours: int = 0
    choix: int = 0
    refus: int = 0
    reflexions: tuple[list[float], list[float]] = field(default_factory=lambda: ([], []))  # secondes, par camp


def duel_de_bots(engine: Engine, partie: PartieSimulee, niveaux: tuple[Niveau, Niveau], reserve: Iterable[int],
                 savoirs: tuple[Savoir | None, Savoir | None] = (None, None), tours: int = MAX_TOURS,
                 suivre: Callable[[Deroulement, Decision, CoupPrevu], None] | None = None,
                 lignes: tuple[Sequence[Ligne], Sequence[Ligne]] = ((), ())) -> Bilan:
    """`savoirs` : ce que chaque camp a appris de son deck ; `lignes` : les combos qu'il en connaît. `suivre` reçoit chaque
    coup, juste avant qu'il soit joué."""
    imaginables, alea, bilan = Reserve.depuis(engine, reserve), random.Random(partie.graine), Bilan()
    suites: tuple[list[CoupPrevu], list[CoupPrevu]] = ([], [])
    with _duel(engine, partie) as duel:
        duel.precharger(imaginables.cartes)
        deroulement = Deroulement(duel, 0)
        decision = deroulement.suivante()
        while decision is not None and deroulement.tour <= tours and bilan.choix < LIMITE_CHOIX:
            camp = deroulement.camp = decision.joueur
            position = Position(deroulement, decision, imaginables)
            suite = suites[camp]
            if not suite or not suite[0].repond_a(decision):
                debut = time.monotonic()
                suite[:] = prevoir(position, niveaux[camp], alea, savoirs[camp], lignes[camp])
                bilan.reflexions[camp].append(time.monotonic() - debut)
            coup = suite.pop(0)
            bilan.choix += 1
            if suivre:
                suivre(deroulement, decision, coup)
            try:
                deroulement.repondre(decision, coup.indices, coup.valeur)
                decision = deroulement.suivante()
            except CoupRefuse:
                bilan.refus += 1
                suite.clear()
                coup = coup_simple(position)
                deroulement.repondre(decision, coup.indices, coup.valeur)
                decision = deroulement.suivante()
            except DecisionNonSupportee:
                break
        bilan.gagnant, bilan.tours = deroulement.gagnant, deroulement.tour
    return bilan
