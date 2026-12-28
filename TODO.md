# Security, Reliability & Upgrade TODO

Consolidated from the parallel audit (2026-12-28). `[x]` = done, `[ ]` = open.
Note: `whats-new`, `watchlist`, and chunk notes endpoints were removed in `bed8e2c`, so items referencing them are dropped or adjusted.

**Progress:** all original audit items plus all findings from the second-wave fresh security review are implemented and verified (see section below). Conductor tests: **313 passed + 9 skipped** without DB, **8/8 Postgres integration tests passed**, **DB role least-privilege test passed**; frontend: **120 tests**, **8 Playwright e2e tests**, coverage gate active, `tsc`, lint, build, CSP script, ruff/mypy clean (66 files), ruff format clean, compose configs valid, live 4-container stack healthy, encrypted backup/restore+tamper test passed, gateway auth returns 401 without/with wrong key and 200/204 with valid key, DB app role cannot write migrations or delete audits, 18/18 source URLs encrypted with 0 plaintext job URLs.

## Urgent

- [x] **Leaked `.env.dev` history** — verified not a real leak: DB password was literal `changeme`, the shared `blurb_J3o4…` value was a placeholder never reused (current keys differ and token absent from working tree), and path/username leak is trivial. No rotation or history rewrite needed. (Optional: add gitleaks/secret scanning in CI to catch real secrets later.)
- [x] **Fail closed on missing/placeholder/weak secrets** — `palpal-conductor/config.py` + lifespan validation, `palpal-frontend/src/lib/config.ts` + `src/instrumentation.ts`, compose `${VAR:?}` guards, updated `.env.example` files and README (documents `JWT_SECRET`, B2, `TRUSTED_PROXY_HEADER`, secret generation).
- [x] **Fix job-completion ordering** — `worker_complete` parses/validates JSON before marking `completed`; handler failures mark the job `failed` with `error_type='apply_failed'` + event instead of losing the result.
- [x] **Clean up legacy Patreon cookie setting** — migration `052_drop_legacy_patreon_cookie.sql`.

## High

- [x] **Reduce frontend secret set** — removed `BLURB_API_KEY` from the frontend and deleted its `/api/worker/*` route; added a worker-only nginx gateway (`palpal-worker-gateway/`, port `WORKER_GATEWAY_PORT` default 8002) that holds the worker key and proxies only allowlisted worker paths to conductor. Replaced plaintext `ADMIN_PASSWORD` with scrypt `ADMIN_PASSWORD_HASH` (`npm run hash-password`, colon-delimited format avoids `.env` `$` expansion; plaintext kept only as deprecated fallback). Frontend still needs `CONDUCTOR_ADMIN_KEY` + `JWT_SECRET` for its admin BFF/session role — further reduction needs a larger admin-auth rearchitecture.
- [x] **Fix spoofable rate-limit identity** — production only trusts `TRUSTED_PROXY_HEADER` (default `cf-connecting-ip`, configurable/none); dev keeps fallback chain; admin login gained a global secondary cap.
- [x] **Add transaction boundaries around admin mutations** — `_transaction()` helper + atomic audit for metadata update, merge, retry, delete, retranscribe, podcast/source delete.
- [x] **Wrap remaining bulk admin actions in transactions** — bulk blacklist/unblacklist/retry/retranscribe/delete now group DB mutations + audit atomically (B2 blob deletes remain best-effort outside the transaction).
- [x] **Delete B2 transcript blobs on podcast/source delete** — episode ids collected before cascade and blobs deleted best-effort.
- [x] **Fix retry/reclaim double-run** — migration 053 (`episodes.failure_streak`/`next_attempt_at`), attempts-aware/progress-aware reclaim, `JOB_MAX_ATTEMPTS`, exponential rate-limit backoff, legacy 10-min reclaim removed, admin retry resets attempts/streak. (Auto-pause failure counter remains in-memory.)
- [x] **Add outbound timeouts** — `conductor.ts` fetches, admin/worker proxies (502/504 mapping), analytics/placeholders fetches, podcast-image, asyncpg `command_timeout`/acquire timeout.

## Medium — Security

