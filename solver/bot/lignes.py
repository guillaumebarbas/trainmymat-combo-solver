"""Combos que le bot sait suivre : une ligne est la suite d'actions du premier tour de son auteur.

Comme le savoir (`savoir.py`), elle désigne les cartes et leurs effets, jamais les numéros d'une décision : elle se
reconnaît dans un autre duel, avec une autre main. Rien n'y oblige le bot : elle lui donne des essais de plus, qui se
comparent aux siens.
"""

from collections.abc import Iterable
from typing import NamedTuple

from ..ocg import Engine
from ..simulateur import MULTIPLES, Choix, DecisionNonSupportee, LigneNonRejouee, PartieSimulee, _aux_numeros_de_la_partie, _duel, _Libelles
from .interruptions import interruptions
from .position import CoupPrevu, CoupRefuse, Decision, Deroulement
from .savoir import JOUER_UNE_CARTE, PARTOUT, libelle

ETAPES_MAX = 200  # un tour de combo compte une centaine de choix
CHOISIES_MAX = 15  # cartes d'un même choix
NE_RIEN_JOUER = {"passer", "non"}
# Ce que la ligne ne retient pas : le bot attaque d'après ce qu'il a en face, et finit son tour quand il n'a plus rien à faire.
HORS_LIGNE = {"fin-de-tour", "phase-de-combat", "phase-principale-2", "attaque"}


class Choisie(NamedTuple):
    """Option retenue par l'auteur."""
    action: str
    code: int
    effet: int
    camp: int  # 0 : le sien, 1 : celui d'en face
    zone: int
    rang: int


class Etape(NamedTuple):
    type: str
    carte: int  # celle dont l'effet demande ce choix
    indice: int  # texte affiché pour ce choix : il distingue la carte à ajouter en main de celle à défausser
    choisies: tuple[Choisie, ...]
    valeur: int | None = None  # carte déclarée

    @property
    def ouvre(self) -> bool:
        """Une carte est jouée : les étapes suivantes en découlent."""
        return self.type in JOUER_UNE_CARTE


class Ligne(NamedTuple):
    etapes: tuple[Etape, ...]

    @classmethod
    def lire(cls, brutes: Iterable) -> "Ligne | None":
        """Ligne écrite par `ecrire` ; None si elle vient d'un autre format, donc d'une autre version."""
        etapes = []
        for brute in brutes:
            match brute:
                case [str(type_), int(carte), int(indice), list(choisies), None | int() as valeur] if all(map(_lisible, choisies)):
                    etapes.append(Etape(type_, carte, indice, tuple(Choisie(*choisie) for choisie in choisies), valeur))
                case _:
                    return None
        return cls(tuple(etapes)) if etapes else None

    def ecrire(self) -> list[list]:
        """En JSON, pour le backend qui la garde : [type, carte, texte du choix, options retenues, carte déclarée]."""
        return [[etape.type, etape.carte, etape.indice, [list(choisie) for choisie in etape.choisies], etape.valeur]
                for etape in self.etapes]


def _lisible(choisie) -> bool:
    match choisie:
        case [str(), int(), int(), int(), int(), int()]:
            return True
    return False


def traduire(engine: Engine, partie: PartieSimulee, choix: list[Choix], joueur: int = 0) -> Ligne:
    """Actions de `joueur` pendant son premier tour ; `LigneNonRejouee` si la partie enregistrée ne se rejoue plus jusque-là."""
    def jouer(partie: PartieSimulee) -> tuple[dict, list[Etape]]:
        etapes: list[Etape] = []
        with _duel(engine, partie) as duel:
            deroulement = Deroulement(duel, joueur, (0, 1) if partie.avec_adversaire else (0,))
            return {"statut": _rejouer(deroulement, choix, etapes)}, etapes

    (bilan, etapes), _ = _aux_numeros_de_la_partie(engine, partie, jouer, lambda joue: joue[0])
    if bilan["statut"] != "rejouee":
        raise LigneNonRejouee("La ligne ne se rejoue plus.")
    return Ligne(tuple(etapes[:ETAPES_MAX]))


def _rejouer(deroulement: Deroulement, choix: list[Choix], etapes: list[Etape]) -> str:
    """Rejoue la partie en notant les étapes de la ligne ; rend « rejouee », « divergent » ou « invalide »."""
    joueur, libelles, carte = deroulement.camp, _Libelles(), PARTOUT
    premier_tour = 1 if joueur == 0 else 2
    suivie = False  # la carte en cours fait partie de la ligne : ses choix aussi
    try:
        decision = deroulement.suivante()
        for coup in choix:
            if decision is None or deroulement.tour > premier_tour:
                break
            if coup.empreinte and not libelles.reconnait(decision.exposee, coup.empreinte):
                return "divergent"
            if decision.exposee.erreur(coup):
                return "invalide"
            if decision.joueur == joueur and deroulement.tour == premier_tour:
                etape = _etape(decision, coup, carte)
                passe = etape.ouvre and etape.choisies[0].action in NE_RIEN_JOUER
                if etape.ouvre and not passe:
                    suivie = _a_retenir(etape, deroulement.duel.engine)
                    carte = etape.carte
                if suivie and not passe:
                    etapes.append(etape)
            deroulement.duel.repondre(decision.exposee.reponse(coup))
            decision = deroulement.suivante()
    except (CoupRefuse, DecisionNonSupportee):
        return "invalide"
    return "rejouee"


def _etape(decision: Decision, coup: Choix, carte: int) -> Etape:
    options = _options(decision)
    choisies = tuple(options[decision.rangs.index(indice)] for indice in coup.indices)
    type_ = _type(decision)
    if type_ in JOUER_UNE_CARTE:
        carte = choisies[0].code
    return Etape(type_, carte, decision.exposee.description or decision.indice, choisies[:CHOISIES_MAX], coup.valeur)


