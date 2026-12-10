#!/bin/sh
# Start or replace a pde-refined data container on docker09.
# Usage: scripts/docker09-refined.sh <preview|uat|prod> <tag>
#
#   preview  any branch other than main      pde-refined-preview  :8093
#   uat      main                            pde-refined          :8092
#   prod     Jenkins job pde-refined-install pde-refined-prod     :8094
#
# <tag> is a 40-character git sha: image 192.168.150.59:443/pde-refined:<sha>.
# For prod it can also be:
#   uat      the image the UAT container is running now
#   latest   192.168.150.59:443/pde-refined:latest
#   current  deploy nothing; check the production container is running
#
# Each environment has its own NFS directory under
#   blackhole:/mnt/tank04/pde_data/pde-refined/<preview|uat|prod>
# mounted at /var/pde. That tree is a subdirectory of the website's share, but
# the website's pde-data container never reads it, and nothing here writes
# outside pde-refined/. If pde-refined/ is missing the mount fails and the
# deploy stops. There is no fallback to the website's data directory.
#
# The container serves parquet, status, and /pde.duckdb on its own port.
# PDE_PARQUET_URL is the public refined URL for that port. Set PDE_PUBLIC_BASE
# (default http://192.168.10.116) to move it, for example when production
# runs on another host.
set -eu

env_name=${1:?usage: scripts/docker09-refined.sh <preview|uat|prod> <tag>}
tag=${2:?usage: scripts/docker09-refined.sh <preview|uat|prod> <tag>}
registry_repo=192.168.150.59:443/pde-refined
nfs_host=blackhole
nfs_root=/mnt/tank04/pde_data/pde-refined
public_base=${PDE_PUBLIC_BASE:-http://192.168.10.116}

case "$env_name" in
  preview) name=pde-refined-preview; port=8093 ;;
  uat) name=pde-refined; port=8092 ;;
  prod) name=pde-refined-prod; port=8094 ;;
  *) echo "error: environment must be preview, uat, or prod" >&2; exit 1 ;;
esac
uat_name=pde-refined
volume=pde-refined-${env_name}-data
parquet_url="${public_base}:${port}/refined"

if [ "$env_name" = prod ] && [ "$tag" = current ]; then
  ssh docker09 sh -s "$name" <<'EOF2'
set -eu
name=$1
if [ "$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null)" != true ]; then
  echo "error: ${name} is not running; install a tag first" >&2
  exit 1
fi
docker inspect -f '{{.Config.Image}}' "$name"
EOF2
  echo "PRODUCTION left as is on docker09:${port}"
  exit 0
fi

case "$tag" in
  uat)
    [ "$env_name" = prod ] || { echo "error: tag uat is for prod only" >&2; exit 1; }
    image=$(ssh docker09 docker inspect -f '{{.Config.Image}}' "$uat_name") || image=
    if [ -z "$image" ]; then
      echo "error: UAT container ${uat_name} not found on docker09; deploy main first" >&2
      exit 1
    fi
    echo "resolving tag=uat -> ${image}"
    ;;
  latest)
    [ "$env_name" = prod ] || { echo "error: tag latest is for prod only" >&2; exit 1; }
    image="${registry_repo}:latest"
    ;;
  *)
    echo "$tag" | grep -Eq '^[0-9a-f]{40}$' || {
      echo "error: tag must be a 40-character git sha (prod also takes uat, latest, current)" >&2
      exit 1
    }
    image="${registry_repo}:${tag}"
    ;;
esac

ssh docker09 sh -s "$image" "$name" "$port" "$env_name" "$volume" "$nfs_host" "$nfs_root" "$parquet_url" <<'EOF2'
set -eu
image=$1
name=$2
port=$3
env_name=$4
volume=$5
nfs_host=$6
nfs_root=$7
parquet_url=$8
repo=${image%:*}

# docker09's root is a 64G dataset. Drop images no container uses.
docker images "$repo" --format '{{.ID}}' | sort -u | while read -r id; do
  if [ -z "$(docker ps -aq --filter ancestor="$id")" ]; then
    docker rmi "$id" >/dev/null 2>&1 || true
  fi
done
docker pull "$image"

# The parent volume is pde-refined/ itself. It makes the environment
# directory, and fails if pde-refined/ is not on the share.
if ! docker volume inspect pde-refined-root >/dev/null 2>&1; then
  docker volume create --driver local \
    --opt type=nfs \
    --opt "o=addr=${nfs_host},rw,nolock" \
    --opt "device=:${nfs_root}" \
    pde-refined-root >/dev/null
fi
docker run --rm -v pde-refined-root:/v alpine:3.20 mkdir -p "/v/${env_name}"
if ! docker volume inspect "$volume" >/dev/null 2>&1; then
  docker volume create --driver local \
    --opt type=nfs \
    --opt "o=addr=${nfs_host},rw,nolock" \
    --opt "device=:${nfs_root}/${env_name}" \
    "$volume" >/dev/null
fi

if docker inspect "$name" >/dev/null 2>&1; then
  docker rm -f "$name" >/dev/null
fi
# The bridge has no IPv6 route. www.pa.gov publishes an AAAA record, and
# a connect to it returns ENETUNREACH. Keep the download on IPv4.
docker run -d --name "$name" --restart unless-stopped \
  --sysctl net.ipv6.conf.all.disable_ipv6=1 \
  -p "${port}:${port}" \
  -e PDE_ROOT=/app \
  -e PDE_DATA=/var/pde \
  -e PDE_DATA_PORT="$port" \
  -e PDE_PARQUET_URL="$parquet_url" \
  -v "${volume}:/var/pde" \
  "$image" >/dev/null

i=0
while [ "$i" -lt 30 ]; do
  if docker exec "$name" python -c \
    "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${port}/').read()" \
    >/dev/null 2>&1; then
    echo "serving: http://127.0.0.1:${port}/"
    docker inspect -f '{{.Config.Image}}' "$name"
    exit 0
  fi
  i=$((i + 1))
  sleep 2
done
echo "error: ${name} did not answer on ${port}" >&2
docker logs "$name" --tail 40 >&2 || true
exit 1
EOF2
echo "${env_name} deployed ${image} on docker09:${port}  nfs=${nfs_host}:${nfs_root}/${env_name} -> /var/pde"
