"""Fait apprendre des decks au bot, comme la nuit, pour mesurer ensuite ce qu'il en tire (`outils/mesurer_bot.py`).

Usage : .venv/bin/python -m outils.apprendre_decks <decks.json> <decks appris.json> --secondes 240

`decks appris.json` reprend `decks.json` avec un champ `savoir` par deck.
"""

import argparse
import json
from functools import partial
from multiprocessing import get_context
from pathlib import Path

from outils.mesurer_bot import reserve_des
from solver.bot.apprentissage import apprendre
from solver.bot.savoir import Savoir
from solver.cartes import donnees_du_service


def deck_appris(reserve: tuple[int, ...], secondes: float, graine: int, deck: dict) -> dict:
    moteur = donnees_du_service().actives().moteur()
    savoir, duels = apprendre(moteur, tuple(deck["main"]), tuple(deck["extra"]), reserve, secondes, graine,
                               su=Savoir.lire(deck.get("savoir") or ()))
    lignes = savoir.ecrire()
    print(f"{deck['name']} : {duels} duels, {len(lignes)} préférences", flush=True)
    return {**deck, "savoir": lignes}


def main():
    options = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    options.add_argument("decks", type=Path)
    options.add_argument("appris", type=Path)
    options.add_argument("--secondes", type=float, default=240)
    options.add_argument("--graine", type=int, default=0)
    options.add_argument("--processus", type=int, default=4)
    lues = options.parse_args()
    decks = json.loads(lues.decks.read_text())
    apprendre_un = partial(deck_appris, reserve_des(decks), lues.secondes, lues.graine)
    with get_context("spawn").Pool(lues.processus) as processus:
        lues.appris.write_text(json.dumps(processus.map(apprendre_un, decks, chunksize=1), ensure_ascii=False))


if __name__ == "__main__":
    main()
