"""Binding ctypes minimal du moteur de règles EDOPro (ocgcore, AGPL-3.0).

Le moteur n'expose aucun clonage d'état : une position de recherche est
reconstruite en rejouant la même suite de réponses depuis un duel neuf
(graine fixe, donc déterministe).
"""

from __future__ import annotations

import ctypes
import logging
import os
import re
import sqlite3
import struct
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger("combo-solver")

VENDOR = Path(os.environ.get("COMBO_SOLVER_VENDOR", Path(__file__).resolve().parent.parent / "vendor"))

# --- Constantes ocgapi_constants.h ------------------------------------------------
LOCATION_DECK = 0x01
LOCATION_HAND = 0x02
LOCATION_MZONE = 0x04
LOCATION_SZONE = 0x08
LOCATION_GRAVE = 0x10
LOCATION_REMOVED = 0x20
LOCATION_EXTRA = 0x40
LOCATION_OVERLAY = 0x80

POS_FACEUP_ATTACK = 0x1
POS_FACEDOWN_ATTACK = 0x2
POS_FACEUP_DEFENSE = 0x4
POS_FACEDOWN_DEFENSE = 0x8
POS_FACEDOWN = POS_FACEDOWN_ATTACK | POS_FACEDOWN_DEFENSE

TYPE_MONSTER = 0x1
TYPE_SPELL = 0x2
TYPE_TRAP = 0x4
TYPE_NORMAL = 0x10
TYPE_FUSION = 0x40
TYPE_RITUAL = 0x80
TYPE_SYNCHRO = 0x2000
TYPE_TOKEN = 0x4000
TYPE_XYZ = 0x800000
TYPE_PENDULUM = 0x1000000
TYPE_LINK = 0x4000000
TYPES_EXTRA = TYPE_FUSION | TYPE_SYNCHRO | TYPE_XYZ | TYPE_LINK

REASON_DESTROY = 0x1
REASON_RELEASE = 0x2
REASON_MATERIAL = 0x8
REASON_COST = 0x80
REASON_DISCARD = 0x4000

QUERY_CODE = 0x1
QUERY_POSITION = 0x2
QUERY_TYPE = 0x8
QUERY_LEVEL = 0x10
QUERY_RANK = 0x20
QUERY_ATTACK = 0x100
QUERY_DEFENSE = 0x200
QUERY_OVERLAY_CARD = 0x10000
QUERY_COUNTERS = 0x20000
QUERY_OWNER = 0x40000
QUERY_STATUS = 0x80000
QUERY_IS_PUBLIC = 0x100000
QUERY_LINK = 0x800000
QUERY_END = 0x80000000

STATUS_DISABLED = 0x1  # carte du terrain dont les effets sont annulés

DUEL_STATUS_END = 0
DUEL_STATUS_AWAITING = 1
DUEL_STATUS_CONTINUE = 2

DUEL_ATTACK_FIRST_TURN = 0x2
DUEL_PSEUDO_SHUFFLE = 0x10
DUEL_1ST_TURN_DRAW = 0x200
DUEL_MODE_MR5 = 0x800 | 0x2000 | 0x4000 | 0x8000 | 0x20000


class OCGCardData(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_uint32),
        ("alias", ctypes.c_uint32),
        ("setcodes", ctypes.POINTER(ctypes.c_uint16)),
        ("type", ctypes.c_uint32),
        ("level", ctypes.c_uint32),
        ("attribute", ctypes.c_uint32),
        ("race", ctypes.c_uint64),
        ("attack", ctypes.c_int32),
        ("defense", ctypes.c_int32),
        ("lscale", ctypes.c_uint32),
        ("rscale", ctypes.c_uint32),
        ("link_marker", ctypes.c_uint32),
    ]


class OCGPlayer(ctypes.Structure):
    _fields_ = [("startingLP", ctypes.c_uint32), ("startingDrawCount", ctypes.c_uint32), ("drawCountPerTurn", ctypes.c_uint32)]


DataReader = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(OCGCardData))
DataReaderDone = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(OCGCardData))
ScriptReader = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p)
LogHandler = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int)


