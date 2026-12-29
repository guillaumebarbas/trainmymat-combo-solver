"""Choix des coups du bot : la partie qu'une IA entraînée remplacera.

En entrée, une position telle que le bot la voit ; en sortie, un coup et la suite qu'il prévoit. Pendant son tour, il
essaie des tours entiers dans le moteur de règles et garde le meilleur. Pendant celui de l'autre camp, il compare ses
réponses, « passer » compris, en imaginant plusieurs fois la fin du tour.
"""

import random
import time
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from functools import partial
from itertools import combinations, islice
from math import ceil, log2
from statistics import fmean
from typing import NamedTuple

from ..simulateur import MULTIPLES, VALEUR_LIBRE, Choix
from ..ocg import LOCATION_HAND
from .combat import attaque_utile, cible_utile
from .evaluation import noter
from .interruptions import interruptions
from .position import Decision, Deroulement, Enfant, Position
from .savoir import PARTOUT, Savoir, carte_qui_agit

# Chances de tirer une action plutôt qu'une autre dans une suite au hasard : agir d'abord, finir le tour ensuite.
POIDS = {"activation": 6, "invocation-speciale": 6, "invocation-normale": 5, "attaque": 8, "poser-magie-piege": 2,
         "poser-monstre": 1, "changer-position": 0.3, "phase-de-combat": 1.5, "oui": 3, "retirer": 0.1,
         "annuler": 0.2}
REVENIR = ("retirer", "annuler")  # défaire son dernier choix : le bot tournerait en rond
INVOQUER_UNE_HANDTRAP = 0.02  # au premier tour : elle peut servir de matériel, mais un tour sans elle s'essaie souvent
REPONDRE = 0.5  # chances d'activer une carte à une fenêtre de chaîne, dans une suite au hasard
ASH_BLOSSOM = 14558127  # carte déclarée à défaut d'une autre : la plus jouée
LIMITE_CHOIX = 200  # par essai : un tour de combo en compte une centaine
COUT_D_UN_CHOIX = 0.02  # à terrain égal, la suite la plus courte
PART_EXPLORATION = 0.75  # le reste du temps sert à rejouer les meilleures suites avec d'autres cartes cachées
MEILLEURES = 6
PROCHES = 3  # parmi les suites à confirmer, celles qui peuvent avoir le même début
CANDIDATS = 12
SOMMES_ESSAYEES = 3000
DELAI_DE_REPLI = 0.4  # secondes pour trouver un coup permis quand la recherche n'a rien donné


class CoupPrevu(NamedTuple):
    cle: int  # décision à laquelle il répond (`Decision.cle`)
    indices: tuple[int, ...]
    valeur: int | None = None


@dataclass(frozen=True)
class Effort:
    """Ce que le bot peut dépenser pour un coup : il s'arrête à la première limite atteinte."""
    secondes: float
    essais: int
    horloge: Callable[[], float] = time.monotonic


@dataclass(frozen=True)
class Apports:
    """Ce qu'un niveau ajoute ou change à la recherche de base. Chacun se mesure seul (`outils/mesurer_bot.py`)."""
    interruptions: float = 0  # points d'une carte du bot qui peut annuler un coup de l'autre camp (`evaluation.py`)
    verrous: float = 0  # points d'une carte du bot qui interdit à l'autre camp d'activer (`evaluation.py`)
    savoir: float = 0  # part de ce que le bot a appris de son deck qui guide ses essais (`savoir.py`)
    reponses: float = 0  # poids, dans la note finale d'une suite, des essais où l'autre camp y répond une fois
    variation: float = 0.8  # part des essais qui repartent du début d'une bonne suite
    finir: float = 0.8  # chances de finir le tour dans une suite au hasard, à côté de celles de `POIDS`
    manches: bool = False  # en répondant, la moins bonne moitié des réponses s'arrête à chaque manche
    garder_handtraps: bool = True  # au premier tour du duel, il ne les laisse pas sur le terrain ; à couper pour mesurer
    combat: float = 0  # part des attaques d'une suite au hasard choisies d'après l'ATK et la DEF visibles (`combat.py`)
    ensemble: int = 1  # essais menés en même temps, chacun sur un cœur libre


class Essai(NamedTuple):
    coups: tuple[CoupPrevu, ...]  # début imposé ; la suite se joue au hasard
    graine: int
    riposte: bool = False  # l'autre camp répond une fois au tour du bot, avec une carte imaginée ou qu'il a sur le terrain


