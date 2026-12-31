"""Real Postgres integration tests for migrations, jobs, and FTS.

These tests run only when ``TEST_DATABASE_URL`` points at a disposable Postgres
database whose name ends in ``_test`` (or starts with ``test_``). They reset
the ``public`` schema and run the real migration runner, so they must never be
pointed at a production database such as ``palpal``.

In CI the ``conductor-integration`` job provides a fresh ``postgres:16-alpine``
service container / ``palpal_test`` database.
"""

import asyncio
import hashlib
import json
import os
from datetime import date
from urllib.parse import urlparse

import asyncpg
import pytest
from starlette.requests import Request

import db
import db_migrations

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not set; skipping real Postgres integration tests",
)


def _validated_test_dsn() -> str:
    assert TEST_DATABASE_URL
    parsed = urlparse(TEST_DATABASE_URL)
    db_name = parsed.path.lstrip("/").split("/", 1)[0]
    is_test_name = db_name == "test" or db_name.endswith("_test") or db_name.startswith("test_")
    if (
        not db_name
        or db_name in {"palpal", "postgres", "template0", "template1"}
        or not is_test_name
    ):
        raise RuntimeError(
            "Refusing to run destructive integration tests against database "
            f"{db_name!r}: TEST_DATABASE_URL must point at a disposable test "
            "database named '*_test' or 'test_*' (e.g. palpal_test)."
        )
    return TEST_DATABASE_URL


async def _prepare_database(dsn: str) -> None:
    """Reset the disposable test database's public schema and run migrations."""
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        await conn.execute("CREATE SCHEMA public")
    finally:
        await conn.close()

    os.environ["DATABASE_URL"] = dsn
    await db.init_pool()
    try:
        await db_migrations.run_migrations()
    finally:
        await db.close_pool()


@pytest.fixture(scope="module", autouse=True)
def migrated_database():
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    dsn = _validated_test_dsn()
    previous_database_url = os.environ.get("DATABASE_URL")
    asyncio.run(_prepare_database(dsn))
    try:
        yield dsn
    finally:
        if previous_database_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_database_url


@pytest.fixture
async def pool(migrated_database):
    os.environ["DATABASE_URL"] = migrated_database
    await db.init_pool()
    db_pool = db.get_pool()
    try:
        # Each test starts with an empty job queue / worker heartbeat set; the
        # seeded podcasts and sources from migration 003 remain available.
        await db_pool.execute("TRUNCATE TABLE jobs, worker_heartbeats CASCADE")
        yield db_pool
    finally:
        await db.close_pool()


def _make_json_request(path: str, payload: dict) -> Request:
    body = json.dumps(payload).encode("utf-8")
    delivered = False

    async def receive():
        nonlocal delivered
        if delivered:
            return {"type": "http.disconnect"}
        delivered = True
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
        ],
        "scheme": "http",
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 12345),
    }
    return Request(scope, receive)


@pytest.mark.asyncio
async def test_migrations_record_checksums_and_rerun_is_idempotent(pool):
    migration_files = sorted(db_migrations.MIGRATIONS_DIR.glob("*.sql"))
    assert len(migration_files) >= 53
    expected_checksums = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in migration_files
    }

    rows = await pool.fetch("SELECT name, checksum FROM schema_migrations ORDER BY name")
    recorded = {row["name"]: row["checksum"] for row in rows}
    assert recorded == expected_checksums

    await db_migrations.run_migrations()

    count = await pool.fetchval("SELECT count(*) FROM schema_migrations")
    assert count == len(expected_checksums)
    rows_after = await pool.fetch("SELECT name, checksum FROM schema_migrations ORDER BY name")
    assert {row["name"]: row["checksum"] for row in rows_after} == expected_checksums


