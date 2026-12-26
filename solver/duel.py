"""Duel entre deux joueurs : le même rejeu que le simulateur, rendu en une vue par joueur, sans rien de caché de l'autre.

Les règles de visibilité suivent le serveur d'EDOPro (`generic_duel.cpp`). Chaque vue se construit à partir des champs
autorisés, jamais en retirant ceux qui gênent : un champ ajouté au simulateur reste donc hors des vues tant qu'il n'est
pas inscrit ici. Une carte cachée garde sa place, avec le code 0 (`CACHEE`) ; son rang disparaît là où il ne se voit pas.

Ce que l'arbitre doit savoir et qu'aucun joueur ne doit recevoir (empreinte de la décision, vainqueur, camp qui répond)
est rendu à part, dans `serveur`.
"""

from __future__ import annotations

from . import messages as M
from .ocg import (
    LOCATION_DECK, LOCATION_EXTRA, LOCATION_GRAVE, LOCATION_HAND, LOCATION_MZONE, LOCATION_OVERLAY, LOCATION_REMOVED,
    LOCATION_SZONE, POS_FACEUP_ATTACK, POS_FACEUP_DEFENSE, QUERY_IS_PUBLIC, Duel, Engine,
)
from .simulateur import (
    FLAGS_CARTES, INVOCATIONS, PILES, Choix, PartieSimulee, _Decision, _duel, _face, _position, _Rejeu, _vue_pile,
    _vue_terrain, emplacement, libelle_description,
)

CACHEE = 0
JOUEURS = (0, 1)
RECTO = POS_FACEUP_ATTACK | POS_FACEUP_DEFENSE
# Raisons de fin données par le moteur (MSG_WIN) ; les autres viennent d'un effet de carte (Exodia…).
MOTIFS = {1: "lp", 2: "deck"}

# Champs d'un événement que les deux joueurs voient tels quels ; cartes et emplacements sont traités à part. Un
# événement absent de cette liste n'est montré à personne.
EVENEMENTS = {
    "invocation-normale": (), "invocation-speciale": (), "invocation-flip": (), "pose": (), "ciblage": (), "equipement": (),
    "deplacement": ("raisons",), "activation": ("effet", "maillon"), "resolution": ("maillon",), "resolu": ("maillon",),
    "activation-annulee": ("maillon",), "effet-annule": ("maillon",), "fin-de-chaine": (), "nouveau-tour": ("joueur",),
    "nouvelle-phase": ("phase",), "pioche": ("joueur",), "paiement-lp": ("joueur", "montant"),
    "degats": ("joueur", "montant"), "gain-lp": ("joueur", "montant"), "lp": ("joueur", "montant"),
    "melange-deck": ("joueur",), "changement-position": ("avant",), "attaque": ("direct",),
}
LIEUX = ("emplacement", "de", "vers", "cible")
OPTION = ("index", "action", "libelle", "valeur", "position", "face", "direct")
OPTION_CARTE_VISIBLE = ("effet", "niveau", "niveauAlternatif")
DECISION = ("type", "joueur", "min", "max", "speciaux", "momentsAutreCamp", "cible")


def etat_du_duel(engine: Engine, partie: PartieSimulee, choix: list[Choix]) -> dict:
    """Rejoue le duel et rend ce qui s'est passé depuis le dernier choix, en étapes vues par chaque joueur.

    `etapes` finit par l'état présent ; avant lui, une étape `fenetreVide` marque chaque moment où un joueur n'avait rien
    à répondre. L'arbitre la montre comme une vraie attente : passer aussitôt dirait que l'autre n'a pas de hand trap.
    """
    with _duel(engine, partie) as duel:
        return _RejeuDuel(engine, duel, choix, True, partie.tours).jouer()


