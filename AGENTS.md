# Combo Solver — règles locales

## Périmètre

`combo-solver-service/` est un service FastAPI qui pilote le moteur de règles EDOPro (`ocgcore`)
et les scripts de cartes Project Ignis, tous deux sous **AGPL-3.0** : le service l'est aussi
(`LICENSE`, `NOTICE.md`) et son code doit rester publiable. Le front et le backend ne l'appellent
qu'en HTTP/JSON : ne jamais lier ce moteur ni ces scripts au backend Java ou à l'application.

Usages :

- `POST /generer` — graphe TrainMyMat à partir d'un deck et d'une main : rejeu déterministe du duel
  (`solver/simulation.py`) → exploration bornée avec fusion des états équivalents
  (`solver/explorer.py`) → traduction des meilleures lignes en `DeckGraph` (`solver/graphe.py`).
  Chaque choix de carte d'une ligne affichée est développé en arbre (`solver/service.py`) :
  5 candidats au plus, chacun avec sa meilleure suite limitée à 5 actions, greffée sur la même
  action. Une Magie ou un Piège joué depuis la main ou le terrain est une action `activer-carte` ;
  tout autre effet est nommé par le premier résultat de sa résolution, d'après la table du front
  (`mapZoneTransitionToAction`, clés de `STEP_ACTIONS` uniquement : `tuto`, `deck-to-field`,
  `foolish`, `gy-to-field`… ; voir `cle_resultat`) ; sans résultat, `effet-negate` s'il a annulé un
  autre maillon (`MSG_CHAIN_NEGATED`/`MSG_CHAIN_DISABLED`), sinon `effet`. L'effet obtenu reste
  décrit sur le lien de sortie. Une activation en réponse à un maillon reçoit en plus une entrée
  `REQUIREMENT` « En chaîne » depuis la carte de ce maillon, sauf si elle la cible déjà.
