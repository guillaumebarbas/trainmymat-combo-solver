"""La seule porte entre le vrai duel et le bot : ce qu'il voit de la partie, et les essais où il l'imagine.

Le moteur ne sait pas copier un duel. La vraie partie est donc rejouée une fois jusqu'à la décision du bot, puis chaque
essai se joue dans un processus enfant (`fork`), qui part d'une copie de cette position et disparaît ensuite : un essai
coûte une milliseconde au lieu de rejouer toute la partie. Avant de jouer, l'enfant remplace tout ce que le bot ne voit
pas : l'ordre des decks, la main, les cartes face cachée de l'autre camp et la suite du hasard.
"""

import logging
import os
import pickle
import random
import select
import signal
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property, partial
from typing import NamedTuple

from .. import messages as M
from ..ocg import (
    DUEL_STATUS_END, LOCATION_DECK, LOCATION_EXTRA, LOCATION_GRAVE, LOCATION_HAND, LOCATION_MZONE, LOCATION_REMOVED,
    LOCATION_SZONE, POS_FACEDOWN, QUERY_STATUS, STATUS_DISABLED, TYPE_FUSION, TYPE_LINK, TYPE_MONSTER, TYPE_NORMAL, TYPE_SPELL,
    TYPE_SYNCHRO, TYPE_TRAP, TYPE_XYZ, Duel, Engine)
from ..simulateur import (
    LIMITE_MESSAGES, Choix, DecisionNonSupportee, PartieSimulee, _Decision, _duel, _reponse_automatique,
    decision_exposee)

ZONES = (LOCATION_DECK, LOCATION_HAND, LOCATION_MZONE, LOCATION_SZONE, LOCATION_GRAVE, LOCATION_REMOVED, LOCATION_EXTRA)
TYPES_EXTRA = TYPE_FUSION | TYPE_SYNCHRO | TYPE_XYZ | TYPE_LINK
SANS_RANG = -1  # rang d'une carte dans un deck : personne ne le connaît
CARTES_ANNONCEES = {M.MSG_HINT, M.MSG_CONFIRM_DECKTOP}  # carte qui va être posée ou invoquée, dessus du deck retourné
INVOQUEES_OU_POSEES = {M.MSG_SUMMONING, M.MSG_SET}
# Les autres ne servent qu'à l'écran.
MESSAGES_LUS = M.DECISIONS | CARTES_ANNONCEES | INVOQUEES_OU_POSEES | {M.MSG_RETRY, M.MSG_NEW_TURN, M.MSG_WIN}
DECISIONS_OUVERTES = {M.MSG_SELECT_IDLECMD, M.MSG_SELECT_BATTLECMD, M.MSG_SELECT_CHAIN}  # aucun effet en train de se résoudre
TIRAGES_ECARTES = 64  # nombres au hasard sautés, au plus, pour que l'essai ne devine pas les prochains tirages du duel

type Option = tuple  # (action, code ou 0 si la carte est cachée, camp, zone, rang, texte de l'effet, précisions)


class PositionInvalide(ValueError):
    """Partie où le bot n'a rien à décider, ou réserve qui ne permet pas d'imaginer les cartes cachées."""


class CoupRefuse(Exception):
    """Réponse que le moteur de règles n'accepte pas."""


class Maillon(NamedTuple):
    """Effet activé qui attend sa résolution : les deux camps le voient."""
    code: int
    camp: int
    sans_effet: bool  # sa carte est sur le terrain et ses effets y sont annulés


class CoupPrevu(NamedTuple):
    cle: int  # décision à laquelle il répond (`Decision.cle`)
    indices: tuple[int, ...]
    valeur: int | None = None
    main: tuple[int, ...] | None = None  # rangs des cartes de la main (`Decision.main`), s'ils doivent aussi correspondre

    def repond_a(self, decision: "Decision") -> bool:
        return self.cle == decision.cle and self.main in (None, decision.main)