class _RejeuDuel(_Rejeu):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.etapes: list[dict] = []
        self.nouveaux: tuple[list[dict], list[dict]] = ([], [])  # événements de chaque joueur depuis la dernière étape
        # Cartes cachées qu'un joueur a vues par un effet : leur place → leur code, jusqu'à ce qu'elles bougent.
        self.connues: tuple[dict, dict] = ({}, {})
        self.joueur_du_tour = 0
        self.camp_du_maillon: int | None = None  # camp du dernier maillon de la chaîne en cours
        self.serveur: dict = {"joueur": None, "empreinte": None, "vainqueur": None, "raison": None}

    # --- Déroulé --------------------------------------------------------------------

    def _evenement(self, message: M.Message) -> dict | None:
        """Suit la partie et range l'événement dans chaque vue ; rien ne va dans le journal commun du simulateur."""
        if message.type == M.MSG_NEW_TURN:
            self.joueur_du_tour = message.joueur
        elif message.type == M.MSG_CHAINING:
            self.camp_du_maillon = message.joueur
        elif message.type == M.MSG_CHAIN_END:
            self.camp_du_maillon = None
        brut = super()._evenement(message)
        for lecteur in JOUEURS:
            vue = self._evenement_vu(message, brut, lecteur)
            if vue and self.appliques == len(self.choix):
                self.nouveaux[lecteur].append(vue)
        self._oublier(message)
        return None

    def _avant_reponse_automatique(self, decision: M.Message):
        if (self.appliques < len(self.choix) or decision.type != M.MSG_SELECT_CHAIN
                or not self._attendue_de_l_autre(decision.joueur)):
            return
        # Deux fenêtres sans rien de neuf entre elles n'en font qu'une aux yeux de l'autre joueur.
        if self.nouveaux[0] or (not self.etapes and self.appliques and self.repondue[0].joueur != decision.joueur):
            self.etapes.append({"fenetreVide": True, "joueur": decision.joueur, "vues": self._vues()})

    def _attendue_de_l_autre(self, joueur: int) -> bool:
        """Moment public où ce joueur peut répondre à l'autre : à son dernier maillon, sinon pendant son tour. S'appuyer
        sur ce qui est public évite que l'étape elle-même trahisse une carte."""
        return joueur != (self.joueur_du_tour if self.camp_du_maillon is None else self.camp_du_maillon)

    def _fin_de_duel(self, message: M.Message) -> dict:
        self.serveur["vainqueur"] = message.joueur if message.joueur in JOUEURS else None
        return self._resultat("fin", raison="victoire" if message.joueur in JOUEURS else "egalite", motif=message.extra["raison"])

    def _resultat(self, statut: str, decision: dict | None = None, erreur: str | None = None, raison: str | None = None,
                  motif: int | None = None) -> dict:
        self.serveur |= {"choixAppliques": self.appliques, "raison": raison, "erreur": erreur}
        if motif is not None:
            self.serveur["motif"] = MOTIFS.get(motif, "effet")
        if statut in ("decision", "fin"):
            self.etapes.append({"vues": self._vues(decision, attente=statut == "decision")})
        else:
            self.etapes = []
        return {"statut": statut, "serveur": self.serveur, "etapes": self.etapes}

    # --- Vues -----------------------------------------------------------------------

    def _vues(self, decision: dict | None = None, attente: bool = True) -> list[dict]:
        vues = []
        for lecteur, vu in zip(JOUEURS, plateaux(self.engine, self.duel)):
            vue = {"tour": self.tours, "phase": self.phase, "plateau": vu, "evenements": self.nouveaux[lecteur]}
            if decision is not None and self.serveur["joueur"] == lecteur:
                vue["decision"] = decision
            elif attente:
                vue["attente"] = True
            vues.append(vue)
        self.nouveaux = ([], [])
        return vues

    def _vue_decision(self, decision: M.Message, vue: _Decision) -> dict:
        lecteur = decision.joueur
        self.serveur |= {"joueur": lecteur, "empreinte": vue.empreinte(),
                         "reponse": decision.type == M.MSG_SELECT_CHAIN and self._attendue_de_l_autre(lecteur)}
        brute = super()._vue_decision(decision, vue)
        vue_joueur = {cle: brute[cle] for cle in DECISION if cle in brute}
        vue_joueur["options"] = [self._option_vue(option, o.loc, lecteur) for option, o in zip(brute["options"], vue.options)]
        if "obligatoires" in brute:
            vue_joueur["obligatoires"] = [self._carte_vue(c.code, c.loc, lecteur) for c in decision.extra["obligatoires"]]
        if vue.carte is not None:
            vue_joueur["carte"] = self._carte_vue(vue.carte.code, vue.carte.loc, lecteur)
        # Le texte d'une question porte le nom de sa carte.
        if "texte" in brute and (vue.carte is None or vue_joueur["carte"]["code"]):
            vue_joueur["texte"] = brute["texte"]
        return vue_joueur

    def _option_vue(self, option: dict, loc: M.Loc | None, lecteur: int) -> dict:
        vue = {cle: option[cle] for cle in OPTION if cle in option}
        if loc is None:
            return {**vue, "code": option["code"], **{cle: option[cle] for cle in OPTION_CARTE_VISIBLE if cle in option}}
        carte = self._carte_vue(option["code"], loc, lecteur)
        # Une zone libre n'a pas de carte : son code reste absent, ce n'est pas une carte cachée.
        if option["code"] is None:
            return {**vue, "code": None, "emplacement": carte["emplacement"]}
        if carte["code"]:
            vue |= {cle: option[cle] for cle in OPTION_CARTE_VISIBLE if cle in option}
        return {**vue, **carte}

    def _carte_vue(self, code: int, loc: M.Loc, lecteur: int) -> dict:
        visible = loc.controleur == lecteur or self._publique(loc) or _place(loc) in self.connues[lecteur]
        return {"code": code if visible else CACHEE, "emplacement": lieu(emplacement(loc), lecteur)}

    def _publique(self, loc: M.Loc) -> bool:
        """Carte que tout le monde voit, d'après l'état réel du duel."""
        if loc.location & LOCATION_OVERLAY or loc.location == LOCATION_GRAVE:
            return True
        if loc.location not in (LOCATION_HAND, LOCATION_MZONE, LOCATION_SZONE, LOCATION_REMOVED, LOCATION_EXTRA):
            return False
        cartes = self.duel.details(loc.controleur, loc.location, FLAGS_CARTES | QUERY_IS_PUBLIC)
        carte = cartes[loc.sequence] if loc.sequence < len(cartes) else None
        return carte is not None and _montree(carte, loc.location)

    # --- Événements -----------------------------------------------------------------

    def _evenement_vu(self, message: M.Message, brut: dict | None, lecteur: int) -> dict | None:
        if message.type in REVELATIONS:
            return self._revelation(message, lecteur)
        if message.type == M.MSG_HINT:
            return self._annonce(message)
        if brut is None or brut["type"] not in EVENEMENTS:
            return None
        vue = {"type": brut["type"], **{cle: brut[cle] for cle in EVENEMENTS[brut["type"]] if cle in brut}}
        if message.type == M.MSG_DRAW:
            vue["nombre"] = len(message.cartes)
            if message.joueur == lecteur:
                vue["codes"] = brut["codes"]
            return vue
        if "code" in brut:
            vue["code"] = brut["code"] if self._code_vu(message, lecteur) else CACHEE
        for cle in LIEUX:
            if cle in brut:
                vue[cle] = lieu(brut[cle], lecteur)
        if "emplacements" in brut:
            vue["emplacements"] = [lieu(place, lecteur) for place in brut["emplacements"]]
        return vue

    def _code_vu(self, message: M.Message, lecteur: int) -> bool:
        if message.type in (M.MSG_CHAINING, M.MSG_ATTACK):
            return True
        loc = message.cartes[-1].loc  # où elle se trouve maintenant
        if loc.controleur == lecteur:
            return True
        if message.type == M.MSG_SET:
            return False
        if message.type in INVOCATIONS:
            return bool(loc.position & RECTO)
        if message.type == M.MSG_POS_CHANGE:
            return bool((loc.position | message.extra["avant"]) & RECTO)
        avant = message.cartes[0].loc
        # Partie de chez le lecteur, elle lui est connue, sauf prise au hasard dans son deck.
        return (_vue_de_tous(avant) or _vue_de_tous(loc) or _place(avant) in self.connues[lecteur]
                or (avant.controleur == lecteur and avant.location != LOCATION_DECK))

    def _revelation(self, message: M.Message, lecteur: int) -> dict:
        """Cartes montrées : à tous pour le dessus d'un deck ; sinon au joueur visé, et à qui elles appartiennent."""
        cartes = []
        for carte in message.cartes:
            vue = message.type != M.MSG_CONFIRM_CARDS or message.joueur == lecteur or (
                carte.loc.controleur == lecteur and carte.loc.location != LOCATION_DECK)
            if vue:
                self.connues[lecteur][_place(carte.loc)] = carte.code
            cartes.append({"code": carte.code if vue else CACHEE, "emplacement": lieu(emplacement(carte.loc), lecteur)})
        return {"type": "revelation", "cartes": cartes}

    def _annonce(self, message: M.Message) -> dict | None:
        """Ce qu'un joueur déclare (effet, Type, Attribut, carte, nombre) s'entend des deux côtés."""
        type_, valeur = message.extra["type"], message.extra["donnee"]
        annonce = {"type": "annonce", "joueur": message.joueur}
        if type_ == M.HINT_CODE:
            return {**annonce, "code": valeur}
        if type_ == M.HINT_NUMBER:
            return {**annonce, "nombre": valeur}
        if type_ == M.HINT_OPSELECTED:
            libelle = libelle_description(self.engine, valeur)
            return {**annonce, "libelles": [libelle]} if libelle else None
        if type_ in TEXTES_ANNONCES:
            textes = [self.engine.chaines.systeme(TEXTES_ANNONCES[type_] + bit) for bit in range(valeur.bit_length()) if valeur >> bit & 1]
            return {**annonce, "libelles": [texte for texte in textes if texte]}
        return None

    def _oublier(self, message: M.Message):
        """Une carte montrée n'est plus reconnue dès que sa zone bouge ou se mélange."""
        if message.type == M.MSG_MOVE:
            zones = {(c.loc.controleur, c.loc.location) for c in message.cartes}
        elif message.type in MELANGES:
            zones = {(message.joueur, MELANGES[message.type])}
        elif message.type == M.MSG_SHUFFLE_SET_CARD:
            zones = {(joueur, zone) for joueur in JOUEURS for zone in (LOCATION_MZONE, LOCATION_SZONE)}
        else:
            return
        for connues in self.connues:
            for place in [place for place in connues if place[:2] in zones]:
                del connues[place]


