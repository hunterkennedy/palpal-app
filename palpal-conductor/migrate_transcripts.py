"""One-time migration: move raw transcripts into compact Postgres storage.

Run inside the conductor container (where dependencies and the old B2 env
credentials are present) after migration 056 has been applied:

    python migrate_transcripts.py [--dry-run] [--skip-b2] [--no-cleanup]

For each episode without an ``episode_transcripts`` row that either has search
chunks / processed status or a transcript-bearing process job result:
  1. download the raw transcript from B2 when configured/available,
  2. otherwise use the newest process job's ``result.transcript``,
  3. store the compact gzip-compressed word stream in Postgres.

After all episode candidates have been handled, ``transcript`` is stripped from
``jobs.result`` rows only where the episode no longer exists or now has a
compact transcript row — so an incomplete migration never destroys the last
recoverable copy. The script is idempotent and never deletes B2 objects.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from dataclasses import dataclass, field
from typing import Any

import db
import transcripts
from activities import b2

logger = logging.getLogger(__name__)

_EPISODE_CANDIDATES_SQL = """
    SELECT e.id::text AS id
    FROM episodes e
    WHERE NOT EXISTS (
        SELECT 1 FROM episode_transcripts t WHERE t.episode_id = e.id
    )
      AND (
        e.status = 'processed'
        OR EXISTS (
            SELECT 1 FROM transcript_chunks tc WHERE tc.episode_id = e.id
        )
        OR EXISTS (
            SELECT 1 FROM jobs j
            WHERE j.kind = 'process'
              AND j.episode_id = e.id
              AND j.result IS NOT NULL
              AND j.result ? 'transcript'
        )
      )
    ORDER BY e.created_at, e.id
"""

_JOB_RESULT_FALLBACK_SQL = """
    SELECT j.result->'transcript' AS transcript
    FROM jobs j
    WHERE j.kind = 'process'
      AND j.episode_id = $1::uuid
      AND j.result IS NOT NULL
      AND j.result ? 'transcript'
    ORDER BY COALESCE(j.finished_at, j.created_at) DESC, j.id DESC
    LIMIT 1
"""

_CLEANUP_JOBS_SQL = """
    UPDATE jobs j
    SET result = j.result - 'transcript'
    WHERE j.kind = 'process'
      AND j.result IS NOT NULL
      AND j.result ? 'transcript'
      AND (
          j.episode_id IS NULL
          OR NOT EXISTS (SELECT 1 FROM episodes e WHERE e.id = j.episode_id)
          OR EXISTS (
              SELECT 1 FROM episode_transcripts t WHERE t.episode_id = j.episode_id
          )
      )
"""

_REMAINING_JOB_TRANSCRIPTS_SQL = """
    SELECT COUNT(*)
    FROM jobs
    WHERE kind = 'process'
      AND result IS NOT NULL
      AND result ? 'transcript'
