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
```

Generate strong random secrets (for example `openssl rand -hex 32`), then edit `.env` and replace every `replace-with-*` placeholder. Both services refuse to start if required secrets are missing, too short, or left as example placeholders.

| Variable | What it's for |
|---|---|
| `POSTGRES_PASSWORD` | Password for the Postgres user (at least 16 random chars recommended) |
| `DATABASE_URL` | Full connection string — update to match if you changed `POSTGRES_PASSWORD` |
| `BLURB_API_KEY` | Shared worker secret used by conductor, the worker gateway, and blurb (≥16 chars) — set the same value in your blurb config. The frontend container does not receive it. |
| `CONDUCTOR_ADMIN_KEY` | Secret for the conductor admin API (≥16 chars) — make it strong |
| `ADMIN_PASSWORD_HASH` | Preferred: scrypt hash of the admin login password (frontend never sees the plaintext). Generate with `read -rsp "Admin password: " PW; echo; printf '%s' "$PW" \| npm --prefix palpal-frontend run --silent hash-password` |
| `ADMIN_PASSWORD` | Deprecated plaintext fallback used only if `ADMIN_PASSWORD_HASH` is empty (≥8 chars); remove it once you switch to a hash |
| `JWT_SECRET` | Secret used to sign admin session cookies (≥32 chars) — rotating it logs everyone out |
| `WORKER_GATEWAY_PORT` | Local port for the worker-only gateway that holds `BLURB_API_KEY` (default `8002`) |
| `B2_ENDPOINT_URL` / `B2_KEY_ID` / `B2_APP_KEY` / `B2_BUCKET` | Backblaze B2 transcript storage (or set `B2_DISABLED=true` for local/testing) |
| `TRUSTED_PROXY_HEADER` | Which proxy-injected header carries the client IP for rate limiting: `cf-connecting-ip` (default), `x-real-ip`, `x-forwarded-for`, or `none` |
| `APP_PORT` | Port the frontend listens on (default `3001`) |

---

## Start

```bash
podman compose up -d
```

Four services come up:

| Service | What it does | Default port |
|---|---|---|
| `postgres` | Database — conductor applies migrations and seed data automatically on startup | `5432` (localhost only) |
| `palpal-conductor` | Pipeline + worker API | `$CONDUCTOR_PORT` (default `8000`, localhost only) |
| `palpal-worker-gateway` | Worker-only ingress holding `BLURB_API_KEY`; proxies `/api/worker/*` to conductor | `$WORKER_GATEWAY_PORT` (default `8002`, localhost only) |
| `palpal-frontend` | Search UI + admin panel (no worker key) | `$APP_PORT` (default `3001`, localhost only) |

Both compose files (`docker-compose.yml` and `docker-compose.prod.yml`) use the same network topology: a `data` bridge network for `postgres` + `palpal-conductor`, and a `web` bridge network for `palpal-conductor` + `palpal-frontend` + `palpal-worker-gateway`. Only conductor is attached to both, so frontend and gateway can resolve `palpal-conductor` but cannot resolve or connect to Postgres. All published ports bind to `127.0.0.1`; in the prod file Postgres has no host port at all.

All services run with `no-new-privileges` and explicit memory, CPU, and PID limits (`postgres` 1 GB / 1 CPU / 512 PIDs; `palpal-conductor` and `palpal-frontend` 1 GB / 1 CPU / 256 PIDs; `palpal-worker-gateway` 128 MB / 0.5 CPU / 256 PIDs). Frontend and conductor drop all Linux capabilities. The worker gateway runs with a read-only root filesystem and writable tmpfs mounts for its rendered nginx config, cache, `/run`, and `/tmp`.

Check everything started cleanly:

```bash
podman compose ps
podman logs palpal-conductor
```

### Worker gateway / blurb routing

The frontend container no longer receives `BLURB_API_KEY` and no longer serves `/api/worker/*`. Instead, `palpal-worker-gateway` (nginx, port `WORKER_GATEWAY_PORT`, default `8002`) is the only public-tier container that holds the worker key, and it proxies only the worker protocol paths to conductor.

- If blurb reaches the stack directly on a LAN, set its `WEB_URL` to `http://<host>:$WORKER_GATEWAY_PORT`.
- If you publish palpal through a tunnel/reverse proxy, route only the `/api/worker/*` path to `127.0.0.1:$WORKER_GATEWAY_PORT` (keep everything else pointed at the frontend port). Existing blurb URLs that end in `/api/worker/...` continue to work unchanged.

To stop giving the frontend the plaintext admin password, generate a hash and set `ADMIN_PASSWORD_HASH` in `.env` (then remove `ADMIN_PASSWORD`):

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

Create a timestamped, gzip-compressed SQL dump of the running Postgres container:

```bash
scripts/backup-db.sh
# Write somewhere else:
BACKUP_DIR=/mnt/backups scripts/backup-db.sh
# Show the planned output path without dumping:
scripts/backup-db.sh --dry-run
```

Dumps default to `${XDG_DATA_HOME:-$HOME/.local/share}/palpal-backups` (mode `0600`, never inside the repo). The script runs `pg_dump` via `podman exec` as the container's Postgres user over the local socket, so it does not read or print database passwords. Override the container name with `POSTGRES_CONTAINER` if needed.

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
podman compose up -d --build
```

---

## Reset

```bash
# Wipe everything and start fresh (deletes all episodes and transcripts)
podman compose down -v && podman compose up -d

# Restart one service without touching data
podman compose restart palpal-conductor

# Rebuild and recreate one service
podman compose up -d --build --force-recreate palpal-conductor
```

### Local development (VS Code tasks)

`.vscode/tasks.json` runs the stack with `podman compose`: **Start DB** brings up Postgres, **Run conductor (live)** runs it from `palpal-conductor/.venv` with reload against `palpal-conductor/.env.dev`, and **Start backend** builds/restarts Postgres + conductor in containers. The live task expects `palpal-conductor/.env.dev` to exist (copy from `palpal-conductor/.env.example`).
