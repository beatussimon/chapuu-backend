#!/usr/bin/env bash
# Internal-only checkout test. The only input is the commit-tagged local image.
set -Eeuo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
cd "$here/../.."
[[ ! -e /home/ubuntu/chapuu && -z ${SSH_CONNECTION:-} ]]
[[ $1 =~ ^chapuu-backend:[0-9a-f]{40}$ ]]
[[ $(docker context inspect --format '{{.Endpoints.docker.Host}}') == unix://* ]]
[[ -z ${DOCKER_HOST:-} || $DOCKER_HOST == unix://* ]]
[[ $(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$1") == "${1#*:}" ]]
if (( $(nproc) < 8 )); then
  echo "Use an 8-thread local workstation for the fixed test CPU allocation."
  exit 1
fi

t=$(mktemp -d)
net="chapuu-capacity-$(openssl rand -hex 6)"
mkdir "$t/edge"
cleanup() {
  # Only containers created on this unique synthetic network.
  for service in load edge api pg cache broker; do
    if docker inspect "$net-$service" >/dev/null 2>&1; then
      docker stop --timeout 6 "$net-$service" >/dev/null || true
    fi
  done
  docker network rm "$net" >/dev/null || true
  python3 -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$t"
}
docker network create --internal "$net" >/dev/null
trap cleanup EXIT
[[ $(docker network inspect "$net" --format '{{.Internal}}') == true ]]

# No production settings, customer files, external URLs or host ports.
pass=$(openssl rand -hex 24)
echo "POSTGRES_PASSWORD=$pass" >"$t/pg"
cat >"$t/env" <<EOF
DATABASE_URL=postgresql://postgres:$pass@pg:5432/shop
DEBUG=False
SECRET_KEY=$(openssl rand -hex 40)
ALLOWED_HOSTS=localhost,edge.test
REDIS_URL=redis://broker:6379/0
REDIS_CACHE_URL=redis://cache:6379/1
CELERY_BROKER_URL=redis://broker:6379/2
HTTP_SLOTS=3
HTTP_WAIT_SECONDS=24
MALLOC_ARENA_MAX=2
DB_POOL_SIZE=4
EOF
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=edge.test \
  -addext subjectAltName=DNS:edge.test -keyout "$t/edge/test.key" -out "$t/edge/test.pem" 2>/dev/null
cp "$here/traefik/policies/dynamic.yml" "$t/edge/policy.yml"
cp "$here/staging-routing.yml" "$t/edge/routing.yml"
(cd chapuu-clients && node scripts/test-receipts.cjs "$t")
img=$1

docker run --rm -d --cpuset-cpus 0,2 --network "$net" \
      --network-alias pg \
      --name "$net-pg" \
      --env-file "$t/pg" -e POSTGRES_DB=shop \
      --memory 350m postgres:16-alpine \
      -c shared_buffers=96MB -c max_connections=60 -c work_mem=2MB
docker run --rm -d --cpuset-cpus 0,2 --network "$net" \
      --network-alias broker \
      --name "$net-broker" \
      --memory 144m redis:7-alpine redis-server --save 60 1 \
      --appendonly yes --appendfsync everysec \
      --maxmemory 64mb --maxmemory-policy noeviction
docker run --rm -d --cpuset-cpus 0,2 --network "$net" \
      --network-alias cache \
      --name "$net-cache" \
      --memory 64m redis:7-alpine redis-server --save "" \
      --appendonly no \
      --maxmemory 32mb --maxmemory-policy allkeys-lru
for i in {1..30}; do docker exec "$net-pg" pg_isready -U postgres -h 127.0.0.1 -d shop >/dev/null && break; sleep 1; done
docker run --rm --network "$net" \
      --env-file "$t/env" \
      --entrypoint python "$img" manage.py migrate --noinput >"$t/mig" 2>&1 || { tail -4 "$t/mig" | cut -c1-120; exit 1; }
echo migrated

docker run --rm --network "$net" --env-file "$t/env" -e DEBUG=True -e DB_POOL_SIZE=0 \
  -e SECURE_SSL_REDIRECT=False --entrypoint python "$img" manage.py test --noinput

run_trial() (
  set -euo pipefail
  id="$net-api"
  finish() {
      docker logs "$net-edge" >"$t/tls-idle.log" 2>&1 || true
      docker exec "$net-edge" cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events || true
      docker inspect "$net-edge" --format "oom {{.State.OOMKilled}}" || true
      docker stop --timeout 4 "$net-edge" >/dev/null || true
      docker exec "$id" cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events /sys/fs/cgroup/cpu.stat || true
      docker logs "$id" > "$t/api100.log" 2>&1 || true
      docker stop --timeout 6 "$id" >/dev/null || true
      # A stopped --rm container can retain its volume until Docker finishes removal.
      # Never force detachment or reuse receipts from an earlier trial.
      for attempt in {1..20}; do
          if docker volume rm "$id-files" >/dev/null 2>&1; then return 0; fi
          sleep 0.5
      done
      docker volume rm "$id-files" >/dev/null
  }
  space_guard() {
      while docker inspect "$id" >/dev/null 2>&1; do
          avail=$(df -Pm "$disk" | awk 'END {print $4}')
          if test "$avail" -lt 1536; then
              echo "Host safety limit reached. Stopping synthetic load generator."
              docker stop --timeout 5 "$net-load" >/dev/null 2>&1 || true
              break
          fi
          sleep 8
      done
  }
  disk=/
  [[ ! -d /mnt/c ]] || disk=/mnt/c
  docker volume create "$id-files" >/dev/null
  trap finish EXIT
  docker run --rm -d \
      --name "$net-edge" --network "$net" \
      --network-alias edge.test \
      --cpuset-cpus=0,2 \
      --memory 256m --memory-swap 256m -e GOMAXPROCS=2 -e GOMEMLIMIT=64MiB \
      -v "$t/edge:/check:ro" traefik:v2.11 --entrypoints.websecure.address=:8443 \
      --providers.file.directory=/check --serversTransport.forwardingTimeouts.idleConnTimeout=2s --log.level=WARN
  docker run -d -v "$id-files:/app/media" --rm \
      --name "$id" --network "$net" \
      --network-alias checkout \
      --memory 512m --memory-swap 512m --cpus 2 \
      --cpuset-cpus=0,2 \
      --env-file "$t/env" -e HTTP_SLOTS=3 -e SESSION_COOKIE_SECURE=True -e CSRF_COOKIE_SECURE=True \
      -e SECURE_SSL_REDIRECT=True -e SECURE_HSTS_SECONDS=3600 -e SECURE_HSTS_INCLUDE_SUBDOMAINS=True -e SECURE_HSTS_PRELOAD=True -e SECURE_CONTENT_TYPE_NOSNIFF=True \
      --entrypoint uvicorn "$img" config.asgi:application --host 0.0.0.0 --port 8000 \
      --workers 2 --timeout-keep-alive 15 --no-access-log --log-level warning
  space_guard &
  monitor=$!
  trap 'kill "$monitor" 2>/dev/null || true; finish' EXIT
  for i in {1..45}; do if docker exec "$id" curl -fsS -o /dev/null -H 'X-Forwarded-Proto: https' http://localhost:8000/api/health/ 2>/dev/null; then break; fi; sleep 1; done
  docker run --rm --network "$net" \
      --cpuset-cpus=6,7 \
      --memory 950m \
      --env-file "$t/env" \
      -v "$t/receipt.jpg:/receipt.jpg:ro" \
      -v "$t/edge/test.pem:/proof.pem:ro" -v "$id-files:/proofs:ro" -v "$here/staging_orders.py:/app/bench.py:ro" \
      --name "$net-load" \
      --entrypoint python "$img" bench.py "$1"
)
run_trial race
run_trial 10,25,50,75,100,100,100,200,200,200
run_trial soak
echo "Capacity passed for $img"
