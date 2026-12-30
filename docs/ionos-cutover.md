# IONOS Production Cutover: Quadlet + Podman Secrets + Full Rotation

Status: **in progress** — release `3.4.2` built/pushed 2026-12-30; host cutover in progress (3.4.2 fixes legacy B2 segments + strips stored discover icons).
Target release: **`3.4.2`** (production currently runs `3.3.5`).
Last updated: 2026-12-30.

This file records everything needed to execute the cutover in a fresh session without
re-discovering the host. Do **not** write secret values into this file.

---

## 1. Access & host layout

- SSH alias: `ionos` (`hunter@74.208.190.89`), key `~/.ssh/ionos_id_ed25519`.
- Passwordless `sudo` works for `hunter`. `sudo -u palpal -H ...` works.
- OS: AlmaLinux 9.9, kernel 5.14 (x86_64), SELinux **Enforcing**, firewalld public (ssh only),
  rootless Podman **5.8.2**, no Docker, no `git`, no `podman-compose`, no `node`/`npm`
  (has `openssl`, `python3`).
- Resources: 1.7 GiB RAM + 1 GiB swap, ~69 GB free disk.
- Runtime user: **`palpal`** (UID 1001, linger enabled), rootless storage under
  `/home/palpal/.local/share/containers/storage`.
- Quadlet unit dir: `/home/palpal/.config/containers/systemd/`
  - `palpal-postgres.container`
  - `palpal-conductor.container`
  - `palpal-frontend.container`
  - `palpal-postgres-data.volume`
  - `palpal.network` (single bridge; all three services currently share it)
- Env files (mode `0600`, `palpal:palpal`): `/opt/palpal/podman/env/{postgres,conductor,frontend}.env`.
  Current keys:
  - `postgres.env`: `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`
  - `frontend.env`: `PORT`, `NODE_ENV`, `CONDUCTOR_URL`, `CONDUCTOR_ADMIN_KEY`,
    `ADMIN_PASSWORD` (plaintext), `JWT_SECRET`, `BLURB_API_KEY`
  - `conductor.env`: `DATABASE_URL` (owner role), `BLURB_API_KEY`, `PORT`,
    `CONDUCTOR_ADMIN_KEY`, plus legacy `B2_ENDPOINT_URL`, `B2_KEY_ID`, `B2_APP_KEY`,
    `B2_BUCKET` (used only until one-time transcript migration is verified, then removed)
- Deployment helper: `/home/palpal/update-palpal.sh <tag>` (run as `palpal` via
  `sudo -u palpal -H /home/palpal/update-palpal.sh 3.4.2`). It:
  - refuses non-palpal user; uses flock; saves rollback image tags; runs B2 backup via
    `sudo -n /usr/local/sbin/palpal-backup.sh`; pulls exact frontend/conductor GHCR tag;
    rewrites Quadlet `Image=` lines; restarts conductor then frontend; waits healthy
    (conductor up to 900s); verifies HTTP; rolls back images on failure.
  - **Warning:** image rollback will not undo DB migrations/URL encryption.
- `/home/hunter/update-palpal.sh` is a thin wrapper: `exec sudo -n -u palpal -H /home/palpal/update-palpal.sh "$@"`.
- Sudoers: `/etc/sudoers.d/90-palpal-backup` allows `palpal` to run
  `/usr/local/sbin/palpal-backup.sh` as root NOPASSWD.
- Cloudflare tunnel: `cloudflared.service` (system service, config `/etc/cloudflared/config.yml`,
  creds `/etc/cloudflared/<tunnel-id>.json`). Currently only:
  ```yaml
  ingress:
    - hostname: palpal.app
      service: http://localhost:3001
    - service: http_status:404
  ```
- Backups: root systemd timer/service + restic to Backblaze B2:
  - `/usr/local/sbin/palpal-backup.sh`, `/etc/palpal-backup.env` (B2/restic repo, mode 600 root),
    `/etc/palpal-backup/restic-password` (mode 600 root), `/usr/local/bin/restic`.
  - `palpal-backup.timer`: daily 03:30 America/Los_Angeles, `Persistent=true`.
  - Retention: `--keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune`, tag `palpal-db`.
  - Dumps via `podman exec palpal-postgres pg_dump -Fc -Z6` run as `palpal` user.

