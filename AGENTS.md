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
