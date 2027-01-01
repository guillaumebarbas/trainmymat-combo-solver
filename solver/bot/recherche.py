"""Choix des coups du bot : la partie qu'une IA entraînée remplacera.

En entrée, une position telle que le bot la voit ; en sortie, un coup et la suite qu'il prévoit. Pendant son tour, il
essaie des tours entiers dans le moteur de règles et garde le meilleur. Pendant celui de l'autre camp, il compare ses
réponses, « passer » compris, en imaginant plusieurs fois la fin du tour.
"""

import random
import time
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from itertools import combinations, islice, takewhile
from math import ceil, inf, log2
from statistics import fmean
from typing import NamedTuple

from ..simulateur import MULTIPLES, VALEUR_LIBRE, Choix
from ..ocg import LOCATION_HAND, Engine
from .combat import attaque_mortelle, attaque_utile, attaques_a_perte, cible_utile
from .evaluation import PERDUE, VICTOIRE, noter, perd_une_handtrap
from .interruptions import interruptions
from .lignes import Guide, Ligne
from .position import CoupPrevu, Decision, Deroulement, Enfant, Position
from .savoir import PARTOUT, Savoir, carte_qui_agit

# Chances de tirer une action plutôt qu'une autre dans une suite au hasard : agir d'abord, finir le tour ensuite.
POIDS = {"activation": 6, "invocation-speciale": 6, "invocation-normale": 5, "attaque": 8, "poser-magie-piege": 2,
         "poser-monstre": 1, "changer-position": 0.3, "phase-de-combat": 1.5, "oui": 3, "retirer": 0.1,
         "annuler": 0.2}
REVENIR = ("retirer", "annuler")  # défaire son dernier choix : le bot tournerait en rond
INVOQUER_UNE_HANDTRAP = 0.02  # elle peut servir de matériel, mais un tour sans elle s'essaie souvent
ATTAQUER_A_PERTE = 0.05  # une carte de la main peut encore retourner le combat
VISER_SA_CARTE = 0.1  # quand un effet qui nuit peut aussi viser celles de l'autre camp
NUIT = {502, 503, 504, 505, 507, 575}  # textes d'un choix : détruire, bannir, envoyer au Cimetière, en main, au Deck, annuler
REPONDRE = 0.5  # chances d'activer une carte à une fenêtre de chaîne, dans une suite au hasard
ASH_BLOSSOM = 14558127  # carte déclarée à défaut d'une autre : la plus jouée
LIMITE_CHOIX = 200  # par essai : un tour de combo en compte une centaine
COUT_D_UN_CHOIX = 0.02  # à terrain égal, la suite la plus courte
PART_EXPLORATION = 0.75  # le reste du temps sert à rejouer les meilleures suites avec d'autres cartes cachées
MEILLEURES = 6
PROCHES = 3  # parmi les suites à confirmer, celles qui peuvent avoir le même début
CANDIDATS = 12
ATTAQUER = Ligne(())  # combo sans carte : suivi strictement, il va au combat puis finit le tour
REPRISES = 6  # essais ajoutés pour gagner sans une handtrap sortie pour rien
SOMMES_ESSAYEES = 3000
DELAI_DE_REPLI = 0.4  # secondes pour trouver un coup permis quand la recherche n'a rien donné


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
    garder_ensuite: bool = True  # aux tours suivants non plus, sauf pour ne pas perdre, et il cherche de nouveau sans elles
    marge: float = 0  # points qu'une carte jouée depuis la main doit rapporter de plus que passer, au tour de l'autre camp
    sans_doublon: bool = False  # aucune annulation depuis la main contre un effet déjà arrêté
    combat: float = 0  # part des attaques d'une suite au hasard choisies d'après l'ATK et la DEF visibles (`combat.py`)
    prudent: bool = False  # ni attaque perdue d'avance, ni effet qui nuit sur ses propres cartes, sauf s'il y gagne
    lignes: int = 0  # combos connus essayés avant de chercher, les meilleurs d'abord, après l'attaque directe (`lignes.py`)
    main_melangee: bool = False  # la suite prévue tient quand un effet a mélangé la main : toute recherche dans le deck
    revoir: bool = False  # dans la vraie partie, il réfléchit de nouveau après ce mélange : il voit la carte qu'il a cherchée
    ensemble: int = 1  # essais menés en même temps, chacun sur un cœur libre

    def garde_ses_handtraps(self, tour: int) -> bool:
        return self.garder_handtraps if tour == 1 else self.garder_ensuite


