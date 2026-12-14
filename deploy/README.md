# Chapuu release and recovery

Run the commands from the **local Ubuntu workstation** with Python 3.10+, Docker Engine, Compose V2, Node 22 and a working SSH agent. Keep the two repositories next to each other. The backend contains the release driver for both.

The local client directory and GitHub repository are both named `chapuu-clients`. The existing Lightsail checkout remains at `chapuu-web-frontend` for compatibility with its `pull.sh` launcher. Verify its Git remote before the next release.

## Standard production release

The legacy certificate transition is complete. Use local Ubuntu with the backend and frontend next to one another. Keep the Docker engine on the local Unix socket. Select Node 22 and use an SSH agent unlocked in the owner's private terminal. Never paste a passphrase in chat. Report the revision pair in the release summary, including any other features already committed on master.

From the backend root, run these commands in order. Stop on any failure.

```bash
set -euo pipefail
git status --short --branch
git -C ../chapuu-clients status --short --branch
python3 deploy/release.py doctor
python3 deploy/release.py ship
```

- `doctor` verifies clean master branches, GitHub push access with dry runs, the local Docker endpoint and the current Lightsail repositories, fast-forward ancestry, architecture, disk space, certificate and launcher. It changes no services.
- `ship` performs a full release. It repeats the preflight, runs the release tests, exports clean Git snapshots, builds the current client workspaces, discovers web tests, builds tagged Linux amd64 images locally, checks nginx and SQLite, and runs `capacity`. It then verifies a fresh encrypted off-host backup, publishes both tested revisions to GitHub, checks the remote tips, runs the server's existing pull launcher, transfers only the compressed Docker images, activates without building or pulling images, and verifies both public hosts and the WebSocket endpoint.
- `capacity` is a standalone local rehearsal. It requires eight available logical CPUs with indices 0 through 7, local PostgreSQL 16 Alpine, Redis 7 Alpine and Traefik v2.11 images, and Playwright with Chromium. The script creates its own TLS certificate, isolated Docker network, synthetic PostgreSQL, Redis services and synthetic receipt. It checks PostgreSQL tests and race cases, three 100-order bursts, three 200-order bursts and a 30-minute sustained run. It stops when Windows free space drops below 1.5 GiB. Keep the workstation awake. Never point the generator at production.
- Install the local browser test tools once if needed. Use `npm install --prefix "$HOME/.local/share/chapuu-tests" --no-save playwright@1.61.0` and `"$HOME/.local/share/chapuu-tests/node_modules/.bin/playwright" install chromium`. In each release shell set `export NODE_PATH="$HOME/.local/share/chapuu-tests/node_modules"` if Playwright is installed there.
- The encrypted database, media and runtime archives and checksums stay in `~/chapuu-backups`. The matching recovery key stays separately in `~/.config/chapuu-recovery`. Preserve both locations. Restore testing uses network-isolated disposable PostgreSQL and memory-backed storage. A larger database or media archive may require increasing the isolated restore volume limits. Never skip a failed restore.
- A successful web deployment does not publish an installable iOS or Android app. New native dependencies require a separate binary build and distribution.
- After activation, confirm the live revisions and check the running container labels, health, background jobs, memory, restarts, DB locks and Redis evictions. Use the isolated checkout results for order and receipt verification. Never submit a synthetic production transaction. If public checks fail after activation, inspect the live pair before retrying. Do not blindly re-run the release.

## HTTPS policy

All Chapuu subdomains must support HTTPS before activation. Traefik reads only
the policies directory. Keep its HSTS settings and the production Django
environment in sync. Both send a one-hour policy with includeSubDomains and
the preload directive. This short rollout does not enroll the site in any
browser preload list. Do not submit the domain or increase the duration
without a separate decision after monitoring HTTPS across all subdomains.
The local release check starts the built nginx image without external networking and
requires both /logo.png and /favicon.png to return HTTP 200, image/png and the
packaged PNG bytes. Release smoke checks verify both PNGs on each public hostname
and one HSTS policy per HTTPS response, including static files and protected media. Never mount the certificate store as a policy directory.

Production uses JSON for REST responses and disables both automatic route
directories. Local debug mode retains the browsable API. Keep authorization
checks on the individual resources independent of this presentation setting.

## Individual operations

| Local command from chapuu-backend | Effect |
| --- | --- |
| `python3 deploy/release.py check` | Check clean master branches, build the client workspaces, run web tests, build both Linux amd64 images locally from the exact commits and run backend and nginx checks. |
| `python3 deploy/release.py push` | Repeat the checks, dry-run both Git pushes, push both master revisions, then verify the GitHub tips. |
| `python3 deploy/release.py deploy` | Use only after separately verifying capacity for the same application code. Repeat the build, rehearse recovery, push, run the server's existing pull.sh, verify both checked-out commits, stream a compressed image bundle over SSH and run the checked-in activation script. |

