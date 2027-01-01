"""Ce qu'une carte peut opposer à l'autre camp, lu dans son script : aucune liste à tenir, une carte nouvelle est
couverte dès que ses données arrivent.

Une interruption est un effet rapide ; un verrou, un effet continu qui interdit à l'autre camp d'activer. Seuls comptent
ceux que la carte déclare dans `initial_effect`, avec la zone d'où ils se jouent. Un effet construit autrement (fonction
commune à une famille de cartes) n'est pas reconnu : la carte compte alors comme les autres.
"""

import re
from functools import lru_cache
from typing import NamedTuple

from ..ocg import (
    LOCATION_GRAVE, LOCATION_HAND, LOCATION_MZONE, LOCATION_SZONE, POS_FACEDOWN, TYPE_MONSTER, TYPE_TRAP, Engine)

ANNULE, GENE = 1, 0.5  # annuler arrête un coup ; détruire, bannir ou renvoyer une carte le gêne seulement
VERROU, VERROU_PARTAGE = 1, 0.5  # le second limite aussi le bot
POSEE = LOCATION_SZONE << 8  # une carte posée s'active ; face recto, elle ne joue plus que les effets de sa zone
ANNULATIONS = {"NEGATE", "DISABLE", "DISABLE_SUMMON"}
GENES = {"DESTROY", "REMOVE", "TODECK", "TOHAND", "CONTROL"}
ZONES = {"HAND": LOCATION_HAND, "MZONE": LOCATION_MZONE, "MMZONE": LOCATION_MZONE, "EMZONE": LOCATION_MZONE,
         "SZONE": LOCATION_SZONE, "STZONE": LOCATION_SZONE, "FZONE": LOCATION_SZONE, "PZONE": LOCATION_SZONE,
         "ONFIELD": LOCATION_MZONE | LOCATION_SZONE, "GRAVE": LOCATION_GRAVE}

DEBUT = re.compile(r"function s\.initial_effect\(c\)(.*?)\nend", re.DOTALL)
CREATION = re.compile(r"(\w+)=(?:Effect\.CreateEffect\(|(\w+):Clone\()")
REGLAGE = re.compile(r"(\w+):Set(Type|Category|Range|TargetRange|Code|Condition)\((.*)\)")
COMBAT = re.compile(r"Attack|Battle|PHASE_DAMAGE")  # condition d'un effet qui ne dure qu'un combat


class Lecture(NamedTuple):
    """Ce que le script d'une carte déclare."""
    forces: dict[int, float]  # par zone, force de ses interruptions
    verrous: dict[int, float]  # par zone, force de ses verrous
    handtrap: bool  # un effet rapide se joue depuis la main, même s'il n'annule rien
    s_invoque: bool  # un effet joué depuis la main invoque : le monstre a sa place sur le terrain


class Interruptions:
    """Force des interruptions et des verrous de chaque carte, par zone. Une carte lue avant un essai l'est pour tous :
    l'essai est une copie du processus, et ce qu'il lit meurt avec lui."""

    def __init__(self, engine: Engine):
        self._engine = engine
        self._lectures: dict[int, Lecture] = {}

    def lire(self, codes):
        for code in codes:
            self._lire(code)

    def force(self, code: int, zone: int, position: int) -> float:
        """0 si la carte n'interrompt rien de là où elle est."""
        zone = POSEE if zone == LOCATION_SZONE and position & POS_FACEDOWN else zone
        return self._lire(code).forces.get(zone, 0)

    def depuis(self, code: int, zone: int) -> float:
        """Force de la carte dans cette zone, posée ou non."""
        return max(self.force(code, zone, position) for position in (0, POS_FACEDOWN))

    def annule(self, code: int) -> bool:
        """La carte peut annuler un effet ou une invocation, d'où qu'elle se joue."""
        return ANNULE in self._lire(code).forces.values()

    def verrou(self, code: int, zone: int, position: int) -> float:
        """0 si la carte n'empêche pas l'autre camp d'activer, de là où elle est."""
        return 0 if position & POS_FACEDOWN else self._lire(code).verrous.get(zone, 0)

    def handtrap(self, code: int) -> bool:
        """Monstre qui se joue depuis la main pendant le tour de l'autre camp."""
        return self._lire(code).handtrap

    def perdue_sur_le_terrain(self, code: int) -> bool:
        """Handtrap qui ne sert qu'en main : l'invoquer sans raison revient à la défausser."""
        lecture = self._lire(code)
        return lecture.handtrap and not lecture.s_invoque

    def _lire(self, code: int) -> Lecture:
        if code not in self._lectures:
            script = self._engine.scripts.lire(f"c{self._engine.base.code_script(code)}.lua") or b""
            effets, type_ = _effets(script.decode(errors="replace")), self._engine.base.type(code)
            en_main = [effet for effet in effets if type_ & TYPE_MONSTER and LOCATION_HAND in _zones_de_jeu(effet, False)]
            s_invoque = any("SPECIAL_SUMMON" in effet.get("Category", "") for effet in en_main)
            self._lectures[code] = Lecture(_forces(effets, bool(type_ & TYPE_TRAP)), _verrous(effets), bool(en_main), s_invoque)
        return self._lectures[code]