class Essai(NamedTuple):
    coups: tuple[CoupPrevu, ...]  # début imposé ; la suite se joue au hasard
    graine: int
    riposte: bool = False  # l'autre camp répond une fois au tour du bot, avec une carte imaginée ou qu'il a sur le terrain
    guide: Guide | None = None  # combo suivi après le début imposé, avant le hasard
    sans_handtrap: bool = False  # le hasard ne pose ni n'invoque de handtrap, tant qu'il a un autre choix


class Suite(NamedTuple):
    note: float
    coups: tuple[CoupPrevu, ...]
    prevus: int | None = None  # coups à jouer avant de réfléchir de nouveau ; None : tous
    mains: tuple[tuple[int, ...], ...] = ()  # rangs des cartes de la main à chaque coup : ils changent quand elle est mélangée
    perdue: int | None = None  # rang du coup qui sort une handtrap, quand cette carte n'a servi à rien

    @property
    def gagne(self) -> bool:
        return self.note > VICTOIRE / 2


def coups_du_bot(position: Position, effort: Effort, alea: random.Random, apports: Apports = Apports(),
                 savoir: Savoir | None = None, lignes: Sequence[Ligne] = ()) -> list[Choix]:
    """Choix du bot dans la vraie partie : au moins un, puis la suite prévue tant que l'autre camp ne fait que passer."""
    choix = position.realiser(choisir(position, effort, alea, apports, savoir, lignes), DELAI_DE_REPLI)
    if choix:
        return choix
    coup = coup_simple(position)
    return [position.decision.choix(coup.indices, coup.valeur)]


def choisir(position: Position, effort: Effort, alea: random.Random, apports: Apports = Apports(),
            savoir: Savoir | None = None, lignes: Sequence[Ligne] = ()) -> list[CoupPrevu]:
    """Le coup du bot, suivi de la suite prévue de son tour. `lignes` : les combos qu'il connaît, le meilleur d'abord."""
    recherche = _Recherche(position, effort, alea, apports, savoir, lignes)
    coups = recherche.meilleur_tour() if position.tour_du_bot else recherche.meilleure_reponse()
    return coups or [coup_simple(position)]