class OCGDuelOptions(ctypes.Structure):
    _fields_ = [
        ("seed", ctypes.c_uint64 * 4),
        ("flags", ctypes.c_uint64),
        ("team1", OCGPlayer),
        ("team2", OCGPlayer),
        ("cardReader", DataReader),
        ("payload1", ctypes.c_void_p),
        ("scriptReader", ScriptReader),
        ("payload2", ctypes.c_void_p),
        ("logHandler", LogHandler),
        ("payload3", ctypes.c_void_p),
        ("cardReaderDone", DataReaderDone),
        ("payload4", ctypes.c_void_p),
        ("enableUnsafeLibraries", ctypes.c_uint8),
    ]


class OCGNewCardInfo(ctypes.Structure):
    _fields_ = [
        ("team", ctypes.c_uint8),
        ("duelist", ctypes.c_uint8),
        ("code", ctypes.c_uint32),
        ("con", ctypes.c_uint8),
        ("loc", ctypes.c_uint32),
        ("seq", ctypes.c_uint32),
        ("pos", ctypes.c_uint32),
    ]


class OCGQueryInfo(ctypes.Structure):
    _fields_ = [
        ("flags", ctypes.c_uint32),
        ("con", ctypes.c_uint8),
        ("loc", ctypes.c_uint32),
        ("seq", ctypes.c_uint32),
        ("overlay_seq", ctypes.c_uint32),
    ]


def _charger_bibliotheque() -> ctypes.CDLL:
    nom = "libocgcore.dylib" if sys.platform == "darwin" else "libocgcore.so"
    lib = ctypes.CDLL(str(VENDOR / nom))
    lib.OCG_CreateDuel.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(OCGDuelOptions)]
    lib.OCG_CreateDuel.restype = ctypes.c_int
    lib.OCG_DestroyDuel.argtypes = [ctypes.c_void_p]
    lib.OCG_DuelNewCard.argtypes = [ctypes.c_void_p, ctypes.POINTER(OCGNewCardInfo)]
    lib.OCG_StartDuel.argtypes = [ctypes.c_void_p]
    lib.OCG_DuelProcess.argtypes = [ctypes.c_void_p]
    lib.OCG_DuelProcess.restype = ctypes.c_int
    lib.OCG_DuelGetMessage.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    lib.OCG_DuelGetMessage.restype = ctypes.c_void_p
    lib.OCG_DuelSetResponse.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    lib.OCG_LoadScript.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p]
    lib.OCG_LoadScript.restype = ctypes.c_int
    lib.OCG_DuelQueryLocation.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(OCGQueryInfo)]
    lib.OCG_DuelQueryLocation.restype = ctypes.c_void_p
    lib.OCG_DuelQueryField.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    lib.OCG_DuelQueryField.restype = ctypes.c_void_p
    return lib


def chemins_cdb(dossier: Path) -> list[Path]:
    """Bases BabelCDB lues par le moteur, de la plus prioritaire à la moins prioritaire."""
    return [dossier / "cards.cdb", *sorted(dossier.glob("release-*.cdb")), *sorted(dossier.glob("prerelease-*.cdb"))]


MAX_JETONS_PAR_CARTE = 9
OCG_LOG_TYPE_ERROR = 0  # erreur d'un script de carte (Lua), les autres types sont des messages de débogage
OCG_LOG_TYPE_FROM_SCRIPT = 1  # `Debug.Message` d'un script : sortie des scripts que le service exécute lui-même
MAX_ERREURS_JOURNALISEES = 200  # messages distincts par processus : le journal ne se remplit pas d'une même panne
TAILLE_LOT_CHARGEMENT = 300  # cartes par duel quand on vérifie le chargement de tous les scripts (15 000 en 2 s)
# Illustration alternative : alias à moins de 10 du code (règle d'ocgcore, `interpreter::register_card`).
ECART_ILLUSTRATIONS = 10