@pytest.mark.asyncio
async def test_migration_052_removes_legacy_cookie_settings(pool):
    migration_name = "052_drop_legacy_patreon_cookie.sql"
    migration_path = db_migrations.MIGRATIONS_DIR / migration_name
    assert migration_path.exists()

    legacy_keys = [
        "patreon_session_cookie",
        "patreon_cookies",
        "youtube_cookies",
    ]
    await pool.execute(
        """
        INSERT INTO settings (key, value) VALUES
            ('patreon_session_cookie', 'legacy-session'),
            ('patreon_cookies', 'legacy-cookies'),
            ('youtube_cookies', 'legacy-youtube')
        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
        """
    )
    await pool.execute(
        "DELETE FROM schema_migrations WHERE name = $1",
        migration_name,
    )

    # 052 only deletes rows, so re-applying it is safe and exercises the real
    # cleanup against an existing database.
    await db_migrations.run_migrations()

    remaining = await pool.fetch(
        "SELECT key FROM settings WHERE key = ANY($1::text[])",
        legacy_keys,
    )
    assert remaining == []

    restored = await pool.fetchrow(
        "SELECT checksum FROM schema_migrations WHERE name = $1",
        migration_name,
    )
    assert restored is not None
    assert restored["checksum"] == hashlib.sha256(migration_path.read_bytes()).hexdigest()


@pytest.mark.asyncio
async def test_migration_053_columns_and_indexes_exist(pool):
    columns = await pool.fetch(
        """
        SELECT column_name, data_type, is_nullable, column_default
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'episodes'
          AND column_name IN ('failure_streak', 'next_attempt_at')
        """
    )
    columns_by_name = {row["column_name"]: row for row in columns}
    assert set(columns_by_name) == {"failure_streak", "next_attempt_at"}

    failure_streak = columns_by_name["failure_streak"]
    assert failure_streak["data_type"] == "integer"
    assert failure_streak["is_nullable"] == "NO"
    assert failure_streak["column_default"] == "0"

    next_attempt_at = columns_by_name["next_attempt_at"]
    assert next_attempt_at["data_type"] == "timestamp with time zone"
    assert next_attempt_at["is_nullable"] == "YES"

    index_names = [
        "idx_episodes_next_attempt_at",
        "idx_jobs_claimed_by_worker",
        "idx_worker_heartbeats_last_seen",
    ]
    index_rows = await pool.fetch(
        """
        SELECT indexname, indexdef
        FROM pg_indexes
        WHERE schemaname = 'public' AND indexname = ANY($1::text[])
        """,
        index_names,
    )
    indexes = {row["indexname"]: row["indexdef"] for row in index_rows}
    assert set(indexes) == set(index_names)

    assert "next_attempt_at" in indexes["idx_episodes_next_attempt_at"]
    assert "WHERE" in indexes["idx_episodes_next_attempt_at"]
    assert "claimed_by_worker" in indexes["idx_jobs_claimed_by_worker"]
    assert "WHERE" in indexes["idx_jobs_claimed_by_worker"]
    assert "last_seen_at DESC" in indexes["idx_worker_heartbeats_last_seen"]


