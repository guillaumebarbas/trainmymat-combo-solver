"""Réflexions du bot dans des processus à part : elles durent des secondes et ne doivent faire attendre aucune partie.

Chaque processus garde son propre moteur, tourne en priorité basse et reprend les données de cartes en service à chaque
demande. L'échéance d'un coup compte l'attente d'un processus libre : un bot très demandé réfléchit moins longtemps.
"""

import os
import time
from collections.abc import Callable
from concurrent.futures import Future, ProcessPoolExecutor, TimeoutError as DelaiDepasse
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from functools import lru_cache
from multiprocessing import TimeoutError as TropLong, get_context
from threading import Lock

from ..cartes import Donnees, donnees_du_service
from ..ocg import Engine
from ..simulateur import Choix, PartieSimulee
from .apprentissage import apprendre
from .lignes import Ligne
from .niveaux import NIVEAUX, reflechir
from .savoir import Savoir
from .tri import Combo, LigneTriee, trier

ECHEANCE = 4.5  # secondes pour un coup, attente comprise : 5 s au plus pour le joueur, réseau compris
PRIORITE = 10  # `nice` : le processeur va d'abord aux parties
DEMANDES_PAR_PROCESSUS = 500  # le moteur garde les scripts lus : un processus neuf rend cette mémoire
ARRET = 285  # secondes : au-delà, un apprentissage ou un tri est abandonné, avant que le backend cesse de l'attendre (300 s)


class BotOccupe(RuntimeError):
    """Aucun processus n'a rendu de coup à temps."""


@dataclass(frozen=True)
class Demande:
    partie: PartieSimulee
    choix: list[Choix]
    camp: int
    reserve: tuple[int, ...]
    niveau: str
    savoir: Savoir | None  # ce que le bot a appris du deck qu'il joue
    lignes: tuple[Ligne, ...]  # combos qu'il en connaît, le meilleur d'abord
    echeance: float  # sur l'horloge `time.monotonic`, commune aux processus d'une machine


@dataclass(frozen=True)
class CoupDuBot:
    choix: list[Choix]
    attente: float  # secondes avant qu'un processus soit libre


class Reflexions:
    def __init__(self, processus: int):
        self._processus = processus
        self._verrou = Lock()
        self._executeur: ProcessPoolExecutor | None = None

    def demander(self, partie: PartieSimulee, choix: list[Choix], camp: int, reserve: tuple[int, ...],
                 niveau: str, savoir: Savoir | None = None, lignes: tuple[Ligne, ...] = ()) -> CoupDuBot:
        """Coup du bot ; `PositionInvalide` si la décision n'est pas à lui, `BotOccupe` si rien ne vient à temps."""
        debut = time.monotonic()
        demande = Demande(partie, choix, camp, reserve, niveau, savoir, lignes, debut + ECHEANCE)
        reflexion = self._soumettre(_reflechir, demande)
        try:
            coups, commence = reflexion.result(ECHEANCE)
        except (DelaiDepasse, BrokenProcessPool) as erreur:
            reflexion.cancel()
            raise BotOccupe("Le bot est très demandé, réessaie dans un instant.") from erreur
        return CoupDuBot(coups, commence - debut)

    def arreter(self):
        with self._verrou:
            if self._executeur:
                self._executeur.shutdown(wait=False, cancel_futures=True)
            self._executeur = None

    def _soumettre(self, tache: Callable, demande: Demande) -> Future:
        """Lancés au premier duel : un service sans duel contre le bot n'en paie pas la mémoire."""
        with self._verrou:
            for _ in range(2):
                self._executeur = self._executeur or ProcessPoolExecutor(
                    self._processus, get_context("spawn"), initializer=ceder_le_processeur,
                    max_tasks_per_child=DEMANDES_PAR_PROCESSUS)
                try:
                    return self._executeur.submit(tache, demande)
                except BrokenProcessPool:  # un processus est mort : on repart d'une réserve neuve
                    self._executeur = None
        raise BotOccupe("Le bot ne répond pas, réessaie dans un instant.")


class Apprentissage:
    """Travail de nuit sur les decks des bots : apprendre à les jouer, trier leurs combos. Un deck à la fois, dans un
    processus lancé pour lui : les coups des parties gardent les leurs."""

    def __init__(self, secondes: float, arret: float = ARRET):
        self._secondes, self._arret = secondes, arret
        self._verrou = Lock()

    @property
    def en_cours(self) -> bool:
        return self._verrou.locked()

    def apprendre(self, main: tuple[int, ...], extra: tuple[int, ...], reserve: tuple[int, ...],
                  su: Savoir | None = None) -> tuple[list[list], int]:
        """Savoir du deck, en JSON, et nombre de duels joués ; `BotOccupe` si un autre deck est en cours ou si c'est trop long."""
        return self._seul(_apprendre, main, extra, reserve, self._secondes, su)

    def trier(self, main: tuple[int, ...], extra: tuple[int, ...], reserve: tuple[int, ...],
              combos: list[Combo]) -> list[LigneTriee]:
        """Les lignes de ces combos qui servent à ce deck, la meilleure d'abord ; `BotOccupe` dans les mêmes cas."""
        return self._seul(_trier, main, extra, reserve, combos)

    def _seul[T](self, tache: Callable[..., T], *args) -> T:
        if not self._verrou.acquire(blocking=False):
            raise BotOccupe("Le bot travaille déjà sur un autre deck.")
        try:
            with get_context("spawn").Pool(1, ceder_le_processeur) as processus:  # arrêté en sortant, quoi qu'il fasse
                return processus.apply_async(tache, args).get(self._arret)
        except TropLong as erreur:
            raise BotOccupe("Le bot n'a pas fini avec ce deck à temps.") from erreur
        finally:
            self._verrou.release()


def ceder_le_processeur():
    """Les parties d'abord. Sous Linux, une réflexion ne prend que les cœurs libres et rend le sien dès qu'une partie se
    réveille : `nice` seul la laisserait finir son tour de calcul."""
    os.nice(PRIORITE)
    if hasattr(os, "SCHED_IDLE"):
        os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))


def _reflechir(demande: Demande) -> tuple[list[Choix], float]:
    commence = time.monotonic()
    moteur = _moteur(donnees_du_service().actives())
    return (reflechir(moteur, demande.partie, demande.choix, demande.camp, demande.reserve, NIVEAUX[demande.niveau],
                      demande.savoir, demande.echeance, lignes=demande.lignes), commence)


def _apprendre(main: tuple[int, ...], extra: tuple[int, ...], reserve: tuple[int, ...], secondes: float,
               su: Savoir | None) -> tuple[list[list], int]:
    savoir, duels = apprendre(_moteur(donnees_du_service().actives()), main, extra, reserve, secondes, su=su)
    return savoir.ecrire(), duels


def _trier(main: tuple[int, ...], extra: tuple[int, ...], reserve: tuple[int, ...], combos: list[Combo]) -> list[LigneTriee]:
    return trier(_moteur(donnees_du_service().actives()), main, extra, reserve, combos)


@lru_cache(maxsize=1)
def _moteur(donnees: Donnees) -> Engine:
    """Moteur du processus, reconstruit quand d'autres données de cartes passent en service."""
    return donnees.moteur()