class CardDatabase:
    """Lit les données de cartes BabelCDB et les textes d'effets (anglais).

    `cards.cdb` ne contient pas les sorties les plus récentes : elles sont dans `release-*.cdb`, puis
    `prerelease-*.cdb`. La première base qui connaît un code l'emporte. `numeros` relie le numéro d'une carte dans
    l'application à celui du moteur (`numeros.py`) : il ne sert qu'aux codes qu'aucune base ne connaît.
    """

    def __init__(self, chemins: list[Path] | None = None, numeros: Mapping[int, int] | None = None):
        self.chemins = chemins or chemins_cdb(VENDOR / "cdb")
        self.numeros = dict(numeros or {})
        self._connexions = [sqlite3.connect(chemin, check_same_thread=False) for chemin in self.chemins]
        self._cache: dict[int, tuple | None] = {}
        self._textes: dict[int, tuple] = {}
        self._codes: dict[int, int] = {}

    def donnees(self, code: int) -> tuple | None:
        if code not in self._cache:
            self._cache[code] = self._lire_donnees(self.code_moteur(code))
        return self._cache[code]

    def code_moteur(self, code: int) -> int:
        """Code sous lequel les bases et les scripts connaissent la carte : `code` lui-même, sauf numéro relié."""
        if code not in self._codes:
            self._codes[code] = self._relier(code)
        return self._codes[code]

    def _relier(self, code: int) -> int:
        if self._lire_donnees(code):
            return code
        relie = self.numeros.get(code)
        if relie is not None:
            return relie if self._lire_donnees(relie) else code
        # Un script numérote ses Jetons juste après sa carte (`id+1`).
        for ecart in range(1, MAX_JETONS_PAR_CARTE + 1):
            relie = self.numeros.get(code - ecart)
            jeton = self._lire_donnees(relie + ecart) if relie is not None else None
            if jeton and jeton[3] & TYPE_TOKEN:
                return relie + ecart
        return code

    def code_script(self, code: int) -> int:
        """Code du script que le moteur charge pour la carte : celui de l'originale pour une illustration alternative."""
        moteur = self.code_moteur(code)
        ligne = self._lire_donnees(moteur)
        alias = ligne[1] if ligne else 0
        return alias if alias and abs(moteur - alias) < ECART_ILLUSTRATIONS else moteur

    def cartes(self) -> Iterable[tuple[int, str, int]]:
        """(code, nom anglais, type) de chaque carte des bases, hors illustrations alternatives ; un code par carte.

        Un alias lointain n'est pas une illustration : « le nom de cette carte est considéré comme… ».
        """
        vus: set[int] = set()
        for connexion in self._connexions:
            for code, nom, type_ in connexion.execute(
                    "select d.id, t.name, d.type from datas d join texts t on t.id = d.id"
                    " where d.alias = 0 or abs(d.id - d.alias) >= ?", (ECART_ILLUSTRATIONS,)):
                if code not in vus:
                    vus.add(code)
                    yield code, nom, type_

    def _lire_donnees(self, code: int) -> tuple | None:
        return self._premiere(
            "select id, alias, setcode, type, atk, def, level, race, attribute from datas where id = ?", code)

    def _premiere(self, requete: str, code: int) -> tuple | None:
        for connexion in self._connexions:
            ligne = connexion.execute(requete, (code,)).fetchone()
            if ligne:
                return ligne
        return None

    def existe(self, code: int) -> bool:
        return self.donnees(code) is not None

    def type(self, code: int) -> int:
        ligne = self.donnees(code)
        return ligne[3] if ligne else 0

    def nom(self, code: int) -> str:
        return self._texte(code)[0] or str(code)

    def texte_effet(self, description: int) -> str | None:
        """Résout `aux.Stringid(code, index)` vers la chaîne strN de la carte."""
        code, index = description >> 20, description & 0xFFFFF
        if not code or index > 15:
            return None
        return self._texte(code)[2 + index] or None

    def _texte(self, code: int) -> tuple:
        if code not in self._textes:
            ligne = self._premiere("select * from texts where id = ?", self.code_moteur(code))
            self._textes[code] = ligne[1:] if ligne else (None,) * 18
        return self._textes[code]