## 2. Current production state (at time of writing)

- Containers (`sudo -u palpal -H sh -c 'cd /home/palpal && XDG_RUNTIME_DIR=/run/user/1001 podman ps'`):
  - `palpal-postgres` `docker.io/library/postgres:16-alpine`, healthy, `127.0.0.1:5432`
  - `palpal-conductor` `ghcr.io/hunterkennedy/palpal-conductor:3.3.5`, healthy, `127.0.0.1:8000`
  - `palpal-frontend` `ghcr.io/hunterkennedy/palpal-frontend:3.3.5`, healthy, `127.0.0.1:3001`
- Images retained: 3.3.5 and 3.3.4 plus `rollback-pre-*` tags.
- Database schema: **49 migrations applied**, last `049_analytics_feature_usage.sql`.
  - `sources`: 18 rows, **0 encrypted** (all plaintext; no `palpal_app` role yet).
  - Tables `schema_migrations` and `admin_audit` exist.
  - Existing production commit predates migrations 050–054 and URL encryption.
- Cloudflared route `/api/worker/*` currently goes to frontend (old frontend requires
  `X-API-Key` and proxies). Current `curl 127.0.0.1:3001/api/worker/jobs/next` → 401 (no key).
- Container hardening currently: all three `NoNewPrivileges=true`, conductor/frontend
  `DropCapability=all`; log driver `journald`; single network; no memory limits;
  Postgres image tag (not digest) and no capability drop.

## 3. Backup incident fixed 2026-12-28

- `/etc/systemd/system/palpal-backup.service` had `Requires=docker.service` and
  `After=docker.service network-online.target`; Docker is not installed, so the timer
  had been failed since the Dec 24 reboot.
- Fix applied: removed `Requires=docker.service`, set `After=network-online.target`
  (pre-edit backup at `/tmp/palpal-backup.service.bak.<epoch>`).
- Verified: `systemctl daemon-reload`, timer reset/restarted (active + enabled),
  manual `systemctl start palpal-backup.service` succeeded (exit 0, 2m44s).
- New restic snapshot: **`21fce3f9`**, 2026-12-28 21:54:56 local, 1.212 GiB.
  Earlier snapshots: `9eb9f88e` (Dec 16 06:22), `853b0216` (Dec 16 22:54).
- Next timer run at recording: Dec 29 2026 11:31 UTC (~03:31 PST).

## 4. Repo state relevant to cutover

- Current repo commit at planning: `2077506 Fix second-wave security audit findings`
  (previous `44bc388`, `170b026`, `4e861af`). CI all green; 0 open Dependabot alerts.
- New architecture in repo expects:
  - `SOURCE_URL_ENCRYPTION_KEY` mandatory for conductor startup (64 hex/base64 32-byte key).
  - Hash-only admin (`ADMIN_PASSWORD_HASH` / `_FILE`; plaintext `ADMIN_PASSWORD` only legacy fallback).
  - Worker gateway (`palpal-worker-gateway/nginx.conf.template`) forwarding client
    `X-API-Key` to conductor; gateway does **not** hold `BLURB_API_KEY`; default body
    limit 1m, 65m only on UUID `complete` path.
  - Frontend no longer serves `/api/worker/*`; route `/api/worker/*` to gateway `127.0.0.1:8002`.
  - Conductor runtime uses app-role `DATABASE_URL`; migrations use owner `MIGRATION_DATABASE_URL`.
  - Secrets can be supplied as files via `<NAME>_FILE` env vars for all secret values
    (backend, frontend, postgres entrypoint supports `POSTGRES_PASSWORD_FILE`).
  - Raw transcripts are stored compactly in Postgres `episode_transcripts` (`migrate_transcripts.py`
    imports legacy B2/job-result transcripts once); conductor no longer requires B2 transcript
    credentials `B2_*`, and `jobs.result` no longer stores the raw transcript.
  - Conductor first startup runs migrations 050–056 then one-time encrypted URL backfill
    (`settings.url_encryption_backfill_v1` marker); can take seconds/minutes and uses RAM.
