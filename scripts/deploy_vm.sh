#!/usr/bin/env bash
# Deploy na VM: atualiza o clone, constrói a imagem e recria o container.
# Uso (na VM): APP_DIR=... CONTAINER=... ENV_FILE=... bash deploy_vm.sh <sha>
# Opcional: DATA_DIR (padrão $HOME/agente-data), montado em /data no container.
set -euo pipefail

SHA="${1:?uso: deploy_vm.sh <sha>}"
: "${APP_DIR:?defina APP_DIR}" "${CONTAINER:?defina CONTAINER}" "${ENV_FILE:?defina ENV_FILE}"
DATA_DIR="${DATA_DIR:-$HOME/agente-data}"

cd "$APP_DIR"
git fetch origin main
git checkout --detach "$SHA"
CURTO="$(git rev-parse --short=7 HEAD)"

# SQLite (chamados.db, github.db) precisam sobreviver ao recriar o container.
# Primeira vez: copia /data do container atual, se existir, antes de removê-lo.
if [ ! -d "$DATA_DIR" ]; then
  mkdir -p "$DATA_DIR"
  if docker container inspect "$CONTAINER" >/dev/null 2>&1; then
    docker cp "$CONTAINER:/data/." "$DATA_DIR/" || echo "aviso: sem /data no container atual"
  fi
fi

docker build -t "$CONTAINER:$CURTO" -t "$CONTAINER:latest" --label "sha=$CURTO" .

docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
docker run -d --name "$CONTAINER" --restart unless-stopped \
  --env-file "$ENV_FILE" \
  -p 127.0.0.1:8080:8080 \
  -v "$DATA_DIR:/data" \
  "$CONTAINER:$CURTO"

sleep 15
if [ "$(docker inspect -f '{{.State.Running}}' "$CONTAINER")" != "true" ]; then
  docker logs --tail 50 "$CONTAINER" || true
  echo "ERRO: container não ficou de pé" >&2
  exit 1
fi

# Mantém só as 3 imagens mais recentes (rollback rápido); latest nunca é removida.
docker images "$CONTAINER" --format '{{.Tag}}' | grep -vx latest | tail -n +4 \
  | xargs -r -I{} docker rmi "$CONTAINER:{}" || true

echo "Deploy ok: $CONTAINER:$CURTO"