class Decision:
    """Décision du moteur telle que la voit le joueur qui la prend.

    Ses options sont rangées par carte : dans le moteur, elles suivent l'ordre du deck et citent les cartes cachées.
    """

    def __init__(self, message: M.Message, exposee: _Decision, indice: int = 0):
        self.message, self.exposee = message, exposee
        self.indice = indice  # texte affiché au joueur pour ce choix (HINTMSG_* des scripts), 0 si la carte n'en donne pas
        self.joueur, self.type, self.min, self.max = message.joueur, exposee.type, exposee.min, exposee.max
        vues = [self._vue(option) for option in exposee.options]
        self.rangs = sorted(range(len(vues)), key=lambda rang: (repr(vues[rang]), rang))
        self.options: tuple[Option, ...] = tuple(vues[rang] for rang in self.rangs)

    def _vue(self, option) -> Option:
        loc, code = option.loc, option.code or 0
        if loc is None:
            return option.action, code, 0, 0, 0, option.description, _precisions(option)
        if loc.controleur != self.joueur and face_cachee(loc.location, loc.position):
            code = 0
        rang = SANS_RANG if loc.location in (LOCATION_DECK, LOCATION_HAND) else loc.sequence
        return option.action, code, loc.controleur, loc.location, rang, option.description, _precisions(option)

    @cached_property
    def cle(self) -> int:
        """Identifie la décision d'un essai à l'autre, et de l'essai à la vraie partie."""
        return hash((self.type, self.min, self.max, self.options))

    @property
    def main(self) -> tuple[int, ...]:
        """Rangs des cartes de la main proposées : ils changent à chaque mélange, donc après chaque recherche dans le deck."""
        locs = (self.exposee.options[rang].loc for rang in self.rangs)
        return tuple(loc.sequence for loc in locs if loc and loc.location == LOCATION_HAND)

    def passer(self) -> tuple[int, ...]:
        """Réponse « passer », vide si la décision ne le permet pas."""
        return tuple(i for i, option in enumerate(self.options) if option[0] == "passer")

    def reponse(self, indices: Iterable[int] = (), valeur: int | None = None) -> bytes:
        """Réponse à donner au moteur pour ces options, numérotées comme dans `options`."""
        return self.exposee.reponse(Choix(tuple(self.rangs[i] for i in indices), valeur))

    def choix(self, indices: Iterable[int] = (), valeur: int | None = None) -> Choix:
        """Choix du simulateur pour ces options, avec l'empreinte qui le rejoue : trop longue à calculer dans un essai."""
        return Choix(tuple(self.rangs[i] for i in indices), valeur, self.exposee.empreinte())


def _precisions(option) -> tuple:
    return tuple(sorted((option.details or {}).items()))


def face_cachee(zone: int, position: int) -> bool:
    """Carte que l'autre camp ne voit pas."""
    return zone in (LOCATION_HAND, LOCATION_DECK) or bool(position & POS_FACEDOWN)