- Local dev machine (`/home/hunter/Projects/palpal-app`):
  - **Not logged into GHCR** (`podman login --get-login ghcr.io` fails); `gh` token lacks
    `write:packages`. Run `podman login ghcr.io` before building/pushing.
  - Build/push: `scripts/build-push.sh 3.4.2` (refuses dirty tree; pushes version tags only;
    no `latest`; rollback tags preserved by update script).
  - Local stack/verify commands exist (`docker-compose.yml`, `scripts/check-csp.sh`,
    `scripts/backup-crypt.mjs`, etc.); production host does NOT use Compose.

## 5. Agreed architecture decisions

1. **Stay on Quadlet + rootless Podman** (do not switch IONOS to Compose).
2. **Secrets: rootless Podman secrets + Quadlet `Secret=` mounts** (type mount, default
   target `/run/secrets/<name>`, mode 0444 by default; readable by non-root app users).
   Containers receive only `*_FILE=/run/secrets/<name>` env vars; non-secret topology stays
   in Quadlet `Environment=` lines or small non-secret env files.
   Delete secret values from `/opt/palpal/podman/env/*.env` after migration.
3. **Rotate everything in the cutover window** (backup already fixed).
4. **Target image tag: `3.4.2`**.
5. **Keep restic/B2 backup on host** (already encrypted/offsite); rotate the separate restic
   backup key/password as planned. The app raw-transcript B2 bucket/key is retired after the
   one-time migration to Postgres — do not create a new app transcript key. Root system backup
   files stay `0600 root` (optionally later `systemd-creds`/TPM).
6. **Cloudflare tunnel credential rotation optional**; ingress path change is required.
7. **Rollback plan:** image rollback is unsafe after URL backfill/schema changes; restore
   pre-deploy restic snapshot if needed. Verify snapshot before starting.

### Secret inventory / mapping

Podman secret names (create as `palpal` user; `printf '%s' "$VALUE" | sudo -u palpal -H podman secret create --replace NAME -`):

| Secret name | Used by | Env var in container |
|---|---|---|
| `database_url` | conductor | `DATABASE_URL_FILE=/run/secrets/database_url` (app role DSN) |
| `migration_database_url` | conductor | `MIGRATION_DATABASE_URL_FILE=/run/secrets/migration_database_url` (owner DSN) |
| `conductor_admin_key` | conductor + frontend | `CONDUCTOR_ADMIN_KEY_FILE` |
| `blurb_api_key` | conductor only | `BLURB_API_KEY_FILE` (gateway does NOT need it) |
| `source_url_encryption_key` | conductor | `SOURCE_URL_ENCRYPTION_KEY_FILE` |
| `postgres_password` | postgres | `POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password` |
| `palpal_app_password` | postgres fresh init/role scripts (optional for existing volume) | `PALPAL_APP_PASSWORD_FILE` |
| `jwt_secret` | frontend | `JWT_SECRET_FILE` |
| `admin_password_hash` | frontend | `ADMIN_PASSWORD_HASH_FILE` |

Quadlet example (conductor):
```ini
[Container]
Secret=database_url,type=mount
Secret=migration_database_url,type=mount
Secret=conductor_admin_key,type=mount
Secret=blurb_api_key,type=mount
Secret=source_url_encryption_key,type=mount
Environment=DATABASE_URL_FILE=/run/secrets/database_url
Environment=MIGRATION_DATABASE_URL_FILE=/run/secrets/migration_database_url
Environment=CONDUCTOR_ADMIN_KEY_FILE=/run/secrets/conductor_admin_key
Environment=BLURB_API_KEY_FILE=/run/secrets/blurb_api_key
Environment=SOURCE_URL_ENCRYPTION_KEY_FILE=/run/secrets/source_url_encryption_key
Environment=PORT=8000
```
Frontend secrets: `conductor_admin_key`, `jwt_secret`, `admin_password_hash`; remove
`ADMIN_PASSWORD` and `BLURB_API_KEY` from frontend. Non-secret frontend env: `PORT=3001`,
`NODE_ENV=production`, `CONDUCTOR_URL=http://palpal-conductor:8000`,
`TRUSTED_PROXY_HEADER=cf-connecting-ip`.

### Required Quadlet / cloudflared changes

