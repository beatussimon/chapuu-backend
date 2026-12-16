# Chapuu agent instructions

## Release rules

- Read the project Instructions.md and the backend deploy/README.md. Work on local master in each repository. Keep source, migrations and lockfiles together. Commit reviewed changes separately in the repository that owns them.
- Protect production data and credentials. Never print secrets, embed passphrases, stage runtime files, overwrite server changes, wipe volumes or run destructive seeds. Use verified backups and only additive migrations unless explicitly authorized. Leave secret rotation to the owner.
- Run Django tests and migration checks, web tests and the full client workspace build. Build Linux amd64 images exclusively on the local workstation. Use the backend release driver for both projects. Never build on production or publish application images to a registry.
- Push the exact tested master commits to GitHub and verify both tips before the server pulls through its existing pull.sh. Never rsync, scp, stream source or scripts, or edit production source. The only transfer exception is the compressed bundle of locally built Docker images. Verify checksums, labels and commit IDs. Stop on drift or a failed check.
- Require non-interactive SSH with a verified host key and an authorized agent. Check both working trees including untracked files before pulling. Verify Linux amd64 image labels locally and again before activation. Never log request query strings or raw exception text.
- Production Compose uses preloaded images with --no-build and --pull never. The backend entrypoint alone applies migrations. Keep background workers behind backend readiness. Verify HTTPS, order flow, protected receipt access, jobs and WebSockets. Keep recovery records private.
- Test at least 100 simultaneous order submissions (three bursts, p95 within six seconds and p99 below ten seconds, plus a 30-minute sustained trial) through an isolated TLS proxy in isolated staging with PostgreSQL, Redis, realistic receipts and stock reconciliation. Unit tests and synthetic queue timings cannot establish capacity. Never generate load on production.

- Revalidate menu data on each read, including bulk writes. Keep checkout prices, stock, payment destinations and order decisions authoritative in the database. Test sellout, restock and price changes with a warm cache.

## Normal deployment and receipt limits
Read the backend deploy/README.md standard release section first. Run `python3 deploy/release.py doctor` then `python3 deploy/release.py ship` from the backend root on local Ubuntu. Stop on failure. Keep the legacy certificate switch off. The server gets source exclusively through its GitHub pull launcher. Only locally built compressed Docker images travel from the workstation. Never expose secrets or remove runtime data.
All new order, reservation and seller billing receipts are processed on the client. Prefer 100–200 KB, accept smaller clear images, cap at 300,000 bytes. Keep the exact accepted file and preserve existing proofs. Verify text readability and byte integrity with synthetic data in isolated staging. Native app distribution is separate from the website.

## Release verification and handoff

Start by checking both master working trees and reading deploy/README.md. Local clients live in the sibling chapuu-clients repository. The existing production checkout still uses chapuu-web-frontend. Use Node 22 and a local Docker Unix socket. Confirm Playwright can launch Chromium, the SSH agent has an unlocked identity and Windows has room above the 1.5 GiB staging stop threshold. Request an unlock in the owner's own terminal if necessary. Never ask for a passphrase in chat.

The standard ship run includes three 100-order bursts (p95 at most 6 seconds), three 200-order bursts (p95 at most 6.5 seconds), p99 below 10 seconds and the 30-minute sustained trial. Keep these isolated. Verify the encrypted backup and test restore before publication. Do not infer production latency from staging.

Record both commit IDs, release phase and any remaining checks in the private workspace handoff. If activation may have run, compare live Git revisions, container labels and health before retrying. Recheck deploy/smoke.py on both public hosts, including logo.png and favicon.png. If a CDN response differs from the origin, identify the exact URL and seek permission before a purge. Do not purge the entire zone.