"""


@dataclass
class MigrationStats:
    candidates: int = 0
    migrated_from_b2: int = 0
    migrated_from_job_result: int = 0
    missing: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    jobs_stripped: int = 0
    remaining_job_transcripts: int = 0
    dry_run: bool = False


def _parse_command_count(result: str) -> int:
    try:
        return int(str(result).split()[-1])
    except ValueError, IndexError:
        return 0


async def _resolve_b2_downloader() -> Any | None:
    try:
        if not b2._enabled():
            return None
    except RuntimeError as exc:
        logger.info("B2 not configured (%s); using jobs.result fallback only", exc)
        return None
    return b2.download_transcript


async def migrate_transcripts(
    pool,
    *,
    download_b2: Any | None = None,
    cleanup_jobs: bool = True,
    dry_run: bool = False,
) -> MigrationStats:
    stats = MigrationStats(dry_run=dry_run)
    rows = await pool.fetch(_EPISODE_CANDIDATES_SQL)

    for row in rows:
        stats.candidates += 1
        episode_id = str(row["id"])
        b2_transcript: Any = None

        if download_b2 is not None:
            try:
                candidate = await download_b2(episode_id)
                if isinstance(candidate, dict):
                    b2_transcript = candidate
            except Exception as exc:
                logger.warning("B2 download failed for episode %s: %s", episode_id, exc)

        errors: list[str] = []
        migrated = False

        for source in ("b2", "job_result"):
            if source == "b2":
                candidate = b2_transcript
            else:
                job_row = await pool.fetchrow(_JOB_RESULT_FALLBACK_SQL, episode_id)
                candidate = job_row["transcript"] if job_row else None
            if not isinstance(candidate, dict):
                continue
            try:
                data, word_count, language = await transcripts.encode_transcript_in_thread(
                    candidate
                )
                if not dry_run:
                    await transcripts.save_encoded_transcript(
                        pool,
                        episode_id,
                        data=data,
                        word_count=word_count,
                        language=language,
                    )
            except Exception as exc:
                errors.append(f"{source}: {exc}")
                logger.warning("Could not migrate episode %s from %s: %s", episode_id, source, exc)
                continue
            if source == "b2":
                stats.migrated_from_b2 += 1
            else:
                stats.migrated_from_job_result += 1
            logger.info("Migrated episode %s from %s (%d words)", episode_id, source, word_count)
            migrated = True
            break

        if migrated:
            continue

        if b2_transcript is not None or errors:
            message = "; ".join(errors) if errors else "transcript could not be decoded"
            stats.failed.append((episode_id, message))
            logger.error("Failed to migrate transcript for episode %s: %s", episode_id, message)
        else:
            stats.missing.append(episode_id)
            logger.warning("No raw transcript found for episode %s", episode_id)

    if cleanup_jobs and not dry_run:
        result = await pool.execute(_CLEANUP_JOBS_SQL)
        stats.jobs_stripped = _parse_command_count(result)
        if stats.jobs_stripped:
            logger.info("Stripped transcript from %d job result(s)", stats.jobs_stripped)

    remaining = await pool.fetchval(_REMAINING_JOB_TRANSCRIPTS_SQL)
    stats.remaining_job_transcripts = int(remaining or 0)
    return stats


def _summary(stats: MigrationStats) -> str:
    lines = [
        f"candidates={stats.candidates}",
        f"migrated_from_b2={stats.migrated_from_b2}",
        f"migrated_from_job_result={stats.migrated_from_job_result}",
        f"missing={len(stats.missing)}",
        f"failed={len(stats.failed)}",
        f"jobs_stripped={stats.jobs_stripped}"
        if not stats.dry_run
        else "jobs_stripped=0 (dry-run)",
        f"remaining_job_transcripts={stats.remaining_job_transcripts}",
    ]
    if stats.missing:
        lines.append("missing_episode_ids=" + ",".join(stats.missing))
    for episode_id, error in stats.failed:
        lines.append(f"failed_episode={episode_id}: {error}")
    return "\n".join(lines)


async def _run(args: argparse.Namespace) -> MigrationStats:
    download_b2: Any | None = None
    if not args.skip_b2:
        download_b2 = await _resolve_b2_downloader()

    await db.init_pool()
    try:
        return await migrate_transcripts(
            db.get_pool(),
            download_b2=download_b2,
            cleanup_jobs=not args.no_cleanup,
            dry_run=args.dry_run,
        )
    finally:
        await db.close_pool()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true", help="report actions without writing to Postgres"
    )
    parser.add_argument(
        "--skip-b2", action="store_true", help="do not download from B2; use jobs.result only"
    )
    parser.add_argument(
        "--no-cleanup", action="store_true", help="do not strip transcript from jobs.result"
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    stats = asyncio.run(_run(args))
    print(_summary(stats))
    incomplete = bool(stats.missing or stats.failed)
    if not stats.dry_run and stats.remaining_job_transcripts:
        incomplete = True
    return 1 if incomplete else 0


if __name__ == "__main__":
    sys.exit(main())