1. **New `palpal-worker-gateway.container`:**
   - Image: `docker.io/nginxinc/nginx-unprivileged:1.27-alpine@sha256:28d91bdce70ad09025ea901458fdd149259d8e05982ade79d4ef2c0d9470eb48`
     (same digest as repo compose).
   - Copy the updated `palpal-worker-gateway/nginx.conf.template` to the host e.g.
     `/opt/palpal/podman/worker-gateway/nginx.conf.template`, mode `0644`, and mount it at
     `/etc/nginx/templates/default.conf.template:ro,Z` (SELinux `Z`). The updated template
     disables request buffering on `/complete` and sets `Cache-Control: private, no-store`.
   - Gateway nginx resolves `CONDUCTOR_URL` once at startup, so Quadlet ordering and restart
     propagation are required. Use:
     ```ini
     [Unit]
     Description=Palpal worker gateway (rootless Podman)
     Wants=palpal-web.network
     After=palpal-web.network palpal-conductor.service
     Requires=palpal-conductor.service
     PartOf=palpal-conductor.service

     [Container]
     ContainerName=palpal-worker-gateway
     Image=docker.io/nginxinc/nginx-unprivileged:1.27-alpine@sha256:28d91bdce70ad09025ea901458fdd149259d8e05982ade79d4ef2c0d9470eb48
     Environment=CONDUCTOR_URL=http://palpal-conductor:8000
     Network=palpal-web.network
     NetworkAlias=palpal-worker-gateway
     PublishPort=127.0.0.1:8002:8080
     User=101:101
     NoNewPrivileges=true
     DropCapability=all
     ReadOnly=true
     Tmpfs=/etc/nginx/conf.d:rw,mode=1777,size=1m
     Tmpfs=/var/cache/nginx:rw,mode=1777,size=16m
     Tmpfs=/tmp:rw,mode=1777,size=16m
     Volume=/opt/palpal/podman/worker-gateway/nginx.conf.template:/etc/nginx/templates/default.conf.template:ro,Z
     LogDriver=journald
     HealthCmd=wget -qO- http://127.0.0.1:8080/health > /dev/null 2>&1 || exit 1
     HealthInterval=15s
     HealthTimeout=5s
     HealthRetries=5
     HealthStartPeriod=10s

     [Service]
     Restart=on-failure
     RestartSec=5

     [Install]
     WantedBy=default.target
     ```
     `PartOf` restarts the gateway whenever conductor is restarted/recreated. After any manual
     conductor recreation without systemd, restart the gateway too.
   - Gateway holds **no** secrets and forwards client `X-API-Key`; blurb keeps sending it.
   - `systemctl --user daemon-reload` (with `XDG_RUNTIME_DIR=/run/user/1001`) after **all**
     unit/network changes.
2. **Cloudflared config** `/etc/cloudflared/config.yml`:
   ```yaml
   ingress:
     - hostname: palpal.app
       path: ^/api/worker(/.*)?$
       service: http://127.0.0.1:8002
     - hostname: palpal.app
       service: http://127.0.0.1:3001
     - service: http_status:404
   ```
   Validate before restart: `sudo cloudflared tunnel ingress validate`, then restart
   `cloudflared.service`. Do this only **after** the new conductor/frontend/gateway are healthy
   and the gateway passes local auth tests. Test: no key → 401; wrong key → 401; valid key →
   200/204; blocked path → 404; PUT → 405.
3. **Network split:** `palpal-data.network` (postgres + conductor), `palpal-web.network`
   (conductor + frontend + gateway). Keep `NetworkAlias=postgres` on the Postgres unit on
   `palpal-data.network` so DSN host `postgres` resolves (the existing production unit already
   has this alias). Conductor must attach to both networks; frontend/gateway only to web.
   Verify frontend/gateway cannot resolve postgres. Moving Postgres to the new network requires
   recreating Postgres and conductor together in the sequence below.
4. **Postgres image pin + caps:** pin `postgres:16-alpine` by digest
   (`docker.io/library/postgres:16-alpine@sha256:a21b89cba8b1d2fde2c32d6bf5b50d540ab370ac05e93dfc63ad36a8893341ae`);
   optionally `DropCapability=all` + minimal `CHOWN DAC_OVERRIDE FOWNER SETGID SETUID`.
   Note Quadlet `HealthCmd=pg_isready -U palpal -d palpal` currently hardcodes username.