def _type(decision: Decision) -> str:
    """Un déclencheur facultatif se propose seul (oui ou non) ou parmi d'autres (chaîne) : c'est la même activation."""
    return "chaine" if decision.type == "oui-non" and decision.exposee.carte else decision.type


def _options(decision: Decision) -> list[Choisie]:
    """Options de la décision, écrites comme dans une ligne."""
    if _type(decision) != decision.type:
        carte = decision.exposee.carte
        lieu = (int(carte.loc.controleur != decision.joueur), carte.loc.location, carte.loc.sequence)
        return [Choisie("activation" if action == "oui" else action, carte.code if action == "oui" else 0,
                        decision.exposee.description, *lieu) for action, *_ in decision.options]
    return [Choisie(libelle(action, precisions), code, effet, int(bool(zone) and camp != decision.joueur), zone, rang)
            for action, code, camp, zone, rang, effet, precisions in decision.options]


def _a_retenir(etape: Etape, engine: Engine) -> bool:
    """Une handtrap posée ne sert plus : le bot garde les siennes, quoi que fasse l'auteur du combo."""
    action, code = etape.choisies[0][:2]
    return action.split()[0] not in HORS_LIGNE and not (action == "poser-monstre" and interruptions(engine).handtrap(code))


class Guide:
    """Suit une ligne dans un essai. Avec souplesse : une action impossible ou annulée est sautée, il reprend à la suivante
    jouable. `stricte` : rien d'autre que la ligne ; sinon, le hasard y ajoute ce que l'auteur n'a pas joué."""

    def __init__(self, ligne: Ligne, stricte: bool):
        self._etapes, self.stricte = ligne.etapes, stricte
        self._faites: set[int] = set()
        self._derniere = -1  # dernière action de la ligne jouée
        self._carte = PARTOUT  # celle qui agit, dans la ligne ou non
        self._perdue = False  # plus aucune action jouable, au dernier moment où le bot pouvait en choisir une

    def peut_jouer(self, decision: Decision) -> bool:
        """La ligne a-t-elle une carte à jouer maintenant ? Pendant un effet, on ne le sait pas encore."""
        return decision.type not in ("commande", "combat") or self._ouvrir(decision) is not None

    def choisir(self, decision: Decision) -> CoupPrevu | None:
        """Choix de la ligne à cette décision du bot ; None si elle n'en a pas."""
        ouvre = _type(decision) in JOUER_UNE_CARTE
        trouve = self._ouvrir(decision) if ouvre else self._continuer(decision)
        if trouve is None:
            self._perdue = decision.type in ("commande", "combat") or self._perdue and ouvre
            return self._attendre(decision) if ouvre else None
        numero, rangs = trouve
        etape = self._etapes[numero]
        if ouvre:
            self._derniere, self._perdue = numero, False
        if etape.carte == self._carte or ouvre:
            self._faites.add(numero)
        return CoupPrevu(decision.cle, rangs, etape.valeur)

    def retenir(self, decision: Decision, rangs: tuple[int, ...]):
        """Choix joué par le bot, celui de la ligne ou un autre : la carte qui agit a pu changer."""
        if _type(decision) in JOUER_UNE_CARTE:
            self._carte = _options(decision)[rangs[0]].code or self._carte

    def _ouvrir(self, decision: Decision) -> tuple[int, tuple[int, ...]] | None:
        type_, options = _type(decision), _options(decision)
        for numero, etape in enumerate(self._etapes):
            if etape.type == type_ and numero not in self._faites and (rangs := _retrouver(etape, options)):
                return numero, rangs
        return None

    def _continuer(self, decision: Decision) -> tuple[int, tuple[int, ...]] | None:
        """Choix fait pour la carte qui agit, sinon le même choix ailleurs dans la ligne."""
        indice, options = decision.exposee.description or decision.indice, _options(decision)
        numeros = [numero for numero, etape in enumerate(self._etapes)
                   if (etape.type, etape.indice) == (decision.type, indice) and numero not in self._faites]
        for numero in sorted(numeros, key=lambda n: (self._etapes[n].carte != self._carte, n < self._derniere, n)):
            etape = self._etapes[numero]
            if etape.valeur is not None:
                return numero, ()
            rangs = _retrouver(etape, options)
            complet = len(rangs) == len(etape.choisies)
            if rangs and (complet or decision.type == "cartes" and len(rangs) >= decision.min):
                return numero, rangs[:decision.max] if decision.type in MULTIPLES else rangs
        return None

    def _attendre(self, decision: Decision) -> CoupPrevu | None:
        """Fenêtre où la ligne ne joue rien : le bot passe. Sauf, si le hasard complète la ligne, quand une carte se déclenche
        ou que la ligne n'a plus rien à jouer."""
        declenchee = decision.type == "oui-non" or decision.type == "chaine" and decision.exposee.infos["speciaux"]
        if not self.stricte and (declenchee or self._perdue):
            return None
        passer = [rang for rang, option in enumerate(decision.options) if option[0] in NE_RIEN_JOUER]
        return CoupPrevu(decision.cle, (passer[0],)) if passer else None


def _retrouver(etape: Etape, options: list[Choisie]) -> tuple[int, ...]:
    """Options de même carte et de même effet que celles de l'étape, au même endroit si possible."""
    rangs: list[int] = []
    for voulue in etape.choisies:
        pareilles = [rang for rang, option in enumerate(options) if option[:4] == voulue[:4] and rang not in rangs
                     and (etape.type != "zone" or option == voulue)]
        if pareilles:
            rangs.append(max(pareilles, key=lambda rang: (options[rang].zone == voulue.zone, options[rang].rang == voulue.rang)))
    return tuple(rangs)