class Suite(NamedTuple):
    note: float
    coups: tuple[CoupPrevu, ...]


def coups_du_bot(position: Position, effort: Effort, alea: random.Random, apports: Apports = Apports(),
                 savoir: Savoir | None = None) -> list[Choix]:
    """Choix du bot dans la vraie partie : au moins un, puis la suite prévue tant que l'autre camp ne fait que passer."""
    choix = position.realiser(choisir(position, effort, alea, apports, savoir), DELAI_DE_REPLI)
    if choix:
        return choix
    coup = coup_simple(position)
    return [position.decision.choix(coup.indices, coup.valeur)]


def choisir(position: Position, effort: Effort, alea: random.Random, apports: Apports = Apports(),
            savoir: Savoir | None = None) -> list[CoupPrevu]:
    """Le coup du bot, suivi de la suite prévue de son tour."""
    recherche = _Recherche(position, effort, alea, apports, savoir)
    coups = recherche.meilleur_tour() if position.tour_du_bot else recherche.meilleure_reponse()
    return coups or [coup_simple(position)]


class _Recherche:
    def __init__(self, position: Position, effort: Effort, alea: random.Random, apports: Apports,
                 savoir: Savoir | None):
        self.position, self.effort, self.alea, self.apports = position, effort, alea, apports
        self.savoir = savoir if apports.savoir else None
        self.debut, self.essais = effort.horloge(), 0
        self.ripostes: dict[int, float] = {}  # cartes de la méta qui interrompent depuis la main, avec leur force
        if apports.interruptions or apports.verrous or apports.reponses:
            lues = interruptions(position.engine)
            lues.lire(position.cartes_connues())
            self.ripostes = {code: force for code in position.reserve.main if (force := lues.force(code, LOCATION_HAND, 0))}

    def _reste(self, part: float = 1) -> bool:
        """Peut-on encore commencer un essai ?"""
        return self.essais < part * self.effort.essais and self._temps(part) > 0

    def _temps(self, part: float = 1) -> float:
        return max(0.0, self.debut + part * self.effort.secondes - self.effort.horloge())

    def _essayer(self, essais: Iterator[Essai]) -> Iterator[tuple[Essai, Suite | None]]:
        """Ce que donne chaque essai, dans l'ordre demandé même s'ils se jouent à plusieurs : le coup choisi ne dépend pas
        de celui qui finit le premier. Un essai n'est demandé qu'au moment de partir : il profite de ceux d'avant."""
        en_cours: deque[tuple[Essai, Enfant[Suite]]] = deque()
        try:
            while True:
                while len(en_cours) < self.apports.ensemble and (essai := next(essais, None)):
                    en_cours.append((essai, self._lancer(essai)))
                if not en_cours:
                    return
                essai, enfant = en_cours.popleft()
                yield essai, enfant.resultat(self._temps())
        finally:
            for _, enfant in en_cours:
                enfant.arreter()

    def _lancer(self, essai: Essai) -> Enfant[Suite]:
        self.essais += 1
        alea = random.Random(essai.graine)
        en_main = alea.choices(*zip(*self.ripostes.items()))[0] if essai.riposte and self.ripostes else None
        jouer = partial(_jouer_le_tour, self.position.decision, essai.coups, alea, self.apports, self.savoir, essai.riposte)
        return self.position.lancer(jouer, essai.graine, en_main)

    def meilleur_tour(self) -> list[CoupPrevu]:
        suites = self._explorer()
        return list(self._confirmer(suites))

    def _explorer(self) -> list[Suite]:
        """Suites au hasard, puis variations des meilleures. Les suites à confirmer, la meilleure d'abord."""
        meilleures: list[Suite] = []
        par_debut: dict[CoupPrevu, Suite] = {}  # la meilleure de chaque premier coup

        def essais() -> Iterator[Essai]:
            while self._reste(PART_EXPLORATION):
                debut: tuple[CoupPrevu, ...] = ()
                if meilleures and self.alea.random() < self.apports.variation:
                    modele = meilleures[min(int(self.alea.expovariate(1)), len(meilleures) - 1)].coups
                    debut = modele[:self.alea.randrange(len(modele))]
                yield Essai(debut, self.alea.getrandbits(32))

        for _, suite in self._essayer(essais()):
            if suite and suite.coups:
                meilleures = sorted({s.coups: s for s in (*meilleures, suite)}.values(), key=lambda s: -s.note)[:MEILLEURES]
                par_debut[suite.coups[0]] = max(suite, par_debut.get(suite.coups[0], suite), key=lambda s: s.note)
        if not self.apports.reponses:
            return meilleures
        # Les meilleures se ressemblent, une même réponse les casserait toutes : d'autres débuts leur sont comparés.
        autres = sorted(par_debut.values(), key=lambda s: -s.note)
        return list({s.coups: s for s in (*meilleures[:PROCHES], *autres)}.values())[:MEILLEURES]

    def _confirmer(self, suites: list[Suite]) -> tuple[CoupPrevu, ...]:
        """Rejoue les meilleures suites avec d'autres cartes cachées : une bonne note ne doit rien au tirage. Une fois sur
        deux l'autre camp répond, si le niveau le prévoit : une suite qui tient malgré tout vaut mieux."""
        sans, avec = {suite.coups: [suite.note] for suite in suites}, {suite.coups: [] for suite in suites}
        part = self.apports.reponses

        def essais() -> Iterator[Essai]:
            riposte = False
            while len(sans) > 1 and self._reste():
                graine, riposte = self.alea.getrandbits(32), bool(part) and not riposte
                yield from (Essai(coups, graine, riposte) for coups in sans if self._reste())

        for essai, suite in self._essayer(essais()):
            if suite:
                (avec if essai.riposte else sans)[essai.coups].append(suite.note)

        def jugement(coups: tuple[CoupPrevu, ...]) -> float:
            return fmean(sans[coups]) if not avec[coups] else (1 - part) * fmean(sans[coups]) + part * fmean(avec[coups])
        return max(sans, key=jugement, default=())

    def meilleure_reponse(self) -> list[CoupPrevu]:
        """Compare les réponses permises, chacune avec les mêmes cartes imaginées, jusqu'à la fin du tour adverse. Par
        manches, si le niveau le prévoit : le temps va à celles qui se valent."""
        candidats = _candidats(self.position.decision, self.alea)
        if len(candidats) == 1:
            return candidats
        notes: dict[CoupPrevu, list[float]] = {coup: [] for coup in candidats}
        manches = ceil(log2(len(candidats))) if self.apports.manches else 1

        def essais(part: float) -> Iterator[Essai]:
            while self._reste(part):
                graine = self.alea.getrandbits(32)
                yield from (Essai((coup,), graine) for coup in candidats if self._reste())

        for manche in range(1, manches + 1):
            for essai, suite in self._essayer(essais(manche / manches)):
                if suite:
                    notes[essai.coups[0]].append(suite.note)
            candidats = sorted((coup for coup in candidats if notes[coup]), key=lambda coup: -fmean(notes[coup]))
            candidats = candidats[:ceil(len(candidats) / 2)]
        return candidats[:1]