class _Recherche:
    def __init__(self, position: Position, effort: Effort, alea: random.Random, apports: Apports,
                 savoir: Savoir | None, lignes: Sequence[Ligne]):
        self.position, self.effort, self.alea, self.apports = position, effort, alea, apports
        self.lignes = lignes if apports.lignes else ()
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
        jouer = partial(jouer_un_essai, self.position.decision, essai, alea, self.apports, self.savoir, self.lignes)
        return self.position.lancer(jouer, essai.graine, en_main)

    def meilleur_tour(self) -> list[CoupPrevu]:
        """S'arrête avant de quitter sa phase principale tant qu'un combo connu a une carte à jouer : le bot l'essaie d'abord."""
        suites = self._explorer()
        coups = self._confirmer(suites)
        suite = next((suite for suite in suites if suite.coups == coups), Suite(0, coups))
        prevus = coups[:suite.prevus]
        return [coup._replace(main=main) for coup, main in zip(prevus, suite.mains)] if self.apports.revoir else list(prevus)

    def _explorer(self) -> list[Suite]:
        """Combos connus, suites au hasard, puis variations des meilleures. Les suites à confirmer, la meilleure d'abord."""
        meilleures: list[Suite] = []
        par_debut: dict[CoupPrevu, Suite] = {}  # la meilleure de chaque premier coup

        def essais() -> Iterator[Essai]:
            for guide in self._guides():
                if self._reste(PART_EXPLORATION):
                    yield Essai((), self.alea.getrandbits(32), guide=guide)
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
        perdante = next((s for s in meilleures if s.perdue is not None and (s is meilleures[0] or s.gagne)), None)
        if perdante:
            meilleures = sorted((*self._sans_handtrap(perdante), *meilleures), key=lambda s: -s.note)[:MEILLEURES]
        if not self.apports.reponses:
            return meilleures
        # Les meilleures se ressemblent, une même réponse les casserait toutes : d'autres débuts leur sont comparés.
        autres = sorted(par_debut.values(), key=lambda s: -s.note)
        return list({s.coups: s for s in (*meilleures[:PROCHES], *autres)}.values())[:MEILLEURES]

    def _sans_handtrap(self, perdante: Suite) -> list[Suite]:
        """Autres fins de ce tour, reprises au coup qui sort une handtrap pour rien : les autres essais en ont peut-être tous
        sorti une, ou n'ont gagné que grâce à une pioche imaginée."""
        debut = perdante.coups[:perdante.perdue]
        essais = (Essai(debut, self.alea.getrandbits(32), sans_handtrap=True) for _ in range(REPRISES) if self._temps())
        return [suite for _, suite in self._essayer(essais) if suite and suite.coups]

    def _guides(self) -> list[Guide]:
        """Attaquer tout de suite, pour ne jamais manquer une victoire déjà sur le terrain ; puis chaque combo qui a une carte
        à jouer maintenant, suivi tel quel, puis complété au hasard."""
        if not self.apports.lignes:
            return []
        jouables = (ligne for ligne in self.lignes if Guide(ligne, True).peut_jouer(self.position.decision))
        return [Guide(ATTAQUER, True)] + [Guide(ligne, stricte) for ligne in islice(jouables, self.apports.lignes) for stricte in (True, False)]

    def _confirmer(self, suites: list[Suite]) -> tuple[CoupPrevu, ...]:
        """Rejoue les meilleures suites avec d'autres cartes cachées : une bonne note ne doit rien au tirage. Une fois sur
        deux l'autre camp répond, si le niveau le prévoit : une suite qui tient malgré tout vaut mieux. Une suite qui perd une
        handtrap n'est comparée que si elle gagne et qu'aucune autre ne gagne à coup sûr."""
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
        gagne_sans_perte = any(suite.perdue is None and min(sans[suite.coups]) > VICTOIRE - PERDUE for suite in suites)
        comparees = [suite.coups for suite in suites if suite.perdue is None or suite.gagne and not gagne_sans_perte]
        return max(comparees or sans, key=jugement, default=())

    def meilleure_reponse(self) -> list[CoupPrevu]:
        """Compare les réponses permises, chacune avec les mêmes cartes imaginées, jusqu'à la fin du tour adverse. Par
        manches, si le niveau le prévoit : le temps va à celles qui se valent."""
        candidats = _candidats(self.position.decision, self.alea)
        if self.apports.sans_doublon and self._effet_deja_arrete():
            lues = interruptions(self.position.engine)
            candidats = [coup for coup in candidats if not any(map(lues.annule, self._depuis_la_main(coup)))] or candidats
        if len(candidats) == 1:
            return candidats
        notes: dict[CoupPrevu, dict[int, float]] = {coup: {} for coup in candidats}  # par graine
        passer = CoupPrevu(self.position.decision.cle, self.position.decision.passer())
        repere = notes[passer] if self.apports.marge and passer in notes else None
        manches = ceil(log2(len(candidats))) if self.apports.manches else 1

        def essais(part: float) -> Iterator[Essai]:
            while self._reste(part):
                graine = self.alea.getrandbits(32)
                yield from (Essai((coup,), graine) for coup in candidats if self._reste())

        def jugement(coup: CoupPrevu) -> float:
            """Sa note, ou ce qu'il rapporte de plus que passer face aux mêmes cartes imaginées : l'écart d'un tirage à
            l'autre pèse alors bien moins, et une carte de la main ne part pas pour un gain douteux."""
            if repere is None:
                return fmean(notes[coup].values())
            gains = [note - repere[graine] for graine, note in notes[coup].items() if graine in repere]
            cout = self.apports.marge if self._depuis_la_main(coup) else 0
            return fmean(gains) - cout if gains else -inf

        for manche in range(1, manches + 1):
            for essai, suite in self._essayer(essais(manche / manches)):
                if suite:
                    notes[essai.coups[0]][essai.graine] = suite.note
            classes = sorted((coup for coup in candidats if notes[coup]), key=jugement, reverse=True)
            candidats = classes[:ceil(len(classes) / 2)]
            if repere is not None and passer not in candidats:
                candidats.append(passer)
        return candidats[:1]

    def _depuis_la_main(self, coup: CoupPrevu) -> list[int]:
        """Cartes que ce coup active depuis la main du bot."""
        options = (self.position.decision.options[rang] for rang in coup.indices)
        return [code for action, code, camp, zone, *_ in options
                if (action, camp, zone) == ("activation", self.position.camp, LOCATION_HAND)]

    def _effet_deja_arrete(self) -> bool:
        """L'effet en cours n'aboutira pas : une annulation du bot le vise, ou la carte qui l'a activé n'a plus d'effet."""
        chaine = self.position.chaine()
        siens = list(takewhile(lambda maillon: maillon.camp == self.position.camp, reversed(chaine)))
        if siens:
            return any(interruptions(self.position.engine).annule(maillon.code) for maillon in siens)
        return bool(chaine) and chaine[-1].sans_effet


