"""Phase de combat dans un essai : qui attaque, et quel monstre, d'après l'ATK et la DEF que chacun voit.

Au hasard, un monstre se jette aussi souvent sur plus fort que lui que sur une proie. Ce module ne lit que les monstres
face recto du terrain : la DEF d'un monstre posé reste une inconnue pour celui qui l'attaque.
"""

from ..ocg import LOCATION_MZONE, POS_FACEDOWN, QUERY_ATTACK, QUERY_DEFENSE, QUERY_POSITION
from .position import Decision, Deroulement

POS_DEFENSE = 0xC
DESTRUCTION = 2000  # points de vie que vaut un monstre détruit au combat, en plus des dommages
POSE = 200  # attaquer un monstre posé : sans doute utile, sans certitude
ECONOMIE = 0.01  # à résultat égal, le plus faible des attaquants suffisants


def attaque_utile(decision: Decision, essai: Deroulement) -> int | None:
    """Rang de l'attaque qui rapporte le plus ; None si aucune ne vaut mieux que de s'abstenir."""
    siens, autres = _monstres(essai, decision.joueur), _monstres(essai, 1 - decision.joueur)
    gains = {}
    for rang, (action, _, camp, zone, sequence, _, precisions) in enumerate(decision.options):
        if action != "attaque" or not (attaquant := siens.get(sequence)):
            continue
        cibles = [_gain(attaquant["atk"], cible) for cible in autres.values()]
        if dict(precisions).get("direct"):
            cibles.append(attaquant["atk"])
        gains[rang] = max(cibles, default=0) - ECONOMIE * attaquant["atk"]
    meilleur = max(gains, key=gains.__getitem__, default=None)
    return meilleur if meilleur is not None and gains[meilleur] > 0 else None


def cible_utile(decision: Decision, attaquant: int, essai: Deroulement) -> int | None:
    """Rang de la cible que cet attaquant (sa zone) a le plus d'intérêt à viser ; None si le choix ne porte pas sur elles."""
    siens, autres = _monstres(essai, decision.joueur), _monstres(essai, 1 - decision.joueur)
    if attaquant not in siens:
        return None
    gains = {rang: _gain(siens[attaquant]["atk"], autres[sequence])
             for rang, (_, _, camp, zone, sequence, *_) in enumerate(decision.options)
             if zone == LOCATION_MZONE and camp != decision.joueur and sequence in autres}
    return max(gains, key=gains.__getitem__, default=None)


def _monstres(essai: Deroulement, joueur: int) -> dict[int, dict]:
    champs = QUERY_POSITION | QUERY_ATTACK | QUERY_DEFENSE
    return {rang: carte for rang, carte in enumerate(essai.duel.details(joueur, LOCATION_MZONE, champs)) if carte}


def _gain(atk: int, cible: dict) -> float:
    if cible["position"] & POS_FACEDOWN:
        return POSE
    en_defense = bool(cible["position"] & POS_DEFENSE)
    ecart = atk - (cible["def"] if en_defense else cible["atk"])
    if en_defense:
        return DESTRUCTION + cible["atk"] / 2 if ecart > 0 else ecart
    if ecart == 0:
        return 0 if atk else -1
    return DESTRUCTION + cible["atk"] / 2 + ecart if ecart > 0 else ecart - DESTRUCTION