class SystemStrings:
    """Textes système d'EDOPro (`strings.conf` de ProjectIgnis/Distribution, anglais)."""

    def __init__(self, chemin: Path | None = None):
        self.chemin = chemin or VENDOR / "strings.conf"
        self._systeme: dict[int, str] = {}
        if self.chemin.is_file():
            for ligne in self.chemin.read_text(encoding="utf-8").splitlines():
                parties = ligne.split(" ", 2)
                if len(parties) == 3 and parties[0] == "!system" and parties[1].isdigit():
                    self._systeme[int(parties[1])] = parties[2].strip()

    def systeme(self, identifiant: int) -> str | None:
        return self._systeme.get(identifiant)


class ScriptLibrary:
    """Résout le nom d'un script (cXXXX.lua, utility.lua…) vers son contenu."""

    DOSSIERS = ("", "official", "pre-release", "unofficial", "pre-errata")

    def __init__(self, racine: Path | None = None):
        self.racine = racine or VENDOR / "scripts"
        self._cache: dict[str, bytes | None] = {}

    def lire(self, nom: str) -> bytes | None:
        if nom not in self._cache:
            self._cache[nom] = None
            base = os.path.basename(nom)
            for dossier in self.DOSSIERS:
                chemin = self.racine / dossier / base
                if chemin.is_file():
                    self._cache[nom] = chemin.read_bytes()
                    break
        return self._cache[nom]


@dataclass(frozen=True)
class _NumerosDuel:
    """Numéros propres à un duel, que le moteur désigne par son identifiant (`payload`) à chaque lecture."""
    # Code du moteur → code de l'application, à réécrire dans les scripts : les cartes se citent par leur numéro.
    reecrits: dict[int, int] = field(default_factory=dict)
    inconnues: frozenset[int] = frozenset()  # cartes jouées sans données ni script