def jouer_un_essai(decision: Decision, demande: Essai, alea: random.Random, apports: Apports, savoir: Savoir | None,
                   lignes: Sequence[Ligne], essai: Deroulement) -> Suite | None:
    """Joue le début imposé, puis ce que propose le guide, sinon continue au hasard, jusqu'à la fin du tour en cours.
    None si une attaque perdue d'avance, tirée au hasard, n'a rien rapporté. Tourne dans l'essai."""
    tour, prevus, joues, mains, carte, attaquant = essai.tour, list(demande.coups), [], [], PARTOUT, None
    riposte, guide = demande.riposte, demande.guide
    a_reprendre: int | None = None  # premier coup qui quitte la phase principale alors qu'un combo connu y a une suite
    avant_l_attaque: float | None = None  # note du terrain quand une attaque perdue d'avance est tentée
    sortie: int | None = None  # premier coup qui pose ou invoque une handtrap
    savoir = savoir if essai.joueur_du_tour == essai.camp else None  # il est appris pendant les tours du bot
    while decision is not None and essai.tour == tour and len(joues) < LIMITE_CHOIX:
        if avant_l_attaque is not None and decision.type in ("combat", "commande"):
            if noter(essai) <= avant_l_attaque:
                return None
            avant_l_attaque = None
        if decision.joueur != essai.camp and essai.joueur_du_tour == essai.camp:
            reponse = _riposter(decision, essai, alea) if riposte else None
            riposte = riposte and not reponse
            coup = reponse or _laisser_faire(decision, alea)
        elif prevus and prevus[0].repond_a(decision):
            coup = prevus.pop(0)
        else:
            prevus.clear()
            coup = _suivre(guide, decision, attaquant, essai) if guide and decision.joueur == essai.camp else None
        if coup is None and not prevus and decision.joueur == essai.camp:
            coup = _combattre(decision, attaquant, essai, alea, apports.finir) if apports.combat and alea.random() < apports.combat else None
        if coup is None:
            chances = savoir.chances(decision, carte, apports.savoir) if savoir and decision.joueur == essai.camp else None
            retenues = retenue(decision, essai, apports)
            if demande.sans_handtrap:
                retenues = {**retenues, **dict.fromkeys(_handtraps_sorties(decision, essai.duel.engine), 0)}
            coup = au_hasard(decision, alea, chances, apports.finir, retenues)
            if apports.prudent and decision.joueur == essai.camp and decision.type == "combat" \
                    and coup.indices[0] in attaques_a_perte(decision, essai):
                avant_l_attaque = noter(essai)
        attaquant = _attaquant(decision, coup)
        if decision.joueur == essai.camp:
            if joues and a_reprendre is None and _quitte_la_phase(decision, coup) and _suite_connue(lignes, decision):
                a_reprendre = len(joues)
            if sortie is None and decision.type == "commande" and coup.indices[0] in _handtraps_sorties(decision, essai.duel.engine):
                sortie = len(joues)
            joues.append(coup if apports.main_melangee else coup._replace(main=decision.main))
            mains.append(decision.main)
            carte = carte_qui_agit(decision, coup.indices, carte)
            if guide:
                guide.retenir(decision, coup.indices)
        essai.repondre(decision, coup.indices, coup.valeur)
        decision = essai.suivante()
    if avant_l_attaque is not None and noter(essai) <= avant_l_attaque:
        return None
    garder = apports.garde_ses_handtraps(tour)
    note = noter(essai, apports.interruptions, apports.verrous, garder)
    perdue = sortie if apports.garder_ensuite and garder and perd_une_handtrap(essai, tour) else None
    return Suite(note - COUT_D_UN_CHOIX * len(joues), tuple(joues), a_reprendre, tuple(mains), perdue)