@pytest.mark.asyncio
async def test_jobs_lifecycle_trigger_tracks_attempts_and_finished_at(pool):
    job_id = await pool.fetchval(
        "INSERT INTO jobs (kind, payload) VALUES ('discover', '{}'::jsonb) RETURNING id::text"
    )

    row = await pool.fetchrow(
        "SELECT status, attempts, claimed_at, claimed_by_worker, finished_at, "
        "progress, progress_at FROM jobs WHERE id = $1::uuid",
        job_id,
    )
    assert row["status"] == "pending"
    assert row["attempts"] == 0
    assert row["claimed_at"] is None
    assert row["claimed_by_worker"] is None
    assert row["finished_at"] is None

    await pool.execute(
        "UPDATE jobs SET status = 'claimed', claimed_by_worker = 'worker-1' WHERE id = $1::uuid",
        job_id,
    )
    row = await pool.fetchrow(
        "SELECT status, attempts, claimed_at, claimed_by_worker, finished_at "
        "FROM jobs WHERE id = $1::uuid",
        job_id,
    )
    assert row["status"] == "claimed"
    assert row["attempts"] == 1
    assert row["claimed_by_worker"] == "worker-1"
    assert row["claimed_at"] is not None
    assert row["finished_at"] is None

    await pool.execute(
        "UPDATE jobs SET progress = $1::jsonb, progress_at = now() WHERE id = $2::uuid",
        {"stage": "working"},
        job_id,
    )
    await pool.execute(
        "UPDATE jobs SET status = 'completed', result = $1::jsonb WHERE id = $2::uuid",
        {"ok": True},
        job_id,
    )
    row = await pool.fetchrow(
        "SELECT status, attempts, finished_at FROM jobs WHERE id = $1::uuid",
        job_id,
    )
    assert row["status"] == "completed"
    assert row["attempts"] == 1
    assert row["finished_at"] is not None

    # Retrying resets the claim metadata and finished_at, but keeps attempts.
    await pool.execute(
        "UPDATE jobs SET status = 'pending' WHERE id = $1::uuid",
        job_id,
    )
    row = await pool.fetchrow(
        "SELECT status, attempts, claimed_at, claimed_by_worker, finished_at "
        "FROM jobs WHERE id = $1::uuid",
        job_id,
    )
    assert row["status"] == "pending"
    assert row["attempts"] == 1
    assert row["claimed_at"] is None
    assert row["claimed_by_worker"] is None
    assert row["finished_at"] is None

    await pool.execute(
        "UPDATE jobs SET status = 'claimed', claimed_by_worker = 'worker-2' WHERE id = $1::uuid",
        job_id,
    )
    row = await pool.fetchrow(
        "SELECT status, attempts, progress, progress_at FROM jobs WHERE id = $1::uuid",
        job_id,
    )
    assert row["status"] == "claimed"
    assert row["attempts"] == 2
    assert row["progress"] == {}
    assert row["progress_at"] is None

    await pool.execute(
        "UPDATE jobs SET status = 'failed', error = 'boom' WHERE id = $1::uuid",
        job_id,
    )
    row = await pool.fetchrow(
        "SELECT status, finished_at FROM jobs WHERE id = $1::uuid",
        job_id,
    )
    assert row["status"] == "failed"
    assert row["finished_at"] is not None


@pytest.mark.asyncio
async def test_worker_claim_and_complete_lifecycle(pool):
    import main

    source_id = await pool.fetchval("SELECT id::text FROM sources ORDER BY created_at, id LIMIT 1")
    assert source_id
    payload = {
        "source_id": source_id,
        "podcast_id": "pal",
        "site": "youtube",
        "url": "https://example.test/feed",
        "auto_queue": False,
    }
    job_id = await pool.fetchval(
        """
        INSERT INTO jobs (kind, payload, source_id)
        VALUES ('discover', $1::jsonb, $2::uuid)
        RETURNING id::text
        """,
        payload,
        source_id,
    )

    claimed = await main.worker_next_job(
        _key="test-worker-key",
        x_worker_id="integration-worker",
    )
    assert claimed["id"] == job_id
    assert claimed["kind"] == "discover"
    assert claimed["payload"]["source_id"] == source_id

    row = await pool.fetchrow(
        "SELECT status, attempts, claimed_by_worker FROM jobs WHERE id = $1::uuid",
        job_id,
    )
    assert row["status"] == "claimed"
    assert row["attempts"] == 1
    assert row["claimed_by_worker"] == "integration-worker"

    events = await pool.fetch(
        "SELECT stage, message FROM job_events WHERE job_id = $1::uuid ORDER BY id",
        job_id,
    )
    assert any(event["stage"] == "claimed" for event in events)
    heartbeat = await pool.fetchrow(
        "SELECT last_seen_at FROM worker_heartbeats WHERE worker_id = $1",
        "integration-worker",
    )
    assert heartbeat is not None
    assert heartbeat["last_seen_at"] is not None

    request = _make_json_request(
        f"/worker/jobs/{job_id}/complete",
        {"entries": []},
    )
    result = await main.worker_complete(
        job_id,
        request,
        _key="test-worker-key",
        x_worker_id="integration-worker",
    )
    assert result == {"status": "accepted", "kind": "discover"}

    row = await pool.fetchrow(
        "SELECT status, attempts, result, finished_at FROM jobs WHERE id = $1::uuid",
        job_id,
    )
    assert row["status"] == "completed"
    assert row["attempts"] == 1
    assert row["result"] == {"entries": []}
    assert row["finished_at"] is not None

    events = await pool.fetch(
        "SELECT stage FROM job_events WHERE job_id = $1::uuid ORDER BY id",
        job_id,
    )
    assert "completed" in {event["stage"] for event in events}

    # Completing an already-completed job must be treated as stale and must not
    # overwrite the stored result.
    stale_request = _make_json_request(
        f"/worker/jobs/{job_id}/complete",
        {"entries": [{"video_id": "stale"}]},
    )
    stale_result = await main.worker_complete(
        job_id,
        stale_request,
        _key="test-worker-key",
        x_worker_id="integration-worker",
    )
    assert stale_result == {"status": "stale"}
    stored = await pool.fetchrow(
        "SELECT status, result FROM jobs WHERE id = $1::uuid",
        job_id,
    )
    assert stored["status"] == "completed"
    assert stored["result"] == {"entries": []}


