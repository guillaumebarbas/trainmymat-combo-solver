"""Service moteur de TrainMyMat : génération de graphes de combos et simulation interactive.

Moteur de règles : EDOPro ocgcore + CardScripts Project Ignis (AGPL-3.0).
Ce service est donc distribué sous AGPL-3.0, comme draw2-service.
"""

import hmac
import logging
import os
import time
from contextlib import asynccontextmanager
from threading import Lock, Thread
from typing import Annotated, Literal

from fastapi import FastAPI, Header, HTTPException
from pydantic import AfterValidator, BaseModel, Field

from solver import amont
from solver.bot.lignes import CHOISIES_MAX, ETAPES_MAX, Ligne
from solver.bot.niveaux import NIVEAUX
from solver.bot.position import PositionInvalide
from solver.bot.processus import Apprentissage, BotOccupe, Reflexions
from solver.bot.savoir import ACTIONS_MAX, VERSION_DU_BOT, Savoir
from solver.bot.tri import COMBOS_MAX, Combo
from solver.cartes import Donnees, MiseAJourImpossible, dernier_commit, donnees_du_service
from solver.duel import etat_du_duel
from solver.numeros import couverture
from solver.graphe_simulation import MAX_LIGNES, TITRE_PAR_DEFAUT, DemandeGraphe, LigneSimulee, graphe_des_lignes
from solver.ocg import POS_FACEDOWN_ATTACK, POS_FACEDOWN_DEFENSE, POS_FACEUP_ATTACK, POS_FACEUP_DEFENSE, Engine
from solver.service import RequeteInvalide, Requete, generer
from solver.simulateur import (
    MAX_TOURS, ZONES_INVOCATION, Adversaire, CarteTerrain, Choix, LigneNonRejouee, PartieInvalide, PartieSimulee, Terrain,
    simuler, terrain_en_fin_de_tour, valider,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("combo-solver")


@asynccontextmanager
async def cycle_de_vie(_app: FastAPI):
    # Un conteneur neuf démarre sur les données de l'image : il rattrape Project Ignis sans attendre la nuit.
    if os.environ.get("COMBO_SOLVER_CARTES_AUTO") == "1":
        Thread(target=_mettre_a_jour_les_cartes_au_demarrage, name="cartes-au-demarrage", daemon=True).start()
    yield
    BOT.arreter()


def _mettre_a_jour_les_cartes_au_demarrage():
    try:
        mettre_a_jour_les_cartes()
    except MiseAJourImpossible:
        pass  # déjà journalisé ; le service tourne sur les données de l'image
    except Exception:
        logger.exception("Données de cartes : mise à jour du démarrage interrompue")


app = FastAPI(title="TrainMyMat Combo Solver", lifespan=cycle_de_vie)
TOKEN = os.environ.get("COMBO_SOLVER_TOKEN", "")
SOURCE = "https://github.com/guillaumebarbas/trainmymat-combo-solver"
DONNEES = donnees_du_service()
_moteur: tuple[Donnees, Engine] | None = None
# Le moteur et ses callbacks ctypes ne sont pas prévus pour un usage concurrent : un moteur par processus
# (plusieurs workers uvicorn pour servir en parallèle).
_verrou = Lock()
# Le bot réfléchit pendant des secondes : ses processus à part (par worker uvicorn) laissent ce verrou aux parties.
BOT = Reflexions(int(os.environ.get("COMBO_SOLVER_BOT_PROCESSUS", "2")))
# Il apprend un deck la nuit, dans un processus de plus : ses secondes de duels contre lui-même.
APPRENTISSAGE = Apprentissage(float(os.environ.get("COMBO_SOLVER_BOT_APPRENTISSAGE", "240")))

Code = Annotated[int, Field(ge=1, le=0xFFFFFFFF)]
LigneDeSavoir = Annotated[list[int | float | Annotated[str, Field(max_length=100)]], Field(max_length=8)]
# Un duel entre deux joueurs répond aussi aux fenêtres de l'autre : le double d'une partie en solo.
Option = Annotated[list[int | Annotated[str, Field(max_length=100)]], Field(max_length=6)]
EtapeDeCombo = Annotated[list[int | Annotated[str, Field(max_length=100)] | Annotated[list[Option], Field(max_length=CHOISIES_MAX)]
                              | None], Field(max_length=5)]
LigneDeCombo = Annotated[list[EtapeDeCombo], Field(max_length=ETAPES_MAX)]

MAX_CHOIX_DUEL = 3000
MAX_LIGNES_DU_BOT = 20


class LimitesGrapheDTO(BaseModel):
    maxCartes: int = Field(25, ge=1, le=10_000)
    maxLiens: int = Field(75, ge=1, le=30_000)


class LimitesDTO(LimitesGrapheDTO):
    maxLignes: int = Field(3, ge=1, le=30)


class GenerationDTO(BaseModel):
    titre: str = Field("Graphe généré", max_length=160)
    deck: list[int] = Field(..., max_length=60)
    extra: list[int] = Field(default_factory=list, max_length=15)
    main: list[int] = Field(..., min_length=1, max_length=6)
    limites: LimitesDTO = Field(default_factory=LimitesDTO)


class ChoixDTO(BaseModel):
    indices: list[int] = Field(default_factory=list, max_length=60)
    valeur: int | None = Field(None, ge=1, le=0xFFFFFFFF)
    empreinte: str | None = Field(None, pattern=r"^[0-9a-f]{16}$")


class AdversaireDTO(BaseModel):
    """Cartes du joueur 1 ; sa main de départ fait partie de son deck."""
    deck: list[Code] = Field(default_factory=list, max_length=60)
    extra: list[Code] = Field(default_factory=list, max_length=15)
    main: list[Code] = Field(default_factory=list, max_length=6)


class CompteurDTO(BaseModel):
    type: int = Field(..., ge=1, le=0xFFFF)
    nombre: int = Field(..., ge=1, le=999)


class CarteTerrainDTO(BaseModel):
    """Carte posée de l'endboard : monstre (rangs 0-6, 5 et 6 = zones Extra) ou magie-piège (0-5, 5 = Terrain)."""
    sequence: int = Field(..., ge=0, le=6)
    code: Code
    position: Literal["attaque", "defense"] = "attaque"
    face: Literal["recto", "verso"] = "recto"
    # Type d'invocation du moteur (SUMMON_TYPE_*) et zone d'origine ; absent : déduit du type de la carte.
    invocation: int | None = Field(None, ge=0, le=0xFFFFFFFF)
    depuis: Literal["main", "deck", "cimetiere", "bannis", "extra"] | None = None
    correcte: bool = True
    materiaux: list[Code] = Field(default_factory=list, max_length=20)
    compteurs: list[CompteurDTO] = Field(default_factory=list, max_length=10)
    equipe: int | None = Field(None, ge=0, le=6)
    cibles: list[int] = Field(default_factory=list, max_length=7)

    def carte(self, monstre: bool) -> CarteTerrain:
        recto = self.face == "recto"
        if monstre and self.position == "defense":
            position = POS_FACEUP_DEFENSE if recto else POS_FACEDOWN_DEFENSE
        else:
            position = POS_FACEUP_ATTACK if recto else (POS_FACEDOWN_ATTACK if monstre else POS_FACEDOWN_DEFENSE)
        return CarteTerrain(
            self.code, self.sequence, position, self.invocation, ZONES_INVOCATION.get(self.depuis) if self.depuis else None,
            self.correcte, tuple(self.materiaux), tuple((c.type, c.nombre) for c in self.compteurs), self.equipe,
            tuple(self.cibles))


class BanniDTO(BaseModel):
    code: Code
    face: Literal["recto", "verso"] = "recto"


class TerrainDTO(BaseModel):
    """Endboard du joueur 1, posé avant le début du duel (mode Endboard) ; sa main et ses decks sont `adversaire`."""
    lp: int = Field(8000, ge=1, le=999_999)
    monstres: list[CarteTerrainDTO] = Field(default_factory=list, max_length=7)
    magiesPieges: list[CarteTerrainDTO] = Field(default_factory=list, max_length=6)
    cimetiere: list[Code] = Field(default_factory=list, max_length=75)
    bannis: list[BanniDTO] = Field(default_factory=list, max_length=75)
    extraRecto: list[Code] = Field(default_factory=list, max_length=15)

    def terrain(self) -> Terrain:
        return Terrain(
            self.lp, tuple(c.carte(True) for c in self.monstres), tuple(c.carte(False) for c in self.magiesPieges),
            tuple(self.cimetiere), tuple((b.code, b.face == "recto") for b in self.bannis), tuple(self.extraRecto))


def _graine_sur_64_bits(graine: str) -> str:
    if int(graine) >= 1 << 64:
        raise ValueError("La graine doit tenir sur 64 bits.")
    return graine


# Entier 64 bits transmis en texte : JavaScript perd la précision au-delà de 2^53.
Graine = Annotated[str, Field(pattern=r"^\d{1,20}$"), AfterValidator(_graine_sur_64_bits)]


class PartieDTO(BaseModel):
    """Partie rejouée par le simulateur, commune à `/simulation/etat` et `/simulation/graphe`."""
    deck: list[Code] = Field(..., min_length=1, max_length=60)
    extra: list[Code] = Field(default_factory=list, max_length=15)
    main: list[Code] = Field(..., min_length=1, max_length=6)
    graine: Graine
    # Absent, null ou sans aucune carte : le joueur 1 passe toujours, comme avant l'ajout de ce champ.
    adversaire: AdversaireDTO | None = None
    # Absent ou 1 : la partie s'arrête au début du tour 2, comme avant l'ajout de ce champ.
    tours: int = Field(1, ge=1, le=MAX_TOURS)
    # Partie enregistrée avant la correspondance des numéros (`solver/numeros.py`) : ses versions n'ont pas `numeros`.
    anciensNumeros: bool = False
    # Mode Endboard : terrain du joueur 1 posé au départ. Absent ou null : partie d'avant ce champ.
    terrain: TerrainDTO | None = None

    def partie(self) -> PartieSimulee:
        adverse = self.adversaire
        adversaire = Adversaire(tuple(adverse.deck), tuple(adverse.extra), tuple(adverse.main)) if adverse else None
        return PartieSimulee(tuple(self.deck), tuple(self.extra), tuple(self.main), int(self.graine), adversaire, self.tours,
                             self.anciensNumeros, self.terrain.terrain() if self.terrain else None)


class SimulationDTO(PartieDTO):
    choix: list[ChoixDTO] = Field(default_factory=list, max_length=1500)
    evenementsDepuis: int = Field(0, ge=0)


class TerrainLigneDTO(PartieDTO):
    """Ligne enregistrée dont on veut l'endboard : ses choix depuis le début de partie et le joueur de son auteur."""
    choix: list[ChoixDTO] = Field(default_factory=list, max_length=1500)
    joueur: int = Field(0, ge=0, le=1)


class BotDTO(PartieDTO):
    """Décision que le bot doit prendre dans une partie contre une personne."""
    adversaire: AdversaireDTO
    choix: list[ChoixDTO] = Field(default_factory=list, max_length=1500)
    camp: int = Field(..., ge=0, le=1)  # joueur du moteur tenu par le bot
    niveau: Literal[tuple(NIVEAUX)]
    # Cartes jouées dans la méta : le bot y puise celles qu'il imagine chez l'autre joueur, sans connaître son deck.
    reserve: list[Code] = Field(..., min_length=1, max_length=3000)
    # Ce que le bot a appris de son deck (`/simulation/bot/apprentissage`). Une ligne inconnue de cette version ne sert pas.
    savoir: list[LigneDeSavoir] = Field(default_factory=list, max_length=ACTIONS_MAX)
    # Combos qu'il connaît, le meilleur d'abord, tels que rendus par `/simulation/bot/combos`. D'une autre version, ignorés.
    lignes: list[LigneDeCombo] = Field(default_factory=list, max_length=MAX_LIGNES_DU_BOT)


class DeckAApprendreDTO(BaseModel):
    """Deck d'un bot, et cartes jouées dans la méta pour ce qu'il imagine chez l'autre joueur."""
    deck: list[Code] = Field(..., min_length=40, max_length=60)
    extra: list[Code] = Field(default_factory=list, max_length=15)
    reserve: list[Code] = Field(..., min_length=1, max_length=3000)
    # Ce qu'il savait déjà du deck, s'il l'a appris avec une autre façon de jouer : il part de là.
    savoir: list[LigneDeSavoir] = Field(default_factory=list, max_length=ACTIONS_MAX)


class CouvertureDTO(BaseModel):
    """Numéros des cartes de l'application : son catalogue entier tient sous ce plafond."""
    codes: list[Code] = Field(..., min_length=1, max_length=40_000)


class LigneDTO(BaseModel):
    """Ligne d'un arbre de simulation : ses choix depuis le début de la partie, comme `SimulationDTO.choix`."""
    nom: str = Field(..., min_length=1, max_length=20)
    choix: list[ChoixDTO] = Field(default_factory=list, max_length=1500)


class ComboDTO(PartieDTO):
    """Combo publié : sa partie, le joueur de son auteur et ses lignes. `repere` est rendu tel quel."""
    repere: str = Field(..., min_length=1, max_length=40)
    joueur: int = Field(0, ge=0, le=1)
    lignes: list[LigneDTO] = Field(..., min_length=1, max_length=MAX_LIGNES)

    def combo(self) -> Combo:
        return Combo(self.repere, self.partie(), self.joueur, tuple(_choix(ligne.choix) for ligne in self.lignes))


class CombosATrierDTO(BaseModel):
    """Deck d'un bot et combos publiés qui lui ressemblent, le plus proche d'abord."""
    deck: list[Code] = Field(..., min_length=40, max_length=60)
    extra: list[Code] = Field(default_factory=list, max_length=15)
    reserve: list[Code] = Field(..., min_length=1, max_length=3000)
    combos: list[ComboDTO] = Field(..., min_length=1, max_length=COMBOS_MAX)


class GrapheSimulationDTO(PartieDTO):
    titre: str = Field(TITRE_PAR_DEFAUT, max_length=160)
    # Joueur du moteur dont les cartes sont « à soi » dans le graphe : 1 quand l'utilisateur joue en second.
    joueur: int = Field(0, ge=0, le=1)
    lignes: list[LigneDTO] = Field(..., min_length=1, max_length=MAX_LIGNES)
    limites: LimitesGrapheDTO = Field(default_factory=LimitesGrapheDTO)


class JoueurDuelDTO(BaseModel):
    """Cartes d'un des deux joueurs ; sa main de départ fait partie de son deck."""
    deck: list[Code] = Field(..., min_length=1, max_length=60)
    extra: list[Code] = Field(default_factory=list, max_length=15)
    main: list[Code] = Field(..., min_length=1, max_length=6)


class DuelDTO(BaseModel):
    """Duel entre deux joueurs, le premier commence. `choix` mêle leurs réponses, dans l'ordre où elles ont été jouées."""
    joueurs: list[JoueurDuelDTO] = Field(..., min_length=2, max_length=2)
    graine: Graine
    choix: list[ChoixDTO] = Field(default_factory=list, max_length=MAX_CHOIX_DUEL)

    def partie(self) -> PartieSimulee:
        premier, second = ((tuple(j.deck), tuple(j.extra), tuple(j.main)) for j in self.joueurs)
        return PartieSimulee(*premier, int(self.graine), Adversaire(*second), MAX_TOURS)


def _choix(choix: list[ChoixDTO]) -> list[Choix]:
    return [Choix(tuple(c.indices), c.valeur, c.empreinte) for c in choix]


def engine() -> Engine:
    """Moteur du processus, reconstruit quand d'autres données de cartes passent en service (autre worker compris)."""
    global _moteur
    donnees = DONNEES.actives()
    if _moteur is None or _moteur[0] != donnees:
        _moteur = (donnees, donnees.moteur())
    return _moteur[1]


def donnees_du_moteur() -> Donnees | None:
    """Données du moteur de ce processus : celles de la partie qui vient d'être jouée sous `_verrou`."""
    return _moteur[0] if _moteur else None


def verifier_jeton(jeton: str):
    if not TOKEN:
        raise HTTPException(status_code=503, detail="Service non configuré : COMBO_SOLVER_TOKEN manquant.")
    if not hmac.compare_digest(jeton, TOKEN):
        raise HTTPException(status_code=401, detail="Jeton invalide.")


def versions(donnees: Donnees | None = None) -> dict:
    """Commits du moteur (image) et des données de cartes en service, à stocker avec chaque replay.

    `source` + `service` forment l'offre de code source AGPL affichée par l'application : un fork déployé
    doit faire pointer `SOURCE` vers son propre dépôt. Sans COMBO_SOLVER_VERSION au build, le commit vient de
    SOURCE_COMMIT, injecté au démarrage par Coolify. Les données de cartes sont celles de Project Ignis à ces commits ;
    `numeros` identifie la correspondance des numéros de cartes, absente des parties jouées sans elle.
    """
    service = os.environ.get("COMBO_SOLVER_VERSION") or os.environ.get("SOURCE_COMMIT") or "dev"
    return {**DONNEES.versions(donnees), "numeros": (donnees or DONNEES.actives()).version_numeros(),
            "service": service, "source": SOURCE}


def mettre_a_jour_les_cartes() -> dict:
    """Met les données de cartes sur les derniers commits de Project Ignis ; journalise le bilan."""
    debut = time.perf_counter()
    try:
        resultat = DONNEES.mettre_a_jour(verrou_moteur=_verrou)
    except MiseAJourImpossible as erreur:
        logger.error("Données de cartes : mise à jour impossible, données en service gardées (%s)", erreur)
        raise
    secondes = round(time.perf_counter() - debut, 1)
    if resultat["statut"] == "mise-a-jour":
        apres = versions()
        changes = ", ".join(f"{cle} {resultat['avant'].get(cle, '?')[:10]} → {apres[cle][:10]}"
                            for cle in ("scripts", "cartes", "chaines") if resultat["avant"].get(cle) != apres[cle])
        logger.info("Données de cartes mises à jour : %s (%s s)", changes, secondes)
    else:
        logger.info("Données de cartes : %s (%s s)", resultat["statut"], secondes)
    return {**resultat, "secondes": secondes}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/version")
def version():
    return {**versions(), "versionBot": VERSION_DU_BOT}


@app.post("/cartes/mettre-a-jour")
def mettre_a_jour_cartes(x_solver_token: str = Header(default="")):
    """Amène les données de cartes sur les derniers commits de Project Ignis (appelé chaque nuit par le backend).

    `statut` : `a-jour`, `mise-a-jour` (avec `avant`), `en-cours` (un autre worker s'en charge) ou `desactivee`
    (COMBO_SOLVER_CARTES_AUTO≠1 : le service garde les données de l'image). 502 si les dépôts sont injoignables ou si
    les nouvelles données ratent le duel d'essai : les données en service restent les mêmes.
    """
    verifier_jeton(x_solver_token)
    if os.environ.get("COMBO_SOLVER_CARTES_AUTO") != "1":
        return {"statut": "desactivee", "versions": versions()}
    try:
        resultat = mettre_a_jour_les_cartes()
    except MiseAJourImpossible as erreur:
        raise HTTPException(status_code=502, detail=str(erreur)) from erreur
    return {**resultat, "versions": versions()}


@app.get("/amont")
def etat_des_depots_d_origine(x_solver_token: str = Header(default="")):
    """Moteur et données en service face à leurs dépôts d'origine (edo9300, Project Ignis) et au moteur d'EDOPro.

    Lu par l'admin (chaque nuit et à la demande) : dit si le service est désynchronisé et quoi faire.
    """
    verifier_jeton(x_solver_token)
    return amont.etat_amont(versions(), dernier_commit, amont.github, DONNEES.derniere_erreur())


@app.post("/cartes/couverture")
def couverture_des_cartes(requete: CouvertureDTO, x_solver_token: str = Header(default="")):
    """Cartes de l'application que le moteur relie à un numéro provisoire, ne connaît pas, ou connaît sans script.

    Les deux dernières se jouent sans effet : ce sont les manques de Project Ignis (vérification admin, chaque nuit).
    """
    verifier_jeton(x_solver_token)
    with _verrou:
        moteur = engine()
        resultat = couverture(moteur.base, moteur.scripts, requete.codes)
        erreurs = moteur.erreurs_de_chargement(code for code in requete.codes if moteur.base.existe(code))
        donnees = donnees_du_moteur()
    resultat["scriptsEnErreur"] = [{"code": code, "erreur": erreur} for code, erreur in sorted(erreurs.items())]
    logger.info("Couverture des cartes : %d vérifiées, %d reliées, %d inconnues, %d sans script, %d scripts en erreur",
                len(set(requete.codes)), len(resultat["reliees"]), len(resultat["inconnues"]), len(resultat["sansScript"]),
                len(resultat["scriptsEnErreur"]))
    return {**resultat, "versions": versions(donnees)}


@app.post("/generer")
def generer_graphe(requete: GenerationDTO, x_solver_token: str = Header(default="")):
    verifier_jeton(x_solver_token)
    try:
        with _verrou:
            resultat = generer(engine(), Requete(
                titre=requete.titre, deck=tuple(requete.deck), extra=tuple(requete.extra), main=tuple(requete.main),
                max_cartes=requete.limites.maxCartes, max_liens=requete.limites.maxLiens, max_lignes=requete.limites.maxLignes,
            ))
    except RequeteInvalide as erreur:
        raise HTTPException(status_code=400, detail=str(erreur)) from erreur
    stats = resultat["stats"]
    logger.info("Graphe généré : %s parties, %ss, %s lignes", stats["parties"], stats["secondes"], stats["lignes"])
    return resultat


@app.post("/simulation/etat")
def etat_simulation(requete: SimulationDTO, x_solver_token: str = Header(default="")):
    """Rejoue la partie (graine + choix) et renvoie la décision en cours, le plateau et les événements.

    Avec un adversaire, ses décisions (`joueur: 1`) sont exposées et répondues dans la même liste de choix.
    Avec `tours: 2`, le tour adverse est joué aussi ; le début du tour `tours + 1` termine la partie.
    """
    verifier_jeton(x_solver_token)
    partie = requete.partie()
    try:
        valider(partie)
        debut = time.perf_counter()
        with _verrou:
            attente = time.perf_counter() - debut
            resultat = simuler(engine(), partie, _choix(requete.choix), requete.evenementsDepuis)
            # Versions des données qui ont joué cette partie, même si d'autres passent en service juste après.
            donnees = donnees_du_moteur()
        duree = time.perf_counter() - debut
    except PartieInvalide as erreur:
        raise HTTPException(status_code=400, detail=str(erreur)) from erreur
    # Durée vue par le backend (attente comprise) : elle croît avec le nombre de choix, la partie étant rejouée en entier.
    logger.info("Simulation : %s choix, statut %s, %d ms (attente du moteur %d ms)",
                resultat["choixAppliques"], resultat["statut"], duree * 1000, attente * 1000)
    jouee_avec = versions(donnees)
    if resultat.pop("anciensNumeros"):
        del jouee_avec["numeros"]
    return {**resultat, "versions": jouee_avec}


@app.post("/duel/etat")
def etat_duel(requete: DuelDTO, x_solver_token: str = Header(default="")):
    """Rejoue un duel entre deux joueurs et renvoie une vue par joueur, sans rien de caché de l'autre (`solver/duel.py`).

    `serveur` est réservé à l'arbitre (backend) : il ne se transmet à aucun joueur.
    """
    verifier_jeton(x_solver_token)
    partie = requete.partie()
    try:
        valider(partie)
        debut = time.perf_counter()
        with _verrou:
            attente = time.perf_counter() - debut
            resultat = etat_du_duel(engine(), partie, _choix(requete.choix))
            donnees = donnees_du_moteur()
        duree = time.perf_counter() - debut
    except PartieInvalide as erreur:
        raise HTTPException(status_code=400, detail=str(erreur)) from erreur
    logger.info("Duel : %s choix, statut %s, %d ms (attente du moteur %d ms)",
                resultat["serveur"]["choixAppliques"], resultat["statut"], duree * 1000, attente * 1000)
    return {**resultat, "versions": versions(donnees)}


@app.post("/simulation/bot")
def coup_du_bot(requete: BotDTO, x_solver_token: str = Header(default="")):
    """Coup du bot à la décision en cours, puis la suite qu'il prévoit : chaque choix porte l'empreinte de sa décision.

    La suite se joue tant que la partie pose ces décisions-là ; sinon, redemander. 400 si la décision n'est pas au bot ou
    si la partie ne se rejoue pas, 503 si aucun processus de réflexion ne répond à temps.
    """
    verifier_jeton(x_solver_token)
    partie, choix = requete.partie(), _choix(requete.choix)
    debut = time.perf_counter()
    try:
        valider(partie)
        coup = BOT.demander(partie, choix, requete.camp, tuple(requete.reserve), requete.niveau,
                            Savoir.lire(requete.savoir), tuple(filter(None, map(Ligne.lire, requete.lignes))))
    except (PartieInvalide, PositionInvalide) as erreur:
        raise HTTPException(status_code=400, detail=str(erreur)) from erreur
    except BotOccupe as erreur:
        logger.warning("Bot : aucun coup à temps après %d ms", (time.perf_counter() - debut) * 1000)
        raise HTTPException(status_code=503, detail=str(erreur)) from erreur
    logger.info("Bot : niveau %s, %d choix rendus après %d, %d ms (attente d'un processus %d ms)", requete.niveau,
                len(coup.choix), len(choix), (time.perf_counter() - debut) * 1000, coup.attente * 1000)
    return {"choix": [{"indices": c.indices, "valeur": c.valeur, "empreinte": c.empreinte} for c in coup.choix]}


@app.post("/simulation/bot/apprentissage")
def apprendre_un_deck(requete: DeckAApprendreDTO, x_solver_token: str = Header(default="")):
    """Le bot joue ce deck contre lui-même pendant plusieurs minutes et rend ce qu'il en retient (`savoir`), à renvoyer avec
    chacun de ses coups, et la façon de jouer du bot (`versionBot`, comme `GET /version`). 503 si un autre deck est en
    cours : le backend les demande un par un, la nuit.
    """
    verifier_jeton(x_solver_token)
    debut = time.perf_counter()
    try:
        savoir, duels = APPRENTISSAGE.apprendre(tuple(requete.deck), tuple(requete.extra), tuple(requete.reserve),
                                                Savoir.lire(requete.savoir))
    except BotOccupe as erreur:
        logger.warning("Bot : aucun deck appris après %d ms", (time.perf_counter() - debut) * 1000)
        raise HTTPException(status_code=503, detail=str(erreur)) from erreur
    logger.info("Bot : deck appris en %d s (%d duels, %d préférences)", time.perf_counter() - debut, duels, len(savoir))
    return {"savoir": savoir, "duels": duels, "versionBot": VERSION_DU_BOT}


@app.post("/simulation/bot/combos")
def trier_les_combos(requete: CombosATrierDTO, x_solver_token: str = Header(default="")):
    """Lignes de ces combos qui servent à ce deck, la meilleure d'abord, chacune avec le `repere` de son combo : chaque
    `ligne` se renvoie telle quelle avec les coups du bot. Un combo qui ne se rejoue plus, dont le départ manque au deck ou
    qui ne vaut pas mieux que ne rien jouer n'en donne aucune. 503 comme l'apprentissage, 400 si la réserve ne suffit pas.
    """
    verifier_jeton(x_solver_token)
    debut = time.perf_counter()
    try:
        lignes = APPRENTISSAGE.trier(tuple(requete.deck), tuple(requete.extra), tuple(requete.reserve),
                                     [combo.combo() for combo in requete.combos])
    except PositionInvalide as erreur:
        raise HTTPException(status_code=400, detail=str(erreur)) from erreur
    except BotOccupe as erreur:
        logger.warning("Bot : aucun combo trié après %d ms", (time.perf_counter() - debut) * 1000)
        raise HTTPException(status_code=503, detail=str(erreur)) from erreur
    logger.info("Bot : %d combos triés en %d s, %d lignes gardées", len(requete.combos), time.perf_counter() - debut, len(lignes))
    return {"lignes": [{"combo": triee.repere, "ligne": triee.ligne.ecrire()} for triee in lignes]}


@app.post("/simulation/terrain")
def terrain_simulation(requete: TerrainLigneDTO, x_solver_token: str = Header(default="")):
    """Endboard d'une ligne : le terrain de son auteur (`joueur`) à la fin de son premier tour, au format de `terrain`,
    et ce qui lui reste au format d'`adversaire` (`camp`). 400 si la ligne ne se rejoue plus jusque-là."""
    verifier_jeton(x_solver_token)
    partie = requete.partie()
    try:
        valider(partie)
        with _verrou:
            resultat = terrain_en_fin_de_tour(engine(), partie, _choix(requete.choix), requete.joueur)
    except (PartieInvalide, LigneNonRejouee) as erreur:
        raise HTTPException(status_code=400, detail=str(erreur)) from erreur
    logger.info("Endboard lu : tour %s, %d monstres", resultat["tour"], len(resultat["terrain"]["monstres"]))
    return resultat


@app.post("/simulation/graphe")
def graphe_simulation(requete: GrapheSimulationDTO, x_solver_token: str = Header(default="")):
    """Graphe TrainMyMat des lignes d'un arbre de simulation : une branche par ligne, les débuts communs partagés.

    400 si une ligne ne se rejoue pas jusqu'à son dernier choix (choix refusé, empreinte divergente…).
    """
    verifier_jeton(x_solver_token)
    demande = DemandeGraphe(
        titre=requete.titre, partie=requete.partie(), joueur=requete.joueur,
        lignes=tuple(LigneSimulee(ligne.nom, tuple(_choix(ligne.choix))) for ligne in requete.lignes),
        max_cartes=requete.limites.maxCartes, max_liens=requete.limites.maxLiens,
    )
    try:
        valider(demande.partie)
        debut = time.perf_counter()
        with _verrou:
            attente = time.perf_counter() - debut
            resultat = graphe_des_lignes(engine(), demande)
    except PartieInvalide as erreur:
        raise HTTPException(status_code=400, detail=str(erreur)) from erreur
    stats = resultat["stats"]
    logger.info("Graphe de simulation : %s lignes dessinées, %s ignorées, %ss (attente du moteur %d ms)",
                stats["lignes"], len(stats["lignesIgnorees"]), stats["secondes"], attente * 1000)
    return resultat