Use `CHAPUU_HOST` or the private sibling file `.chapuu-host` in the local workspace. Keep SSH host verification enabled. Never put a key, passphrase, certificate, receipt, private host, database dump or production environment file in Git, logs, or the build context. Rotate any exposed credentials outside Git. Removing a tracked file does not remove older commits.

## First release prerequisites

1. Reconcile production drift before the first pull. Preserve the live settings and infinite-scroll changes in a private backup on the server, compare their intent with the local revision and incorporate any required behavior locally. Resolve the difference through the authorized release process. The pipeline stops on a dirty checkout, a tracked ACME path, or a missing or empty certificate file. The local deploy command requires a loaded SSH agent before publishing. Never force a pull, reset a branch, stash a private certificate in Git, or copy local source.
2. The live ACME file was tracked as an empty placeholder. Preserve the populated file outside the checkout with restricted permissions and a verified backup before the transition to untracked state. Keep the running proxy's storage intact. The new Compose expects the existing runtime directory and file mode 0600. Do not proceed if the live certificate cannot be preserved safely.
3. Verify a restorable off-host backup and rehearse the database migrations on isolated PostgreSQL. Check the machine architecture, actual free space for the images, backups and temporary files, and existing Compose project name `deploy`. Confirm the existing infrastructure images are available locally on the server. Production never pulls or builds images. Keep configuration in the server's protected deployment .env. Confirm SECRET_KEY, hostnames, database credentials, SSL, media permissions and Redis destinations before rollout.
4. Use a maintenance window. Ensure no scheduled jobs are running during the schema change and verify a way to restore the previous image pair. Keep the old deployment active until preflight checks and image validation finish. Push first, then pull from GitHub using the server launcher. A partial push requires reconciliation of both master tips before activation.
5. During activation the server verifies the compressed image hash, revision labels and CPU architecture. It backs up PostgreSQL, media and runtime state locally, tags the prior images for recovery, pauses background workers and starts the new stack with `--no-build --pull never`. Only the backend entrypoint migrates. Wait for web and storage services before starting Celery separately. Verify the worker ping and the scheduler file directly because Celery disables the inherited HTTP health check. A failed activation can leave workers stopped. Inspect the failing service before resuming. Do not run another migration process in parallel.
6. Check both hostnames externally after the on-host TLS checks. Include the apex and www names in ALLOWED_HOSTS. Require HTTPS and secure session and CSRF cookies. The internal health probe uses plain HTTP at /api/health/ only. Traefik redirects all public HTTP traffic. Check HTTPS, the health endpoint, logins, permissioned receipt views, checkout confirmation, inventory, kitchen WebSockets, queue processing and scheduled jobs. Check PostgreSQL sessions and lock waits, Redis memory and eviction counts, 429/503 rates, worker restarts, CPU credits, available memory and swap activity. The server records the verified revision pair in ~/.chapuu-current. Export those two variables before subsequent Compose commands. Never print a fully interpolated Compose configuration.

### One-time migration of the legacy certificate

Only after the encrypted off-host restore rehearsal, capacity checks, maintenance approval and drift review have passed, use `python3 deploy/release.py deploy --migrate-acme` for the original legacy pair. Review and back up the three untracked YAML files and both source changes first. Only the populated certificate may still differ from the legacy checkout. After a renewal, retain the earlier backup outside the active drift directory and verify a new snapshot of all six files before moving the mount. Keep the verified six-file drift backup in its original protected location.

The driver verifies the empty Git placeholder, live bind mount, drift checksums and exact baseline revisions. It restricts the runtime file to mode 0600, then renames the mounted directory within the same filesystem. Traefik keeps its original directory inode. Git restores only the empty placeholder before the existing pull launcher runs. The driver returns the mounted directory to its original path on success or ordinary failure and checks file identity, ownership and contents before activation. Never restart the proxy during this transition. In the event of an abrupt host shutdown, locate the protected runtime directory under the operator home, verify its checksum and confirm the mount path before restarting anything. Stop on partial pulls and reconcile the revision pair. Subsequent releases use the ordinary deploy command.

## Recovery