- [x] **Streaming body limits on analytics routes** — uses `readBodyWithLimit`; admin proxy body capped at 1 MiB.
- [x] **Server-side CSV formula injection** — `_csv_response` neutralizes leading `= + - @ \t \r`.
- [x] **Validate source URLs to prevent worker SSRF** — `url_validation.py` scheme/host allowlist + private-IP/localhost blocking + best-effort DNS check; enforced on preview/create/update and `site` enum. (Worker-side fetch re-check lives in external blurb repo.)
- [x] **Harden CSP** — per-request nonce CSP generated in `src/proxy.ts` (`script-src 'self' 'nonce-…' 'strict-dynamic'`), nonces verified on rendered scripts; trimmed unused origins, added COOP/CORP/X-Permitted-Cross-Domain-Policies/browsing-topics, de-duplicated headers. Root layout sets `force-dynamic` so every page receives the request nonce.
- [x] **Allowlist admin proxy response types** — JSON/CSV only, safe `Content-Disposition` validation, Origin/Sec-Fetch-Site check on writes, fail-fast missing env.
- [x] **Rate-limit & harden `podcast-image/[id]`** — rate limit, upstream timeout, streaming 5 MB byte cap, sharp pixel limit, bounded in-memory cache; `fresh=1` placeholders bypass rate-limited + timeout.
- [x] **Address `domutils` advisory** — `npm audit fix` to `domutils@4.1.2`; `npm audit` reports 0 vulnerabilities. (Could still remove client-side sanitize-html by rendering `<mark>` from plain text.)
- [x] **Add CSRF/Origin checks on admin mutations & logout** — Origin/Sec-Fetch-Site required on admin writes, logout is POST with Origin check + form button. (Shorter JWT TTL/server-side revocation still optional.)
- [x] **Apply URL/secret redaction consistently** — `redaction.py` scrubs credentials/query strings from job errors, events, progress, episode errors, CSV exports, and `_job_payload`. (Admin podcast list still returns full source URLs for editing.)
- [x] **Tighten analytics same-origin check** — now requires Origin or `Sec-Fetch-Site: same-origin`.
- [x] **Validate analytics identifiers** — `source_site` constrained to `youtube|patreon|rss`; search/open writes verify `podcast_id` exists (`WHERE EXISTS` / existence check).
- [x] **Fix non-ASCII auth header 500** — `auth.py` compares bytes and returns 401; missing key returns 503.
- [x] **Fail fast when `CONDUCTOR_ADMIN_KEY` unset** in admin proxy/stream/worker proxy; SSE slot reserved synchronously; conductor subscriber cap (64).
- [x] **Enforce server/client module boundary** — added `server-only` dependency + guards to `conductor.ts`, `auth.ts`, `adminRateLimit.ts`, `validation.ts`, `config.ts`, `body.ts`; client components use `import type`; vitest alias stub added.
- [x] **Tighten sanitize-html / links** — only remaining sanitize-html use is strict `<mark>`-only allowlist; video/episode ids URL-encoded in watch URLs. (No permissive What's New sanitizer remains after content-view changes.)
- [x] **Add missing security headers** — COOP, CORP, `X-Permitted-Cross-Domain-Policies`, `browsing-topics=()`; HSTS preload still optional.
- [x] **Make `Secure` cookie flag robust** — cookie is `Secure` unless `NODE_ENV === 'development'`; `__Host-` prefix still optional (would invalidate existing sessions).
- [x] **Stop mangling search queries** — `sanitizeInput` now trims and strips only control chars; tag-like text (`a < b`, `<b>world</b>`) is preserved; tests updated.

## Medium — Reliability, Performance & Quality

- [x] **Bulk writes** — transcript chunks use `executemany`, discovery inserts use batched `unnest()` chunks of 500, `_enqueue_process_jobs` atomically inserts via unnest + single status update in a transaction, and the two analytics podcast upserts are merged into one statement per podcast.
- [x] **SSE reliability & fan-out** — conductor slow-table coalescing (1.5s), listener active ping, subscriber cap, `failed_24h` in `admin_overview` gather; frontend now scopes bumps per active view/table, ignores unknown tables, and keeps initial/reconnect refresh behavior.
- [x] **Caching** — bounded LRU/TTL + single-flight caches, cross-process invalidation hooked into the Postgres NOTIFY listener (podcasts/sources/episodes/settings/settings cache + placeholders), frontend fetch tags with `revalidateTag` after admin mutations. Public `/episodes` catalog was already removed; `/admin/episodes` pagination bounds have regression tests.
- [x] **Migration safety & version alignment** — advisory lock + SHA-256 checksum tracking/backfill/modified-migration refusal, CI Python 3.15 aligned, unit tests + real Postgres integration tests (8 passing). Migration 054 adds `rechunk_runs`.
- [x] **Scheduler & task cleanup** — `job_defaults` set; tracked background task registry with shutdown drain/timeout, async dispatch-worker shutdown, persisted auto-pause failure streak, persisted `rechunk_runs` progress + `/admin/rechunk/status`, interrupted-run recovery on startup/shutdown.
- [x] **Add missing DB indexes** — migration 053 adds `jobs(claimed_by_worker)`, `worker_heartbeats(last_seen_at)`, `episodes(next_attempt_at)`.
- [x] **Structured logging/observability** — JSON logs (`LOG_FORMAT=json|text`), request-ID middleware (`X-Request-ID`), `/health/live` + `/health/ready` (DB timeout, migration check, scheduler/worker freshness; `/health` unchanged). Metrics/tracing remain optional.
- [x] **Untyped request bodies** — Pydantic request models + typed UUID/body validation with 4xx errors across admin endpoints (and `asyncpg.UniqueViolationError`/foreign-key handling); frontend zod response schemas validate conductor search/chunks/podcasts/health responses.
- [x] **Split monolithic modules** — `main.py` 3955→356 lines via `routers/`, `pipeline.py` 1072→115-line facade over `job_queue.py`/`scheduler.py`/`handlers.py`; frontend `AdminConsole`/`EpisodesView`/`PodcastsView`/`AnalyticsView` all <600 lines via split subcomponents/hooks.
- [x] **Core test coverage + CI checks** — conductor 229 tests + 8 real-Postgres integration tests in CI; frontend 97 tests (including React Testing Library component tests), Playwright e2e smoke (5 tests), coverage gate (v8, thresholds set at current baseline), runtime CSP-nonce check, CI audits both Python requirement sets.
- [x] **Frontend perf** — abortable admin fetches, scoped SSE, RSC page shells, `next/dynamic` admin views/drawers/modals, `after()` analytics ingestion, tagged conductor fetches + `revalidateTag`, and `useTransition` interactions.

## Low / Quick Wins

- [x] Validate JSON before marking job completed; wrap completion handlers in try/except → `failed`.
- [x] Add `command_timeout` to pool; `AbortSignal.timeout` everywhere.
- [x] Restore container log rotation (`json-file`, 10m × 5) in both compose files; removed prod Postgres host port; frontend `depends_on` now waits for conductor health and probes `/api/health`; frontend Dockerfile `EXPOSE 3001`.
- [x] Pin base images and GitHub Actions by digest/SHA; pin `pip-audit`; require version tag (not `latest`) in prod; make GHCR prune opt-in/dry-run first. (Includes nginx gateway pinned by digest; gitleaks secret scanning added with `.gitleaks.toml` allowlist for the verified placeholder `.env.dev` history.)
- [x] Python lockfile with hashes (`requirements.lock`, `requirements-dev.lock`), install with `--require-hashes`; audit both runtime and dev deps in CI.
- [x] Compose hardening — split `data`/`web` networks (Postgres only reachable from conductor), `mem_limit`/`cpus`/`pids_limit` on all services, `no-new-privileges` + `cap_drop: ALL` in dev too, read-only gateway rootfs with tmpfs; verified live isolation; backup script `scripts/backup-db.sh` + README backup notes.
- [x] **Secret files + encrypted backups** — Compose mounts `./secrets/*` and services receive only `*_FILE` paths (backend + frontend native readers; gateway entrypoint reads its file); `scripts/init-secrets.sh` bootstraps/rotates the untracked secret dir. `scripts/backup-db.sh` writes AES-256-CBC+PBKDF2 encrypted dumps with optional `rclone` offsite copy + retention; `restore-db.sh` + `test-backup-restore.sh` verify restore into a disposable DB (passed, 54 migrations restored).
- [x] **Separate DB roles** — `postgres-init/01-app-role.sh` (fresh volumes) / `scripts/init-db-roles.sh` (existing) create least-privilege `palpal_app` (DML/sequence only, no DDL); runtime pool uses app `DATABASE_URL`, migrations use owner `MIGRATION_DATABASE_URL` on a dedicated connection with advisory lock/checksums preserved.
- [x] **Encrypt private feed URLs at rest** — `source_urls.py` (AES-256-GCM via `cryptography`, random nonce, AAD bound to column/row/field path, `enc:v1:` prefix); encrypts `sources.url` and URL fields in `jobs.payload`/`jobs.result` on write, decrypts at worker/admin/rebind boundaries, legacy plaintext pass-through, idempotent startup backfill after migrations (counts only), validated `SOURCE_URL_ENCRYPTION_KEY` secret (compose/init-secrets/CI/README rotation notes). (Redaction of error text remains separate.)
- [x] **Python lint/type tooling** — `pyproject.toml` with ruff (`E,F,I,UP,B,SIM,C4`, line length 100) + mypy (checked untyped defs, no implicit optional, warn unused ignores/casts), pinned `ruff==0.17.8`/`mypy==2.5.0` in `requirements-dev.txt` + hashed lock; 146 lint + 60 type diagnostics fixed, all 62 files formatted; CI runs `ruff check`, `ruff format --check`, `mypy .` in conductor job.
- [x] Docs/cleanup remainder — removed orphan root `package-lock.json`; excluded `tests/`/`pytest.ini`/`requirements-dev.txt` from conductor image; `.vscode/tasks.json` binds `127.0.0.1`. (Verify README local-dev paths still optional.)
- [x] A11y/UI nits — shared `useFocusTrap` across FilterModal/ConfirmDialog/admin Modal/drawers (Tab trap, Escape, scroll lock, focus restore); login error `role="alert"`; conflicting Tailwind classes cleaned up.
- [x] Code hygiene nits — pipeline setting missing-default lookups are cached/invalidated; `AbortController` and `sanitizeInput` fixes done.

## Second-wave security review (fresh audit after 44bc388)

Four independent read-only agents re-audited auth/access, injection/crypto/data, frontend/browser, and infra/scripts/deployment. All confirmed findings were fixed and re-verified:

- [x] **High — worker gateway auth bypass** — gateway now forwards client `X-API-Key` (no injected `BLURB_API_KEY`, no worker secret mounted in gateway); unauthenticated calls return 401; body limit 1m default / 65m only for `complete`.
- [x] **Medium — admin login global throttle exhaustion** — per-IP bucket checked first (blocked IP never increments global), success resets both, 1024-char password cap; tests added.
- [x] **Medium — hash-only admin password config/fallback** — plaintext `admin_password` secret removed from compose/init-secrets; frontend ignores missing/empty plaintext fallback when valid hash exists and fails closed if configured hash is unreadable/invalid; tests added; local plaintext secret removed.
- [x] **Medium — DB app role over-privileged** — runtime role cannot write `schema_migrations` (SELECT only) or delete/truncate `admin_audit`; enforced at startup by `db_migrations` and init scripts; owner role names rejected; TEMP revoked; `test_db_roles.py` now runs in CI with provisioned app role.
- [x] **Medium — restore/backup script hardening** — restore requires validated explicit `--database`, refuses non-empty targets without `--force`, uses psql variable binding + `--single-transaction`; backups now stream chunked AES-256-GCM AEAD (`scripts/backup-crypt.mjs`) with no plaintext temp file, exclusive temp paths, dir/key permission checks, tamper test passes.
- [x] **Medium — supply chain/deploy** — Postgres image pinned by digest in compose + CI; `persist-credentials: false`; `pip-audit` audits installed lock; `build-push.sh` dirty-tree guard; `deploy-prod.sh` rejects `latest`/non-semver `IMAGE_TAG`; `prune-ghcr.sh` fails closed on missing version tag.
- [x] **Medium — encryption backfill performance/concurrency/coverage** — persisted `url_encryption_backfill_v1` marker (no full scan every boot), case-insensitive mixed-case/array URL field handling, optimistic update guards, dedicated backfill advisory lock, migration lock timeout.
- [x] **Medium — gateway/container privilege & logs** — gateway runs unprivileged nginx user with `cap_drop: ALL`; Postgres uses `cap_drop: ALL` + minimal caps; Podman `max-file` limitation documented with journald/external rotation guidance.
- [x] **Medium — redaction gaps** — URL redaction fails closed on malformed URLs/invalid ports, redacts paths/query, applied to worker progress/heartbeats/apply errors/admin response boundaries.
- [x] **Medium — UUID case mismatch** — path/body UUIDs canonicalized lowercase everywhere including encryption AAD/bulk/rebind/worker; uppercase tests added.
- [x] **Medium — SSRF validation** — malformed URL/IPv6/port/userinfo/backslash/control/shorthand-IP rejection, fail-closed DNS by default (test-only override), private/CGNAT/IPv4-mapped blocking; worker should still re-check connect/redirects in blurb.
- [x] **Medium — analytics validation/bounds** — chunk existence/site/podcast/episode match check; bounded visitor sets; capped daily distinct queries; stricter browser-origin checks (defense in depth; direct clients still can spoof headers).
- [x] **Medium — public podcast cache stale repopulation** — `/podcasts` uses generation-safe single-flight `get_or_load_podcasts`.
- [x] **Medium — worker body limits/threading** — streaming capped complete body reader, 1 MiB limits on other worker endpoints, safe JSON type handling, encryption/parse offloaded to threads with recursion guard.
- [x] **Medium — admin response caching/validation** — conductor adds `Cache-Control: no-store` to all `/admin/*` responses; query/filter bounds and playlist encoding fixed.
- [x] **Low fixes** — strict `TRUSTED_PROXY_HEADER` validation; CSP matcher covers dotted-path 404s, NODE_ENV production default, strict every-script nonce tests; immediate `revalidateTag(..., { expire: 0 })` + lower public CDN TTLs; removed per-IP `X-Forwarded-For` from cached search fetch; window.open noopener; CSV leading-whitespace guard; encoded admin video IDs; `/api/health` rate limit; e2e script forces localhost/test secrets; gitleaks commit-scoped historical allowlist; GHCR prune fail-closed; docs/runbooks updated.