def _jouer_le_tour(decision: Decision, coups: tuple[CoupPrevu, ...], alea: random.Random, apports: Apports,
                   savoir: Savoir | None, riposte: bool, essai: Deroulement) -> Suite:
    """Joue la suite donnée puis continue au hasard, jusqu'à la fin du tour en cours. Tourne dans l'essai."""
    tour, prevus, joues, carte, attaquant = essai.tour, list(coups), [], PARTOUT, None
    savoir = savoir if essai.joueur_du_tour == essai.camp else None  # il est appris pendant les tours du bot
    while decision is not None and essai.tour == tour and len(joues) < LIMITE_CHOIX:
        if decision.joueur != essai.camp and essai.joueur_du_tour == essai.camp:
            reponse = _riposter(decision, essai, alea) if riposte else None
            riposte = riposte and not reponse
            coup = reponse or _laisser_faire(decision, alea)
        elif prevus and prevus[0].cle == decision.cle:
            coup = prevus.pop(0)
        else:
            prevus.clear()
            coup = _combattre(decision, attaquant, essai, alea, apports.finir) if apports.combat and alea.random() < apports.combat else None
        if coup is None:
            chances = savoir.chances(decision, carte, apports.savoir) if savoir and decision.joueur == essai.camp else None
            coup = au_hasard(decision, alea, chances, apports.finir, retenue(decision, essai, apports))
        attaquant = _attaquant(decision, coup)
        if decision.joueur == essai.camp:
            joues.append(coup)
            carte = carte_qui_agit(decision, coup.indices, carte)
        essai.repondre(decision, coup.indices, coup.valeur)
        decision = essai.suivante()
    note = noter(essai, apports.interruptions, apports.verrous, premier_tour=apports.garder_handtraps and tour == 1)
    return Suite(note - COUT_D_UN_CHOIX * len(joues), tuple(joues))