class Engine:
    """Ressources partagées entre duels : bibliothèque native, CDB et scripts."""

    def __init__(self, base: CardDatabase | None = None, scripts: ScriptLibrary | None = None,
                 chaines: SystemStrings | None = None):
        self.lib = _charger_bibliotheque()
        self.base = base or CardDatabase()
        self.scripts = scripts or ScriptLibrary()
        self.chaines = chaines or SystemStrings()
        self._setcodes: dict[int, ctypes.Array] = {}
        self._numeros: dict[int, _NumerosDuel] = {}
        self._dernier_duel = 0
        # Les callbacks doivent rester référencés tant que des duels existent.
        self._lecteur_cartes = DataReader(self._lire_carte)
        self._lecteur_cartes_fini = DataReaderDone(lambda payload, data: None)
        self._lecteur_scripts = ScriptReader(self._lire_script)
        self._capture: list[str] | None = None
        self._sortie_script: list[str] | None = None
        self._erreurs_journalisees: set[str] = set()
        self._journal = LogHandler(self._noter_journal)

    def _lire_carte(self, payload, code, data_ptr):
        ligne = None if code in self._numeros_du_duel(payload).inconnues else self.base.donnees(code)
        data = data_ptr.contents
        data.code = code
        data.setcodes = self._codes_archetype(code, ligne[2] if ligne else 0)
        if not ligne:
            return
        _, alias, _, type_, atk, def_, level, race, attribute = ligne
        data.alias = alias
        data.type = type_
        data.level = level & 0xFF
        data.lscale = (level >> 24) & 0xFF
        data.rscale = (level >> 16) & 0xFF
        data.attribute = attribute
        data.race = race
        data.attack = atk
        data.defense = 0 if type_ & TYPE_LINK else def_
        data.link_marker = def_ if type_ & TYPE_LINK else 0

    def _noter_journal(self, payload, texte, type_):
        """Erreur d'un script : gardée pendant une vérification, sinon journalisée une fois (carte sans son effet).

        Pendant `Duel.executer`, les `Debug.Message` du script exécuté sont gardés, ses erreurs aussi.
        """
        if type_ == OCG_LOG_TYPE_FROM_SCRIPT and self._sortie_script is not None:
            self._sortie_script.append((texte or b"").decode(errors="replace"))
            return
        if type_ != OCG_LOG_TYPE_ERROR:
            return
        message = (texte or b"").decode(errors="replace")[:300]
        if self._sortie_script is not None:
            self._sortie_script.append("ERREUR|" + message)
            return
        if self._capture is not None:
            self._capture.append(message)
        elif message not in self._erreurs_journalisees and len(self._erreurs_journalisees) < MAX_ERREURS_JOURNALISEES:
            self._erreurs_journalisees.add(message)
            logger.warning("Script de carte en erreur, carte jouée sans son effet : %s", message)

    def erreurs_de_chargement(self, codes: Iterable[int]) -> dict[int, str]:
        """Cartes dont le script ne se charge pas, avec la première erreur : par lots, chaque lot dans un duel neuf."""
        codes = sorted(set(codes))
        erreurs: dict[int, str] = {}
        for debut in range(0, len(codes), TAILLE_LOT_CHARGEMENT):
            lot = codes[debut:debut + TAILLE_LOT_CHARGEMENT]
            duel = self.creer_duel(cartes=lot)
            try:
                for code in lot:
                    self._capture = []
                    duel.ajouter_carte(code, 0, LOCATION_DECK)
                    if self._capture:
                        erreurs[code] = self._capture[0]
            finally:
                self._capture = None
                duel.fermer()
        return erreurs

    def _codes_archetype(self, code: int, setcode: int):
        if code not in self._setcodes:
            valeurs = [v for v in ((setcode >> (16 * i)) & 0xFFFF for i in range(4)) if v] + [0]
            self._setcodes[code] = (ctypes.c_uint16 * len(valeurs))(*valeurs)
        return ctypes.cast(self._setcodes[code], ctypes.POINTER(ctypes.c_uint16))

    def _lire_script(self, payload, duel, nom):
        contenu = self._script(nom.decode(), self._numeros_du_duel(payload))
        if contenu is None:
            return 0
        return self.lib.OCG_LoadScript(duel, contenu, len(contenu), nom)

    def _script(self, nom: str, numeros: _NumerosDuel) -> bytes | None:
        carte = re.fullmatch(r"(.*\bc)(\d+)\.lua", nom)
        if carte:
            code = int(carte[2])
            if code in numeros.inconnues:
                return None
            nom = f"{carte[1]}{self.base.code_moteur(code)}.lua"
        contenu = self.scripts.lire(nom)
        if contenu is None or not numeros.reecrits:
            return contenu
        return re.sub(rb"\b\d{5,9}\b", lambda m: b"%d" % numeros.reecrits.get(int(m[0]), int(m[0])), contenu)

    def _numeros_du_duel(self, payload: int | None) -> _NumerosDuel:
        return self._numeros.get(payload or 0) or _NumerosDuel()

    def _reecrits(self, cartes: Iterable[int]) -> dict[int, int]:
        presentes = set(cartes)
        relies = {self.base.code_moteur(code): code for code in presentes}
        # Une carte présente sous les deux numéros garde ses scripts tels quels.
        return {moteur: code for moteur, code in relies.items() if moteur != code and moteur not in presentes}

    def creer_duel(self, seed: int = 1, *, graines: tuple[int, int, int, int] | None = None,
                   flags: int = DUEL_MODE_MR5 | DUEL_PSEUDO_SHUFFLE, pioches: tuple[int, int] = (1, 1),
                   cartes: Iterable[int] = (), inconnues: frozenset[int] = frozenset(),
                   lp: tuple[int, int] = (8000, 8000)) -> "Duel":
        """`pioches` : cartes piochées par chaque joueur au début de son tour (0 : il ne pioche pas) ; `lp` : LP de départ.

        `cartes` : celles des deux decks, pour citer dans les scripts celles dont le numéro est relié ; `inconnues` :
        celles à jouer sans données ni script.
        """
        self._dernier_duel += 1
        identifiant = self._dernier_duel
        self._numeros[identifiant] = _NumerosDuel(self._reecrits(set(cartes) - inconnues), inconnues)
        try:
            return self._creer_duel(identifiant, seed, graines, flags, pioches, lp)
        except BaseException:
            self.oublier_duel(identifiant)
            raise

    def oublier_duel(self, identifiant: int):
        self._numeros.pop(identifiant, None)

    def _creer_duel(self, identifiant: int, seed: int, graines: tuple[int, int, int, int] | None, flags: int,
                    pioches: tuple[int, int], lp: tuple[int, int]) -> "Duel":
        options = OCGDuelOptions()
        options.seed[:] = list(graines) if graines else [seed, seed * 3 + 1, seed * 7 + 2, seed * 11 + 3]
        options.flags = flags
        for equipe, pioche, points in zip((options.team1, options.team2), pioches, lp):
            equipe.startingLP, equipe.startingDrawCount, equipe.drawCountPerTurn = points, 0, pioche
        options.payload1 = options.payload2 = identifiant
        options.cardReader = self._lecteur_cartes
        options.scriptReader = self._lecteur_scripts
        options.logHandler = self._journal
        options.cardReaderDone = self._lecteur_cartes_fini
        pointeur = ctypes.c_void_p()
        statut = self.lib.OCG_CreateDuel(ctypes.byref(pointeur), ctypes.byref(options))
        if statut != 0:
            raise RuntimeError(f"Création du duel impossible (statut {statut}).")
        duel = Duel(self, pointeur, identifiant)
        for script in ("constant.lua", "utility.lua"):
            contenu = self.scripts.lire(script)
            if contenu is None or not self.lib.OCG_LoadScript(pointeur, contenu, len(contenu), script.encode()):
                duel.fermer()
                raise RuntimeError(f"Script {script} introuvable ou invalide.")
        return duel