REVELATIONS = (M.MSG_CONFIRM_CARDS, M.MSG_CONFIRM_DECKTOP, M.MSG_CONFIRM_EXTRATOP)
MELANGES = {M.MSG_SHUFFLE_DECK: LOCATION_DECK, M.MSG_SHUFFLE_HAND: LOCATION_HAND, M.MSG_SHUFFLE_EXTRA: LOCATION_EXTRA}
TEXTES_ANNONCES = {M.HINT_ATTRIB: 1010, M.HINT_RACE: 1020}  # premier texte système de chaque liste


def plateaux(engine: Engine, duel: Duel) -> list[dict]:
    """Plateau vu par chaque joueur : ses cartes entières ; de l'autre, ce qui est face recto, le reste en dos."""
    terrain = duel.terrain()
    zones = {(joueur, location): duel.details(joueur, location, FLAGS_CARTES | QUERY_IS_PUBLIC)
             for joueur in JOUEURS for location in (LOCATION_MZONE, LOCATION_SZONE, *(zone for _, zone in PILES))}
    chaine = [(M.Loc(m["controleur"], m["location"], m["sequence"]), m) for m in terrain["chaine"]]
    vues = []
    for lecteur in JOUEURS:
        camps = []
        for joueur, comptes in enumerate(terrain["joueurs"]):
            a_lui = joueur == lecteur
            camp = {"lp": comptes["lp"], "deck": comptes["deck"]}
            for nom, location in (("monstres", LOCATION_MZONE), ("magiesPieges", LOCATION_SZONE)):
                camp[nom] = [_carte_de_terrain(c, location, a_lui) for c in zones[joueur, location]]
            for nom, location in PILES:
                camp[nom] = [_carte_de_pile(c, location, a_lui) for c in zones[joueur, location] if c]
            camps.append(camp)
        vues.append({"joueurs": camps, "chaine": [
            {"maillon": i, "code": m["code"], "effet": libelle_description(engine, m["description"]),
             "emplacement": lieu(emplacement(loc), lecteur)} for i, (loc, m) in enumerate(chaine, start=1)]})
    return vues


