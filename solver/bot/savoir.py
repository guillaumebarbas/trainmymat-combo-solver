"""Ce que le bot a appris d'un deck : les actions que ses meilleurs tours préfèrent, avec la carte qui les a amenées.

Une action se décrit par sa carte et son effet, jamais par la clé d'une décision : elle se reconnaît ainsi dans un autre
duel et un autre processus. Une action absente du duel ne sert pas, une action inconnue garde ses chances de départ : un
savoir périmé ou d'un autre deck ne bloque donc jamais le bot.
"""

import math
from collections.abc import Iterable

from .position import Decision

type Action = tuple[int, str, int, int]  # (carte qui agit, ou 0 pour toutes ; action ; carte choisie ; effet)

# Façon de jouer du bot. À augmenter à la main quand ses règles ou ses réglages changent ce qu'il apprend : le backend fait
# alors réapprendre chaque deck une fois, la nuit, et l'ancien savoir sert en attendant.
VERSION_DU_BOT = 2
PARTOUT = 0
FORCE_MAX = 5  # au-delà, le bot n'essaierait plus rien d'autre
JOUER_UNE_CARTE = {"commande", "combat", "chaine"}
ACTIONS_MAX = 1200  # taille bornée : le savoir voyage avec chaque coup


class Savoir:
    def __init__(self, preferences: dict[Action, float] | None = None):
        self._preferences = preferences or {}

    @classmethod
    def lire(cls, lignes: Iterable) -> "Savoir":
        """Savoir écrit par `ecrire` ; une ligne d'un autre format, donc d'une autre version, est ignorée."""
        preferences = {}
        for ligne in lignes:
            match ligne:
                case [int(carte), str(action), int(code), int(effet), int() | float() as force]:
                    preferences[carte, action, code, effet] = max(-FORCE_MAX, min(FORCE_MAX, force))
        return cls(preferences)

    def ecrire(self) -> list[list]:
        """Préférences les plus nettes, en JSON : [carte qui agit, action, carte choisie, effet, force]."""
        nettes = sorted(self._preferences.items(), key=lambda preference: (-abs(preference[1]), preference[0]))[:ACTIONS_MAX]
        return [[*action, round(force, 2)] for action, force in nettes if round(force, 2)]

    def chances(self, decision: Decision, carte: int, part: float) -> list[float]:
        """Ce qui multiplie les chances de chaque option quand `carte` vient d'agir ; `part` atténue ce qui est appris."""
        return [math.exp(part * max(-FORCE_MAX, min(FORCE_MAX, self._force(option)))) for option in _actions(decision, carte)]

    def renforcer(self, decision: Decision, carte: int, retenues: tuple[int, ...], chances: list[float], pas: float):
        """Rapproche les préférences du choix retenu, d'autant plus qu'il était peu probable (`chances` : avant ce choix)."""
        total = sum(chances)
        for rang, option in enumerate(_actions(decision, carte)):
            ecart = pas * ((rang in retenues) - len(retenues) * chances[rang] / total)
            for action in option:
                self._preferences[action] = self._preferences.get(action, 0) + ecart

    def _force(self, option: tuple[Action, Action]) -> float:
        return sum(self._preferences.get(action, 0) for action in option)


def _actions(decision: Decision, carte: int) -> list[tuple[Action, Action]]:
    """Chaque option deux fois : quelle que soit la carte qui agit, et avec elle."""
    indice = decision.exposee.description
    libelles = [(libelle(action, precisions), code, effet or indice)
                for action, code, _, _, _, effet, precisions in decision.options]
    return [((PARTOUT, *libelle), (carte, *libelle)) for libelle in libelles]


def libelle(action: str, precisions: tuple) -> str:
    """Action et ses précisions (position, valeur annoncée…), écrites de la même façon d'un duel à l'autre."""
    return " ".join((action, *(str(valeur) for _, valeur in precisions)))


def carte_qui_agit(decision: Decision, indices: tuple[int, ...], carte: int) -> int:
    """Carte dont l'effet amène les prochaines décisions : la dernière jouée, sinon la même qu'avant."""
    if decision.type not in JOUER_UNE_CARTE:
        return carte
    return decision.options[indices[0]][1] or carte