- Before services change, leave running containers in place on a failed check. Preserve the archive and deployment logs privately for investigation.
- Backups under ~/chapuu-backups are local recovery copies. Verify encrypted off-host copies and retention separately. The script checks the database archive catalog and tar readability. A restore rehearsal is still necessary.
- After a release failure, prevent new writes if consistency is uncertain. Use the backup timestamp to identify the prior backend and frontend image IDs and restore tags. Check schema compatibility before starting the prior images. Prefer a tested forward fix. For a code rollback, revert locally on master, test, rebuild locally, push and deploy through the same process. Do not reset production Git or restore a database over live orders. Rehearse any required data recovery in a separate database and reconcile intervening writes first.

## Capacity gate

The initial 2-vCPU configuration uses two Uvicorn workers with two active checkouts and one other active HTTP request per worker and a 24-second maximum queue wait, one Celery process, separate Redis cache memory and a four-connection Psycopg pool per web worker. The pool releases each connection at request completion. With one to three slots per worker, Django spools request bodies larger than 1 MiB to disk. Other configurations retain a 128 KiB threshold. The API caps each new receipt at 300,000 bytes. Existing receipts stay unchanged. These are tuning starting points. Verify with PostgreSQL and Redis on isolated staging before promising capacity. WebSockets and health probes do not consume checkout slots. Test through Traefik with TLS. Traefik retires idle backend connections after two seconds, before Uvicorn closes them at 15 seconds. The proxy reserves a separate burst allowance for checkout and order confirmation on shared networks. The application still authenticates each customer and validates the idempotency key.

Run the load generator separately from the server CPU allocation. For a two-CPU trial, share those same two CPUs across the application, proxy, PostgreSQL and both Redis services. Use synthetic customers and receipts, with live payments and notifications disabled. Submit synchronized batches of 10, 25, 50, 75 and 100 customer orders. Compare multiple stores, one store, one popular product, shared Wi-Fi and retries with identical checkout IDs. Run three 100-customer bursts, then three 200-customer bursts, followed by a sustained 30-minute trial at 100 orders per minute. Use the synthetic 100–200 KB photo or screenshot created by the actual browser compressor. Test the exact 300,000-byte limit separately. Measure the full HTTPS submission through order confirmation. Check every order, payment and stock change, including out-of-stock responses. Require zero duplicates or lost orders. Each 100-customer burst must return 100 confirmations on stocked carts, with p95 within six seconds, p99 below ten seconds, no unexpected rejections or restarts, and recovery within two minutes. Each 200-customer burst must confirm all 200 orders with p95 at most 6.5 seconds and p99 below ten seconds. Keep the six-second p95 limit for smaller batches and the sustained run. Stop when pressure or data inconsistencies appear. Never generate this traffic on production.

### Resource budget for the current Lightsail instance

These settings are release candidates. Validate peak usage and CPU credits with the actual proxy, Redis and images before relying on them.

| Service | Memory limit in MiB | Scheduling and data limits |
| --- | ---: | --- |
| Django | 512 | Two web workers. Each has four database connections at most, including capacity for health and background access. Limit active requests before they open database sessions. |
| PostgreSQL | Soft reservation of 256 | 60 connections, 96 MiB shared buffers, 2 MiB work memory per operation. No hard cap on the database. |
| Celery worker | 288 | One child, prefetch one, recycle at 80 jobs or about 142 MiB after a task. |
| Celery beat | 144 | One scheduler. Check the schedule file and monitor overdue jobs. |
| Redis broker and Channels | 144 | 64 MiB key budget, persistence and no eviction. Alert on rejected writes and growth in queued tasks. |
| Disposable Redis cache | 64 | 32 MiB key budget, LRU eviction, no persistence. |
| Traefik and two nginx containers | 320 total | Allow 256 MiB for Traefik, including TLS socket buffers, with a 64 MiB Go memory target. Prioritize API and database CPU time over optional background work when the host is busy. |

Non-database container ceilings total 1,472 MiB. If all reach their ceilings, 433 MiB of the sampled 1,905 MiB remains for PostgreSQL, the kernel, Docker and other host processes. The PostgreSQL reservation is a soft target. These limits cannot guarantee protection against memory exhaustion. Check the peak during backup, restart, migration, image upload, large receipts, Redis persistence and simultaneous orders. Use one local build at a time. Keep the prior image pair for recovery and monitor backup retention and free space.

The web checkout requests only the new order ID and loads details once on confirmation. Duplicate submissions with the same request ID and data return the original order. Preserve the request ID after a network timeout. A busy response calls for a delayed retry with the same request ID. The 24-second queue ceiling leaves a narrow margin before the web client's 30-second timeout. Keep checking latency from the customer device, including uploads. Never increase queue duration just to reach a success count.

