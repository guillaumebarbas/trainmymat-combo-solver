"""Mesure ce que le bot coûte aux autres parties : temps de réponse de `/simulation/etat`, sans lui puis avec ses duels
(`--duels`) ou l'apprentissage d'un deck (`--apprentissage`), sur un service en marche.

Usage : COMBO_SOLVER_TOKEN=… .venv/bin/python -m outils.mesurer_charge <decks.json> --url http://localhost:8002

`decks.json` : liste de decks {"name", "main": [codes], "extra": [codes]}, avec "savoir" s'ils ont été appris
(`outils/apprendre_decks.py`) et "lignes" s'ils ont des combos. Les autres parties avancent dans un duel déjà joué, une demande toutes les `--pause`
secondes par joueur. Chaque duel contre le bot fait jouer les deux camps par le bot, sans temps mort : c'est plus lourd
qu'un vrai duel, où le bot attend son adversaire. Les deux mesures s'alternent (`--series`) pour que la charge de la
machine pèse autant sur l'une que sur l'autre. Avec `--apprentissage`, chaque série attend la fin du deck commencé :
lancer le service avec un `COMBO_SOLVER_BOT_APPRENTISSAGE` court.
"""

import argparse
import json
import os
import random
import statistics
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from itertools import cycle
from pathlib import Path

MAIN = 5
TOURS = 99


@dataclass
class Service:
    url: str
    entetes: dict[str, str]
    etat: str = "/simulation/etat"
    bot: str = "/simulation/bot"
    apprentissage: str = "/simulation/bot/apprentissage"
    champs: dict = field(default_factory=dict)  # ajoutés à chaque demande d'état
    connus: dict[tuple, dict] = field(default_factory=dict)  # savoir et combos de chaque deck, envoyés avec les coups du bot

    def appeler(self, chemin: str, corps: dict, delai: float = 30) -> tuple[dict, float]:
        requete = urllib.request.Request(self.url + chemin, json.dumps(corps).encode(),
                                         {"Content-Type": "application/json", **self.entetes})
        debut = time.perf_counter()
        with urllib.request.urlopen(requete, timeout=delai) as reponse:
            contenu = json.load(reponse)
        return contenu, time.perf_counter() - debut


@dataclass
class Coups:
    durees: list[float] = field(default_factory=list)
    occupes: int = 0


def tirer(decks: list[dict], alea: random.Random) -> dict:
    premier, second = alea.sample(decks, 2)
    return {"deck": premier["main"], "extra": premier["extra"], "main": alea.sample(premier["main"], MAIN),
            "graine": str(alea.getrandbits(32)), "tours": TOURS,
            "adversaire": {"deck": second["main"], "extra": second["extra"], "main": alea.sample(second["main"], MAIN)}}


def jouer(service: Service, partie: dict, demande_bot: dict, coups: Coups, arret: threading.Event,
          limite: int = 1500) -> list[dict]:
    """Un duel où le bot tient les deux camps ; rend les choix joués."""
    choix, suite = [], []
    while not arret.is_set() and len(choix) < limite:
        etat, _ = service.appeler(service.etat, {**partie, **service.champs, "choix": choix})
        if etat["statut"] != "decision":
            break
        decision = etat["decision"]
        if not suite or suite[0]["empreinte"] != decision["empreinte"]:
            deck = (partie["adversaire"] if decision["joueur"] else partie)["deck"]
            demande = {**partie, **demande_bot, **service.connus.get(tuple(deck), {}), "choix": choix, "camp": decision["joueur"]}
            debut = time.perf_counter()
            try:
                reponse, duree = service.appeler(service.bot, demande)
            except urllib.error.HTTPError as erreur:
                if erreur.code != 503:
                    raise
                coups.occupes += 1
                coups.durees.append(time.perf_counter() - debut)
                continue
            coups.durees.append(duree)
            suite = reponse["choix"]
        choix.append(suite.pop(0))
    return choix


def mesurer(service: Service, partie: dict, choix: list[dict], joueurs: int, secondes: float, pause: float) -> list[float]:
    """Temps de réponse des autres parties : chaque joueur avance dans le duel déjà joué, à son rythme."""
    durees, fin = [], time.monotonic() + secondes

    def joueur(numero: int):
        rang = numero * len(choix) // joueurs
        time.sleep(numero * pause / joueurs)
        while time.monotonic() < fin:
            rang = (rang + 1) % len(choix)
            durees.append(service.appeler(service.etat, {**partie, **service.champs, "choix": choix[:rang]})[1])
            time.sleep(pause)

    fils = [threading.Thread(target=joueur, args=(numero,)) for numero in range(joueurs)]
    for fil in fils:
        fil.start()
    for fil in fils:
        fil.join()
    return durees