- `POST /simulation/etat` — simulation interactive sans état (`solver/simulateur.py`) : la requête
  porte le deck, la main, la graine et les choix déjà faits ; le service rejoue le duel depuis zéro
  et renvoie la décision en cours (options légales libellées, empreinte), le plateau et les
  événements. Le deck est mélangé selon la graine. Le champ optionnel `adversaire` (`deck` ≤ 60,
  main de départ comprise, `extra` ≤ 15, `main` ≤ 6) donne des cartes au joueur 1 : son deck est
  mélangé par un second générateur dérivé de la graine (le mélange du joueur 0 et les graines du
  duel ne changent pas) et ses décisions, marquées `joueur: 1`, sont répondues dans la même liste
  `choix`. Absent, `null` ou sans aucune carte, le joueur 1 passe toujours et les replays existants
  se rejouent à l'identique. Le champ optionnel `tours` (1 à 99, 1 par défaut ; 99 = partie complète) fixe la durée : le
  début du tour `tours + 1` termine la simulation (`raison: fin-de-tour`). Absent ou 1, rien ne
  change (le tour adverse n'est pas joué). Avec 2, le tour 2 est celui du joueur 1 : avec un
  adversaire, il pioche et ses décisions (`joueur: 1`) sont exposées (un adversaire au deck vide
  perd à sa pioche, `raison: victoire`) ; sans adversaire, il ne pioche pas et finit son tour seul.
  En Battle Phase, le joueur exposé reçoit une décision `combat` : `activation` (effet), `attaque` (monstre qui
  peut attaquer, `direct: true` s'il peut viser le joueur), `phase-principale-2` et `fin-de-tour` ; la cible d'une
  attaque se choisit ensuite comme une sélection de cartes. Chaque attaque déclarée est journalisée (`attaque` : `de`,
  `code` de l'attaquant, `vers` ou `direct`). Pour un joueur absent, le combat reste automatique (End Phase).
  Une fenêtre de chaîne (`chaine`) porte `speciaux` : le nombre d'activations déclenchées par ce qui vient de se
  passer (Ash Blossom sur une recherche). À 0, la fenêtre est « libre » (Magie Jeu-Rapide, Effet Rapide sans
  déclencheur) : le front la passe d'office en Draw, Standby et End Phase, comme EDOPro. Le champ n'entre pas dans
  l'empreinte.
  Le champ optionnel `terrain` (mode Endboard) pose avant le début du duel l'endboard du joueur 1 par l'API `Debug`
  d'EDOPro, comme un puzzle : `lp`, `monstres` (rang 0-6, `position`, `face`, `invocation` = SUMMON_TYPE_* et `depuis`,
  sinon déduits du type de la carte ; `correcte` = STATUS_PROC_COMPLETE ; `materiaux`, `compteurs`, `cibles`),
  `magiesPieges` (rang 0-5, 5 = Terrain ; `equipe` = rang du monstre équipé), `cimetiere`, `bannis` (`face`),
  `extraRecto`. Sa main et ses decks restent `adversaire`. Le joueur 0 pioche et peut attaquer dès le tour 1
  (`DUEL_1ST_TURN_DRAW`, `DUEL_ATTACK_FIRST_TURN`) ; sa main de départ compte alors 5 cartes au plus. Absent, null
  ou vide : rien ne change.
- `POST /simulation/terrain` — endboard d'une ligne enregistrée : même partie que `/simulation/etat`, `choix` de la
  ligne et `joueur` de son auteur. Rejoue jusqu'à la fin du premier tour de l'auteur (ou la fin de la ligne) et rend
  `terrain` (format ci-dessus, posable tel quel) et `camp` (`deck` restant main comprise, `extra` face verso, `main`,
  au format d'`adversaire`), sans les cartes de l'autre joueur. 400 si la ligne ne se rejoue plus jusque-là.
- `POST /duel/etat` — duel entre deux joueurs (`solver/duel.py`) : `joueurs` (deux camps `deck`, `extra`, `main`, le
  premier commence), `graine`, `choix` (≤ 3000, mêlés dans l'ordre joué). Même rejeu que `/simulation/etat`, rendu en
  `etapes` depuis le dernier choix ; `vues[p]` est ce que voit le joueur `p` : `tour`, `phase`, `plateau`, `evenements`
  nouveaux, puis `decision` (sans empreinte) ou `attente: true`. Une carte cachée garde sa place avec le code 0, sans
  rang dans le deck, ni dans la main et l'Extra Deck de l'autre. Une étape `fenetreVide` marque un moment où `joueur`
  n'avait rien à répondre : le backend la montre comme une vraie attente, sinon passer aussitôt dirait que l'autre n'a
  pas de réponse. `serveur` (camp qui répond, empreinte, `reponse` : il répond à l'autre, vainqueur, motif) est réservé
  au backend.
  Les vues se bâtissent à partir de listes de champs autorisés : un champ ajouté au simulateur n'y entre que s'il est
  inscrit dans `solver/duel.py`, avec un test de `tests/test_duel.py`.
- `POST /simulation/bot` — coup du bot du mode « vs Bot » (`solver/bot/`) : même partie que `/simulation/etat`, `choix`
  déjà joués, `camp` (joueur du moteur tenu par le bot), `niveau` (`facile`, `normal`, `difficile`), `reserve` (cartes
  jouées dans la méta, ≤ 3000 : ce qu'il imagine dans les zones cachées), `savoir` facultatif (≤ 1200 lignes : ce qu'il
  a appris de son deck) et `lignes` facultatif (≤ 20 combos rendus par `/simulation/bot/combos`, le meilleur d'abord) ; un
  élément d'une autre version est ignoré. Rend `choix` : son coup, puis la suite qu'il prévoit, chacun avec l'empreinte
  de sa décision ; on joue la suite tant que les décisions correspondent, sinon on redemande. 400 si la décision n'est pas à lui ou si la partie ne se rejoue pas, 503 si aucun processus ne répond à
  temps (4,5 s, attente comprise).
  La réflexion tourne dans des processus à part (`solver/bot/processus.py`, `COMBO_SOLVER_BOT_PROCESSUS` par worker) et
  ne prend jamais `_verrou` : ne pas la ramener dans un worker, elle ferait attendre toutes les parties.
  Le bot ne lit que ce qu'un joueur verrait : `solver/bot/position.py` retire au hasard les cartes cachées avant chaque
  essai et range les options sans l'ordre du moteur. Les cartes du deck citées par l'effet en cours gardent leur place :
  le moteur en tient une, et la réécrire fausse l'essai ou fait planter ocgcore. Toute information ajoutée passe par ce
  module, avec un test « même coup quand le caché change » (`tests/test_bot.py`).
  À tous les tours, aucun niveau ne pose de handtrap (monstre dont le script a un effet rapide depuis la main), sauf si
  l'attaque visible d'en face le tuerait sans elle ou, au premier tour, si rien d'autre n'est jouable (`garder_handtraps`,
  `garder_ensuite`, coupés seulement pour mesurer). Invoquée et laissée sur le terrain au même tour, elle retire à la suite
  plus qu'un bon terrain ne rapporte (`PERDUE`) ; elle peut encore servir de matériel. Un tour qui en perd une se
  cherche de nouveau sans elle (`REPRISES`), et ne se joue que s'il gagne quand rien d'autre ne gagne. Celles qui s'invoquent
  elles-mêmes ne sont pas concernées.
  Ce qu'un niveau ajoute à la recherche de base (`Apports`) : les interruptions du terrain, lues dans le script des
  cartes (`interruptions.py`), les verrous (effets continus qui empêchent l'autre camp d'activer, dans leur zone
  seulement ; ceux qui gênent aussi le bot comptent moitié, ceux du combat pas du tout), le savoir du deck
  (`savoir.py`), les réponses imaginées (l'autre camp répond une fois pendant que le bot départage ses meilleures
  suites), les attaques choisies d'après l'ATK et la DEF visibles
  (`combat.py`), `marge` (ce qu'une carte jouée depuis la main au tour adverse doit rapporter de plus que passer),
  `sans_doublon` (pas d'annulation depuis la main contre un effet déjà arrêté), `prudent` (ni attaque perdue d'avance, ni
  effet qui détruit ses propres cartes, sauf s'il y gagne), `lignes` (attaquer tout de suite puis les combos connus,
  essayés avant de chercher et comparés à ses propres idées : `lignes.py`), `main_melangee` (dans un essai, la suite
  prévue tient après une recherche dans le deck, qui mélange la main), `revoir` (dans la vraie partie, il y réfléchit de
  nouveau, avec la carte cherchée sous les yeux), les manches (les réponses les moins bonnes s'arrêtent tôt) et
  `ensemble` (essais menés en même temps, rendus dans l'ordre demandé pour que le coup reste le même d'une fois sur
  l'autre). Il change aussi deux réglages de cette recherche : `variation` et `finir`.
  Réglages des niveaux : `solver/bot/niveaux.py` seulement ; après un changement, refaire `outils/mesurer_bot.py`
  (niveaux entre eux, `avant` pour le bot sans apport, `actuel` pour Difficile au 2026-12-31, avant les handtraps
  gardées à tous les tours et les combos) et `outils/mesurer_charge.py` (temps de réponse des autres parties).
- `POST /simulation/bot/apprentissage` — ce que le bot retient d'un deck : `deck` (40 à 60), `extra` et `reserve`, comme
  ci-dessus. Il le joue contre lui-même (`solver/bot/apprentissage.py`) pendant `COMBO_SOLVER_BOT_APPRENTISSAGE` secondes
  et rend `savoir`, à renvoyer tel quel avec chaque coup : le service n'en garde rien. Un deck à la fois par worker, dans
  un processus lancé pour lui, en priorité basse ; 503 s'il y en a déjà un, ou après 285 s. Le backend l'appelle la nuit.
  `savoir`, facultatif : ce que le bot savait du deck, qu'il reprend au lieu de repartir de zéro (deux apprentissages de
  quatre minutes se ressemblent peu : un nouveau départ peut le faire jouer moins bien qu'avant).
  `outils/apprendre_decks.py` fait la même chose sur un fichier de decks, pour mesurer.
  `versionBot`, rendu ici et par `GET /version`, numérote la façon de jouer du bot (`VERSION_DU_BOT`, `savoir.py`) : le
  backend réapprend une fois chaque deck dont le savoir porte un autre numéro. L'augmenter à la main avec tout changement
  des règles ou des réglages du bot, sinon les decks gardent ses anciennes habitudes. Il n'entre pas dans les `versions`
  d'une partie : un bot qui change ne fait revérifier aucun replay.
- `POST /simulation/bot/combos` — les combos publiés qui servent au deck d'un bot (`solver/bot/tri.py`) : `deck`, `extra`,
  `reserve`, et `combos` (1 à 40, le plus proche du deck d'abord), chacun avec sa partie comme `/simulation/etat`
  (`adversaire`, `tours`, `terrain` et `anciensNumeros` compris), `repere` (rendu tel quel), `joueur` de l'auteur et ses
  `lignes` (`nom`, `choix`). Chaque ligne est rejouée, traduite en suite d'actions, puis jouée avec quatre mains du deck
  qui contiennent ses cartes de départ. Rend `lignes` (≤ 12, `combo` = le repère, `ligne` à renvoyer telle quelle avec les
  coups) ; une ligne qui ne se rejoue plus, dont le départ manque au deck ou qui ne vaut pas mieux que ne rien jouer est
  écartée. Même processus et même verrou que l'apprentissage, donc un deck à la fois ; il rend ce qu'il a après 120 s.
- `POST /simulation/graphe` — graphe TrainMyMat tiré des lignes d'un arbre de simulation
  (`solver/graphe_simulation.py`) : même partie que `/simulation/etat` (deck, main, graine,
  `adversaire`, `tours`), `joueur` (0, ou 1 quand l'utilisateur joue en second), `titre` et
  `lignes` (1 à 30, `nom` ≤ 20 caractères, ≤ 1500 `choix` depuis le début de partie), `limites`
  (`maxCartes`, `maxLiens`, bornés comme `/generer`). Chaque ligne est rejouée par le simulateur,
  qui tient un journal au format de `simulation.py` (marqueurs partagés), puis dessinée par
  `ConstructeurGraphe` comme une ligne de `/generer` : les débuts communs partagent les mêmes
  actions, une branche par ligne (≤ 100 étapes, au-delà les étapes sont coupées et la ligne est
  citée dans `stats.etapesTronquees`). Les cartes du joueur suivi sont des nœuds ordinaires, celles
  de l'autre joueur des nœuds `adverse` (instances `i-a-…`), les cartes hors des deux decks des
  nœuds génériques. Une ligne qui ne se rejoue pas jusqu'à son dernier choix renvoie 400.

## Règles de travail

- Ne jamais versionner `vendor/` : moteur, scripts, base de cartes et `strings.conf` sont
  récupérés par `build_core.sh` (local) ou le `Dockerfile`, aux commits épinglés dans
  `build_core.sh` : ce sont les données de départ d'un conteneur neuf et celles des tests.
- En service, les données de cartes suivent Project Ignis (`solver/cartes.py`, `COMBO_SOLVER_CARTES_AUTO=1` dans
  l'image) : au démarrage, puis chaque nuit sur `POST /cartes/mettre-a-jour` appelé par le backend (3 h 30 Paris),
  qui revérifie ensuite les replays quand les versions ont changé. Une mise à jour n'entre en service qu'après le
  duel d'essai (`essayer_un_duel`) ; ne pas retirer ce garde-fou ni le verrou entre workers. `ocgcore` ne bouge
  qu'avec l'image (revue à part). `GET /version` et les `versions` de chaque partie donnent les commits réellement en
  service : ils servent à l'offre de source AGPL et sont stockés avec chaque replay.
- Numéros de cartes : l'application connaît une carte récente sous son vrai numéro, Project Ignis sous un provisoire.
  `solver/numeros.py` les relie (YGOProDeck, à chaque mise à jour) ; le moteur lit alors la carte et son script sous le
  numéro de l'application. Les parties enregistrées avant n'ont pas `numeros` dans leurs versions et se jouent avec
  `anciensNumeros` (cartes reliées sans effet) : ne retirer aucune entrée de `solver/numeros_connus.json`.
- Une mise à jour des cartes peut n'ajouter ou ne renuméroter que des libellés d'effets : l'empreinte des décisions
  change, pas la partie. `_Libelles` (`solver/simulateur.py`) retrouve les anciens libellés qui redonnent l'empreinte
  enregistrée ; ne pas changer ce qui entre dans `_Decision.empreinte`, tous les replays enregistrés divergeraient.
- `./mettre_a_jour_cartes.sh` avance les épingles de l'image (`build_core.sh`, `NOTICE.md`), reconstruit `vendor/`
  et relance les tests ; utile pour que les tests et un conteneur neuf partent de données récentes.
- Le contrat de sortie de `/generer` et de `/simulation/graphe` doit rester valide pour
  `BreakdownService.normaliserGraphe` : références limitées au deck (au deck adverse pour un nœud
  `adverse`), une seule entrée `PRIMARY` par action, identifiants stables et branches ≤ 100 étapes.
  Le test `ComboSolverGrapheContratTest` du backend utilise un graphe réel produit
  par ce service ; le régénérer si le format change. `tests/test_graphe_simulation.py`
  reprend ces règles (`verifier_contrat_backend`).
- Les contrats de `/simulation/etat` et `/simulation/graphe` sont consommés par le backend : toute
  modification d'un champ se répercute dans les DTO du backend et dans le front.
- Les limites (cartes, liens, parties, secondes, choix, messages) sont bornées côté service ; ne
  pas retirer ces plafonds.
- Le jeton `COMBO_SOLVER_TOKEN` est obligatoire : sans lui, le service répond 503.
- Ne jamais journaliser de jeton ni de donnée utilisateur (deck, main, choix).
- Le dossier est publié tel quel dans le dépôt public `guillaumebarbas/trainmymat-combo-solver` : n'y mettre ni
  secret ni donnée privée. Ce dépôt reste public : c'est l'offre de source AGPL, proposée dans la page À propos du
  front (`DEPOT_SOURCE_MOTEUR`) ; `SOURCE` (`app.py`) et `GET /version` donnent le dépôt et le commit en service.
  Publier chaque version déployée.

## Dépôts d'origine

Le service n'est pas un fork : il télécharge ces dépôts à des commits épinglés (`build_core.sh`, cités par
`NOTICE.md`) et ne versionne que son propre code. On le tient à jour par rapport à eux.

| Composant | Dépôt d'origine | Épingle | Mise à jour |
|---|---|---|---|
| Moteur de règles ocgcore (C++) | https://github.com/edo9300/ygopro-core | `OCGCORE_COMMIT` | à la main : `./mettre_a_jour_cartes.sh --moteur`, puis image redéployée |
| Scripts des cartes (Lua) | https://github.com/ProjectIgnis/CardScripts | `SCRIPTS_COMMIT` | en service : au démarrage et chaque nuit (3 h 30) |
| Base des cartes | https://github.com/ProjectIgnis/BabelCDB | `CDB_COMMIT` | en service : au démarrage et chaque nuit |
| Textes système (`config/strings.conf`) | https://github.com/ProjectIgnis/Distribution | `DISTRIBUTION_COMMIT` | en service : au démarrage et chaque nuit |
| Moteur livré aux joueurs d'EDOPro (référence, « Update core to … ») | https://github.com/ProjectIgnis/bin | — | à surveiller |
| Vrais numéros des cartes récentes (`beta_id`) | API YGOProDeck | `solver/numeros_connus.json` | en service : chaque nuit |

- Le moteur du service ne doit jamais être plus ancien que celui d'EDOPro : les scripts de Project Ignis sont écrits
  pour lui. Un moteur en retard joue des cartes sans effet, sans erreur visible.
- `edo9300/edopro` (le jeu) embarque le même moteur ; `ProjectIgnis/EDOPro` et `ProjectIgnis/EDOPro-Core` ne sont que
  des miroirs archivés.
- État en service : admin, onglet Cartes, « Moteur du simulateur » (lu chaque nuit après la mise à jour des cartes), ou
  `GET /amont` (`solver/amont.py`). `etat` vaut `a-jour`, `mise-a-jour-disponible`, `action-requise` ou `inconnu`.

### Démarche quand le service est désynchronisé

1. Moteur en retard (`mise-a-jour-disponible`, ou `action-requise` avec « plus ancien qu'EDOPro ») :
   `./mettre_a_jour_cartes.sh --moteur` (épingles, `vendor/`, `numeros_connus.json`, tests), commit, publication
   ci-dessous, puis redéploiement de `combo-solver` dans Coolify. Le backend revérifie les replays enregistrés la nuit
   suivante (versions changées) ; l'admin peut aussi lancer « Vérifier les replays ».
2. Mise à jour des cartes refusée (`derniereErreur`) : lire le message. Des scripts « qui ne se chargent plus »
   demandent un moteur plus récent : étape 1. Un dépôt injoignable se rattrape seul la nuit suivante.
3. Données en retard de plus d'un jour et demi sans erreur : vérifier que le job de nuit du backend tourne
   (`COMBO_SOLVER_CARTES_SYNC_ENABLED`, `COMBO_SOLVER_CARTES_AUTO=1` dans l'image).
4. Cartes sans effet (liste admin) : `inconnue` = Project Ignis ne l'a pas encore, ou elle porte un autre nom sans
   `beta_id` (ajouter `"<numéro app>": <numéro moteur>` à `solver/numeros_connus.json`) ; `sans script` ou
   `script en erreur` = attendre Project Ignis, ou moteur trop ancien (étape 1).

## Publication

Depuis la racine du workspace, après commit :

```bash
git subtree split --prefix=combo-solver-service -b combo-solver-public
git push https://github.com/guillaumebarbas/trainmymat-combo-solver.git combo-solver-public:main
```

## Validation

```bash
./build_core.sh                      # une fois : moteur + données dans vendor/
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q tests
```

Les tests qui ont besoin du moteur sont ignorés s'il n'est pas construit : le
signaler plutôt que de déclarer la génération ou la simulation validée.
