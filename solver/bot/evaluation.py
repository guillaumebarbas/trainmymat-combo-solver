"""Note d'un terrain, vue par le bot : plus elle est haute, plus la position lui est favorable.

À régler seule, avec `outils/mesurer_bot.py` : la recherche et les niveaux n'en dépendent pas.
"""

from collections.abc import Callable, Container

from ..ocg import (
    LOCATION_GRAVE, LOCATION_HAND, LOCATION_MZONE, LOCATION_SZONE, POS_FACEDOWN)
from .combat import attaque_mortelle
from .interruptions import interruptions
from .position import TYPES_EXTRA, Deroulement, face_cachee

VICTOIRE = 1e6
MONSTRE, MONSTRE_EXTRA = 10, 18
POSEE, MAGIE_PIEGE_RECTO = 6, 4
CIMETIERE, MAIN = 0.3, 3
CAMP_ADVERSE = 1.3  # ce que l'autre camp garde coûte plus que ce que le bot gagne : il doit aussi casser son terrain
POINTS_DE_VIE = 1 / 200
DANGER = 30  # finir son tour face à des attaquants visibles qui suffisent à le faire perdre
PERDUE = 100  # handtrap sortie de sa main pour rien : aucun terrain ne la vaut


def noter(essai: Deroulement, interruption: float = 0, verrou: float = 0, garder_handtraps: bool = False) -> float:
    """`interruption` : points d'une carte visible qui peut annuler un coup pendant le tour de l'autre camp. Celles du bot ne
    comptent que si ce tour vient ensuite : en répondant, il ne gagne rien à les garder. `verrou` : points d'une carte visible
    qui interdit à l'autre camp d'activer ; elle sert tant qu'elle reste en place, donc à tous les tours. `garder_handtraps` :
    une handtrap laissée sur le terrain ne vaut plus rien, et coûte cher au tour où il la sort, même s'il gagne sans elle ;
    sauf si elle seule arrête une attaque visible qui le ferait perdre."""
    camp, autre = essai.camp, 1 - essai.camp
    if essai.gagnant is not None:
        perdues = sorties_pour_rien(essai, essai.tour) if garder_handtraps and essai.gagnant == camp else 0
        return VICTOIRE - PERDUE * perdues if essai.gagnant == camp else -VICTOIRE if essai.gagnant == autre else 0
    vie = essai.points_de_vie()
    note = _cartes(essai, camp) - CAMP_ADVERSE * _cartes(essai, autre) + (vie[camp] - vie[autre]) * POINTS_DE_VIE
    if interruption:
        force = interruptions(essai.duel.engine).force
        siennes = _total(essai, camp, force) if essai.joueur_du_tour == autre else 0
        note += interruption * (siennes - CAMP_ADVERSE * _total(essai, autre, force))
    if verrou:
        force = interruptions(essai.duel.engine).verrou
        note += verrou * (_total(essai, camp, force) - CAMP_ADVERSE * _total(essai, autre, force))
    if garder_handtraps:
        sorties, avant_l_attaque = _handtraps_sur_le_terrain(essai, interruption), essai.joueur_du_tour == autre
        menace = avant_l_attaque and attaque_mortelle(essai, camp)
        utiles = _seul_rempart(essai, sorties)
        perdues = sorties_pour_rien(essai, essai.tour - 1) if avant_l_attaque else 0
        note -= (DANGER if menace else 0) + (0 if utiles else sum(sorties.values()) + PERDUE * perdues)
    return note


def _cartes(essai: Deroulement, joueur: int) -> float:
    duel, type_ = essai.duel, essai.duel.engine.base.type
    monstres = sum(MONSTRE_EXTRA if type_(code) & TYPES_EXTRA else MONSTRE
                   for code, _ in duel.cartes(joueur, LOCATION_MZONE) if code)
    magies_pieges = sum(POSEE if position & POS_FACEDOWN else MAGIE_PIEGE_RECTO
                        for code, position in duel.cartes(joueur, LOCATION_SZONE) if code)
    return (monstres + magies_pieges + CIMETIERE * len(duel.cartes(joueur, LOCATION_GRAVE))
            + MAIN * len(duel.cartes(joueur, LOCATION_HAND)))


def _handtraps_sur_le_terrain(essai: Deroulement, interruption: float) -> dict[int, float]:
    """Ce que chaque handtrap du bot sur le terrain apporte à la note, par zone."""
    lues = interruptions(essai.duel.engine)
    return {zone: MONSTRE + interruption * lues.force(code, LOCATION_MZONE, position)
            for zone, (code, position) in enumerate(essai.duel.cartes(essai.camp, LOCATION_MZONE))
            if code and lues.perdue_sur_le_terrain(code)}


def _seul_rempart(essai: Deroulement, sorties: Container[int]) -> bool:
    """Ces handtraps arrêtent une attaque visible qui, sans elles, ferait perdre le bot au tour suivant."""
    return (essai.joueur_du_tour != essai.camp and bool(sorties) and not attaque_mortelle(essai, essai.camp)
            and attaque_mortelle(essai, essai.camp, sans=sorties))


def perd_une_handtrap(essai: Deroulement, tour: int) -> bool:
    """Une handtrap sortie à ce tour n'a servi ni de matériel, ni de rempart."""
    return sorties_pour_rien(essai, tour) > 0 and not _seul_rempart(essai, _handtraps_sur_le_terrain(essai, 0))


def sorties_pour_rien(essai: Deroulement, tour: int) -> int:
    """Handtraps que le bot a posées ou invoquées à ce tour et qui sont encore sur le terrain : aucune n'a servi de matériel."""
    sur_le_terrain = {code for code, _ in essai.duel.cartes(essai.camp, LOCATION_MZONE) if code}
    return sum((tour, essai.camp, code) in essai.sorties and interruptions(essai.duel.engine).perdue_sur_le_terrain(code)
               for code in sur_le_terrain)


def _total(essai: Deroulement, joueur: int, force: Callable[[int, int, int], float]) -> float:
    """Forces des cartes que le bot voit chez ce joueur. Un second exemplaire n'ajoute rien : la plupart de ces effets ne
    se jouent qu'une fois par tour, et deux verrous identiques n'interdisent pas plus."""
    visibles = {(code, zone, position & POS_FACEDOWN) for zone in (LOCATION_MZONE, LOCATION_SZONE, LOCATION_HAND, LOCATION_GRAVE)
                for code, position in essai.duel.cartes(joueur, zone)
                if code and (joueur == essai.camp or not face_cachee(zone, position))}
    return sum(force(code, zone, position) for code, zone, position in visibles)
