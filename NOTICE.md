# Notices — service moteur TrainMyMat

Ce service (génération de graphes et simulation interactive de combos) est un logiciel libre
distribué sous **GNU Affero General Public License v3** (voir `LICENSE`). Il charge à l'exécution le
moteur de règles et les scripts de cartes ci-dessous, eux-mêmes sous AGPL : toute personne qui utilise
ce service à travers le réseau, y compris via l'application TrainMyMat, peut en obtenir le code source
complet, modifications comprises, pour la version qu'elle utilise : il est publié sur
<https://github.com/guillaumebarbas/trainmymat-combo-solver>, et `GET /version` donne le commit déployé
(`service`) ainsi que ceux du moteur et des données en service.

L'application et le backend TrainMyMat sont des programmes distincts qui dialoguent avec ce service
uniquement par HTTP/JSON ; ils ne sont pas couverts par cette notice.

Yu-Gi-Oh! est une marque de Konami Digital Entertainment. Ce projet n'est ni affilié à Konami, ni
approuvé par Konami. Les noms, textes et illustrations des cartes appartiennent à leurs détenteurs.

## Composants

| Composant | Rôle | Licence | Version épinglée (`build_core.sh`) |
|---|---|---|---|
| [edo9300/ygopro-core](https://github.com/edo9300/ygopro-core) (ocgcore) | moteur de règles | AGPL-3.0-or-later | `e7f3e9b461c09c1aca63a291883bb33ac21d6f58` |
| Lua (sous-module d'ocgcore) | interpréteur des scripts | MIT | celui du commit d'ocgcore |
| [ProjectIgnis/CardScripts](https://github.com/ProjectIgnis/CardScripts) | script Lua de chaque carte | AGPL-3.0 | `b2c46c68531305f7f7fab761787cf3f48417fed4` |
| [ProjectIgnis/BabelCDB](https://github.com/ProjectIgnis/BabelCDB) | caractéristiques et textes des cartes | aucune licence déclarée | `a481fc0ce7c190abd1614d1aee5050920c16ef58` |
| [ProjectIgnis/Distribution](https://github.com/ProjectIgnis/Distribution) (`config/strings.conf`) | textes système (invites, zones, Attributs, Types) | voir le dépôt | `54a6e2395c532648ff762540e9615319fac4f51b` |

Aucun de ces composants n'est modifié : ils sont récupérés tels quels. À la lecture d'un script, le service remplace
seulement le numéro provisoire d'une carte par son vrai numéro, en mémoire (`solver/numeros.py`). L'image Docker embarque les commits
ci-dessus ; quand la mise à jour automatique est active (`COMBO_SOLVER_CARTES_AUTO=1`), CardScripts, BabelCDB et
`strings.conf` sont ensuite repris aux derniers commits publics de Project Ignis, et `GET /version` donne ceux
en service.