class Deroulement:
    """Duel mené décision par décision, à la place des deux camps."""

    def __init__(self, duel: Duel, camp: int, joueurs: tuple[int, ...] = (0, 1)):
        self.duel, self.camp, self.joueurs = duel, camp, joueurs  # un joueur absent de `joueurs` n'a rien à décider
        self.tour = 0
        self.gagnant: int | None = None
        self.sorties: set[tuple[int, int, int]] = set()  # (tour, camp, code) : invocations normales et cartes posées
        # Cartes de deck, (camp, code), citées depuis la dernière décision ouverte : l'effet en cours peut en tenir une.
        self.tenues: set[tuple[int, int]] = set()
        self.indices: dict[int, int] = {}  # texte affiché à chaque joueur pour son prochain choix

    @property
    def joueur_du_tour(self) -> int:
        return (self.tour + 1) % 2

    def suivante(self) -> Decision | None:
        """Prochaine décision à prendre, ou None à la fin du duel."""
        messages = 0
        while messages < LIMITE_MESSAGES:
            statut, bruts = self.duel.avancer()
            messages += len(bruts)
            message = self._lire(bruts)
            if self.gagnant is not None or statut == DUEL_STATUS_END or message is None:
                return None
            indice = self.indices.pop(message.joueur, 0)
            automatique = _reponse_automatique(message, self.joueurs)
            if automatique is None:
                return Decision(message, decision_exposee(message), indice)
            self.duel.repondre(automatique)
        return None

    def _lire(self, bruts: list[bytes]) -> M.Message | None:
        decision = None
        for brut in bruts:
            if brut[0] not in MESSAGES_LUS:
                continue
            message = M.decoder(brut)
            if message.type == M.MSG_RETRY:
                raise CoupRefuse
            self._suivre_les_cartes_tenues(message)
            if message.type in M.DECISIONS:
                decision = message
            elif message.type in INVOQUEES_OU_POSEES:
                self.sorties.update((self.tour, carte.loc.controleur, carte.code) for carte in message.cartes)
            elif message.type == M.MSG_NEW_TURN:
                self.tour += 1
            elif message.type == M.MSG_WIN:
                self.gagnant = message.joueur
        return decision

    def _suivre_les_cartes_tenues(self, message: M.Message):
        if message.type in DECISIONS_OUVERTES:
            self.tenues.clear()
        if message.type == M.MSG_HINT and message.extra["type"] == M.HINT_SELECTMSG:
            self.tenues.add((message.joueur, message.extra["donnee"]))
            self.indices[message.joueur] = message.extra["donnee"]
        self.tenues.update((carte.loc.controleur, carte.code) for carte in message.cartes if carte.loc.location == LOCATION_DECK)

    def repondre(self, decision: Decision, indices: Iterable[int] = (), valeur: int | None = None):
        self.duel.repondre(decision.reponse(indices, valeur))

    def vue(self) -> dict[int, dict[int, list[tuple[int, int]]]]:
        """Cartes de chaque camp par zone, (code, position) ; code 0 pour une carte que le bot ne voit pas.

        Son propre deck est rangé par carte : il connaît sa liste, pas l'ordre.
        """
        return {joueur: {zone: self._zone_vue(joueur, zone) for zone in ZONES} for joueur in (0, 1)}

    def _zone_vue(self, joueur: int, zone: int) -> list[tuple[int, int]]:
        cartes = self.duel.cartes(joueur, zone)
        if joueur == self.camp:
            return sorted(cartes) if zone == LOCATION_DECK else cartes
        return [(0 if face_cachee(zone, position) else code, position) for code, position in cartes]

    def points_de_vie(self) -> list[int]:
        return [joueur["lp"] for joueur in self.duel.terrain()["joueurs"]]


@dataclass(frozen=True)
class Reserve:
    """Cartes jouées dans la méta, rangées par genre : le bot y prend celles qu'il imagine chez l'autre camp."""
    main: tuple[int, ...]
    monstres: tuple[int, ...]
    magies_pieges: tuple[int, ...]
    extra: tuple[int, ...]

    @property
    def cartes(self) -> tuple[int, ...]:
        return self.main + self.extra

    @classmethod
    def depuis(cls, engine: Engine, codes: Iterable[int]) -> "Reserve":
        connues = [code for code in codes if engine.base.existe(code)]
        # Une carte réécrite en Monstre Normal garderait l'effet de la vraie carte.
        connues = [code for code in connues if not engine.base.type(code) & TYPE_NORMAL]
        extra = tuple(code for code in connues if engine.base.type(code) & TYPES_EXTRA)
        main = tuple(code for code in connues if not engine.base.type(code) & TYPES_EXTRA)
        reserve = cls(main, tuple(code for code in main if engine.base.type(code) & TYPE_MONSTER),
                      tuple(code for code in main if engine.base.type(code) & (TYPE_SPELL | TYPE_TRAP)), extra)
        if not (reserve.monstres and reserve.magies_pieges and reserve.extra):
            raise PositionInvalide("La réserve doit compter des monstres, des magies ou pièges et des cartes d'Extra Deck.")
        return reserve