@pytest.mark.asyncio
async def test_worker_self_reclaim_and_max_attempts(pool, monkeypatch):
    import main

    monkeypatch.setenv("JOB_MAX_ATTEMPTS", "3")
    job_id = await pool.fetchval(
        "INSERT INTO jobs (kind, payload) VALUES ('discover', $1::jsonb) RETURNING id::text",
        {"test": "self-reclaim"},
    )

    first = await main.worker_next_job(
        _key="test-worker-key",
        x_worker_id="worker-self-reclaim",
    )
    assert first["id"] == job_id
    row = await pool.fetchrow(
        "SELECT status, attempts, claimed_by_worker FROM jobs WHERE id = $1::uuid",
        job_id,
    )
    assert row["status"] == "claimed"
    assert row["attempts"] == 1
    assert row["claimed_by_worker"] == "worker-self-reclaim"

    # Polling again while the same worker still owns a claimed job resets it to
    # pending and hands it straight back, incrementing attempts.
    second = await main.worker_next_job(
        _key="test-worker-key",
        x_worker_id="worker-self-reclaim",
    )
    assert second["id"] == job_id
    row = await pool.fetchrow(
        "SELECT status, attempts, claimed_by_worker, finished_at FROM jobs WHERE id = $1::uuid",
        job_id,
    )
    assert row["status"] == "claimed"
    assert row["attempts"] == 2
    assert row["claimed_by_worker"] == "worker-self-reclaim"
    assert row["finished_at"] is None

    # Once the attempt budget is exhausted the self-reclaim marks it failed
    # instead of handing it out forever.
    await pool.execute(
        "UPDATE jobs SET attempts = 3 WHERE id = $1::uuid",
        job_id,
    )
    third = await main.worker_next_job(
        _key="test-worker-key",
        x_worker_id="worker-self-reclaim",
    )
    assert third.status_code == 204
    row = await pool.fetchrow(
        "SELECT status, attempts, error_type, finished_at FROM jobs WHERE id = $1::uuid",
        job_id,
    )
    assert row["status"] == "failed"
    assert row["attempts"] == 3
    assert row["error_type"] == "max_attempts"
    assert row["finished_at"] is not None