def _attaquant(decision: Decision, coup: CoupPrevu) -> int | None:
    """Zone du monstre qui vient de déclarer son attaque : la décision suivante lui choisit une cible."""
    if decision.type != "combat" or decision.options[coup.indices[0]][0] != "attaque":
        return None
    return decision.options[coup.indices[0]][4]


def _combattre(decision: Decision, attaquant: int | None, essai: Deroulement, alea: random.Random,
               finir: float) -> CoupPrevu | None:
    """L'attaque ou la cible la plus utile ; sans attaque utile, une autre action. None hors du combat."""
    if decision.type == "combat":
        rang = attaque_utile(decision, essai)
        if rang is None:
            chances = [0 if option[0] == "attaque" else base for option, base in zip(decision.options, poids(decision, finir=finir))]
            rang = alea.choices(range(len(chances)), chances)[0] if any(chances) else None
    elif attaquant is not None and decision.type == "cartes":
        rang = cible_utile(decision, attaquant, essai)
    else:
        return None
    return None if rang is None else CoupPrevu(decision.cle, (rang,))


def _laisser_faire(decision: Decision, alea: random.Random) -> CoupPrevu:
    """Pendant le tour du bot, l'autre camp passe : le bot ne cherche pas ses suites en pariant sur ce qu'il lui imagine."""
    passer = decision.passer()
    return CoupPrevu(decision.cle, passer) if passer else au_hasard(decision, alea)


def _riposter(decision: Decision, essai: Deroulement, alea: random.Random) -> CoupPrevu | None:
    """Réponse de l'autre camp avec une carte qui interrompt, pas toujours à la première occasion ; None s'il attend."""
    if decision.type != "chaine":
        return None
    force = interruptions(essai.duel.engine).depuis
    forces = [0 if option[0] == "passer" else force(option[1], option[3]) for option in decision.options]
    if not any(forces) or alea.random() >= REPONDRE:
        return None
    return CoupPrevu(decision.cle, (alea.choices(range(len(forces)), forces)[0],))


def retenue(decision: Decision, deroulement: Deroulement, apports: Apports) -> dict[int, float]:
    """Options que le bot tire moins, avec ce qui reste de leurs chances : au premier tour du duel, une handtrap se garde en
    main. Il ne la pose jamais et l'invoque rarement."""
    if not apports.garder_handtraps or deroulement.tour != 1 or decision.type != "commande":
        return {}
    lues, retenues = interruptions(deroulement.duel.engine), {}
    for rang, (action, code) in enumerate(option[:2] for option in decision.options):
        if action == "poser-monstre" and lues.handtrap(code):
            retenues[rang] = 0
        elif action == "invocation-normale" and lues.perdue_sur_le_terrain(code):
            retenues[rang] = INVOQUER_UNE_HANDTRAP
    return retenues


def au_hasard(decision: Decision, alea: random.Random, chances: list[float] | None = None,
              finir: float = Apports.finir, retenues: Mapping[int, float] = {}) -> CoupPrevu:
    """Choix permis tiré au hasard, les actions utiles plus souvent que les autres ; `chances` favorise celles qui sont apprises."""
    if decision.type in VALEUR_LIBRE:
        return CoupPrevu(decision.cle, (), ASH_BLOSSOM)
    if decision.type == "somme":
        return CoupPrevu(decision.cle, _somme(decision, _dans_le_desordre(decision, alea, chances)))
    if decision.type not in MULTIPLES:
        return CoupPrevu(decision.cle, (alea.choices(range(len(decision.options)), poids(decision, chances, finir, retenues))[0],))
    nombre = min(alea.randint(max(1, decision.min), max(1, decision.max)), len(decision.options)) if decision.max else 0
    return CoupPrevu(decision.cle, tuple(_dans_le_desordre(decision, alea, chances, nombre)))


def _dans_le_desordre(decision: Decision, alea: random.Random, chances: list[float] | None, nombre: int | None = None) -> list[int]:
    """`nombre` options différentes, toutes par défaut, les plus favorisées plus souvent en tête."""
    options, nombre = range(len(decision.options)), len(decision.options) if nombre is None else nombre
    if chances is None:
        return alea.sample(options, nombre)
    return sorted(options, key=lambda rang: alea.expovariate(chances[rang]))[:nombre]


