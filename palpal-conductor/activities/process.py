import logging

import db
from activities.b2 import upload_transcript

logger = logging.getLogger(__name__)


def chunk_segments(segments: list[dict], target_words: int = 50) -> list[list[dict]]:
    """
    Group Whisper word-level timestamps into ~target_words-word chunks.

    Each returned chunk is a list of word dicts:
        {"word": str, "start": float, "end": float, "probability": float}

    Falls back to splitting segment text evenly if no word-level data is present.
    """
    # Flatten all words across all segments into one stream
    words: list[dict] = []
    for seg in segments:
        seg_words = seg.get("words") or []
        if seg_words:
            words.extend(seg_words)
        else:
            # No word timestamps — synthesise from segment boundaries
            seg_text_words = seg["text"].split()
            if not seg_text_words:
                continue
            duration = (seg["end"] - seg["start"]) / len(seg_text_words)
            for i, w in enumerate(seg_text_words):
                words.append(
                    {
                        "word": w,
                        "start": seg["start"] + i * duration,
                        "end": seg["start"] + (i + 1) * duration,
                        "probability": 1.0,
                    }
                )

    if not words:
        return []

    chunks: list[list[dict]] = []
    current: list[dict] = []
    for word in words:
        current.append(word)
        if len(current) >= target_words:
            chunks.append(current)
            current = []
    if current:
        chunks.append(current)
    return chunks


def format_timestamp(seconds: float) -> str:
    """Format seconds as MM:SS."""
    total_seconds = int(seconds)
    minutes = total_seconds // 60
    secs = total_seconds % 60
    return f"{minutes:02d}:{secs:02d}"


async def _episode_word_frequency_stats(conn, episode_id: str) -> dict[str, tuple[int, int]]:
    """Return {lexeme: (ndoc, nentry)} for one episode's current chunks."""
    rows = await conn.fetch(
        """
        SELECT u.lexeme AS word,
               COUNT(*)::int AS ndoc,
               SUM(COALESCE(array_length(u.positions, 1), 0))::int AS nentry
        FROM transcript_chunks tc
        CROSS JOIN LATERAL unnest(tc.search_vector) AS u(lexeme, positions, weights)
        WHERE tc.episode_id = $1::uuid
          AND tc.search_vector IS NOT NULL
          AND to_tsvector('english', u.lexeme) <> ''::tsvector
        GROUP BY u.lexeme
        """,
        episode_id,
    )
    return {row["word"]: (int(row["ndoc"]), int(row["nentry"])) for row in rows}


async def _apply_word_frequency_delta(
    conn,
    old_stats: dict[str, tuple[int, int]],
    new_stats: dict[str, tuple[int, int]],
) -> None:
    """Apply an episode's chunk add/remove delta to word_frequencies."""
    delta: dict[str, tuple[int, int]] = {}
    for word in old_stats.keys() | new_stats.keys():
        old_ndoc, old_nentry = old_stats.get(word, (0, 0))
        new_ndoc, new_nentry = new_stats.get(word, (0, 0))
        d_ndoc = new_ndoc - old_ndoc
        d_nentry = new_nentry - old_nentry
        if d_ndoc or d_nentry:
            delta[word] = (d_ndoc, d_nentry)
    if not delta:
        return

    words = sorted(delta)
    ndocs = [delta[word][0] for word in words]
    nentries = [delta[word][1] for word in words]

    await conn.execute(
        """
        UPDATE word_frequencies wf
        SET ndoc = GREATEST(0, wf.ndoc + d.ndoc),
            nentry = GREATEST(0, wf.nentry + d.nentry)
        FROM (
            SELECT *
            FROM unnest($1::text[], $2::int[], $3::int[]) AS d(word, ndoc, nentry)
            ORDER BY word
        ) d
        WHERE wf.word = d.word
        """,
        words,
        ndocs,
        nentries,
    )
    await conn.execute(
        """
        INSERT INTO word_frequencies (word, ndoc, nentry)
        SELECT d.word, d.ndoc, d.nentry
        FROM unnest($1::text[], $2::int[], $3::int[]) AS d(word, ndoc, nentry)
        WHERE d.ndoc > 0
        ORDER BY d.word
        ON CONFLICT (word) DO NOTHING
        """,
        words,
        ndocs,
        nentries,
    )
    await conn.execute(
        """
        DELETE FROM word_frequencies
        WHERE word = ANY($1::text[])
          AND ndoc <= 0
          AND nentry <= 0
        """,
        words,
    )