def _carte_de_terrain(carte: dict | None, location: int, a_lui: bool) -> dict | None:
    if carte is None:
        return None
    monstre = location == LOCATION_MZONE
    if a_lui or _montree(carte, location):
        return _vue_terrain(carte, monstre)
    return {"code": CACHEE, **(_position(carte.get("position", 0)) if monstre else {"face": "verso"})}


def _carte_de_pile(carte: dict, location: int, a_lui: bool) -> dict:
    if a_lui or _montree(carte, location):
        return _vue_pile(carte, location)
    return {"code": CACHEE, **({} if location == LOCATION_HAND else {"face": "verso"})}


def _montree(carte: dict, location: int) -> bool:
    """Carte d'une zone lue dans le moteur, visible des deux joueurs."""
    if location == LOCATION_GRAVE:
        return True
    if location == LOCATION_HAND:
        return bool(carte.get("public"))
    return _face(carte) == "recto"


def _vue_de_tous(loc: M.Loc) -> bool:
    """Emplacement d'un déplacement où la carte se voit : cimetière, matériel, ou face recto hors de la main et du deck."""
    if loc.location & LOCATION_OVERLAY or loc.location == LOCATION_GRAVE:
        return True
    return loc.location not in (0, LOCATION_HAND, LOCATION_DECK) and bool(loc.position & RECTO)


def _place(loc: M.Loc) -> tuple[int, int, int]:
    return loc.controleur, loc.location, loc.sequence


def lieu(emplacement: dict, lecteur: int) -> dict:
    """Emplacement sans le rang d'une carte du deck, ni celui d'une carte de la main ou de l'Extra Deck de l'autre."""
    champs = ("controleur", "zone", "sequence", "position", "face")
    if emplacement["zone"] == "deck" or (emplacement["zone"] in ("main", "extra") and emplacement["controleur"] != lecteur):
        champs = ("controleur", "zone")
    return {cle: emplacement[cle] for cle in champs if cle in emplacement}