@pytest.mark.asyncio
async def test_pipeline_reclaim_stuck_jobs_requeues_and_fails_exhausted(pool, monkeypatch):
    import pipeline

    monkeypatch.setenv("JOB_MAX_ATTEMPTS", "3")

    stuck_id = await pool.fetchval(
        "INSERT INTO jobs (kind, payload) VALUES ('discover', $1::jsonb) RETURNING id::text",
        {"test": "stuck"},
    )
    await pool.execute(
        """
        UPDATE jobs
        SET status = 'claimed',
            claimed_at = now() - interval '3 hours',
            claimed_by_worker = 'dead-worker-1'
        WHERE id = $1::uuid
        """,
        stuck_id,
    )

    exhausted_id = await pool.fetchval(
        "INSERT INTO jobs (kind, payload) VALUES ('discover', $1::jsonb) RETURNING id::text",
        {"test": "exhausted"},
    )
    await pool.execute(
        """
        UPDATE jobs
        SET status = 'claimed',
            claimed_at = now() - interval '3 hours',
            claimed_by_worker = 'dead-worker-2'
        WHERE id = $1::uuid
        """,
        exhausted_id,
    )
    await pool.execute(
        "UPDATE jobs SET attempts = 3 WHERE id = $1::uuid",
        exhausted_id,
    )

    active_id = await pool.fetchval(
        "INSERT INTO jobs (kind, payload) VALUES ('discover', $1::jsonb) RETURNING id::text",
        {"test": "active"},
    )
    await pool.execute(
        """
        UPDATE jobs
        SET status = 'claimed',
            claimed_at = now(),
            claimed_by_worker = 'live-worker'
        WHERE id = $1::uuid
        """,
        active_id,
    )

    await pipeline.reclaim_stuck_jobs()

    stuck = await pool.fetchrow(
        """
        SELECT status, attempts, claimed_at, claimed_by_worker, finished_at, error
        FROM jobs WHERE id = $1::uuid
        """,
        stuck_id,
    )
    assert stuck["status"] == "pending"
    assert stuck["attempts"] == 1
    assert stuck["claimed_at"] is None
    assert stuck["claimed_by_worker"] is None
    assert stuck["finished_at"] is None
    assert stuck["error"] is None

    exhausted = await pool.fetchrow(
        """
        SELECT status, attempts, error_type, error, finished_at
        FROM jobs WHERE id = $1::uuid
        """,
        exhausted_id,
    )
    assert exhausted["status"] == "failed"
    assert exhausted["attempts"] == 3
    assert exhausted["error_type"] == "max_attempts"
    assert "exceeded maximum attempts" in exhausted["error"]
    assert exhausted["finished_at"] is not None

    active = await pool.fetchrow(
        "SELECT status, claimed_by_worker FROM jobs WHERE id = $1::uuid",
        active_id,
    )
    assert active["status"] == "claimed"
    assert active["claimed_by_worker"] == "live-worker"


