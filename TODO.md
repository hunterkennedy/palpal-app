# Security, Reliability & Upgrade TODO

Consolidated from the parallel audit (2026-12-28). `[x]` = done, `[ ]` = open.
Note: `whats-new`, `watchlist`, and chunk notes endpoints were removed in `bed8e2c`, so items referencing them are dropped or adjusted.

**Progress:** third implementation pass completed (frontend secret reduction, worker gateway, scrypt admin password, supply-chain pinning + hashed Python locks, observability `/health/ready` + JSON logs/request IDs, migration advisory lock + checksums). Conductor tests: **90 passed**. Frontend tests: **56 passed**, `tsc`, lint, `next build`, runtime CSP/worker-route smoke checks, nginx gateway config test, and `npm audit` (0 vulnerabilities) all clean.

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
- [ ] **Stop mangling search queries** — `sanitizeInput` HTML-tag stripping retained (tests depend on analytics query normalization); only added raw length precheck before sanitization.

## Medium — Reliability, Performance & Quality

- [ ] **Bulk writes** — transcript chunk inserts now use `executemany`; **still need** bulk discovery inserts, atomic `_enqueue_process_jobs`, analytics upsert contention work.
- [x] **SSE reliability & fan-out** — slow-table coalescing (1.5s for heartbeats/job_events), listener active ping, subscriber cap, `failed_24h` moved into `admin_overview` gather. (Frontend active-view-only refetch still pending.)
- [ ] **Caching** — podcast-image cache added; conductor caches still unbounded/TTL-only; no cross-process invalidation or tag-based revalidation/pagination for `/episodes`.
- [x] **Migration safety & version alignment** — `db_migrations.py` now takes a Postgres session advisory lock (terminates connection if unlock fails) and records/validates SHA-256 checksums (backfills legacy rows, refuses modified applied migrations); CI aligned to Python 3.15; unit tests added. (Still open: real Postgres migration integration test in CI.)
- [ ] **Scheduler & task cleanup** — scheduler `job_defaults` set (`misfire_grace_time=300`, `coalesce`, `max_instances=1`); **still need** tracked `create_task` references/shutdown drain and persisted rechunk progress.
- [x] **Add missing DB indexes** — migration 053 adds `jobs(claimed_by_worker)`, `worker_heartbeats(last_seen_at)`, `episodes(next_attempt_at)`.
- [x] **Structured logging/observability** — JSON logs (`LOG_FORMAT=json|text`), request-ID middleware (`X-Request-ID`), `/health/live` + `/health/ready` (DB timeout, migration check, scheduler/worker freshness; `/health` unchanged). Metrics/tracing remain optional.
- [ ] **Untyped request bodies** — Pydantic request/response models, proper 4xx for invalid UUIDs/values; zod or generated types on frontend.
- [ ] **Split monolithic modules** — `main.py`, `pipeline.py`, `AdminConsole.tsx`, `EpisodesView.tsx`, `PodcastsView.tsx`, `AnalyticsView.tsx`.
- [ ] **Test coverage** — conductor now has 90 tests (hardening, migration locking/checksums, observability); frontend 56 tests (admin password hashing, secret validation, CSP/IP/proxy behavior). CI audits both Python requirement sets. **Still need** real Postgres integration tests (migrations/claim-complete-reclaim/FTS), component tests, Playwright smoke, coverage gate, and a CI runtime/HTML CSP-nonce check.
- [ ] **Frontend perf** — RSC shells, `next/dynamic` for admin views, `after()` analytics, `revalidateTag`, abortable fetches, `useTransition`.

## Low / Quick Wins

- [x] Validate JSON before marking job completed; wrap completion handlers in try/except → `failed`.
- [x] Add `command_timeout` to pool; `AbortSignal.timeout` everywhere.
- [x] Restore container log rotation (`json-file`, 10m × 5) in both compose files; removed prod Postgres host port; frontend `depends_on` now waits for conductor health and probes `/api/health`; frontend Dockerfile `EXPOSE 3001`.
- [x] Pin base images and GitHub Actions by digest/SHA; pin `pip-audit`; require version tag (not `latest`) in prod; make GHCR prune opt-in/dry-run first. (Includes nginx gateway pinned by digest; gitleaks secret scanning added with `.gitleaks.toml` allowlist for the verified placeholder `.env.dev` history.)
- [x] Python lockfile with hashes (`requirements.lock`, `requirements-dev.lock`), install with `--require-hashes`; audit both runtime and dev deps in CI.
- [ ] Split compose networks (only conductor reaches Postgres), add resource limits/read-only rootfs, apply `no-new-privileges` to dev too; deliver secrets via files.
- [ ] Separate DB migration owner role from least-privilege runtime role.
- [ ] Encrypt private feed URLs at rest (redaction of error text is done); add backup/restore docs + automated encrypted `pg_dump`.
- [ ] Add a real Postgres-backed integration test job to CI (apply migrations, claim/complete/reclaim lifecycle, FTS queries).
- [ ] Add `ruff` + `mypy` + `pyproject.toml` to CI; check/format Python.
- [x] Docs/cleanup remainder — removed orphan root `package-lock.json`; excluded `tests/`/`pytest.ini`/`requirements-dev.txt` from conductor image; `.vscode/tasks.json` binds `127.0.0.1`. (Verify README local-dev paths still optional.)
- [ ] A11y/UI nits — login error now `role="alert"`; still: filter modal focus trap, duplicate Tailwind classes.
- [ ] Code hygiene nits — cache missing pipeline setting keys, `AbortController` in admin effects, tolerate/remove `sanitizeInput` tag stripping if analytics tests updated.
