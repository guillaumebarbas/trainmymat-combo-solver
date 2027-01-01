"""Les trois niveaux du bot : le même joueur, avec plus ou moins de réflexion.

Un niveau ne donne jamais au bot une carte ni une information de plus. Tous les réglages sont ici ; après chaque
changement, `outils/mesurer_bot.py` dit si l'écart entre les niveaux tient encore.
"""

import random
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace

from ..ocg import Engine
from ..simulateur import Choix, PartieSimulee
from .lignes import Ligne
from .position import CoupPrevu, Position, position_du_bot
from .recherche import DELAI_DE_REPLI, Apports, Effort, choisir, coups_du_bot
from .savoir import Savoir

FINITION = 2 * DELAI_DE_REPLI  # secondes gardées après la recherche : rejouer la suite choisie, sinon un coup simple


@dataclass(frozen=True)
class Niveau:
    nom: str
    tour: Effort  # pour préparer son tour entier
    reponse: Effort  # pour chaque fenêtre pendant le tour de l'autre camp
    reponses_ratees: float = 0  # part de ces fenêtres où il passe sans réfléchir
    apports: Apports = Apports()

    def effort(self, position: Position) -> Effort:
        return self.tour if position.tour_du_bot else self.reponse

    def rate(self, position: Position, alea: random.Random) -> bool:
        return not position.tour_du_bot and bool(position.decision.passer()) and alea.random() < self.reponses_ratees


# Facile garde sa force d'avant, pour découvrir un deck.
APPORTS = Apports(interruptions=8, verrous=40, savoir=1, reponses=0.5, variation=0.6, finir=0.2, manches=True, combat=0.9,
                  ensemble=3, marge=2, sans_doublon=True, prudent=True, lignes=5,
                  main_melangee=True, revoir=True)

NIVEAUX = {niveau.nom: niveau for niveau in (
    Niveau("facile", tour=Effort(secondes=0.3, essais=12), reponse=Effort(secondes=0.3, essais=8), reponses_ratees=0.5),
    Niveau("normal", tour=Effort(secondes=1.5, essais=100), reponse=Effort(secondes=0.6, essais=40), apports=APPORTS),
    Niveau("difficile", tour=Effort(secondes=3.5, essais=2000), reponse=Effort(secondes=1.2, essais=200), apports=APPORTS),
)}


def reflechir(engine: Engine, partie: PartieSimulee, choix: list[Choix], camp: int, reserve: Iterable[int], niveau: Niveau,
              savoir: Savoir | None = None, echeance: float | None = None,
              horloge: Callable[[], float] = time.monotonic, lignes: Sequence[Ligne] = ()) -> list[Choix]:
    """Choix du bot à la décision en cours : au moins un, puis la suite prévue de son tour, à jouer tant que la partie
    pose les décisions attendues (empreintes). `savoir` : ce qu'il a appris de son deck ; `lignes` : les combos qu'il en connaît.
    `echeance` (heure de `horloge`) raccourcit une réflexion partie en retard."""
    alea = random.Random(f"{partie.graine} {len(choix)} {niveau.nom}")
    with position_du_bot(engine, partie, choix, camp, reserve) as position:
        if niveau.rate(position, alea):
            return [position.decision.choix(position.decision.passer())]
        effort = replace(niveau.effort(position), horloge=horloge)
        if echeance is not None:
            effort = replace(effort, secondes=max(0.0, min(effort.secondes, echeance - FINITION - horloge())))
        return coups_du_bot(position, effort, alea, niveau.apports, savoir, lignes)


def prevoir(position: Position, niveau: Niveau, alea: random.Random, savoir: Savoir | None = None,
            lignes: Sequence[Ligne] = ()) -> list[CoupPrevu]:
    """Même réflexion, pour un duel déjà en cours dans ce processus (`arene.py`)."""
    if niveau.rate(position, alea):
        return [CoupPrevu(position.decision.cle, position.decision.passer())]
    return choisir(position, niveau.effort(position), alea, niveau.apports, savoir, lignes)
