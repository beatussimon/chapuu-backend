#!/usr/bin/env bash
# Local only. Called with the verified backend tag after image tests.
set -euo pipefail
umask 077
unset PYTHONOPTIMIZE
cd "$(dirname "$0")/../.."
[[ ! -e /home/ubuntu/chapuu && -z ${SSH_CONNECTION:-} ]]
[[ $1 =~ ^chapuu-backend:[a-f0-9]{40}$ ]]
img=$1
host=${CHAPUU_HOST:-$(tr -d '[:space:]' < .chapuu-host)}
[[ $host =~ ^[a-zA-Z0-9.-]+$ ]]
[[ $(docker context inspect --format '{{.Endpoints.docker.Host}}') == unix://* ]]
[[ -z ${DOCKER_HOST:-} || $DOCKER_HOST == unix://* ]]
docker image inspect "$img" >/dev/null
install -d -m 700 "$HOME/chapuu-backups" "$HOME/.config/chapuu-recovery"
d=$(mktemp -d "$HOME/chapuu-backups/lightsail-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
key="$HOME/.config/chapuu-recovery/${d##*/}.key"
test ! -e "$key"
openssl rand -hex 32 > "$key"
chmod 600 "$key"
echo "Backup location $d"
GNUPGHOME=$(mktemp -d)
export GNUPGHOME
cleanup() {
  gpgconf --kill gpg-agent >/dev/null 2>&1 || true
  if [[ -n ${restore_started:-} ]]; then docker stop --timeout 8 "$db" >/dev/null; fi
  rmdir "$GNUPGHOME" 2>/dev/null || true
}
trap cleanup EXIT
gpg_args=(--no-options --batch --quiet --pinentry-mode loopback --no-symkey-cache --passphrase-file "$key")
save() {
  local name=$1 command=$2
  ssh -i "$HOME/.ssh/LightsailDefaultKey-ap-south-1-chapuu.pem" -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o BatchMode=yes -o ConnectTimeout=12 "ubuntu@$host" "$command" | gpg "${gpg_args[@]}" --symmetric --cipher-algo AES256 --output "$d/$name.gpg.part"
  test -s "$d/$name.gpg.part"
  mv "$d/$name.gpg.part" "$d/$name.gpg"
}
save database.dump 'sudo -n docker exec deploy-db-1 sh -ec '\''exec pg_dump -Fc --no-owner --no-privileges --lock-wait-timeout=4s -U "$POSTGRES_USER" "$POSTGRES_DB"'\'''
save media.tar 'sudo -n docker exec deploy-backend-1 tar -C /app -cf - media'
save runtime.tar 'cd /home/ubuntu/chapuu/chapuu-backend/deploy && sudo -n tar -cf - .env traefik/letsencrypt'
cd "$d"
sha256sum *.gpg > SHA256SUMS
sha256sum -c SHA256SUMS
for f in media runtime; do
 gpg "${gpg_args[@]}" --decrypt "$f.tar.gpg" | python3 -c 'import tarfile,sys,pathlib
n=0
with tarfile.open(fileobj=sys.stdin.buffer,mode="r|") as t:
 for m in t:
  assert not m.name.startswith("/") and ".." not in pathlib.PurePosixPath(m.name).parts
  assert m.isdir() or m.isfile()
  if m.isfile():
   f=t.extractfile(m); assert sum(len(c) for c in iter(lambda:f.read(65536),b""))==m.size
   n+=1
sys.stdin.buffer.read()
assert n>0 or sys.argv[1]=="media"
print("verified archive file count", n)' "$f"
done
gpg "${gpg_args[@]}" --decrypt database.dump.gpg | docker run --network none --rm -i --entrypoint pg_restore postgres:16-alpine --list >/dev/null
echo 'Database archive catalog verified'

db=chapuu-offline-restore-$$
docker run --rm -d --network none --name "$db" --memory 384m --memory-swap 384m --cpus 1 --tmpfs /var/lib/postgresql/data:rw,nosuid,nodev,size=160m --tmpfs /restore:rw,nosuid,nodev,noexec,size=40m -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=restorelab postgres:16-alpine >/dev/null
restore_started=yes
dec() { gpg --no-options --batch --quiet --pinentry-mode loopback --no-symkey-cache --passphrase-file "$key" --decrypt "$1.gpg"; }
sql(){ docker exec "$db" psql -X -v ON_ERROR_STOP=1 -U postgres -d restorelab -Atc "$1"; }
for n in {1..40}; do if docker exec "$db" pg_isready -h 127.0.0.1 -U postgres -d restorelab >/dev/null; then break; fi; sleep 1; done
dec database.dump | docker exec -i "$db" pg_restore --exit-on-error --single-transaction --no-owner --no-privileges -U postgres -d restorelab 2>/dev/null
echo "PostgreSQL restored"
for name in media runtime; do
 docker exec "$db" mkdir "/restore/$name"
 dec "$name.tar" | docker exec -i "$db" tar -xf - -C "/restore/$name"
done
docker exec "$db" sh -ec 'test -s /restore/runtime/.env && test -s /restore/runtime/traefik/letsencrypt/acme.json && test -d /restore/media/media'
echo "Media, deployment environment and certificate restored."
counts='SELECT (SELECT count(*) FROM orders_order), (SELECT count(*) FROM payments_payment), (SELECT count(*) FROM billing_monthlyinvoice), (SELECT count(*) FROM catalog_inventorystock), (SELECT count(*) FROM users_user);'
before=$(sql "$counts")
test -n "$before"
for action in --noinput --check; do
  docker run --rm --network "container:$db" --memory 384m --memory-swap 384m -e DEBUG=True -e DATABASE_URL=postgresql://postgres@127.0.0.1:5432/restorelab --entrypoint python "$img" manage.py migrate "$action" >/dev/null 2>&1 || { echo 'Isolated migration failed'; exit 1; }
done
test "$before" = "$(sql "$counts")"
test "$(sql "SELECT count(*) FROM pg_indexes WHERE tablename='billing_monthlyinvoice' AND indexname IN ('unique_store_commission_week','unique_legacy_statement')")" = 2
echo 'All migrations complete. Order, payment, invoice, stock and user row counts unchanged. Both unique indexes present.'
cat > RECOVERY.md <<EOF
Verified off-host restore and migration rehearsal for $img on $(date -u).
Verify SHA256SUMS before decrypting. Keep the matching key under
~/.config/chapuu-recovery/${d##*/}.key separate from this archive.
Use deploy/backup-verify.sh as the isolated restore reference.
The encrypted database is a PostgreSQL 16 custom dump. The two encrypted
tar archives contain media and runtime data including the production
environment and certificate. Keep all three private. Obtain approval
before restoring over any live data.
EOF
echo "Backup and offline restore verified"
