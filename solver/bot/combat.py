"""Phase de combat dans un essai : qui attaque, et quel monstre, d'après l'ATK et la DEF que chacun voit.

Au hasard, un monstre se jette aussi souvent sur plus fort que lui que sur une proie. Ce module ne lit que les monstres
face recto du terrain : la DEF d'un monstre posé reste une inconnue pour celui qui l'attaque.
"""

from collections.abc import Container

from ..ocg import LOCATION_MZONE, POS_FACEDOWN, QUERY_ATTACK, QUERY_DEFENSE, QUERY_POSITION
from .position import Decision, Deroulement

POS_DEFENSE = 0xC
DESTRUCTION = 2000  # points de vie que vaut un monstre détruit au combat, en plus des dommages
POSE = 200  # attaquer un monstre posé : sans doute utile, sans certitude
ECONOMIE = 0.01  # à résultat égal, le plus faible des attaquants suffisants


def attaque_utile(decision: Decision, essai: Deroulement) -> int | None:
    """Rang de l'attaque qui rapporte le plus ; None si aucune ne vaut mieux que de s'abstenir."""
    gains = {rang: gain - ECONOMIE * atk for rang, (gain, atk) in _attaques(decision, essai).items()}
    meilleur = max(gains, key=gains.__getitem__, default=None)
    return meilleur if meilleur is not None and gains[meilleur] > 0 else None


def attaques_a_perte(decision: Decision, essai: Deroulement) -> list[int]:
    """Rangs des attaques où chaque cible visible fait perdre quelque chose à l'attaquant."""
    return [rang for rang, (gain, _) in _attaques(decision, essai).items() if gain < 0]


def cible_utile(decision: Decision, attaquant: int, essai: Deroulement) -> int | None:
    """Rang de la cible que cet attaquant (sa zone) a le plus d'intérêt à viser ; None si le choix ne porte pas sur elles."""
    siens, autres = _monstres(essai, decision.joueur), _monstres(essai, 1 - decision.joueur)
    if attaquant not in siens:
        return None
    gains = {rang: _gain(siens[attaquant]["atk"], autres[sequence])
             for rang, (_, _, camp, zone, sequence, *_) in enumerate(decision.options)
             if zone == LOCATION_MZONE and camp != decision.joueur and sequence in autres}
    return max(gains, key=gains.__getitem__, default=None)


def attaque_mortelle(essai: Deroulement, camp: int, sans: Container[int] = ()) -> bool:
    """Les monstres visibles de l'autre camp suffisent-ils à faire perdre `camp` à leur prochain combat ? Chaque défenseur
    en retient un, le plus faible qui le batte. `sans` : zones de ses monstres à ne pas compter."""
    attaquants = sorted(carte["atk"] for carte in _monstres(essai, 1 - camp).values() if not carte["position"] & POS_FACEDOWN)
    dommages, passage = 0, True
    for defenseur in (carte for zone, carte in _monstres(essai, camp).items() if zone not in sans):
        en_defense = bool(defenseur["position"] & POS_DEFENSE)
        suffisant = next((atk for atk in attaquants if (atk > defenseur["def"] if en_defense else atk >= defenseur["atk"])), None)
        if suffisant is None:
            passage = False  # tant qu'il tient, personne n'attaque directement
            continue
        attaquants.remove(suffisant)
        dommages += 0 if en_defense else suffisant - defenseur["atk"]
    return dommages + (sum(attaquants) if passage else 0) >= essai.points_de_vie()[camp]


def _attaques(decision: Decision, essai: Deroulement) -> dict[int, tuple[float, int]]:
    """Pour chaque attaque permise, ce que rapporte sa meilleure cible et l'ATK de l'attaquant."""
    siens, autres = _monstres(essai, decision.joueur), _monstres(essai, 1 - decision.joueur)
    attaques = {}
    for rang, (action, _, _, _, sequence, _, precisions) in enumerate(decision.options):
        if action != "attaque" or not (attaquant := siens.get(sequence)):
            continue
        cibles = [_gain(attaquant["atk"], cible) for cible in autres.values()]
        if dict(precisions).get("direct"):
            cibles.append(attaquant["atk"])
        attaques[rang] = max(cibles, default=0), attaquant["atk"]
    return attaques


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