def poids(decision: Decision, chances: list[float] | None = None, finir: float = Apports.finir,
          retenues: Mapping[int, float] = {}) -> list[float]:
    """Chances de chaque option dans une suite au hasard : celles de départ, multipliées par ce qui est appris, puis par
    `retenues`, sauf si aucune option n'y survit."""
    depart = _poids(decision, finir)
    tous = [base * appris for base, appris in zip(depart, chances)] if chances else depart
    restantes = [chance * retenues.get(rang, 1) for rang, chance in enumerate(tous)]
    return restantes if any(restantes) else tous


def _poids(decision: Decision, finir: float) -> list[float]:
    if decision.type == "chaine" and len(decision.options) > 1:
        activations = len(decision.options) - 1
        return [1 - REPONDRE if option[0] == "passer" else REPONDRE / activations for option in decision.options]
    return [finir if option[0] == "fin-de-tour" else POIDS.get(option[0], 1) for option in decision.options]


def _somme(decision: Decision, ordre: list[int]) -> tuple[int, ...]:
    """Cartes dont la somme atteint la cible, au plus près des règles du moteur ; n'importe lesquelles s'il n'y en a pas."""
    cartes, extra = decision.message.cartes, decision.message.extra
    obligatoires = [carte.param for carte in extra["obligatoires"]]
    exacte = not extra["sans_max"]
    tailles = range(extra["min"], extra["max"] + 1) if exacte else range(1, len(ordre) + 1)
    for taille in tailles:
        for indices in islice(combinations(ordre, taille), SOMMES_ESSAYEES):
            valeurs = [_valeurs(param) for param in (*obligatoires, *(cartes[decision.rangs[i]].param for i in indices))]
            if (_atteint if exacte else _depasse)(valeurs, extra["cible"]):
                return indices
    return tuple(ordre[:1])


def _valeurs(param: int) -> tuple[int, ...]:
    """Niveaux possibles d'une carte : certaines en ont deux au choix."""
    return tuple({param & 0xFFFF, param >> 16 or param & 0xFFFF})


def _atteint(valeurs: list[tuple[int, ...]], cible: int) -> bool:
    totaux = {0}
    for possibles in valeurs:
        totaux = {total + valeur for total in totaux for valeur in possibles}
    return cible in totaux


def _depasse(valeurs: list[tuple[int, ...]], cible: int) -> bool:
    """Au moins la cible, sans carte de trop."""
    petites = [min(possibles) for possibles in valeurs]
    return sum(max(possibles) for possibles in valeurs) >= cible > sum(petites) - min(petites)


def _candidats(decision: Decision, alea: random.Random) -> list[CoupPrevu]:
    """Choix permis à comparer, sans doublon. « Passer » en fait toujours partie."""
    if decision.type in VALEUR_LIBRE:
        return [CoupPrevu(decision.cle, (), ASH_BLOSSOM)]
    if decision.type not in MULTIPLES:
        actions = [option[0] for option in decision.options]
        indices = [i for i, action in enumerate(actions) if action not in REVENIR] or list(range(len(actions)))
        prioritaires = [i for i in indices if actions[i] in ("passer", "fin-de-tour", "terminer")]
        autres = [i for i in indices if i not in prioritaires]
        retenus = prioritaires + (autres if len(autres) < CANDIDATS else alea.sample(autres, CANDIDATS))
        return [CoupPrevu(decision.cle, (i,)) for i in retenus]
    return list(dict.fromkeys(au_hasard(decision, alea) for _ in range(2 * CANDIDATS)))[:CANDIDATS]


def coup_simple(position: Position) -> CoupPrevu:
    """Coup permis quand la recherche n'a rien trouvé : passer, finir le tour, sinon le premier que le moteur accepte."""
    decision, alea = position.decision, random.Random(0)
    candidats = _candidats(decision, alea)
    candidats += [CoupPrevu(decision.cle, (), code) for code in position.cartes_connues()] if decision.type in VALEUR_LIBRE else []
    fin = time.monotonic() + DELAI_DE_REPLI
    for coup in candidats:
        if position.essayer(partial(_est_permis, decision, coup), 0, max(0.0, fin - time.monotonic())):
            return coup
    return candidats[0]


def _est_permis(decision: Decision, coup: CoupPrevu, essai: Deroulement) -> bool:
    essai.repondre(decision, coup.indices, coup.valeur)
    essai.suivante()
    return True
