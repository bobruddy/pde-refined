#!/bin/sh
# Run refine, personnel, check, and the smoke test inside a pde-refined
# container on docker09. Warm caches skip Excel; new PDE files are downloaded.
# Usage: scripts/refresh.sh <preview|uat|prod>
set -eu
env_name=${1:?usage: scripts/refresh.sh <preview|uat|prod>}
case "$env_name" in
  preview) name=pde-refined-preview ;;
  uat) name=pde-refined ;;
  prod) name=pde-refined-prod ;;
  *) echo "error: environment must be preview, uat, or prod" >&2; exit 1 ;;
esac

ssh docker09 sh -s "$name" <<'EOF2'
set -eu
name=$1
ready=0
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
  if docker exec "$name" python -c "import pa_edu.refine"; then
    ready=1
    break
  fi
  sleep 2
done
test "$ready" = 1
docker exec "$name" python -m pa_edu.refine
docker exec "$name" python -m pa_edu.personnel
docker exec "$name" python -m pa_edu.check
docker exec "$name" python -m pa_edu.smoke
EOF2
echo "${env_name} refresh finished"
