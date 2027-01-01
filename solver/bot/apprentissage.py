"""Apprendre un deck : le bot le joue contre lui-même, avec beaucoup de mains, et retient ce que ses meilleurs tours ont
en commun (`savoir.py`). Chaque tour profite de ce que les précédents ont appris."""

import random
import time
from collections.abc import Callable, Iterable

from ..ocg import Engine
from ..simulateur import Adversaire, PartieSimulee
from .arene import MAIN_DE_DEPART, duel_de_bots
from .niveaux import Niveau
from .position import Decision, Deroulement
from .recherche import Apports, CoupPrevu, Effort, poids, retenue
from .savoir import PARTOUT, Savoir, carte_qui_agit

PAS = 0.5  # part de l'écart rattrapée à chaque choix retenu
TOURS = 3  # commencer, jouer en second, puis poursuivre sur son terrain
# L'autre camp ne répond pas : un tour appris est celui que le deck cherche à jouer.
ELEVE = Niveau("apprentissage", tour=Effort(secondes=3, essais=300), reponse=Effort(secondes=0.3, essais=8), reponses_ratees=1,
               apports=Apports(interruptions=8, verrous=40, savoir=1, variation=0.6, finir=0.2, prudent=True, main_melangee=True))


def apprendre(engine: Engine, main: tuple[int, ...], extra: tuple[int, ...], reserve: Iterable[int], secondes: float,
              graine: int = 0, eleve: Niveau = ELEVE, horloge: Callable[[], float] = time.monotonic,
              su: Savoir | None = None) -> tuple[Savoir, int]:
    """Savoir tiré des duels joués en `secondes`, et leur nombre. Le dernier duel commencé se termine. `su` : ce que le bot
    savait déjà du deck, point de départ du nouveau savoir."""
    savoir = Savoir.lire(su.ecrire() if su else ())
    reserve, alea, duels, fin = tuple(reserve), random.Random(graine), 0, horloge() + secondes
    while horloge() < fin:
        mains = [tuple(alea.sample(main, MAIN_DE_DEPART)) for _ in range(2)]
        partie = PartieSimulee(deck=main, extra=extra, main=mains[0], graine=alea.getrandbits(32), tours=TOURS,
                               adversaire=Adversaire(main, extra, mains[1]))
        duel_de_bots(engine, partie, (eleve, eleve), reserve, (savoir, savoir), TOURS, _Lecon(savoir, eleve.apports).suivre)
        duels += 1
    return savoir, duels


class _Lecon:
    """Tour en cours d'un duel d'apprentissage : la carte qui agit relie un choix à celui qui l'a amené."""

    def __init__(self, savoir: Savoir, apports: Apports):
        self.savoir, self.apports, self.tour, self.carte = savoir, apports, 0, PARTOUT

    def suivre(self, deroulement: Deroulement, decision: Decision, coup: CoupPrevu):
        if decision.joueur != deroulement.joueur_du_tour:
            return
        if deroulement.tour != self.tour:
            self.tour, self.carte = deroulement.tour, PARTOUT
        if len(decision.options) > 1:
            chances = poids(decision, self.savoir.chances(decision, self.carte, 1), self.apports.finir,
                            retenue(decision, deroulement, self.apports))
            self.savoir.renforcer(decision, self.carte, coup.indices, chances, PAS)
        self.carte = carte_qui_agit(decision, coup.indices, self.carte)