class Position:
    """Vraie partie arrêtée à une décision du bot. Il n'en reçoit que la vue d'un joueur, et des essais où il l'imagine."""

    def __init__(self, deroulement: Deroulement, decision: Decision, reserve: Reserve):
        self._deroulement, self.decision, self.reserve = deroulement, decision, reserve
        self.camp, self.tour = deroulement.camp, deroulement.tour
        self.engine = deroulement.duel.engine

    @property
    def tour_du_bot(self) -> bool:
        return self._deroulement.joueur_du_tour == self.camp

    def vue(self) -> dict[int, dict[int, list[tuple[int, int]]]]:
        return self._deroulement.vue()

    def chaine(self) -> list[Maillon]:
        """Effets en attente, le dernier activé à la fin."""
        duel, maillons = self._deroulement.duel, []
        for lien in duel.terrain()["chaine"]:
            camp, zone, rang = lien["controleur"], lien["location"], lien["sequence"]
            cartes = duel.details(camp, zone, QUERY_STATUS) if zone in (LOCATION_MZONE, LOCATION_SZONE) else []
            carte = cartes[rang] if rang < len(cartes) else None
            maillons.append(Maillon(lien["code"], camp, bool(carte and carte["statut"] & STATUS_DISABLED)))
        return maillons

    def cartes_connues(self) -> list[int]:
        """Cartes que le bot peut déclarer : les siennes, celles qu'il voit et celles qu'il imagine."""
        vues = [code for zones in self.vue().values() for cartes in zones.values() for code, _ in cartes if code]
        return list(dict.fromkeys([*vues, *self.reserve.cartes]))

    def lancer[T](self, jouer: Callable[[Deroulement], T], graine: int, en_main: int | None = None) -> "Enfant[T]":
        """Commence un essai avec d'autres cartes cachées, sans l'attendre : plusieurs peuvent se jouer en même temps.
        `en_main` : carte que le bot imagine à coup sûr dans la main de l'autre camp, s'il en a une."""
        def essai():
            self._cacher(random.Random(graine), en_main)
            return jouer(self._deroulement)
        return Enfant(essai)

    def essayer[T](self, jouer: Callable[[Deroulement], T], graine: int, delai: float | None = None) -> T | None:
        return self.lancer(jouer, graine).resultat(delai)

    def realiser(self, suite: list[CoupPrevu], delai: float | None = None) -> list[Choix]:
        """Joue dans la vraie partie la suite prévue par le bot, et rend ses choix.

        S'arrête dès que la partie ne pose plus la décision prévue, ou que l'autre camp a autre chose à faire que passer.
        """
        return Enfant(partial(self._realiser, suite)).resultat(delai) or []

    def _cacher(self, alea: random.Random, en_main: int | None = None):
        """Remplace ce que le bot ne voit pas : ordre des decks, cartes cachées de l'autre camp, suite du hasard."""
        duel, autre = self._deroulement.duel, 1 - self.camp
        lignes = [*self._melanger_le_deck(alea)]
        for zone, imaginables in ((LOCATION_HAND, self.reserve.main), (LOCATION_DECK, self.reserve.main),
                                  (LOCATION_MZONE, self.reserve.monstres), (LOCATION_SZONE, self.reserve.magies_pieges),
                                  (LOCATION_REMOVED, self.reserve.main), (LOCATION_EXTRA, self.reserve.extra)):
            lignes += [_reecrire(autre, zone, rang, alea.choice(imaginables))
                       for rang, (code, position) in enumerate(duel.cartes(autre, zone))
                       if code and face_cachee(zone, position)]
        if en_main and duel.cartes(autre, LOCATION_HAND):
            lignes.append(_reecrire(autre, LOCATION_HAND, 0, en_main))
        lignes.append(f"for _=1,{alea.randrange(TIRAGES_ECARTES)} do Duel.GetRandomNumber(1,2) end")
        duel.executer(REECRITURE + "\n".join(lignes), "bot.lua")

    def _melanger_le_deck(self, alea: random.Random) -> Iterator[str]:
        """Deck du bot dans un ordre au hasard. Les cartes citées par l'effet en cours restent à leur place : il les a vues,
        et le moteur en tient peut-être une qui n'a pas encore quitté le deck (choix de sa zone, main ou terrain…)."""
        cartes = self._deroulement.duel.cartes(self.camp, LOCATION_DECK)
        rangs = [rang for rang, (code, _) in enumerate(cartes) if (self.camp, code) not in self._deroulement.tenues]
        codes = sorted(cartes[rang][0] for rang in rangs)
        alea.shuffle(codes)
        return (_reecrire(self.camp, LOCATION_DECK, rang, code) for rang, code in zip(rangs, codes))

    def _realiser(self, suite: list[CoupPrevu]) -> list[Choix]:
        deroulement, decision, choix = self._deroulement, self.decision, []
        try:
            for prevu in suite:
                while decision is not None and decision.joueur != self.camp and (passer := decision.passer()):
                    deroulement.repondre(decision, passer)
                    decision = deroulement.suivante()
                if decision is None or not prevu.repond_a(decision) or deroulement.tour != self.tour:
                    break
                coup = decision.choix(prevu.indices, prevu.valeur)
                deroulement.repondre(decision, prevu.indices, prevu.valeur)
                decision = deroulement.suivante()
                choix.append(coup)
        except (CoupRefuse, DecisionNonSupportee):
            pass  # le coup refusé n'est pas dans la suite rendue
        return choix


