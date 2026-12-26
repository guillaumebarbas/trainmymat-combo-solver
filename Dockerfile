FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git g++ curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Moteur EDOPro (AGPL-3.0), scripts, base de cartes et strings.conf, épinglés dans build_core.sh.
COPY build_core.sh .
RUN ./build_core.sh \
    && rm -rf vendor/build vendor/ocgcore/.git vendor/scripts/.git vendor/cdb/.git

# Données de cartes tenues à jour depuis Project Ignis à l'exécution (solver/cartes.py) : au démarrage, puis chaque
# nuit à l'appel du backend (POST /cartes/mettre-a-jour). 0 : le service garde les données épinglées ci-dessus.
ENV COMBO_SOLVER_CARTES_AUTO=1

# Processus de réflexion du bot (POST /simulation/bot) par worker uvicorn, en priorité basse, créés au premier coup
# demandé. Total = COMBO_SOLVER_WORKERS × cette valeur : autant de moteurs en mémoire en plus de ceux des workers.
ENV COMBO_SOLVER_BOT_PROCESSUS=2

COPY solver ./solver
COPY app.py LICENSE NOTICE.md ./

# Commit du service déployé, exposé par GET /version (offre de source AGPL). Vide : app.py reprend SOURCE_COMMIT,
# que Coolify injecte au démarrage, sinon « dev ».
ARG COMBO_SOLVER_VERSION=""
ENV COMBO_SOLVER_VERSION=${COMBO_SOLVER_VERSION}

EXPOSE 8002
# Un moteur par processus : plusieurs workers pour servir plusieurs joueurs en parallèle.
CMD ["sh", "-c", "exec uvicorn app:app --host 0.0.0.0 --port 8002 --workers ${COMBO_SOLVER_WORKERS:-2}"]