def _quitte_la_phase(decision: Decision, coup: CoupPrevu) -> bool:
    return decision.type == "commande" and decision.options[coup.indices[0]][0] in ("fin-de-tour", "phase-de-combat")


def _suite_connue(lignes: Sequence[Ligne], decision: Decision) -> bool:
    return any(Guide(ligne, stricte=True).peut_jouer(decision) for ligne in lignes)


def _suivre(guide: Guide, decision: Decision, attaquant: int | None, essai: Deroulement) -> CoupPrevu | None:
    """Choix du combo ; quand il n'en a plus, un guide strict va au combat puis finit le tour."""
    coup = guide.choisir(decision)
    if coup or not guide.stricte or decision.type not in ("commande", "combat"):
        return coup
    rang = attaque_utile(decision, essai) if decision.type == "combat" else None
    finir = [i for action in ("phase-de-combat", "fin-de-tour", "phase-principale-2")
             for i, option in enumerate(decision.options) if option[0] == action]
    return CoupPrevu(decision.cle, (finir[0] if rang is None else rang,)) if finir or rang is not None else None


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
    """Options que le bot tire moins, avec ce qui reste de leurs chances."""
    if decision.type == "commande":
        return _handtraps_retenues(decision, deroulement, apports)
    if not apports.prudent:
        return {}
    if decision.type == "combat":
        return dict.fromkeys(attaques_a_perte(decision, deroulement), ATTAQUER_A_PERTE)
    return dict.fromkeys(_siennes_visees(decision), VISER_SA_CARTE)


def _handtraps_retenues(decision: Decision, deroulement: Deroulement, apports: Apports) -> dict[int, float]:
    """Une handtrap se garde en main : le bot ne la pose que si l'attaque visible d'en face le ferait perdre, et l'invoque
    rarement."""
    if not apports.garde_ses_handtraps(deroulement.tour):
        return {}
    sorties = _handtraps_sorties(decision, deroulement.duel.engine)
    if 0 in sorties.values() and attaque_mortelle(deroulement, decision.joueur):
        return {rang: reste for rang, reste in sorties.items() if reste}
    return sorties


def _handtraps_sorties(decision: Decision, engine: Engine) -> dict[int, float]:
    """Options qui laissent une handtrap sur le terrain, où elle ne sert plus : posée (0) ou invoquée, peut-être comme matériel."""
    lues, sorties = interruptions(engine), {}
    for rang, (action, code) in enumerate(option[:2] for option in decision.options):
        if action == "poser-monstre" and lues.handtrap(code):
            sorties[rang] = 0
        elif action == "invocation-normale" and lues.perdue_sur_le_terrain(code):
            sorties[rang] = INVOQUER_UNE_HANDTRAP
    return sorties


def _siennes_visees(decision: Decision) -> list[int]:
    """Ses propres cartes, quand un effet qui nuit donne le choix entre les deux camps."""
    if decision.indice not in NUIT:
        return []
    siennes = [rang for rang, (action, _, camp, *_) in enumerate(decision.options) if action == "carte" and camp == decision.joueur]
    autres = any(action == "carte" and camp != decision.joueur for action, _, camp, *_ in decision.options)
    return siennes if autres else []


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
    return CoupPrevu(decision.cle, tuple(_dans_le_desordre(decision, alea, chances, nombre, retenues)))


def _dans_le_desordre(decision: Decision, alea: random.Random, chances: list[float] | None, nombre: int | None = None,
                      retenues: Mapping[int, float] = {}) -> list[int]:
    """`nombre` options différentes, toutes par défaut, les plus favorisées plus souvent en tête."""
    options, nombre = range(len(decision.options)), len(decision.options) if nombre is None else nombre
    if chances is None and not retenues:
        return alea.sample(options, nombre)
    return sorted(options, key=lambda rang: alea.expovariate((chances[rang] if chances else 1) * retenues.get(rang, 1)))[:nombre]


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
    """Coup permis quand la recherche n'a rien trouvé : passer, finir le tour, sinon le premier que le moteur accepte. Sortir
    une handtrap ou viser sa propre carte ne vient qu'en dernier."""
    decision, alea = position.decision, random.Random(0)
    evitees = _handtraps_sorties(decision, position.engine) if decision.type == "commande" else _siennes_visees(decision)
    candidats = sorted(_candidats(decision, alea), key=lambda coup: any(rang in evitees for rang in coup.indices))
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
