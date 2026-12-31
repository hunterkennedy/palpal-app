<p align="center">
  <img src="palpal-frontend/public/title.png" alt="palpal" width="220" />
</p>

<p align="center">
  Search podcast transcripts. Find the exact moment someone said the thing. Jump right to it on YouTube.
</p>

---

palpal is a self-hosted podcast search engine. Every episode gets discovered, downloaded, transcribed, chunked, and indexed. You type a phrase, you get back the clip — with a link to the timestamp.

The whole stack lives here: database, job queue, search, and frontend. The only thing outside containers is [blurb](https://github.com/hunterkennedy/blurb), a pull-worker that runs on GPU hardware you already have — a gaming PC, a home server, anything with a decent card. Blurb connects outbound to conductor to pick up work; it doesn't need to be reachable from the outside.

Everything that needs your YouTube/Patreon login — discovery and audio download — runs on blurb, using cookies that live only on blurb's own disk. Conductor, which is the one part of the stack reachable from the internet, never sees those credentials. It only ever hands out source URLs and receives back episode metadata and transcripts.

---

## How it works

```
  palpal-conductor          enqueues discover/process jobs, tracks episode state
        │
        │  (pull — blurb connects outbound, claims jobs, posts results back)
        │
  blurb              scrapes YouTube/Patreon sources, downloads audio, transcribes — all locally
        │
        ▼
  palpal-conductor          applies discovery results, chunks the transcript, writes to postgres
        │
        ▼
    postgres                stores everything, full-text search via tsvector
        │
        ▼
  palpal-frontend           search UI, served on your chosen port
```

Everything in the pipeline is automatic once configured. Conductor enqueues a `discover` job per YouTube, Patreon, or RSS/Atom source on a schedule (every 6h) and a `process` job for every newly-discovered episode; blurb polls, claims one job at a time, and does the work — audio never touches conductor's disk.

---

## Prerequisites

- **Podman + a Compose provider** (Docker + Docker Compose works too)
- **[blurb](https://github.com/hunterkennedy/blurb)** running somewhere with a GPU. Blurb connects *outbound* to the worker gateway to claim jobs — no inbound ports or firewall rules needed on the blurb side. Configure blurb with `WEB_URL` pointing at your worker gateway (or its public `/api/worker/*` route) and the same `BLURB_API_KEY` on conductor and blurb. Blurb sends it as the `X-API-Key` header (it already does); the worker gateway does not hold the key and forwards the header to conductor, which verifies it. Your YouTube/Patreon cookies are configured on blurb, not here — see blurb's README.

### Installing Podman

**Arch / CachyOS:** `podman` pulls in a network stack (`netavark`). CachyOS lists it twice (`cachyos-extra-v3` and `extra`); pick either — they are the same version, and the default `cachyos-extra-v3` build is the CachyOS-optimized one. Install with a Compose provider:

```bash
sudo pacman -S podman podman-compose
```

If your `podman compose` uses the Docker Compose provider instead, install `docker-compose` and start the Podman socket for your user:

```bash
systemctl --user enable --now podman.socket
```

**Fedora/RHEL:** `sudo dnf install podman podman-compose`

**Debian/Ubuntu:** `sudo apt install podman podman-compose`

Verify with `podman info`. Everything below uses `podman compose`; substitute `docker compose` if you're on Docker.

---

## First-time setup

```bash
cp .env.example .env
# Edit .env for non-secret settings (ports, URLs, POSTGRES_USER/DB, admin hash
# or bootstrap password). Secret values can be left blank to generate.
scripts/init-secrets.sh
```

`scripts/init-secrets.sh` creates the gitignored `secrets/` directory (mode `0700`) with mode-`0600` secret files, copying usable values from `.env` or generating missing random secrets with `openssl rand -hex 32`. It is safe to rerun: existing non-empty secret files are kept. Admin auth is hash-only: `secrets/admin_password_hash` is copied from `ADMIN_PASSWORD_HASH`, or derived from a bootstrap `ADMIN_PASSWORD` with `node` (scrypt); the plaintext is never written to `secrets/`. Never commit `secrets/` — it is ignored by `.gitignore`. Leave secret bootstrap values blank in `.env` when possible and manage `secrets/` files directly; if you do put bootstrap values in `.env`, clear them after `init-secrets.sh` has populated `secrets/` (see "Secrets rotation and scrubbing").

Compose mounts those files at `/run/secrets/<name>` and passes `*_FILE` environment variables instead of secret values. The conductor/frontend env resolvers prefer `*_FILE` and fall back to the legacy plain env name for backwards compatibility. Both services refuse to start if required secrets (including file-backed ones) are missing, unreadable, empty, too short, or still example placeholders.

| Secret file (`secrets/`) | Bootstrap key in `.env` | What it's for |
|---|---|---|
| `postgres_password` | `POSTGRES_PASSWORD` (generated if blank) | Owner/superuser Postgres password (`POSTGRES_USER`) — used only for initdb and migrations |
| `palpal_app_password` | `PALPAL_APP_PASSWORD` (generated if blank) | Password for the least-privilege runtime role `PALPAL_APP_USER` (default `palpal_app`) |
| `database_url` | derived | Runtime DSN for the app role (never hand-edit; generated from the app credentials) |
| `migration_database_url` | derived | Owner DSN used only by the schema migration runner (generated from `POSTGRES_USER`/`POSTGRES_PASSWORD`) |
| `conductor_admin_key` | `CONDUCTOR_ADMIN_KEY` (generated if blank) | Secret for the conductor admin API (≥16 chars) |
| `blurb_api_key` | `BLURB_API_KEY` (generated if blank) | Shared worker secret used by conductor and blurb (≥16 chars) — set the same value in your blurb config. It is mounted only into conductor (not the frontend or worker gateway); blurb sends it as `X-API-Key`, and the gateway forwards the header for conductor to verify. |
| `jwt_secret` | `JWT_SECRET` (generated if blank) | Secret used to sign admin session cookies (≥32 chars) — rotating it logs everyone out |
| `source_url_encryption_key` | `SOURCE_URL_ENCRYPTION_KEY` (generated if blank) | AES-256-GCM key (32 bytes as 64 hex chars or base64/urlsafe-base64) used to encrypt private feed/source URLs at rest. **Keep it backed up:** losing or changing it without re-encryption makes existing stored URLs unreadable |
| `admin_password_hash` | `ADMIN_PASSWORD_HASH`, else derived from bootstrap `ADMIN_PASSWORD` with node | Scrypt hash of the admin login password (format `scrypt:16384:8:1:<salt>:<hash>`). The frontend never needs the plaintext. Generate with `read -rsp "Admin password: " PW; echo; printf '%s' "$PW" \| npm --prefix palpal-frontend run --silent hash-password`. |

Non-secret configuration stays in `.env`: `POSTGRES_USER`, `POSTGRES_DB`, `PALPAL_APP_USER`, `APP_PORT`, `CONDUCTOR_URL`, `CONDUCTOR_PORT`, `WORKER_GATEWAY_PORT`, `TRUSTED_PROXY_HEADER`, `GHCR_USER`, `IMAGE_TAG`, and `COMPOSE_FILE` (`docker-compose.yml` by default; set `COMPOSE_FILE=docker-compose.prod.yml` for production or pass `-f`).

Optional `init-secrets.sh` flags: `--env-file PATH`, `--secrets-dir DIR`, `--dry-run`, `--help`. It never prints secret values. The obsolete plaintext `secrets/admin_password` fallback is no longer created; if an old file exists it is warned about (and an empty stale file is removed).

> **Container secret permissions / rootless Podman vs Docker:** the compose files map the invoking user to container uid/gid 1001 via `userns_mode: keep-id:uid=1001,gid=1001` on conductor and frontend so mounted mode-`0600` files are readable by their non-root users. That works with rootless Podman (the primary workflow above). Docker does not support Podman's `keep-id` mapping (recent Docker may reject the option); on Docker, remove/override `userns_mode` and either run those services with a uid/gid matching the host secret owner or use a compose override that mounts readable secret copies for the container user. Postgres starts its entrypoint as root only to copy/chown the app-role secret to a postgres-owned file (with `cap_drop: ALL` plus minimal `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETGID`, `SETUID` capabilities) before dropping to the `postgres` user. The worker gateway holds no secret files and runs unprivileged as uid `101` with all capabilities dropped.

---

## Start

```bash
podman compose up -d
# Production (set COMPOSE_FILE=docker-compose.prod.yml in .env, or):
# podman compose -f docker-compose.prod.yml up -d
```

Four services come up:

| Service | What it does | Default port |
|---|---|---|
| `postgres` | Database — conductor applies migrations and seed data automatically on startup | `5432` (localhost only) |
| `palpal-conductor` | Pipeline + worker API | `$CONDUCTOR_PORT` (default `8000`, localhost only) |
| `palpal-worker-gateway` | Worker-only ingress (holds no worker key); forwards client `X-API-Key` to conductor for verification and proxies `/api/worker/*` | `$WORKER_GATEWAY_PORT` (default `8002`, localhost only) |
| `palpal-frontend` | Search UI + admin panel (no worker key; admin auth via hash only) | `$APP_PORT` (default `3001`, localhost only) |

Both compose files (`docker-compose.yml` and `docker-compose.prod.yml`) use the same network topology: a `data` bridge network for `postgres` + `palpal-conductor`, and a `web` bridge network for `palpal-conductor` + `palpal-frontend` + `palpal-worker-gateway`. Only conductor is attached to both, so frontend and gateway can resolve `palpal-conductor` but cannot resolve or connect to Postgres. All published ports bind to `127.0.0.1`; in the prod file Postgres has no host port at all. Only conductor mounts `blurb_api_key`. The worker gateway does not receive the key: it rejects requests without an `X-API-Key` header with `401` and forwards present keys to conductor, which performs the constant-time check. The frontend uses only `ADMIN_PASSWORD_HASH` (`*_FILE` env vars are preferred by its resolvers).

All services run with `no-new-privileges` and explicit memory, CPU, and PID limits (`postgres` 1 GB / 1 CPU / 512 PIDs; `palpal-conductor` and `palpal-frontend` 1 GB / 1 CPU / 256 PIDs; `palpal-worker-gateway` 128 MB / 0.5 CPU / 256 PIDs). Frontend, conductor, and the worker gateway drop all Linux capabilities. The worker gateway uses `nginx-unprivileged` (uid 101), runs with a read-only root filesystem, and has writable tmpfs mounts only for its rendered nginx config, cache, and `/tmp`; it listens on unprivileged port `8080` inside the container. Postgres drops all capabilities except the minimal setup set (`CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETGID`, `SETUID`).

### Container logs

Compose configures Docker's `json-file` driver with `max-size: 10m` and `max-file: 5` (bounded rotation under Docker). Podman ignores the `max-file` option (and Podman's `json-file` driver only bounds a single log file via `max-size`); do not assume five rotated archives exist on Podman. On Podman, use the `journald` log driver (the default on systemd hosts, where `systemd-journald` handles size/rotation according to its own policy) or an external log-rotation policy for `ctr.log`. Verify with `podman info --format '{{.Host.LogDriver}}'`; for example, a compose override can set `logging.driver: journald` per service if you want journald rotation instead of json-file.

Check everything started cleanly:

```bash
podman compose ps
podman logs palpal-conductor
```

### Database roles and migrations

Fresh volumes: `postgres-init/01-app-role.sh` runs once during initdb as the `POSTGRES_USER` owner. It creates/updates `PALPAL_APP_USER` (default `palpal_app`) with `LOGIN`, no `SUPERUSER`/`CREATEDB`/`CREATEROLE`, grants `CONNECT` + schema `USAGE` and `SELECT/INSERT/UPDATE/DELETE` on tables and `USAGE/SELECT` on sequences, and sets `ALTER DEFAULT PRIVILEGES` so tables/sequences created by owner-run migrations automatically grant to the app role.

Existing volumes (or changing the app password/role): run

```bash
scripts/init-db-roles.sh
```

This is idempotent and never prints passwords. It creates/alters the app role inside the running `palpal-postgres` container, re-grants privileges on existing objects, and rewrites `secrets/database_url` (app role) and `secrets/migration_database_url` (owner role) from the current secret files. Options: `--env-file`, `--secrets-dir`, `--container`; set `CONTAINER_RUNTIME=docker` if not using Podman.

Conductor uses `DATABASE_URL` (file-backed `database_url` secret) for its runtime pool — the app role cannot create tables or run DDL. `db_migrations.run_migrations()` uses a separate short-lived connection from `MIGRATION_DATABASE_URL` (file-backed `migration_database_url` secret, owner role) so startup migrations retain full DDL privileges without giving them to the app. If `MIGRATION_DATABASE_URL` is unset, the runner logs a warning and falls back to `DATABASE_URL` for backwards compatibility/legacy test setups. Conductor fails fast at startup if any configured secret file is missing, unreadable, empty, or a placeholder.

Migration procedure for schema changes:

1. Add a new numbered, idempotent `.sql` file under `palpal-conductor/migrations/` (never edit an already-applied migration — checksum verification refuses startup and tells you to add a new migration instead).
2. Restart/recreate conductor (`podman compose up -d --force-recreate palpal-conductor`). On startup it connects with the owner `migration_database_url`, takes the advisory migration lock, applies pending files in a transaction, and records their SHA-256 checksums.
3. Because the owner's `ALTER DEFAULT PRIVILEGES` was installed by `postgres-init/01-app-role.sh` or `scripts/init-db-roles.sh`, tables/sequences created by the migration are automatically usable by the app role. If you changed grants/roles manually or restored an older dump, rerun `scripts/init-db-roles.sh` to reapply table/sequence privileges and rewrite the DSN secret files.

### Raw transcript storage

Raw Whisper transcripts are compacted into an ordered word stream (`word`, `start`, `end` timestamps plus language), gzip-compressed and stored in `episode_transcripts` in Postgres (migration `056_episode_transcripts.sql`). Search/display still use `transcript_chunks`; re-chunking and duplicate merges now read/write `episode_transcripts`, and database backups cover raw transcripts without any external B2 transcript bucket or credentials. `jobs.result` stores only small job metadata (the huge `transcript` and discover `icon` base64 payloads are stripped before persistence).

To migrate an older deployment that still has raw transcripts in B2 and/or full `jobs.result` rows, deploy the new image while the old B2 env vars are still present, then run inside the conductor container:

```bash
podman exec palpal-conductor python migrate_transcripts.py --dry-run
podman exec palpal-conductor python migrate_transcripts.py
# Verify the summary has no missing/failed episodes and remaining_job_transcripts=0,
# then remove the legacy B2 env/secrets and delete the transcript bucket/app key.
```

The script is idempotent, tries B2 first and falls back to `jobs.result->'transcript'`, and only strips `transcript` from job results whose episode no longer exists or now has a compact row. It never deletes B2 objects.

### Private feed/source URL encryption at rest

Private RSS/Patreon tokens live in feed URLs, so conductor encrypts URL copies
before they reach Postgres:

- **Columns encrypted:** `sources.url`, plus URL-bearing fields (`url`,
  `current_url`, `source_url`, `feed_url`, any `*_url` key, recursively) in
  `jobs.payload` and `jobs.result` (including dry-run/rebind plans). Errors,
  job events, progress messages, and admin job details continue to be redacted
  separately.
- **Format:** AES-256-GCM via `cryptography`, with a fresh random 96-bit nonce
  per encryption and ciphertext prefixed `enc:v1:<base64(nonce+ciphertext+tag)>`.
  Authenticated data binds each value to its column, row id, and field path
  (for example `sources.url:<id>` or `jobs.payload:<id>:url`), so ciphertext
  cannot be swapped between rows or fields.
- **Key:** resolved from `SOURCE_URL_ENCRYPTION_KEY_FILE` (Compose mounts
  `secrets/source_url_encryption_key` at `/run/secrets/source_url_encryption_key`)
  with `SOURCE_URL_ENCRYPTION_KEY` env fallback. `scripts/init-secrets.sh`
  generates it with `openssl rand -hex 32` and keeps existing files. Conductor
  validates the key at startup and refuses to boot if it is missing, weak,
  malformed, or an example placeholder.
- **Read/write boundaries:** conductor encrypts on every write and decrypts
  only in the paths that need plaintext: worker job claims receive plaintext
  `payload` URLs, admin podcast/source editing returns decrypted URLs, and
  source-rebind apply/results use plaintext internally. Admin job detail still
  redacts URL values.
- **Legacy rows and backfill:** `decrypt()` passes through unprefixed plaintext
  for migration compatibility, while new writes always encrypt. Every conductor
  startup runs an idempotent batched/transactional backfill after migrations
  that encrypts existing plaintext `sources.url` and URL fields in
  `jobs.payload`/`jobs.result`; it logs counts only, never URLs or keys. Back up
  the database before the first upgrade restart, and check the conductor log
  for the backfill counts.
- **Key rotation:** there is no automatic re-encryption. Changing/deleting
  `source_url_encryption_key` without re-encrypting existing ciphertext makes
  those URLs undecryptable. To rotate: stop writes/conductor, keep the old key
  available, decrypt and re-encrypt all `sources.url`, `jobs.payload`, and
  `jobs.result` URL fields with the new key (same contexts/format), replace the
  secret file, and restart. Keep a database backup and the old key until the
  rotated rows are verified. Auditing SQL can count unencrypted rows without
  printing values, e.g. `SELECT count(*) FROM sources WHERE url NOT LIKE 'enc:v1:%'`.

### Worker gateway / blurb routing

The frontend container does not receive `BLURB_API_KEY` and does not serve `/api/worker/*`. `palpal-worker-gateway` (nginx-unprivileged, port `WORKER_GATEWAY_PORT`, default `8002`) is a path-scoped proxy that holds **no** worker key. It proxies only the worker protocol paths to conductor:

- Requests to `/api/worker/*` without an `X-API-Key` header get `401` from the gateway; present keys are forwarded unchanged to conductor, which compares them in constant time against `BLURB_API_KEY` and returns `401` for wrong keys.
- Allowed paths are `jobs/next`, `heartbeat`, and UUID-scoped `jobs/<uuid>/{complete,fail,progress}`; everything else returns `404` (non-GET/POST returns `405`). The default request body limit is `1m`, raised to `65m` only for the UUID `complete` upload.
- Blurb must send `X-API-Key` with the same value as `secrets/blurb_api_key` (blurb already does). The gateway never reads or injects that secret.

If blurb reaches the stack directly on a LAN, set its `WEB_URL` to `http://<host>:$WORKER_GATEWAY_PORT`. If you publish palpal through a tunnel/reverse proxy, route only `/api/worker/*` to `127.0.0.1:$WORKER_GATEWAY_PORT` (keep everything else pointed at the frontend port). Existing blurb URLs ending in `/api/worker/...` continue to work. Because the gateway is the public worker entrypoint, still restrict `/api/worker/*` with tunnel/LAN access controls (IP allowlist, mTLS, or an authenticated tunnel) where practical — that is defense in depth on top of the `X-API-Key` check.

### Admin password: hash-only

Compose no longer mounts a plaintext `admin_password` secret. `secrets/admin_password_hash` is the only admin credential file; the frontend fails closed if it is missing, empty, or malformed. `scripts/init-secrets.sh` never creates `secrets/admin_password` and can derive `secrets/admin_password_hash` from a bootstrap `ADMIN_PASSWORD` using `node` (scrypt).

To migrate an existing deployment:

```bash
read -rsp "Admin password: " PW; echo
printf '%s' "$PW" | npm --prefix palpal-frontend run --silent hash-password
# Put the resulting scrypt:... line in ADMIN_PASSWORD_HASH in .env (or write
# it directly to secrets/admin_password_hash), remove ADMIN_PASSWORD from .env,
# and remove any stale plaintext secret file:
rm -f secrets/admin_password secrets/admin_password_hash
scripts/init-secrets.sh
podman compose up -d --force-recreate palpal-frontend
```

If you edit `.env` after the secret file already exists, delete or update `secrets/admin_password_hash` before rerunning `init-secrets.sh` (existing non-empty secret files are kept); alternatively write the hash directly to `secrets/admin_password_hash` with mode `0600`.

---

## Admin panel

Open `http://localhost:$APP_PORT/admin` and log in with the admin password (verified against `ADMIN_PASSWORD_HASH`).

The admin console is a live console backed by conductor's job queue. It updates
over a server-sent event stream, so counts, job state, and worker progress move
as things happen instead of on a polling timer.

- **Overview** — pipeline state, queue depth, per-podcast stage counts, active
  jobs with live download/transcription progress, recent failures, and blurb's
  current state.
- **Episodes** — server-filtered, sortable episode table (status, podcast,
  source, title). Inspect one episode for its full job history and transcript
  stats; process, retry, re-transcribe, blacklist, or delete. Bulk actions work
  across the current filter, not just the visible page.
- **Jobs** — the active queue (cancel, prioritize, watch progress) and a
  filterable history of completed/failed jobs with one-click retry.
- **Podcasts** — podcast metadata, drag-free ordering, and per-source config
  (URL, site, title exclusions, enabled state, last discovery result). Run
  discovery for one source, one podcast, or everything.
- **Content** — What's New entries and the rotating search-bar placeholders.
- **Settings** — auto-discovery/auto-download, duration floor, chunk size,
  scheduler state, re-chunking, and job-history cleanup.

Pausing processing only stops `process` jobs from being claimed. Discovery and
the stuck-job reclaim sweep keep running; explicit admin actions still bypass
the auto-download setting.

> **First run:** discovery may find a large backlog. Use **Discover only** (or
> disable auto-download first) to review what a source returns before queuing
> the whole history.

---

## Using the app

Open `http://localhost:$APP_PORT`. Type something a podcast host said. Get back the clip.

- **Filter by podcast** — or search across all of them at once
- **Group results** by podcast or episode
- **Date range** — narrow down to recent episodes or a specific window
- **Share and save** — copy quotes, link a moment, export saved clips, and keep local recent searches
- **Expand context** — see the chunks before and after a result for more of the conversation
- **Jump to timestamp** — YouTube and Patreon results link directly to the right moment; Patreon-hosted RSS feeds still link out to their Patreon post, while generic RSS results are searchable but intentionally have no external watch link, since the feed URL carries a private token

---

## Maintenance

The admin panel shows pipeline health, recent failures, and lets you retry episodes or trigger discovery manually.

For logs:

```bash
podman logs -f palpal-conductor
```

### Backups, restore, and key runbook

Backups are gzipped plain-SQL dumps streamed into authenticated encryption (AES-256-GCM via `scripts/backup-crypt.mjs`, Node `crypto`) with no plaintext temp file. The container format starts with magic `PALPALBK1` and consists of 64 KiB encrypted records, each with a fresh 96-bit nonce and 128-bit GCM tag, ending in an authenticated final record; tampering, truncation, reordering, or trailing bytes fail closed. `backup-db.sh` requires the key file to be mode `600` or `400`, requires the backup directory to be owned by the current user and not group/world writable, writes through an exclusive mode-`0600` temp file, and honors `CONTAINER_RUNTIME` (default `podman`).

Generate a 32-byte key once, store it **separately** from the encrypted backups (offline/managed secret store), and keep a copy you can restore from:

```bash
install -d -m 700 "${XDG_CONFIG_HOME:-$HOME/.config}/palpal"
(umask 077; openssl rand -hex 32 > "${XDG_CONFIG_HOME:-$HOME/.config}/palpal/backup.key")
chmod 400 "${XDG_CONFIG_HOME:-$HOME/.config}/palpal/backup.key"
```

The key file may be 64 hex characters or a base64/base64url encoding of exactly 32 bytes. If the key is lost, existing backups cannot be decrypted; if it is stolen alongside the backups, confidentiality is lost. Back up the key to a separate secure location (for example a password manager or offline copy), never commit it or upload it to the same remote as the backups.

Create/encrypt a backup:

```bash
scripts/backup-db.sh
# Write somewhere else (owned by you, not group/world writable):
BACKUP_DIR=/mnt/backups scripts/backup-db.sh
# Optional offsite upload via rclone (must be installed/configured):
BACKUP_REMOTE=b2:palpal-backups scripts/backup-db.sh
# Optional local retention (days):
BACKUP_KEEP_DAYS=30 scripts/backup-db.sh
# Show the planned output path without dumping:
scripts/backup-db.sh --dry-run
# Docker instead of Podman:
CONTAINER_RUNTIME=docker scripts/backup-db.sh
```

Outputs are `${BACKUP_DIR}/palpal-db-<UTC>.sql.gz.enc` (default `${XDG_DATA_HOME:-$HOME/.local/share}/palpal-backups`, mode `0600`, never inside the repo). The script runs `pg_dump` via `podman exec` as the container's Postgres user over the local socket, so it does not read or print database passwords; override the container with `POSTGRES_CONTAINER` or key path with `BACKUP_ENCRYPTION_KEY_FILE`. Schedule it with cron/systemd and point `BACKUP_REMOTE` or a separate tool at an offsite destination. `scripts/backup-crypt.mjs` also accepts `encrypt`, `decrypt`, and `verify` directly for custom pipelines (wrong key or tampered input exits non-zero).

Restore requires an explicit `--database` name matching `^[A-Za-z_][A-Za-z0-9_]{0,62}$` (reserved names such as `postgres` and `template*` are refused). The backup is fully authenticated and gzip-validated before the target database is created or modified; restore streams `decrypt | gunzip | psql --single-transaction` (no plaintext temp file). A non-empty target database is refused unless `--force` is passed.

```bash
scripts/restore-db.sh --database palpal_restored --create palpal-db-<UTC>.sql.gz.enc
# Restore over an existing non-empty target (rolls back on error):
scripts/restore-db.sh --database palpal --force palpal-db-<UTC>.sql.gz.enc
# Docker instead of Podman:
CONTAINER_RUNTIME=docker scripts/restore-db.sh --database palpal_restored --create palpal-db-<UTC>.sql.gz.enc
# Verify backup/restore + non-empty refusal + tamper rejection against disposable DBs:
scripts/test-backup-restore.sh
```

Restoring into an existing database overwrites/merges objects — take a fresh backup and stop writes first for real recoveries. Because dumps use `--no-owner --no-acl`, objects in a restored database are owned by the restoring role after `--create`; rerun `scripts/init-db-roles.sh` after restoring into a new/recreated database to recreate the least-privilege app role, grants, and default privileges and to rewrite `secrets/database_url`/`secrets/migration_database_url`, then recreate conductor. Do not point conductor at a restored database with stale role passwords or missing default privileges.

**Key rotation:** generate a new key file with mode `400`/`600`, switch `BACKUP_ENCRYPTION_KEY_FILE` (or replace the default key) for new backups, and keep the previous key until every backup you still retain with the old key has expired or been decrypted and re-encrypted. Run `scripts/test-backup-restore.sh` with the new key after rotating, and remember an offsite copy of the old key alone cannot decrypt new backups (and vice versa).

### Common failure patterns

| `error_message` contains | Likely cause | Fix |
|---|---|---|
| `yt-dlp download failed` | Generic yt-dlp error | Check the video URL; run yt-dlp manually against it |
| `private or unavailable` | Video was deleted or made private | Episode resets to `discovered` automatically and won't block the queue |
| `Rate limited` | YouTube 429 | Worker backs off 60s automatically; retry will happen next cycle |
| `Worker: <message>` | Blurb worker reported a transcription failure | Check blurb logs; retry the episode once blurb is healthy |
| `process_transcript:` | Bad transcript shape from blurb | Check blurb output format; may need a blurb fix |
| `no file found matching` | yt-dlp ran but produced no output | Run yt-dlp manually against the video URL |

---

## Updating

```bash
git pull
scripts/init-secrets.sh                 # keep existing secrets, create any new files
scripts/init-db-roles.sh                # after upgrades that change DB role grants
podman compose up -d --build
# Production: COMPOSE_FILE=docker-compose.prod.yml podman compose up -d (or use deploy-prod.sh below)
```

### Production deployment

> **IONOS production host:** it runs rootless Podman + systemd **Quadlet** (not Compose). See [`docs/ionos-cutover.md`](docs/ionos-cutover.md) for the recorded host layout, backup incident/fix, Podman-secrets migration plan, full rotation checklist, and cutover steps.

Build/push and deploy are separate so production runs an explicit immutable release:

```bash
# Build and push both images (refuses a dirty tracked git worktree; ALLOW_DIRTY=1 overrides)
scripts/build-push.sh 1.2.3
# Deploy prod compose (IMAGE_TAG must be an explicit semver release; empty/latest rejected)
IMAGE_TAG=1.2.3 scripts/deploy-prod.sh
# Docker instead of Podman (or override the full compose command):
CONTAINER_RUNTIME=docker IMAGE_TAG=1.2.3 scripts/deploy-prod.sh
COMPOSE="docker compose" IMAGE_TAG=1.2.3 scripts/deploy-prod.sh
```

`deploy-prod.sh` runs `<compose> -f docker-compose.prod.yml up -d` from the repo root and requires `./secrets/` to exist (run `scripts/init-secrets.sh` on the host first). Prune old GHCR versions only after confirming the release tag exists on every package; prune fails closed (no deletions) if the requested tag is absent:

```bash
scripts/prune-ghcr.sh 1.2.3                              # dry run
scripts/prune-ghcr.sh --apply --yes 1.2.3               # delete older versions
scripts/prune-ghcr.sh --apply --yes --fallback-newest 1.2.3  # explicit fallback only
```

### Secrets rotation and scrubbing

`.env` is only a bootstrap input for `scripts/init-secrets.sh`; Compose secrets come from `./secrets/` files mounted at `/run/secrets/*`. The repo ignores both `.env` and `secrets/`. Prefer leaving secret values blank in `.env` and writing/rotating files directly in `secrets/` with mode `0600`; if you fill secret values in `.env`, clear the secret fields after `init-secrets.sh` has populated `secrets/` so only one copy exists, and never commit `.env` or `secrets/`.

To rotate: replace the corresponding mode-`0600` file in `secrets/` (or delete it, update `.env`, and rerun `init-secrets.sh`), then recreate affected containers. Legacy `secrets/b2_*` files from older releases are no longer used by conductor and can be removed. Admin login is hash-only (`secrets/admin_password_hash`; no `admin_password` file is used). Changing DB owner/app passwords requires updating the secret files and running `scripts/init-db-roles.sh` (it rewrites both DSN files). Rotating `JWT_SECRET` logs everyone out. Rotating `SOURCE_URL_ENCRYPTION_KEY` requires re-encrypting existing `sources`/`jobs` URL ciphertext with the old+new keys first (see the encryption section above). The backup encryption key is separate: see the backup key runbook above. If a secret is accidentally committed, rotate it first and then scrub git history; `.gitleaks.toml` only allowlists the two historical placeholder commits (`64ec6ba7227835eedac0e45da581d82369f2b679` and `b2d128b0840c2a25fdf125436630a903a363c154`) and no longer allowlists paths, so future `.env.dev` or other files are scanned.

### Supply chain and image pinning

- `docker-compose.yml`, `docker-compose.prod.yml`, and `.github/workflows/security.yml` pin `postgres:16-alpine` by manifest-list digest; the gateway pins `nginx-unprivileged:1.27-alpine` by digest. Re-resolve digests deliberately when upgrading.
- CI checks out with `persist-credentials: false`, pins GitHub Actions by commit SHA, pins `pip-audit==2.10.1`, audits the installed locked Python environment (`pip-audit` without re-resolving requirements files), audits npm with `npm audit`, and runs a small `scripts/backup-crypt.mjs` roundtrip/tamper test.
- `scripts/build-push.sh` refuses to build from a dirty tracked git worktree unless `ALLOW_DIRTY=1` is set.
- **Residual:** built container images are not currently signed/attested (no cosign/Sigstore) and CI does not run an automated container CVE scan (Trivy/Grype) or registry signing policy; dependency audits cover Python/npm only. Add image scanning/signing before treating GHCR pushes as fully verified releases.

---

## Reset

```bash
# Wipe everything and start fresh (deletes all episodes and transcripts)
podman compose down -v && podman compose up -d
# Fresh volume reruns postgres-init and reaches the app role automatically.

# Restart one service without touching data
podman compose restart palpal-conductor

# Rebuild and recreate one service
podman compose up -d --build --force-recreate palpal-conductor
```

### Local development (VS Code tasks)

`.vscode/tasks.json` runs the stack with `podman compose`: **Start DB** brings up Postgres, **Run conductor (live)** runs it from `palpal-conductor/.venv` with reload against `palpal-conductor/.env.dev`, and **Start backend** builds/restarts Postgres + conductor in containers. The live task expects `palpal-conductor/.env.dev` to exist (copy from `palpal-conductor/.env.example`).