5. **Existing DB volume role migration:** create/alter `palpal_app` least-privilege role
   (DML on public tables/sequences, CONNECT/USAGE, ALTER DEFAULT PRIVILEGES, revoke DDL/
   schema_migrations writes/admin_audit DELETE/TRUNCATE/TEMP), update `database_url`/`migration_database_url`.
   New conductor `db_migrations` re-applies hardening on startup; `postgres-init/01-app-role.sh`
   only runs on fresh volumes. Can port `scripts/init-db-roles.sh` logic via SSH/SQL; no repo
   on host.
6. **Update `/home/palpal/update-palpal.sh`:** current script restarts conductor then frontend;
   with the gateway `PartOf=palpal-conductor.service` it should restart automatically. Also add
   an explicit gateway health/restart check (or ensure the script restarts
   `palpal-worker-gateway.service` after frontend) so future updates never leave stale nginx DNS.
   No repo on host; patch during cutover and verify.

## 6. User inputs / prerequisites before execution

- [ ] Confirm maintenance window & go-ahead; pause pipeline via admin (`/admin/scheduler/pause`)
      and wait for current blurb job to finish before cutover.
- [ ] On local dev machine: `podman login ghcr.io` (currently not logged in; need push rights),
      build/push tag **3.4.2**: `scripts/build-push.sh 3.4.2` (clean tree).
- [ ] Decide new admin password (user supplies, or authorize assistant to generate and show
      once via secure terminal/root-only file; only scrypt hash stored).
- [ ] Decide new restic password (user supplies/stores in password manager, or authorize
      generation). Rotate via `restic key add` → update `/etc/palpal-backup/restic-password`
      → verify backup → `restic key remove` old key ID.
- [ ] Restic backup B2 key rotation: **deferred** — keep the same backup B2 key; still rotate
      the restic repo password safely. Keep the old app transcript key/env values available
      until `migrate_transcripts.py` reports success.
- [ ] Blurb key rotation: **deferred** — keep the same `BLURB_API_KEY`; no blurb/GPU-host config
      change is needed (blurb already sends `X-API-Key` to its existing
      `https://palpal.app/api/worker/...` URL).
- [ ] Cloudflare tunnel credential rotation: **deferred**; the ingress path change is still
      required.
- [ ] Decide whether assistant may write a one-time `0600` secret export file on IONOS for user
      to copy into password manager and delete (must save `source_url_encryption_key`, DB
      passwords, `JWT_SECRET`, admin/worker keys, restic password; losing URL encryption key
      makes existing encrypted URLs unrecoverable).
- [ ] Confirm full hardening scope: Podman secrets + new gateway unit + cloudflared path +
      network split + Postgres image pin/caps + env cleanup (all recommended).

## 7. Cutover sequence (for next session)

1. Fresh restic snapshot + verify restore capability; pause pipeline processing.
2. Build/push images `3.4.2` from local clean repo.
3. On IONOS: generate app secrets (DB owner/app passwords, `CONDUCTOR_ADMIN_KEY`,
   `BLURB_API_KEY`, `JWT_SECRET`, admin scrypt hash from new password,
   `SOURCE_URL_ENCRYPTION_KEY`). Do not print values in logs/chat.
4. Rotate/alter DB roles: `ALTER ROLE palpal PASSWORD ...`; create/alter `palpal_app` with
   new password/grants/revokes; verify app role cannot DDL, write `schema_migrations`, delete
   `admin_audit`, or use TEMP.
5. Create/replace Podman secrets; create `palpal-data.network` and `palpal-web.network`;
   rewrite Quadlet units for `Secret=` + `*_FILE` envs and the new networks (Postgres keeps
   `NetworkAlias=postgres` on data; conductor on both; frontend/gateway on web); add the
   gateway unit and updated nginx template. Remove other secret values from
   `/opt/palpal/podman/env/*.env`; update `postgres.env` for `POSTGRES_PASSWORD_FILE` (and
   `PALPAL_APP_PASSWORD_FILE` if mounted). **Exception:** temporarily keep the legacy plaintext
   `B2_*` lines in `conductor.env` until step 7b migrates existing transcripts; new conductor
   ignores them but the migration script needs them. Do not create `b2_*` Podman secrets.
   Run `systemctl --user daemon-reload` with `XDG_RUNTIME_DIR=/run/user/1001` after all unit
   changes.