@pytest.mark.asyncio
async def test_fts_triggers_and_boundary_context_search(pool):
    from search_utils import parse_query

    source_id = await pool.fetchval("SELECT id::text FROM sources ORDER BY created_at, id LIMIT 1")
    assert source_id
    episode_id = await pool.fetchval(
        """
        INSERT INTO episodes (source_id, video_id, title, publication_date)
        VALUES ($1::uuid, $2, $3, $4)
        RETURNING id::text
        """,
        source_id,
        "integration-fts-video-1",
        "Harbor Mystery Episode",
        date(2026, 1, 15),
    )
    chunk_text_0 = "The lighthouse keeper said there's multiple marshmallows near the blue peanut"
    chunk_text_1 = "yeah everyone agreed the peanut gallery was loud today"

    async def insert_chunk(chunk_index: int, text: str, word_count: int):
        return await pool.fetchval(
            """
            INSERT INTO transcript_chunks (
                episode_id, text, word_count, chunk_index,
                start_time, end_time, duration,
                start_formatted, end_formatted, start_minutes,
                podcast_id, podcast_name, source_name, site,
                episode_title, video_id, publication_date
            ) VALUES (
                $1::uuid, $2, $3, $4,
                $5::numeric, $6::numeric, $6::numeric - $5::numeric,
                '00:00', '00:05', $5::numeric / 60,
                'pal', 'Podcast About List', 'Integration Source', 'youtube',
                'Harbor Mystery Episode', 'integration-fts-video-1', $7
            )
            RETURNING id::text
            """,
            episode_id,
            text,
            word_count,
            chunk_index,
            chunk_index * 5.0,
            chunk_index * 5.0 + 5.0,
            date(2026, 1, 15),
        )

    chunk0_id = await insert_chunk(0, chunk_text_0, 11)
    chunk1_id = await insert_chunk(1, chunk_text_1, 9)

    rows = await pool.fetch(
        """
        SELECT id::text, chunk_index, next_context, search_vector IS NOT NULL AS has_vector
        FROM transcript_chunks
        WHERE episode_id = $1::uuid
        ORDER BY chunk_index
        """,
        episode_id,
    )
    assert [row["chunk_index"] for row in rows] == [0, 1]
    assert all(row["has_vector"] for row in rows)
    assert rows[0]["next_context"] == chunk_text_1
    assert rows[1]["next_context"] == ""

    # Contraction/stopword phrase lookup goes through palpal_search +
    # normalize_search_text (migration 046).
    contraction_plan = parse_query('"there\'s multiple"')
    assert contraction_plan.tsquery
    matched = await pool.fetch(
        """
        SELECT id::text
        FROM transcript_chunks
        WHERE episode_id = $1::uuid
          AND search_vector @@ to_tsquery('simple', $2)
        """,
        episode_id,
        contraction_plan.tsquery,
    )
    assert [row["id"] for row in matched] == [chunk0_id]

    # Episode title is weighted into the same vector.
    title_plan = parse_query("Harbor")
    assert title_plan.tsquery
    title_matches = await pool.fetch(
        """
        SELECT id::text
        FROM transcript_chunks
        WHERE episode_id = $1::uuid
          AND search_vector @@ to_tsquery('simple', $2)
        ORDER BY chunk_index
        """,
        episode_id,
        title_plan.tsquery,
    )
    assert [row["id"] for row in title_matches] == [chunk0_id, chunk1_id]

    # Migration 047: a phrase crossing the chunk boundary is findable through
    # the expression index over (tail words || next_context).
    boundary_plan = parse_query('"blue peanut yeah everyone"')
    assert boundary_plan.tsquery
    edge_match = await pool.fetchrow(
        """
        SELECT tc.id::text
        FROM transcript_chunks tc
        WHERE tc.episode_id = $1::uuid
          AND to_tsvector(
                'palpal_search',
                normalize_search_text(
                    chunk_tail_words(tc.text) || ' ' || tc.next_context
                )
              ) @@ to_tsquery('simple', $2)
        """,
        episode_id,
        boundary_plan.tsquery,
    )
    assert edge_match is not None
    assert edge_match["id"] == chunk0_id

    # Updating chunk text refreshes search_vector via the trigger.
    await pool.execute(
        "UPDATE transcript_chunks SET text = $1 WHERE id = $2::uuid",
        "Completely different volcano discussion",
        chunk0_id,
    )
    update_plan_old = parse_query("lighthouse")
    update_plan_new = parse_query("volcano")
    assert update_plan_old.tsquery and update_plan_new.tsquery
    refreshed = await pool.fetchrow(
        """
        SELECT search_vector @@ to_tsquery('simple', $1) AS old_matches,
               search_vector @@ to_tsquery('simple', $2) AS new_matches
        FROM transcript_chunks
        WHERE id = $3::uuid
        """,
        update_plan_old.tsquery,
        update_plan_new.tsquery,
        chunk0_id,
    )
    assert refreshed["old_matches"] is False
    assert refreshed["new_matches"] is True

    await pool.execute(
        "DELETE FROM episodes WHERE id = $1::uuid",
        episode_id,
    )