# Table Lua d'une carte, telle que le moteur la prépare avant d'exécuter son script ; sur une ligne, pour garder les
# numéros de ligne du script dans les messages d'erreur.
CLASSE_DE_CARTE = ("self_code=%d self_table=setmetatable({__tostring=Debug.CardToStringWrapper},Card) "
                   'self_table.__index=self_table _G["c"..self_code]=self_table ')


class ErreurScript(RuntimeError):
    """Script exécuté par le service refusé par le moteur (erreur Lua)."""


class Duel:
    def __init__(self, engine: Engine, pointeur: ctypes.c_void_p, identifiant: int):
        self.engine = engine
        self.lib = engine.lib
        self.pointeur = pointeur
        self.identifiant = identifiant

    def ajouter_carte(self, code: int, joueur: int, location: int, sequence: int = 0, position: int = POS_FACEDOWN_DEFENSE):
        info = OCGNewCardInfo(team=joueur, duelist=0, code=code, con=joueur, loc=location, seq=sequence, pos=position)
        self.lib.OCG_DuelNewCard(self.pointeur, ctypes.byref(info))

    def demarrer(self):
        self.lib.OCG_StartDuel(self.pointeur)

    def executer(self, script: str, nom: str = "service.lua") -> list[str]:
        """Exécute un script Lua dans ce duel (API `Debug` d'EDOPro…) et renvoie ses `Debug.Message`.

        Une erreur du script lève `ErreurScript` avec le message du moteur.
        """
        contenu = script.encode()
        self.engine._sortie_script = []
        try:
            charge = self.lib.OCG_LoadScript(self.pointeur, contenu, len(contenu), nom.encode())
            sortie = self.engine._sortie_script
        finally:
            self.engine._sortie_script = None
        erreurs = [ligne[len("ERREUR|"):] for ligne in sortie if ligne.startswith("ERREUR|")]
        if erreurs or not charge:
            raise ErreurScript(erreurs[0] if erreurs else f"Script {nom} refusé par le moteur.")
        return sortie

    def precharger(self, codes: Iterable[int]):
        """Charge d'avance les scripts de cartes absentes du duel, sans rien changer à la partie.

        Même préparation que `interpreter::load_card_script`, que le moteur saute ensuite pour ces cartes. Une copie du
        processus (`fork`) les trouve alors prêts au lieu de les relire à chaque fois.
        """
        codes = list(dict.fromkeys(codes))
        absents = self.executer(f"for _,c in ipairs{{{','.join(map(str, codes))}}} do "
                                'if not rawget(_G,"c"..c) then Debug.Message(c) end end')
        numeros = self.engine._numeros_du_duel(self.identifiant)
        for code in map(int, absents):
            contenu = self.engine._script(f"c{code}.lua", numeros) or b""
            contenu = (CLASSE_DE_CARTE % code).encode() + contenu
            self.lib.OCG_LoadScript(self.pointeur, contenu, len(contenu), f"c{code}.lua".encode())
        self.executer("self_table=nil self_code=nil")

    def avancer(self) -> tuple[int, list[bytes]]:
        """Fait tourner le moteur jusqu'à une attente ou la fin ; renvoie les messages."""
        messages: list[bytes] = []
        while True:
            statut = self.lib.OCG_DuelProcess(self.pointeur)
            messages.extend(self._messages())
            if statut != DUEL_STATUS_CONTINUE:
                return statut, messages

    def repondre(self, reponse: bytes):
        self.lib.OCG_DuelSetResponse(self.pointeur, reponse, len(reponse))

    def _messages(self) -> list[bytes]:
        longueur = ctypes.c_uint32()
        adresse = self.lib.OCG_DuelGetMessage(self.pointeur, ctypes.byref(longueur))
        brut = ctypes.string_at(adresse, longueur.value) if longueur.value else b""
        messages, curseur = [], 0
        while curseur + 4 <= len(brut):
            (taille,) = struct.unpack_from("<I", brut, curseur)
            curseur += 4
            messages.append(brut[curseur:curseur + taille])
            curseur += taille
        return messages

    def cartes(self, joueur: int, location: int) -> list[tuple[int, int]]:
        """Liste (code, position) d'une zone ; code 0 pour un emplacement vide."""
        return lire_requete_location(self._requete_location(joueur, location, QUERY_CODE | QUERY_POSITION))

    def details(self, joueur: int, location: int, flags: int) -> list[dict | None]:
        """Cartes d'une zone avec les champs demandés ; None pour un emplacement vide."""
        return lire_details_location(self._requete_location(joueur, location, flags))

    def terrain(self) -> dict:
        """Points de vie, nombre de cartes par zone et chaîne en cours (OCG_DuelQueryField)."""
        longueur = ctypes.c_uint32()
        adresse = self.lib.OCG_DuelQueryField(self.pointeur, ctypes.byref(longueur))
        return lire_terrain(ctypes.string_at(adresse, longueur.value))

    def _requete_location(self, joueur: int, location: int, flags: int) -> bytes:
        info = OCGQueryInfo(flags=flags, con=joueur, loc=location, seq=0, overlay_seq=0)
        longueur = ctypes.c_uint32()
        adresse = self.lib.OCG_DuelQueryLocation(self.pointeur, ctypes.byref(longueur), ctypes.byref(info))
        return ctypes.string_at(adresse, longueur.value) if longueur.value else b""

    def fermer(self):
        if self.pointeur:
            self.lib.OCG_DestroyDuel(self.pointeur)
            self.pointeur = None
            self.engine.oublier_duel(self.identifiant)