async def process_transcript(episode_id: str, transcript: dict, target_words: int = 50) -> None:
    """
    Chunk the transcript segments and bulk-insert into transcript_chunks.
    Fetches denormalized fields (podcast_id, podcast_name, source_name, etc.)
    from the DB. Deletes existing chunks first so this is safe to call for re-chunking.
    """
    pool = db.get_pool()

    row = await pool.fetchrow(
        """
        SELECT
            e.video_id,
            e.title       AS episode_title,
            e.publication_date,
            s.name        AS source_name,
            s.site,
            s.podcast_id,
            p.display_name AS podcast_name
        FROM episodes e
        JOIN sources s ON s.id = e.source_id
        JOIN podcasts p ON p.id = s.podcast_id
        WHERE e.id = $1::uuid
        """,
        episode_id,
    )
    if not row:
        raise RuntimeError(f"Episode {episode_id} not found in DB")

    video_id: str = row["video_id"]
    episode_title: str = row["episode_title"]
    publication_date = row["publication_date"]
    source_name: str = row["source_name"]
    site: str = row["site"]
    podcast_id: str = row["podcast_id"]
    podcast_name: str = row["podcast_name"]

    segments: list[dict] = transcript.get("segments", [])
    if not segments:
        raise RuntimeError(f"Episode {episode_id}: transcript has no segments")

    chunks = chunk_segments(segments, target_words=target_words)
    logger.info(
        f"Episode {episode_id}: {len(segments)} segments → {len(chunks)} chunks (target_words={target_words})"
    )

    await upload_transcript(episode_id, transcript)

    async with pool.acquire() as conn, conn.transaction():
        old_frequency_stats = await _episode_word_frequency_stats(conn, episode_id)

        await conn.execute(
            "DELETE FROM transcript_chunks WHERE episode_id = $1::uuid",
            episode_id,
        )

        insert_rows = []
        for chunk_index, chunk_words in enumerate(chunks):
            text = " ".join(w["word"].strip() for w in chunk_words)
            start_time = float(chunk_words[0]["start"])
            end_time = float(chunk_words[-1]["end"])
            duration = end_time - start_time
            start_formatted = format_timestamp(start_time)
            start_minutes = start_time / 60
            word_count = len(chunk_words)
            insert_rows.append(
                (
                    episode_id,
                    chunk_index,
                    text,
                    word_count,
                    start_time,
                    end_time,
                    duration,
                    start_formatted,
                    start_minutes,
                    podcast_id,
                    podcast_name,
                    source_name,
                    site,
                    episode_title,
                    video_id,
                    publication_date,
                )
            )

        if insert_rows:
            await conn.executemany(
                """
                    INSERT INTO transcript_chunks (
                        episode_id, chunk_index,
                        text, word_count,
                        start_time, end_time, duration,
                        start_formatted, start_minutes,
                        podcast_id, podcast_name, source_name, site,
                        episode_title, video_id, publication_date
                    ) VALUES (
                        $1::uuid, $2,
                        $3, $4,
                        $5, $6, $7,
                        $8, $9,
                        $10, $11, $12, $13,
                        $14, $15, $16::date
                    )
                    """,
                insert_rows,
            )

        new_frequency_stats = await _episode_word_frequency_stats(conn, episode_id)
        await _apply_word_frequency_delta(conn, old_frequency_stats, new_frequency_stats)

    logger.info(f"Episode {episode_id}: inserted {len(chunks)} transcript chunks")


async def refresh_word_frequencies() -> None:
    """Full rebuild of word_frequencies (maintenance/fallback; normal processing is incremental)."""
    pool = db.get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("TRUNCATE word_frequencies")
        await conn.execute("""
                INSERT INTO word_frequencies (word, ndoc, nentry)
                SELECT word, ndoc, nentry
                FROM ts_stat('SELECT search_vector FROM transcript_chunks')
                WHERE to_tsvector('english', word) <> ''::tsvector
            """)