REECRITURE = """local function r(p,z,s,c) local t=Duel.GetFieldCard(p,z,s)
if t then t:Recreate(c,nil,nil,nil,nil,nil,nil,nil,nil,nil,nil,nil,true) end end
"""


def _reecrire(joueur: int, zone: int, rang: int, code: int) -> str:
    return f"r({joueur},{zone},{rang},{code})"


class Enfant[T]:
    """`jouer`, exécuté dans une copie du processus."""

    def __init__(self, jouer: Callable[[], T]):
        self._lecture, ecriture = os.pipe()
        self._pid = os.fork()
        if not self._pid:
            os.close(self._lecture)
            _jouer_puis_sortir(jouer, ecriture)
        os.close(ecriture)

    def resultat(self, delai: float | None = None) -> T | None:
        """Ce que rend `jouer` ; None s'il échoue ou n'a pas fini dans `delai` secondes : un essai qui tourne en rond dans
        le moteur ne retient jamais le bot."""
        try:
            resultat = _lire_jusqu_a(self._lecture, None if delai is None else time.monotonic() + delai)
        finally:
            self.arreter()
        return pickle.loads(resultat) if resultat else None

    def arreter(self):
        os.close(self._lecture)
        try:
            os.kill(self._pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(self._pid, 0)


def _jouer_puis_sortir(jouer: Callable, ecriture: int):
    """Processus enfant : ne rend jamais la main au code appelant, quoi qu'il arrive."""
    try:
        logging.disable(logging.CRITICAL)
        resultat = pickle.dumps(jouer())
        with os.fdopen(ecriture, "wb") as sortie:
            sortie.write(resultat)
    except (CoupRefuse, DecisionNonSupportee, BrokenPipeError):
        pass  # suite impossible ou échéance passée : l'essai ne compte pas
    except Exception as erreur:  # noqa: BLE001 : le type seulement, un message pourrait citer des cartes
        os.write(2, f"Essai du bot interrompu : {type(erreur).__name__}\n".encode())
    finally:
        os._exit(0)


def _lire_jusqu_a(lecture: int, echeance: float | None) -> bytes:
    """Tout ce que l'enfant écrit, ou rien s'il n'a pas fini à l'échéance."""
    morceaux = []
    while True:
        reste = None if echeance is None else max(0.0, echeance - time.monotonic())
        if not select.select([lecture], [], [], reste)[0]:
            return b""
        morceau = os.read(lecture, 65536)
        if not morceau:
            return b"".join(morceaux)
        morceaux.append(morceau)


@contextmanager
def position_du_bot(engine: Engine, partie: PartieSimulee, choix: list[Choix], camp: int,
                    reserve: Iterable[int]) -> Iterator[Position]:
    """Rejoue la vraie partie jusqu'à la décision que le bot doit prendre."""
    imaginables = Reserve.depuis(engine, reserve)
    with _duel(engine, partie) as duel:
        deroulement = Deroulement(duel, camp)
        try:
            decision = _rejouer(deroulement, choix)
        except (CoupRefuse, DecisionNonSupportee) as erreur:
            raise PositionInvalide("La partie ne se rejoue pas jusqu'à la décision du bot.") from erreur
        if decision is None or decision.joueur != camp:
            raise PositionInvalide("La décision en cours n'est pas celle du bot.")
        duel.precharger(imaginables.cartes)
        yield Position(deroulement, decision, imaginables)


def _rejouer(deroulement: Deroulement, choix: list[Choix]) -> Decision | None:
    decision = deroulement.suivante()
    for coup in choix:
        exposee = decision and decision.exposee
        if not exposee or exposee.erreur(coup) or (coup.empreinte and coup.empreinte != exposee.empreinte()):
            raise PositionInvalide("La partie ne se rejoue pas jusqu'à la décision du bot.")
        deroulement.duel.repondre(exposee.reponse(coup))
        decision = deroulement.suivante()
    return decision