def lire_requete_location(brut: bytes) -> list[tuple[int, int]]:
    """Décode le buffer de OCG_DuelQueryLocation (QUERY_CODE | QUERY_POSITION)."""
    # Format : u32 taille totale, puis par carte une suite de champs
    # [u16 taille][u32 drapeau][valeur] terminée par QUERY_END ; u16 0 = vide.
    cartes: list[tuple[int, int]] = []
    curseur = 4
    while curseur + 2 <= len(brut):
        (taille_champ,) = struct.unpack_from("<H", brut, curseur)
        if taille_champ == 0:
            cartes.append((0, 0))
            curseur += 2
            continue
        code = position = 0
        while curseur + 6 <= len(brut):
            taille_champ, drapeau = struct.unpack_from("<HI", brut, curseur)
            if drapeau == QUERY_CODE:
                (code,) = struct.unpack_from("<I", brut, curseur + 6)
            elif drapeau == QUERY_POSITION:
                (position,) = struct.unpack_from("<I", brut, curseur + 6)
            curseur += 2 + taille_champ
            if drapeau == QUERY_END:
                break
        cartes.append((code, position))
    return cartes


def lire_details_location(brut: bytes) -> list[dict | None]:
    """Décode OCG_DuelQueryLocation champ par champ (`card::get_infos` d'ocgcore)."""
    cartes: list[dict | None] = []
    curseur = 4
    while curseur + 2 <= len(brut):
        (taille,) = struct.unpack_from("<H", brut, curseur)
        if taille == 0:
            cartes.append(None)
            curseur += 2
            continue
        carte: dict = {}
        while curseur + 6 <= len(brut):
            taille, drapeau = struct.unpack_from("<HI", brut, curseur)
            valeur = brut[curseur + 6:curseur + 2 + taille]
            curseur += 2 + taille
            if drapeau == QUERY_END:
                break
            if drapeau in (QUERY_OVERLAY_CARD, QUERY_COUNTERS):
                (nombre,) = struct.unpack_from("<I", valeur)
                elements = struct.unpack_from(f"<{nombre}I", valeur, 4)
                if drapeau == QUERY_OVERLAY_CARD:
                    carte["materiaux"] = list(elements)
                else:
                    carte["compteurs"] = {e & 0xFFFF: e >> 16 for e in elements}
            elif drapeau == QUERY_LINK:
                carte["lien"], carte["fleches"] = struct.unpack_from("<II", valeur)
            elif drapeau in (QUERY_ATTACK, QUERY_DEFENSE):
                carte["atk" if drapeau == QUERY_ATTACK else "def"] = struct.unpack_from("<i", valeur)[0]
            elif drapeau in _CHAMPS_ENTIERS:
                carte[_CHAMPS_ENTIERS[drapeau]] = int.from_bytes(valeur, "little")
        cartes.append(carte)
    return cartes


