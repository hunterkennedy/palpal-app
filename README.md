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
- **[blurb](https://github.com/hunterkennedy/blurb)** running somewhere with a GPU. Blurb connects *outbound* to the worker gateway to claim jobs — no inbound ports or firewall rules needed on the blurb side. Configure blurb with `WEB_URL` pointing at your worker gateway (or its public `/api/worker/*` route) and the same `BLURB_API_KEY` set on conductor, the worker gateway, and blurb. Your YouTube/Patreon cookies are configured on blurb, not here — see blurb's README.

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
# or password, B2_DISABLED/B2_*). Secret values can be left blank to generate.
scripts/init-secrets.sh
```

`scripts/init-secrets.sh` creates the gitignored `secrets/` directory (mode `0700`) with mode-`0600` secret files, copying usable values from `.env` or generating missing random secrets with `openssl rand -hex 32`. It is safe to rerun: existing non-empty secret files are kept. Never commit `secrets/` — it is ignored by `.gitignore`.

Compose mounts those files at `/run/secrets/<name>` and passes `*_FILE` environment variables instead of secret values. The conductor/frontend env resolvers prefer `*_FILE` and fall back to the legacy plain env name for backwards compatibility. Both services refuse to start if required secrets (including file-backed ones) are missing, unreadable, empty, too short, or still example placeholders.

| Secret file (`secrets/`) | Bootstrap key in `.env` | What it's for |
|---|---|---|
| `postgres_password` | `POSTGRES_PASSWORD` (generated if blank) | Owner/superuser Postgres password (`POSTGRES_USER`) — used only for initdb and migrations |
| `palpal_app_password` | `PALPAL_APP_PASSWORD` (generated if blank) | Password for the least-privilege runtime role `PALPAL_APP_USER` (default `palpal_app`) |
| `database_url` | derived | Runtime DSN for the app role (never hand-edit; generated from the app credentials) |
| `migration_database_url` | derived | Owner DSN used only by the schema migration runner (generated from `POSTGRES_USER`/`POSTGRES_PASSWORD`) |
| `conductor_admin_key` | `CONDUCTOR_ADMIN_KEY` (generated if blank) | Secret for the conductor admin API (≥16 chars) |
| `blurb_api_key` | `BLURB_API_KEY` (generated if blank) | Shared worker secret used by conductor, the worker gateway, and blurb (≥16 chars) — set the same value in your blurb config. The frontend container does not receive it. |
| `jwt_secret` | `JWT_SECRET` (generated if blank) | Secret used to sign admin session cookies (≥32 chars) — rotating it logs everyone out |
| `source_url_encryption_key` | `SOURCE_URL_ENCRYPTION_KEY` (generated if blank) | AES-256-GCM key (32 bytes as 64 hex chars or base64/urlsafe-base64) used to encrypt private feed/source URLs at rest. **Keep it backed up:** losing or changing it without re-encryption makes existing stored URLs unreadable |
| `admin_password_hash` | `ADMIN_PASSWORD_HASH`, else derived from `ADMIN_PASSWORD` | Preferred: scrypt hash of the admin login password (frontend never needs the plaintext). Generate with `read -rsp "Admin password: " PW; echo; printf '%s' "$PW" \| npm --prefix palpal-frontend run --silent hash-password` |
| `admin_password` | `ADMIN_PASSWORD` (copied only if provided) | Deprecated plaintext fallback used only if `ADMIN_PASSWORD_HASH` is empty (≥8 chars); remove it once you switch to a hash |
| `b2_endpoint_url`, `b2_key_id`, `b2_app_key`, `b2_bucket` | `B2_*` (copied if set) | Backblaze B2 transcript storage (or set `B2_DISABLED=true` for local/testing) |

Non-secret configuration stays in `.env`: `POSTGRES_USER`, `POSTGRES_DB`, `PALPAL_APP_USER`, `APP_PORT`, `CONDUCTOR_URL`, `CONDUCTOR_PORT`, `WORKER_GATEWAY_PORT`, `TRUSTED_PROXY_HEADER`, `B2_DISABLED`, `GHCR_USER`, `IMAGE_TAG`, and `COMPOSE_FILE` (`docker-compose.yml` by default; set `COMPOSE_FILE=docker-compose.prod.yml` for production or pass `-f`).

Optional `init-secrets.sh` flags: `--env-file PATH`, `--secrets-dir DIR`, `--dry-run`, `--help`. It never prints secret values.

> **Container secret permissions:** the compose files map the invoking user to container uid/gid 1001 via `userns_mode: keep-id:uid=1001,gid=1001` on conductor and frontend so mounted mode-`0600` files are readable by their non-root users. That is the default for rootless Podman (the primary workflow above). On rootful Docker, `keep-id` is not supported: either run the services with the same uid/gid as the host secret owner or use a compose override that mounts/copies the secrets to a readable location for the container user. Postgres and the worker gateway start as root long enough to read their mounted secret files before dropping privileges.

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
| `palpal-worker-gateway` | Worker-only ingress holding `BLURB_API_KEY`; proxies `/api/worker/*` to conductor | `$WORKER_GATEWAY_PORT` (default `8002`, localhost only) |
| `palpal-frontend` | Search UI + admin panel (no worker key) | `$APP_PORT` (default `3001`, localhost only) |

Both compose files (`docker-compose.yml` and `docker-compose.prod.yml`) use the same network topology: a `data` bridge network for `postgres` + `palpal-conductor`, and a `web` bridge network for `palpal-conductor` + `palpal-frontend` + `palpal-worker-gateway`. Only conductor is attached to both, so frontend and gateway can resolve `palpal-conductor` but cannot resolve or connect to Postgres. All published ports bind to `127.0.0.1`; in the prod file Postgres has no host port at all. The worker gateway holds `BLURB_API_KEY`; in the compose files its secret file is loaded into the nginx template process at startup, and the frontend loads its secret files into the existing env names until the image's native `*_FILE` support is rebuilt/removed in a follow-up.

All services run with `no-new-privileges` and explicit memory, CPU, and PID limits (`postgres` 1 GB / 1 CPU / 512 PIDs; `palpal-conductor` and `palpal-frontend` 1 GB / 1 CPU / 256 PIDs; `palpal-worker-gateway` 128 MB / 0.5 CPU / 256 PIDs). Frontend and conductor drop all Linux capabilities. The worker gateway runs with a read-only root filesystem and writable tmpfs mounts for its rendered nginx config, cache, `/run`, and `/tmp`.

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

The frontend container no longer receives `BLURB_API_KEY` and no longer serves `/api/worker/*`. Instead, `palpal-worker-gateway` (nginx, port `WORKER_GATEWAY_PORT`, default `8002`) is the only public-tier container that holds the worker key, and it proxies only the worker protocol paths to conductor.

- If blurb reaches the stack directly on a LAN, set its `WEB_URL` to `http://<host>:$WORKER_GATEWAY_PORT`.
- If you publish palpal through a tunnel/reverse proxy, route only the `/api/worker/*` path to `127.0.0.1:$WORKER_GATEWAY_PORT` (keep everything else pointed at the frontend port). Existing blurb URLs that end in `/api/worker/...` continue to work unchanged.

To stop keeping the frontend's plaintext admin password, generate a hash and set `ADMIN_PASSWORD_HASH` in `.env`, remove `ADMIN_PASSWORD`, delete `secrets/admin_password` and `secrets/admin_password_hash`, rerun `scripts/init-secrets.sh`, and recreate the frontend container:

```bash
read -rsp "Admin password: " PW; echo
printf '%s' "$PW" | npm --prefix palpal-frontend run --silent hash-password
```

---

## Admin panel

Open `http://localhost:$APP_PORT/admin` and log in with the admin password (verified against `ADMIN_PASSWORD_HASH`, or the deprecated `ADMIN_PASSWORD` fallback).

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
- **Content** — the rotating search-bar placeholders.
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
- **Sort** by relevance, publish date, or clip duration
- **Date range** — narrow down to recent episodes or a specific window
- **Expand context** — see the chunks before and after a result for more of the conversation
- **Jump to timestamp** — YouTube and Patreon results link directly to the right moment; RSS results are searchable but intentionally have no external watch link, since the feed URL carries a private token

---

## Maintenance

The admin panel shows pipeline health, recent failures, and lets you retry episodes or trigger discovery manually.

For logs:

```bash
podman logs -f palpal-conductor
```

### Backups

Backups are gzipped SQL dumps encrypted at rest with AES-256-CBC + PBKDF2 via `openssl`. Generate a key once and keep it safe (offline/managed secret store):

```bash
install -d -m 700 "${XDG_CONFIG_HOME:-$HOME/.config}/palpal"
(umask 077; openssl rand -hex 32 > "${XDG_CONFIG_HOME:-$HOME/.config}/palpal/backup.key")
```

Create/encrypt a backup:

```bash
scripts/backup-db.sh
# Write somewhere else:
BACKUP_DIR=/mnt/backups scripts/backup-db.sh
# Optional offsite upload via rclone (must be installed/configured):
BACKUP_REMOTE=b2:palpal-backups scripts/backup-db.sh
# Optional local retention (days):
BACKUP_KEEP_DAYS=30 scripts/backup-db.sh
# Show the planned output path without dumping:
scripts/backup-db.sh --dry-run
```

Outputs are `${BACKUP_DIR}/palpal-db-<UTC>.sql.gz.enc` (default `${XDG_DATA_HOME:-$HOME/.local/share}/palpal-backups`, mode `0600`, never inside the repo). The script runs `pg_dump` via `podman exec` as the container's Postgres user over the local socket, so it does not read or print database passwords; override the container with `POSTGRES_CONTAINER` or key path with `BACKUP_ENCRYPTION_KEY_FILE`. Schedule it with cron/systemd and point `BACKUP_REMOTE` or a separate tool at an offsite destination.

Restore into a database (use a disposable name to verify, or the real DB for disaster recovery):

```bash
scripts/restore-db.sh --database palpal_restored --create palpal-db-<UTC>.sql.gz.enc
# Verify the whole encrypted backup + restore path against a disposable DB:
scripts/test-backup-restore.sh
```

Restoring into an existing database overwrites/merges objects — take a fresh backup and stop writes first for real recoveries.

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
# Production: COMPOSE_FILE=docker-compose.prod.yml podman compose up -d (or -f ...)
```

If you changed the admin password, `JWT_SECRET`, or another bootstrap secret in `.env`, remove/rotate the corresponding file in `secrets/` (or edit it) and rerun `scripts/init-secrets.sh`; to rotate the app role password run `scripts/init-db-roles.sh` (it updates both DSN secret files). Rotating `JWT_SECRET` logs everyone out. Rotating `SOURCE_URL_ENCRYPTION_KEY` requires re-encrypting existing `sources`/`jobs` URL ciphertext with the old+new keys first (see the encryption section above). Never commit `secrets/`.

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