@pytest.mark.asyncio
async def test_migration_056_episode_transcripts_table_and_cascade(pool):
    columns = await pool.fetch(
        """
        SELECT column_name, data_type, is_nullable
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'episode_transcripts'
        ORDER BY ordinal_position
        """
    )
    assert [row["column_name"] for row in columns] == [
        "episode_id",
        "format",
        "codec",
        "language",
        "word_count",
        "data",
        "created_at",
        "updated_at",
    ]
    by_name = {row["column_name"]: row for row in columns}
    assert by_name["data"]["data_type"] == "bytea"
    assert by_name["word_count"]["data_type"] == "integer"
    assert by_name["episode_id"]["is_nullable"] == "NO"

    source_id = await pool.fetchval("SELECT id::text FROM sources ORDER BY created_at, id LIMIT 1")
    episode_id = await pool.fetchval(
        """
        INSERT INTO episodes (source_id, video_id, title, status)
        VALUES ($1::uuid, 'integration-transcript-cascade', 'Cascade', 'processed')
        RETURNING id::text
        """,
        source_id,
    )
    await pool.execute(
        """
        INSERT INTO episode_transcripts (episode_id, language, word_count, data)
        VALUES ($1::uuid, 'en', 1, $2)
        """,
        episode_id,
        b"not-empty",
    )
    await pool.execute("DELETE FROM episodes WHERE id = $1::uuid", episode_id)
    assert (
        await pool.fetchval(
            "SELECT count(*) FROM episode_transcripts WHERE episode_id = $1::uuid", episode_id
        )
        == 0
    )


@pytest.mark.asyncio
async def test_source_link_site_migration_and_backfill(pool):
    import uuid

    import source_links
    import source_urls

    column = await pool.fetchval(
        """
        SELECT column_default
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'sources' AND column_name = 'link_site'
        """
    )
    assert column == "''::text"

    podcast_id = await pool.fetchval("SELECT id FROM podcasts ORDER BY display_order, id LIMIT 1")
    patreon_source_id = str(uuid.uuid4())
    generic_source_id = str(uuid.uuid4())
    await pool.execute(
        """
        INSERT INTO sources (id, podcast_id, name, site, url)
        VALUES ($1::uuid, $2, 'integration-patreon-rss', 'rss', $3),
               ($4::uuid, $2, 'integration-generic-rss', 'rss', $5)
        """,
        patreon_source_id,
        podcast_id,
        source_urls.encrypt_source_url(
            "https://www.patreon.com/api/rss/u/1/feed?token=secret", patreon_source_id
        ),
        generic_source_id,
        "https://feeds.example/podcast.xml",
    )
    patreon_chunk_id = await pool.fetchval(
        """
        WITH ep AS (
            INSERT INTO episodes (source_id, video_id, title, status)
            VALUES ($1::uuid, '179886750', 'Patreon RSS episode', 'processed')
            RETURNING id
        )
        INSERT INTO transcript_chunks (
            episode_id, text, chunk_index, start_time, end_time, duration,
            podcast_id, source_name, episode_title, video_id, site
        )
        SELECT ep.id, 'hello', 0, 0, 1, 1,
               $2, 'integration-patreon-rss', 'Patreon RSS episode', '179886750', 'rss'
        FROM ep
        RETURNING id::text
        """,
        patreon_source_id,
        podcast_id,
    )
    try:
        await source_links.backfill_source_link_sites(pool, force=True)

        patreon_row = await pool.fetchrow(
            "SELECT link_site FROM sources WHERE id = $1::uuid", patreon_source_id
        )
        generic_row = await pool.fetchrow(
            "SELECT link_site FROM sources WHERE id = $1::uuid", generic_source_id
        )
        chunk_row = await pool.fetchrow(
            "SELECT site FROM transcript_chunks WHERE id = $1::uuid", patreon_chunk_id
        )
        assert patreon_row["link_site"] == "patreon"
        assert generic_row["link_site"] == ""
        assert chunk_row["site"] == "patreon"
    finally:
        await pool.execute(
            "DELETE FROM sources WHERE id = ANY($1::uuid[])",
            [patreon_source_id, generic_source_id],
        )


