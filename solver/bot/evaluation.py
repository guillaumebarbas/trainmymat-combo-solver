"""Note d'un terrain, vue par le bot : plus elle est haute, plus la position lui est favorable.

À régler seule, avec `outils/mesurer_bot.py` : la recherche et les niveaux n'en dépendent pas.
"""

from ..ocg import (
    LOCATION_GRAVE, LOCATION_HAND, LOCATION_MZONE, LOCATION_SZONE, POS_FACEDOWN)
from .interruptions import interruptions
from .position import TYPES_EXTRA, Deroulement, face_cachee

VICTOIRE = 1e6
MONSTRE, MONSTRE_EXTRA = 10, 18
POSEE, MAGIE_PIEGE_RECTO = 6, 4
CIMETIERE, MAIN = 0.3, 3
CAMP_ADVERSE = 1.3  # ce que l'autre camp garde coûte plus que ce que le bot gagne : il doit aussi casser son terrain
POINTS_DE_VIE = 1 / 200


def noter(essai: Deroulement, interruption: float = 0) -> float:
    """`interruption` : points d'une carte visible qui peut annuler un coup pendant le tour de l'autre camp. Celles du bot ne
    comptent que si ce tour vient ensuite : en répondant, il ne gagne rien à les garder."""
    if essai.gagnant is not None:
        return VICTOIRE if essai.gagnant == essai.camp else -VICTOIRE if essai.gagnant == 1 - essai.camp else 0
    camp, autre = essai.camp, 1 - essai.camp
    vie = essai.points_de_vie()
    note = _cartes(essai, camp) - CAMP_ADVERSE * _cartes(essai, autre) + (vie[camp] - vie[autre]) * POINTS_DE_VIE
    if interruption:
        siennes = _interruptions(essai, camp) if essai.joueur_du_tour == autre else 0
        note += interruption * (siennes - CAMP_ADVERSE * _interruptions(essai, autre))
    return note


def _cartes(essai: Deroulement, joueur: int) -> float:
    duel, type_ = essai.duel, essai.duel.engine.base.type
    monstres = sum(MONSTRE_EXTRA if type_(code) & TYPES_EXTRA else MONSTRE
                   for code, _ in duel.cartes(joueur, LOCATION_MZONE) if code)
    magies_pieges = sum(POSEE if position & POS_FACEDOWN else MAGIE_PIEGE_RECTO
                        for code, position in duel.cartes(joueur, LOCATION_SZONE) if code)
    return (monstres + magies_pieges + CIMETIERE * len(duel.cartes(joueur, LOCATION_GRAVE))
            + MAIN * len(duel.cartes(joueur, LOCATION_HAND)))


def _interruptions(essai: Deroulement, joueur: int) -> float:
    """Interruptions que le bot peut compter chez ce joueur. Un second exemplaire n'ajoute rien : la plupart de ces effets
    ne se jouent qu'une fois par tour."""
    force = interruptions(essai.duel.engine).force
    visibles = {(code, zone, position & POS_FACEDOWN) for zone in (LOCATION_MZONE, LOCATION_SZONE, LOCATION_HAND, LOCATION_GRAVE)
                for code, position in essai.duel.cartes(joueur, zone)
                if code and (joueur == essai.camp or not face_cachee(zone, position))}
    return sum(force(code, zone, position) for code, zone, position in visibles)