def avec_bots(service: Service, decks: list[dict], demande_bot: dict, duels: int, coups: Coups, alea: random.Random,
              mesure) -> list[float]:
    arret = threading.Event()

    def enchainer(source: random.Random):
        while not arret.is_set():
            jouer(service, tirer(decks, source), demande_bot, coups, arret)

    fils = [threading.Thread(target=enchainer, args=(random.Random(alea.random()),)) for _ in range(duels)]
    for fil in fils:
        fil.start()
    try:
        time.sleep(8)  # les processus de réflexion démarrent au premier coup : hors mesure
        return mesure()
    finally:
        arret.set()
        for fil in fils:
            fil.join()


@contextmanager
def apprentissage_en_cours(service: Service, decks: list[dict], reserve: list[int]):
    """Un deck appris après l'autre, comme la nuit, tant que dure la mesure."""
    arret = threading.Event()

    def enchainer():
        for deck in cycle(decks):
            if arret.is_set():
                return
            corps = {"deck": deck["main"], "extra": deck["extra"], "reserve": reserve}
            service.appeler(service.apprentissage, corps, delai=300)

    fil = threading.Thread(target=enchainer)
    fil.start()
    try:
        time.sleep(8)  # le processus d'apprentissage démarre : hors mesure
        yield
        if not fil.is_alive():
            raise RuntimeError("L'apprentissage s'est arrêté pendant la mesure.")
    finally:
        arret.set()
        fil.join()


def centile(durees: list[float], part: float) -> float:
    return sorted(durees)[min(len(durees) - 1, int(part * len(durees)))]


def resumer(nom: str, durees: list[float]) -> str:
    return (f"{nom} : {len(durees)} demandes, médiane {1000 * statistics.median(durees):.0f} ms, moyenne "
            f"{1000 * statistics.fmean(durees):.0f} ms, 95 % sous {1000 * centile(durees, 0.95):.0f} ms")


def comparer(service: Service, decks: list[dict], demande_bot: dict, lues: argparse.Namespace):
    alea, seules, chargees, coups = random.Random(lues.graine), [], [], Coups()
    partie = tirer(decks, alea)
    choix = jouer(service, partie, {**demande_bot, "niveau": "facile"}, Coups(), threading.Event(), lues.choix)
    charge = " et ".join([f"{lues.duels} duels contre le bot en {demande_bot['niveau']}"] * bool(lues.duels)
                         + ["un apprentissage"] * lues.apprentissage)
    print(f"Autres parties : {lues.joueurs} joueurs dans un duel de {len(choix)} choix ; {charge}")

    def mesure() -> list[float]:
        return mesurer(service, partie, choix, lues.joueurs, lues.secondes, lues.pause)

    for _ in range(lues.series):
        seules += mesure()
        with apprentissage_en_cours(service, decks, demande_bot["reserve"]) if lues.apprentissage else nullcontext():
            chargees += avec_bots(service, decks, demande_bot, lues.duels, coups, alea, mesure)
    print(resumer("Sans le bot", seules))
    print(resumer(f"Avec {charge}", chargees))
    print(f"Écart : médiane {100 * (statistics.median(chargees) / statistics.median(seules) - 1):+.0f} %, moyenne "
          f"{100 * (statistics.fmean(chargees) / statistics.fmean(seules) - 1):+.0f} %")
    if coups.durees:
        print(f"Coups du bot : {len(coups.durees)}, moyenne {statistics.fmean(coups.durees):.2f} s, max "
              f"{max(coups.durees):.2f} s, {coups.occupes} réponses « occupé »")


def options() -> argparse.ArgumentParser:
    lecture = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    lecture.add_argument("decks", type=Path)
    lecture.add_argument("--url", default="http://localhost:8002")
    lecture.add_argument("--duels", type=int, default=4)
    lecture.add_argument("--apprentissage", action="store_true", help="un deck s'apprend pendant la mesure")
    lecture.add_argument("--niveau", default="difficile")
    lecture.add_argument("--joueurs", type=int, default=2)
    lecture.add_argument("--pause", type=float, default=1.0)
    lecture.add_argument("--secondes", type=float, default=30)
    lecture.add_argument("--series", type=int, default=3)
    lecture.add_argument("--choix", type=int, default=200, help="longueur maximale du duel des autres parties")
    lecture.add_argument("--graine", type=int, default=1)
    return lecture


def main():
    lues = options().parse_args()
    decks = json.loads(lues.decks.read_text())
    reserve = sorted({code for deck in decks for code in deck["main"] + deck["extra"]})
    service = Service(lues.url, {"X-Solver-Token": os.environ["COMBO_SOLVER_TOKEN"]},
                      connus={tuple(deck["main"]): {cle: deck[cle] for cle in ("savoir", "lignes") if deck.get(cle)} for deck in decks})
    comparer(service, decks, {"niveau": lues.niveau, "reserve": reserve}, lues)


if __name__ == "__main__":
    main()
