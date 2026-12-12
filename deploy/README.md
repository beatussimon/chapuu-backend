# Chapuu release and recovery

Run the commands from the **local Ubuntu workstation** with Python 3.10+, Docker Engine, Compose V2, Node 22 and a working SSH agent. Keep the two repositories next to each other. The backend contains the release driver for both.

| Local command from chapuu-backend | Effect |
| --- | --- |
| `python3 deploy/release.py check` | Check clean master branches, build web and mobile, run web tests, build both Linux amd64 images locally from the exact commits and run backend and nginx checks. |
| `python3 deploy/release.py push` | Repeat the checks, dry-run both Git pushes, push both master revisions, then verify the GitHub tips. |
| `python3 deploy/release.py deploy` | Repeat the push workflow, run the server's existing pull.sh, verify both checked-out commits, stream a compressed image bundle over SSH and run the checked-in activation script. |

Use `CHAPUU_HOST` or the private sibling file `.chapuu-host` in the local workspace. Keep SSH host verification enabled. Never put a key, passphrase, certificate, receipt, private host, database dump or production environment file in Git, logs, or the build context. Rotate any exposed credentials outside Git. Removing a tracked file does not remove older commits.

## First release prerequisites

1. Reconcile production drift before the first pull. Preserve the live settings and infinite-scroll changes in a private backup on the server, compare their intent with the local revision and incorporate any required behavior locally. Resolve the difference through the authorized release process. The pipeline deliberately stops on a dirty server checkout. Never force a pull, reset a branch, stash a private certificate in Git, or copy local source.
2. The live ACME file was tracked as an empty placeholder. Preserve the populated file outside the checkout with restricted permissions and a verified backup before the transition to untracked state. Keep the running proxy's storage intact. The new Compose expects the existing runtime directory and file mode 0600. Do not proceed if the live certificate cannot be preserved safely.
3. Verify a restorable off-host backup and rehearse the database migrations on isolated PostgreSQL. Check the machine architecture, actual free space for the images, backups and temporary files, and existing Compose project name `deploy`. Confirm the existing infrastructure images are available locally on the server. Production never pulls or builds images. Keep configuration in the server's protected deployment .env. Confirm SECRET_KEY, hostnames, database credentials, SSL, media permissions and Redis destinations before rollout.
4. Use a maintenance window. Ensure no scheduled jobs are running during the schema change and verify a way to restore the previous image pair. Keep the old deployment active until preflight checks and image validation finish. Push first, then pull from GitHub using the server launcher. A partial push requires reconciliation of both master tips before activation.
5. During activation the server verifies the compressed image hash, revision labels and CPU architecture. It backs up PostgreSQL, media and runtime state locally, tags the prior images for recovery, pauses background workers and starts the new stack with `--no-build --pull never`. Only the backend entrypoint migrates. A failed activation can leave workers stopped. Inspect the failing service before resuming. Do not run another migration process in parallel.
6. Check HTTPS, the health endpoint, logins, permissioned receipt views, checkout confirmation, inventory, kitchen WebSockets, queue processing and scheduled jobs. Check PostgreSQL sessions and lock waits, Redis memory and eviction counts, 429/503 rates, worker restarts, CPU credits, available memory and swap activity. The server records the verified revision pair in ~/.chapuu-current. Export those two variables before subsequent Compose commands. Never print a fully interpolated Compose configuration.

## Recovery

- Before services change, leave running containers in place on a failed check. Preserve the archive and deployment logs privately for investigation.
- Backups under ~/chapuu-backups are local recovery copies. Verify encrypted off-host copies and retention separately. The script checks the database archive catalog and tar readability. A restore rehearsal is still necessary.
- After a release failure, prevent new writes if consistency is uncertain. Use the backup timestamp to identify the prior backend and frontend image IDs and restore tags. Check schema compatibility before starting the prior images. Prefer a tested forward fix. For a code rollback, revert locally on master, test, rebuild locally, push and deploy through the same process. Do not reset production Git or restore a database over live orders. Rehearse any required data recovery in a separate database and reconcile intervening writes first.

## Capacity gate

The initial 2-vCPU configuration uses two Uvicorn workers with ten HTTP slots each, one Celery process, separate Redis cache memory and nonpersistent ASGI database connections. These are tuning starting points. Verify with PostgreSQL and Redis on isolated staging before promising capacity. WebSockets and health probes do not consume checkout slots.

Use synthetic customers and receipts, with live payments and notifications disabled. Submit synchronized batches of 10, 25, 50, 100, 250 and 500 customer orders. Compare multiple stores, one store, one popular product, shared Wi-Fi and retries with identical checkout IDs. Run three 500-customer bursts and a sustained 30-minute trial. Check every order, payment and stock change, including out-of-stock responses. Require zero duplicates or lost orders. Suggested targets are 500 confirmations on stocked carts, p95 below five seconds, p99 below ten seconds, no unexpected rejections or restarts, and recovery within two minutes. Stop when pressure or data inconsistencies appear. Never generate this traffic on production.