@lru_cache(maxsize=1)
def interruptions(engine: Engine) -> Interruptions:
    return Interruptions(engine)


def _effets(script: str) -> list[dict[str, str]]:
    """Réglages de chaque effet que la carte déclare ; une fonction y vaut son code, même écrite plus loin."""
    corps, effets, dernier = DEBUT.search(script), {}, None
    for ligne in corps[1].splitlines() if corps else ():
        if creation := CREATION.search(ligne):
            effets[creation[1]] = dict(effets.get(creation[2], {}))
        reglages = REGLAGE.findall(ligne)
        for effet, reglage, valeur in reglages:
            effets.setdefault(effet, {})[reglage] = _code(valeur, script)
            dernier = effet, reglage
        if not reglages and dernier and ligne.startswith("\t\t"):  # suite de la fonction donnée en réglage
            effets[dernier[0]][dernier[1]] += ligne
        elif not reglages:
            dernier = None
    return list(effets.values())


def _code(valeur: str, script: str) -> str:
    fonction = valeur.startswith("s.") and re.search(rf"function {re.escape(valeur)}\(.*?\nend", script, re.DOTALL)
    return fonction[0] if fonction else valeur


def _forces(effets: list[dict[str, str]], piege: bool) -> dict[int, float]:
    forces = {}
    for effet in effets:
        force = _force(effet.get("Category", ""))
        for zone in _zones_de_jeu(effet, piege) if force else ():
            forces[zone] = max(force, forces.get(zone, 0))
    return forces


def _verrous(effets: list[dict[str, str]]) -> dict[int, float]:
    verrous = {}
    for effet in effets:
        if effet.get("Code") != "EFFECT_CANNOT_ACTIVATE" or COMBAT.search(effet.get("Condition", "")):
            continue
        sien, _, autre = effet.get("TargetRange", "").replace(" ", "").partition(",")
        force = 0 if autre in ("", "0") else VERROU if sien == "0" else VERROU_PARTAGE
        for zone in _zones(effet) if force else ():
            verrous[zone] = max(force, verrous.get(zone, 0))
    return verrous


def _force(categories: str) -> float:
    noms = set(re.findall(r"CATEGORY_(\w+)", categories))
    if noms & ANNULATIONS:
        return ANNULE
    return GENE if noms & GENES and "SEARCH" not in noms else 0


def _zones_de_jeu(effet: dict[str, str], piege: bool) -> list[int]:
    """Zones d'où l'effet se joue pendant le tour de l'autre camp : aucune pour un effet qui n'est pas rapide."""
    type_ = effet.get("Type", "")
    if "EFFECT_TYPE_QUICK" in type_:
        return _zones(effet)
    return [POSEE] if piege and "EFFECT_TYPE_ACTIVATE" in type_ else []


def _zones(effet: dict[str, str]) -> list[int]:
    zones = 0
    for nom in re.findall(r"LOCATION_(\w+)", effet.get("Range", "")):
        zones |= ZONES.get(nom, 0)
    return [zone for zone in (LOCATION_HAND, LOCATION_MZONE, LOCATION_SZONE, LOCATION_GRAVE) if zones & zone]