_CHAMPS_ENTIERS = {
    QUERY_CODE: "code", QUERY_POSITION: "position", QUERY_TYPE: "type", QUERY_LEVEL: "niveau",
    QUERY_RANK: "rang", QUERY_OWNER: "proprietaire", QUERY_STATUS: "statut", QUERY_IS_PUBLIC: "public",
}


def lire_terrain(brut: bytes) -> dict:
    """Décode OCG_DuelQueryField (voir ocgapi.cpp)."""
    lecteur = _Curseur(brut)
    lecteur.lire("I")  # options du duel
    joueurs = []
    for _ in range(2):
        # Le moteur garde des LP signés, qui passent sous 0 au coup fatal : le duel est perdu à 0.
        joueur = {"lp": max(0, lecteur.lire("i"))}
        for _ in range(7 + 8):
            if lecteur.lire("B"):
                lecteur.lire("BI")
        joueur["deck"], joueur["main"], joueur["cimetiere"], joueur["bannis"], joueur["extra"], joueur["extra_recto"] = (
            lecteur.lire("6I"))
        joueurs.append(joueur)
    chaine = []
    for _ in range(lecteur.lire("I")):
        code, controleur, location, sequence, _position, _tc, _tl, _ts, description = lecteur.lire("IBBIIBBIQ")
        chaine.append({"code": code, "controleur": controleur, "location": location, "sequence": sequence,
                       "description": description})
    return {"joueurs": joueurs, "chaine": chaine}


class _Curseur:
    def __init__(self, brut: bytes):
        self.brut, self.position = brut, 0

    def lire(self, format_: str):
        valeurs = struct.unpack_from("<" + format_, self.brut, self.position)
        self.position += struct.calcsize("<" + format_)
        return valeurs if len(valeurs) > 1 else valeurs[0]