6. Bring up the new topology in this order (do **not** switch cloudflared yet):
   1. Recreate Postgres on `palpal-data.network` with the pinned image/caps; wait healthy.
   2. Restart/recreate conductor on data+web with image `3.4.2` and new secrets; watch logs for
      migrations 050–056 and URL backfill marker (allow up to 900s; monitor memory).
   3. Restart frontend on `palpal-web.network` with image `3.4.2`; wait healthy.
   4. Start `palpal-worker-gateway` on `palpal-web.network`; verify local health and gateway
      behavior on `127.0.0.1:8002` (401 no/wrong key, 200/204 valid key, 404 blocked, 405 PUT).
   Only then update/validate/restart cloudflared to route `/api/worker/*` to `127.0.0.1:8002`;
   verify public worker path and blurb polling/jobs with the existing key.
   - **7b. Migrate raw transcripts before removing B2 creds:**
     `sudo -u palpal -H sh -c 'XDG_RUNTIME_DIR=/run/user/1001 podman exec palpal-conductor python migrate_transcripts.py --dry-run'`
     then run without `--dry-run`. Verify summary has `missing=0`, `failed=0`,
     `remaining_job_transcripts=0`, and spot-check re-chunk/merge. Then remove the legacy
     `B2_*` lines from `/opt/palpal/podman/env/conductor.env` and recreate conductor; delete
     the legacy B2 transcript bucket/app key only after this succeeds.
8. Verify blurb polling/jobs and transcript upload with the existing `BLURB_API_KEY` (no blurb
   config change needed).
9. Rotate the restic repo password (keep the same restic backup B2 key): `restic key add` →
   update `/etc/palpal-backup/restic-password` → verify backup/unlock → `restic key remove`
   old key. Run manual backup/verify snapshot. Remove the old app transcript B2 key/bucket
   after migration verification (no replacement app key needed).
10. Post-deploy checks:
    - containers healthy, `/api/health` 200, conductor `/health/ready` 200 (56 migrations, 0 pending)
    - admin login with new password/hash; search/podcasts/chunks work; CSP nonce present
    - gateway 401 without/wrong key, valid key works; blocked path 404; frontend `/api/worker` 404
    - DB: `palpal_app` sessions active; app role privileges denied as above; `sources` all
      `enc:v1:` (18/18), no plaintext HTTP URLs in `jobs.payload`/`jobs.result`;
      `episode_transcripts` covers processed episodes; no `transcript` key remains in
      `jobs.result`
    - `podman inspect` no secret values in env; `podman secret ls` names only; no old secrets
      in env files; restic new snapshot exists; timer active.
11. Save/delete one-time secret export; update this doc with completion date, image digest/tag,
    snapshot IDs, and any deviations.

## 8. Known caveats / residuals

- Production has no repo checkout; manual Quadlet/env/SQL edits via SSH or copy repo scripts.
- `update-palpal.sh` image rollback is unsafe after migrations/encryption; restore restic
  snapshot instead. Keep pre-deploy snapshot verified.
- Host memory 1.7 GiB; URL backfill scans jobs table; monitor swap/health; do not interrupt.
- Podman rootless secrets are protected by user storage perms (`0700`), not extra at-rest
  encryption beyond host disk; use full-disk encryption/systemd-creds if stronger at-rest
  requirement.
- Restic/B2 backup keys remain root-owned host files; Cloudflare tunnel creds in
  `/etc/cloudflared`; optional rotation separate. The app transcript B2 bucket is legacy;
  `migrate_transcripts.py` never deletes B2 objects, so delete the old bucket/key manually
  after the summary is clean and a fresh DB backup contains `episode_transcripts`.
- `SOURCE_URL_ENCRYPTION_KEY` rotation currently manual only (no key-versioned re-encryption
  tool); back it up offline.
- Old frontend config contains plaintext `ADMIN_PASSWORD` and `BLURB_API_KEY` until cutover;
  remove during migration.
