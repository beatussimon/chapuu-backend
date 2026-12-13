#!/usr/bin/env bash
# Invoked from the server's GitHub checkout. Standard input is a gzipped Docker archive.
set -Eeuo pipefail
umask 077
cd /home/ubuntu/chapuu/chapuu-backend/deploy
export BACKEND_REV="$1" WEB_REV="$2"
printf '%s\n' "$1" | grep -Eq '^[0-9a-f]{40}$'
printf '%s\n' "$2" | grep -Eq '^[0-9a-f]{40}$'
printf '%s\n' "$3" | grep -Eq '^[0-9a-f]{64}$'
exec 9>"$HOME/.chapuu-deploy.lock"
flock -n 9
test -s .env
sudo -n test -s traefik/letsencrypt/acme.json
test "$(stat -c %a traefik/letsencrypt/acme.json)" = 600
verify_checkout() {
    test "$(git -C "$1" rev-parse HEAD)" = "$2"
    test "$(git -C "$1" branch --show-current)" = master
    local changes
    changes=$(git -C "$1" status --porcelain --untracked-files=all)
    test -z "$changes"
}
verify_checkout .. "$1"
verify_checkout ../../chapuu-web-frontend "$2"
dk() { sudo -n docker "$@"; }
# sudo filters exported variables on this host. Pass only the validated revisions.
dc() { sudo -n BACKEND_REV="$BACKEND_REV" WEB_REV="$WEB_REV" docker compose -p deploy -f docker-compose.prod.yml "$@"; }
dc config --quiet
test "$(df -Pk "$HOME" | awk 'NR==2 {print $4}')" -gt 4194304
bundle=$(mktemp "$HOME/.chapuu-images.XXXXXXXX")
trap 'rm -f -- "$bundle"' EXIT
cat >"$bundle"
printf '%s  %s\n' "$3" "$bundle" | sha256sum -c -
dk load -i "$bundle"
for tag in "chapuu-backend:$1" "chapuu-web:$2"; do
    test "$(dk image inspect --format '{{.Os}}/{{.Architecture}}' "$tag")" = linux/amd64
    test "$(dk image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$tag")" = "$(cut -d: -f2 <<<"$tag")"
done
# All service images, including infrastructure, must already exist on this host.
dc config --images | while read -r image; do dk image inspect "$image" >/dev/null; done
backup="$HOME/chapuu-backups/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$backup"
chmod 700 "$backup"
test -n "$(dc ps -q db)"
dc exec -T db sh -ec 'pg_dump -Fc --no-owner -U "$POSTGRES_USER" "$POSTGRES_DB"' >"$backup/database.dump"
test -s "$backup/database.dump"
dc exec -T db pg_restore --list <"$backup/database.dump" >/dev/null
dc exec -T backend tar -C /app -cf - media | gzip -1 >"$backup/media.tar.gz"
tar -tzf "$backup/media.tar.gz" >/dev/null
sudo -n tar -czf - .env traefik/letsencrypt >"$backup/runtime.tar.gz"
tar -tzf "$backup/runtime.tar.gz" >/dev/null
for service in backend frontend; do
    id=$(dc ps -q "$service")
    test -n "$id"
    dk inspect --format '{{.Image}}' "$id" >"$backup/$service.image"
    dk tag "$(cat "$backup/$service.image")" "chapuu-restore-$service:$(basename "$backup")"
done
if test -s "$HOME/.chapuu-current"; then cp "$HOME/.chapuu-current" "$backup/previous"; fi
printf 'Recovery files ready in %s\n' "$backup"
verify_checkout .. "$1"
verify_checkout ../../chapuu-web-frontend "$2"
# Do not restart old workers while the backend entrypoint owns migrations.
dc stop celery_beat celery_worker
dc up -d --no-build --pull never --wait --wait-timeout 240 db redis cache backend
dc exec -T backend python manage.py migrate --check
# Compose 2.40 can fail --wait for Celery because its inherited HTTP
# healthcheck is explicitly disabled. Check both processes directly.
dc up -d --no-build --pull never --wait --wait-timeout 150 db redis cache backend frontend nginx_static traefik
dc up -d --no-build --pull never --no-deps celery_worker celery_beat
dc exec -T backend python manage.py check --deploy --fail-level WARNING
dc exec -T backend curl -fsS --max-time 10 http://localhost:8000/api/health/ >/dev/null
curl --resolve chapuu.com:443:127.0.0.1 --fail --silent --show-error --max-time 15 --retry 3 https://chapuu.com/api/health/ | grep -Eq '"status":[ ]*"ok"'
curl --resolve chapuu.com:443:127.0.0.1 --fail --silent --show-error --max-time 15 https://chapuu.com/ >/dev/null
curl --resolve www.chapuu.com:443:127.0.0.1 --fail --silent --show-error --max-time 15 https://www.chapuu.com/api/health/ >/dev/null
workers_ready() {
    dc exec -T celery_beat sh -ec 'test -w /celerybeat && test -s /celerybeat/celerybeat-schedule' &&
    dc exec -T celery_worker celery -A config inspect ping --timeout=8 | grep pong >/dev/null
}
for attempt in {1..6}; do
    if workers_ready; then break; fi
    if [ "$attempt" = 6 ]; then
        echo "Celery readiness check failed" >&2
        exit 1
    fi
    sleep 3
done
printf 'BACKEND_REV=%s\nWEB_REV=%s\n' "$1" "$2" >"$HOME/.chapuu-current.next"
mv "$HOME/.chapuu-current.next" "$HOME/.chapuu-current"
dc ps

