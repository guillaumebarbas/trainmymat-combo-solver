"""Ce qu'une carte peut opposer à l'autre camp pendant son tour, lu dans son script : aucune liste à tenir, une carte
nouvelle est couverte dès que ses données arrivent.

Seuls comptent les effets rapides que la carte déclare dans `initial_effect`, avec la zone d'où ils se jouent. Un effet
construit autrement (fonction commune à une famille de cartes) n'est pas reconnu : la carte compte alors comme les autres.
"""

import re
from functools import lru_cache

from ..ocg import (
    LOCATION_GRAVE, LOCATION_HAND, LOCATION_MZONE, LOCATION_SZONE, POS_FACEDOWN, TYPE_TRAP, Engine)

ANNULE, GENE = 1, 0.5  # annuler arrête un coup ; détruire, bannir ou renvoyer une carte le gêne seulement
POSEE = LOCATION_SZONE << 8  # une carte posée s'active ; face recto, elle ne joue plus que les effets de sa zone
ANNULATIONS = {"NEGATE", "DISABLE", "DISABLE_SUMMON"}
GENES = {"DESTROY", "REMOVE", "TODECK", "TOHAND", "CONTROL"}
ZONES = {"HAND": LOCATION_HAND, "MZONE": LOCATION_MZONE, "MMZONE": LOCATION_MZONE, "EMZONE": LOCATION_MZONE,
         "SZONE": LOCATION_SZONE, "STZONE": LOCATION_SZONE, "FZONE": LOCATION_SZONE, "PZONE": LOCATION_SZONE,
         "ONFIELD": LOCATION_MZONE | LOCATION_SZONE, "GRAVE": LOCATION_GRAVE}

DEBUT = re.compile(r"function s\.initial_effect\(c\)(.*?)\nend", re.DOTALL)
CREATION = re.compile(r"(\w+)=(?:Effect\.CreateEffect\(|(\w+):Clone\()")
REGLAGE = re.compile(r"(\w+):Set(Type|Category|Range)\((.*)\)")


class Interruptions:
    """Force des interruptions de chaque carte, par zone. Une carte lue avant un essai l'est pour tous : l'essai est une
    copie du processus, et ce qu'il lit meurt avec lui."""

    def __init__(self, engine: Engine):
        self._engine = engine
        self._forces: dict[int, dict[int, float]] = {}

    def lire(self, codes):
        for code in codes:
            self._zones(code)

    def force(self, code: int, zone: int, position: int) -> float:
        """0 si la carte n'interrompt rien de là où elle est."""
        zone = POSEE if zone == LOCATION_SZONE and position & POS_FACEDOWN else zone
        return self._zones(code).get(zone, 0)

    def depuis(self, code: int, zone: int) -> float:
        """Force de la carte dans cette zone, posée ou non."""
        return max(self.force(code, zone, position) for position in (0, POS_FACEDOWN))

    def _zones(self, code: int) -> dict[int, float]:
        if code not in self._forces:
            script = self._engine.scripts.lire(f"c{self._engine.base.code_script(code)}.lua") or b""
            self._forces[code] = _forces(script.decode(errors="replace"), bool(self._engine.base.type(code) & TYPE_TRAP))
        return self._forces[code]


@lru_cache(maxsize=1)
def interruptions(engine: Engine) -> Interruptions:
    return Interruptions(engine)


def _forces(script: str, piege: bool) -> dict[int, float]:
    corps, effets, forces = DEBUT.search(script), {}, {}
    for ligne in corps[1].splitlines() if corps else ():
        if creation := CREATION.search(ligne):
            effets[creation[1]] = dict(effets.get(creation[2], {}))
        for effet, reglage, valeur in REGLAGE.findall(ligne):
            effets.setdefault(effet, {})[reglage] = valeur
    for effet in effets.values():
        force = _force(effet.get("Category", ""))
        for zone in _zones_de_jeu(effet, piege) if force else ():
            forces[zone] = max(force, forces.get(zone, 0))
    return forces


def _force(categories: str) -> float:
    noms = set(re.findall(r"CATEGORY_(\w+)", categories))
    if noms & ANNULATIONS:
        return ANNULE
    return GENE if noms & GENES and "SEARCH" not in noms else 0


def _zones_de_jeu(effet: dict[str, str], piege: bool) -> list[int]:
    """Zones d'où l'effet se joue pendant le tour de l'autre camp : aucune pour un effet qui n'est pas rapide."""
    type_ = effet.get("Type", "")
    if "EFFECT_TYPE_QUICK" in type_:
        zones = 0
        for nom in re.findall(r"LOCATION_(\w+)", effet.get("Range", "")):
            zones |= ZONES.get(nom, 0)
        return [zone for zone in (LOCATION_HAND, LOCATION_MZONE, LOCATION_SZONE, LOCATION_GRAVE) if zones & zone]
    return [POSEE] if piege and "EFFECT_TYPE_ACTIVATE" in type_ else []