- Production images are now `3.4.2` (cutover completed 2026-12-30); see section 9.
- After cutover, ensure `/opt/palpal/podman/env` only contains non-secret config.
- Worker gateway resolves conductor once at nginx startup; keep `PartOf`/restart handling and
  restart gateway after any manual conductor recreation, or worker traffic returns 502.

## 9. Cutover completion record — 2026-12-30

- **Production release:** `ghcr.io/hunterkennedy/palpal-conductor:3.4.2` and
  `ghcr.io/hunterkennedy/palpal-frontend:3.4.2` (commits `8391e92` → `8c729ef` → `763e0b5`).
  `3.4.0`/`3.4.1` were intermediate builds; `3.4.2` adds legacy stringified-B2
  segments support and strips discover `icon` blobs from stored job results.
- **Topology:** `palpal-data.network` (postgres + conductor), `palpal-web.network`
  (conductor + frontend + `palpal-worker-gateway`), `NetworkAlias=postgres` retained.
  Postgres pinned by digest with `DropCapability=all` + minimal caps.
- **Secrets:** all app secrets in rootless Podman secrets and mounted via `/run/secrets/*`;
  `conductor.env` contains only `PORT`, `frontend.env` only non-secret config, `postgres.env`
  uses `POSTGRES_PASSWORD_FILE`. Legacy `B2_*` env lines removed after transcript migration.
  DB owner/app passwords, `CONDUCTOR_ADMIN_KEY`, `JWT_SECRET`, `SOURCE_URL_ENCRYPTION_KEY`,
  admin password/hash, and restic password rotated. `BLURB_API_KEY` kept unchanged; restic
  backup B2 key kept unchanged; Cloudflare tunnel credentials left unchanged.
- **DB roles:** `palpal_app` exists with least-privilege grants verified
  (`schema_migrations` INSERT false, `admin_audit` DELETE false, public CREATE false);
  conductor sessions active as `palpal_app`.
- **URL encryption:** backfill marker `url_encryption_backfill_v1=done`; `sources` 18/18
  encrypted; 0 plaintext job payload/result URLs. Note: URL backfill must use small batches
  (the default batch of 500 OOMs on 1.7 GiB host when legacy discover results contain large
  icon blobs); large legacy discover icon blobs were stripped before completion.
- **Raw transcripts:** compact storage in `episode_transcripts` = **2,554 rows**;
  processed episodes missing raw = **0**; chunk word-count mismatches = **0**.
  Migration: 705 via `jobs.result` + 1,845 via B2 (+ 4 earlier) ; `missing=0`, `failed=0`,
  `jobs_stripped=749`, `remaining_job_transcripts=0`. Transcript migration took ~21 min
  for 1,845 B2 objects (~85/min) and completed cleanly.
- **Job history cleanup:** stripped transcript (749) and discover icon (1,287) payloads;
  purged 2,257 finished jobs (job_events 10,341 → 2; `jobs.result` bytes 0); pending jobs
  (18) retained; `job_history_retention_days=7` set for automatic future cleanup.
- **Restic:** password rotated via `restic key add` → verify → update
  `/etc/palpal-backup/restic-password` → `restic key remove` old key. Post-migration snapshot
  **`d9a433da`** (588 MiB) saved; `/var/backups` timer active. Note: the earlier same-day
  pre-cutover snapshot `b7e42e16` was pruned by restic's same-day retention rule; older
  pre-cutover snapshot **`343f1126`** (2026-12-29) remains available for rollback.
- **Verification:** containers healthy; `/health/ready` 56/56 migrations; public home 200;
  gateway no/wrong key 401, blocked 404, PUT 405, valid key 200; frontend `/api/worker/*`
  404; cloudflared active with `/api/worker/*` → `127.0.0.1:8002`; backup timer active.
  Processing resumed (`processing_paused=false`). Blurb worker heartbeat was stale at
  cutover verification (last seen before cutover) — verify blurb polling on the GPU host.
- **User follow-ups:**
  - Copy `/home/hunter/palpal-cutover-secrets-20261230T223227Z.txt` to password manager and
    delete it from IONOS.
  - Delete the legacy B2 transcript bucket (`palpal-transcripts`) and app key
    (`0040287fdd56e730000000002`) in the B2 console (restic backup bucket/key stays).
  - Verify blurb heartbeat/job polling with the existing `BLURB_API_KEY` (no blurb change).