@pytest.mark.asyncio
async def test_worker_complete_process_stores_compact_transcript_and_strips_result(pool):
    import main
    import transcripts

    source_id = await pool.fetchval("SELECT id::text FROM sources ORDER BY created_at, id LIMIT 1")
    episode_id = await pool.fetchval(
        """
        INSERT INTO episodes (source_id, video_id, title, status)
        VALUES ($1::uuid, 'integration-process-complete', 'Process Complete', 'downloading')
        RETURNING id::text
        """,
        source_id,
    )
    payload = {"episode_id": episode_id}
    job_id = await pool.fetchval(
        """
        INSERT INTO jobs (kind, payload, status, claimed_by_worker, episode_id)
        VALUES ('process', $1::jsonb, 'claimed', 'integration-worker', $2::uuid)
        RETURNING id::text
        """,
        payload,
        episode_id,
    )
    body = {
        "publication_date": "2026-02-02",
        "duration_seconds": 2.0,
        "transcript": {
            "language": "en",
            "segments": [{"start": 0.0, "end": 2.0, "text": "hello world again"}],
        },
    }
    request = _make_json_request(f"/worker/jobs/{job_id}/complete", body)
    result = await main.worker_complete(
        job_id,
        request,
        _key="test-worker-key",
        x_worker_id="integration-worker",
    )
    assert result == {"status": "accepted", "kind": "process"}

    job_row = await pool.fetchrow("SELECT status, result FROM jobs WHERE id = $1::uuid", job_id)
    assert job_row["status"] == "completed"
    assert "transcript" not in job_row["result"]
    assert job_row["result"]["publication_date"] == "2026-02-02"
    assert job_row["result"]["duration_seconds"] == 2.0

    stored = await transcripts.load_transcript(pool, episode_id)
    assert stored is not None
    assert [w["word"] for w in stored["segments"][0]["words"]] == ["hello", "world", "again"]
    row = await pool.fetchrow(
        "SELECT format, codec, language, word_count, octet_length(data) AS size "
        "FROM episode_transcripts WHERE episode_id = $1::uuid",
        episode_id,
    )
    assert row["format"] == "words-v1"
    assert row["codec"] == "gzip"
    assert row["language"] == "en"
    assert row["word_count"] == 3
    assert row["size"] > 0
    assert (
        await pool.fetchval("SELECT status FROM episodes WHERE id = $1::uuid", episode_id)
        == "processed"
    )
    await pool.execute("DELETE FROM episodes WHERE id = $1::uuid", episode_id)


@pytest.mark.asyncio
async def test_migrate_transcripts_falls_back_to_job_result_and_cleans_it(pool):
    import migrate_transcripts
    import transcripts

    source_id = await pool.fetchval("SELECT id::text FROM sources ORDER BY created_at, id LIMIT 1")
    episode_id = await pool.fetchval(
        """
        INSERT INTO episodes (source_id, video_id, title, status)
        VALUES ($1::uuid, 'integration-migrate-transcript', 'Migrate', 'processed')
        RETURNING id::text
        """,
        source_id,
    )
    transcript = {
        "language": "en",
        "segments": [
            {
                "start": 0.0,
                "end": 1.0,
                "text": "legacy job transcript",
                "words": [
                    {"word": "legacy", "start": 0.0, "end": 0.4, "probability": 0.9},
                    {"word": "job", "start": 0.4, "end": 0.7, "probability": 0.9},
                    {"word": "transcript", "start": 0.7, "end": 1.0, "probability": 0.9},
                ],
            }
        ],
    }
    job_id = await pool.fetchval(
        """
        INSERT INTO jobs (kind, status, payload, result, episode_id)
        VALUES ('process', 'completed', $1::jsonb, $2::jsonb, $3::uuid)
        RETURNING id::text
        """,
        {"episode_id": episode_id},
        {"transcript": transcript, "duration_seconds": 1.0},
        episode_id,
    )

    stats = await migrate_transcripts.migrate_transcripts(pool, download_b2=None)
    assert stats.migrated_from_job_result >= 1
    assert stats.missing == []
    assert stats.failed == []
    assert stats.remaining_job_transcripts == 0

    stored = await transcripts.load_transcript(pool, episode_id)
    assert stored is not None
    assert [w["word"] for w in stored["segments"][0]["words"]] == [
        "legacy",
        "job",
        "transcript",
    ]
    job_row = await pool.fetchrow("SELECT result FROM jobs WHERE id = $1::uuid", job_id)
    assert job_row["result"] == {"duration_seconds": 1.0}
    await pool.execute("DELETE FROM episodes WHERE id = $1::uuid", episode_id)
