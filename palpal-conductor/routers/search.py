"""Public full-text search API."""

from __future__ import annotations

import asyncio
import re
from datetime import date

from fastapi import APIRouter, Query

import compat
import db
from models import ChunkResult, SearchResponse
from search_utils import (
    HighlightSpec,
    build_relaxed_plan,
    highlight_ranges,
    parse_query,
    render_highlights,
)

router = APIRouter()


def _correctable_words(q: str) -> list[str]:
    """Extract plain positive words outside quotes, skipping OR and -negations."""
    words: set[str] = set()
    for index, part in enumerate(re.split(r'("[^"]*")', q)):
        if index % 2:
            continue
        for match in re.finditer(r"(-?)\b([a-zA-Z]{3,})\b", part):
            if match.group(1) == "-":
                continue
            word = match.group(2).lower()
            if word == "or":
                continue
            words.add(word)
    return sorted(words)


def _apply_query_corrections(q: str, corrections: dict[str, str]) -> str:
    """Replace words only outside quoted phrases and without touching -terms."""
    parts = re.split(r'("[^"]*")', q)
    for index, part in enumerate(parts):
        if index % 2:
            continue

        def replace(match: re.Match) -> str:
            prefix, word = match.group(1), match.group(2)
            if prefix == "-" or word.lower() == "or":
                return match.group(0)
            replacement = corrections.get(word.lower())
            return f"{prefix}{replacement}" if replacement else match.group(0)

        parts[index] = re.sub(r"(-?)\b([a-zA-Z]{3,})\b", replace, part)
    return "".join(parts)


async def correct_query(pool, q: str) -> str | None:
    """
    Attempt to correct misspelled words in q against the word_frequencies corpus.
    Returns a corrected query string, or None if no corrections were needed.
    Quoted phrases and operators are left untouched.
    """
    words = _correctable_words(q)
    if not words:
        return None

    corrections: dict[str, str] = {}
    for word in words:
        # Stem via the English FTS config so "marshmallows" → "marshmallow"
        # and we check the same representation that's stored in word_frequencies
        stem = await pool.fetchval(
            "SELECT lexeme FROM unnest(to_tsvector('english', $1)) LIMIT 1",
            word,
        )
        if not stem:
            continue
        if await pool.fetchval("SELECT 1 FROM word_frequencies WHERE word = $1", stem):
            continue  # word is in corpus, no correction needed
        if await pool.fetchval(
            "SELECT 1 FROM word_frequencies WHERE word LIKE $1 || '%' LIMIT 1",
            stem,
        ):
            continue  # incomplete/prefix word; let prefix fallback handle it
        # Find closest trigram match, prefer high-frequency words
        correction = await pool.fetchval(
            """
            SELECT word FROM word_frequencies
            WHERE similarity(word, $1) > 0.45
            ORDER BY similarity(word, $1) DESC, nentry DESC
            LIMIT 1
            """,
            stem,
        )
        if correction:
            corrections[word] = correction

    if not corrections:
        return None

    corrected = _apply_query_corrections(q, corrections)
    return corrected if corrected.lower() != q.lower() else None


_RESULT_COUNT_CAP = 10001
_PHRASE_EDGE_MAX_NDOC = 25000
_EDGE_VECTOR_SQL = (
    "to_tsvector('palpal_search', normalize_search_text("
    "chunk_tail_words(tc.text) || ' ' || tc.next_context))"
)


async def _phrase_edge_worthwhile(pool, plan) -> bool:
    """Run boundary-window matching only for reasonably selective phrases.

    Scanning the boundary index for very common phrases like "don't know"
    adds noticeable latency for little value, while rare phrases benefit most
    from finding a match split across two chunks.
    """
    words = sorted({stem for phrase in plan.highlight.phrases for stem in phrase})
    if not words:
        return False
    min_ndoc = await pool.fetchval(
        """
        SELECT MIN(wf.ndoc)
        FROM unnest($1::text[]) AS w(word)
        JOIN word_frequencies wf ON wf.word = w.word
        """,
        words,
    )
    if min_ndoc is None:
        return False
    return int(min_ndoc) <= _PHRASE_EDGE_MAX_NDOC


def _format_search_rows(rows, spec: HighlightSpec) -> list[ChunkResult]:
    results: list[ChunkResult] = []
    for row in rows:
        data = dict(row)
        next_context = (data.pop("next_context", None) or "").strip()
        original_text = data.get("text") or ""
        full_text = f"{original_text} {next_context}".strip() if next_context else original_text
        if next_context:
            full_ranges = highlight_ranges(full_text, spec)
            # Only show the next chunk's leading words when the matched phrase
            # actually crosses the boundary.
            text_to_render = (
                full_text
                if any(end > len(original_text) for _, end in full_ranges)
                else original_text
            )
        else:
            text_to_render = original_text
        ranges = highlight_ranges(text_to_render, spec)
        data["text"] = text_to_render
        data["text_highlighted"] = render_highlights(text_to_render, ranges)

        title = data.get("episode_title") or ""
        if title:
            title_ranges = highlight_ranges(title, spec)
            data["title_highlighted"] = render_highlights(title, title_ranges)
        else:
            data["title_highlighted"] = None
        results.append(ChunkResult(**data))
    return results


@router.get("/search", tags=["search"], response_model=SearchResponse)
async def search(
    q: str = Query(..., min_length=1, max_length=500, description="Full-text search query"),
    podcast_id: str | None = Query(
        None, max_length=6000, description="Filter to a single podcast ID"
    ),
    page: int = Query(1, ge=1, le=1000, description="Page number (1-based)"),
    page_size: int = Query(20, ge=1, le=100, description="Results per page"),
    # Typed as date so asyncpg receives a date object: the SQL casts ($5::date)
    # make Postgres report these params as `date`, and asyncpg refuses to
    # encode strings for that type.
    date_from: date | None = Query(
        None, description="Only include episodes published on/after this date (YYYY-MM-DD)"
    ),
    date_to: date | None = Query(
        None, description="Only include episodes published on/before this date (YYYY-MM-DD)"
    ),
) -> SearchResponse:
    # Never log the query or client IP here. Search terms can contain personal
    # data, and access logs are deliberately kept identifier-free.
    pool = db.get_pool()
    offset = (page - 1) * page_size

    async def run_search(search_q: str, plan, *, page_offset: int):
        include_edge = False
        if plan.has_positive_phrase:
            include_edge = await _phrase_edge_worthwhile(pool, plan)

        select_cols = """
            tc.id::text, tc.episode_id::text, tc.chunk_index, tc.text,
            tc.start_time, tc.end_time, tc.duration, tc.start_formatted,
            tc.start_minutes, tc.word_count, tc.podcast_id, tc.podcast_name,
            tc.source_name, tc.site, tc.episode_title, tc.video_id, tc.publication_date,
            tc.next_context
        """
        joins = """
            FROM transcript_chunks tc
            JOIN episodes e ON e.id = tc.episode_id
            JOIN sources  s ON s.id = e.source_id
            JOIN podcasts p ON p.id = s.podcast_id
        """
        main_filters = """
              AND numnode(websearch_to_tsquery('english', $1)) > 0
              AND e.blacklisted = FALSE
              AND p.enabled = TRUE
              AND ($2::text IS NULL OR tc.podcast_id = ANY(string_to_array($2, ',')))
              AND ($5::date IS NULL OR tc.publication_date >= $5::date)
              AND ($6::date IS NULL OR tc.publication_date <= $6::date)
        """
        count_filters = """
                  AND numnode(websearch_to_tsquery('english', $1)) > 0
                  AND e.blacklisted = FALSE
                  AND p.enabled = TRUE
                  AND ($2::text IS NULL OR tc.podcast_id = ANY(string_to_array($2, ',')))
                  AND ($3::date IS NULL OR tc.publication_date >= $3::date)
                  AND ($4::date IS NULL OR tc.publication_date <= $4::date)
        """

        if include_edge:
            edge_where = f"""
                WHERE NOT (tc.search_vector @@ query)
                  AND {_EDGE_VECTOR_SQL} @@ query
                  AND NOT EXISTS (
                      SELECT 1
                      FROM transcript_chunks n
                      WHERE n.episode_id = tc.episode_id
                        AND n.chunk_index = tc.chunk_index + 1
                        AND n.search_vector @@ query
                  )
            """
            main_q = f"""
                WITH self_matches AS (
                    SELECT {select_cols},
                           ts_rank(tc.search_vector, query, 1) AS rank
                    {joins}
                    CROSS JOIN (SELECT to_tsquery('simple', $7) AS query) query
                    WHERE tc.search_vector @@ query
                    {main_filters}
                ),
                edge_matches AS (
                    SELECT {select_cols},
                           ts_rank({_EDGE_VECTOR_SQL}, query, 1) AS rank
                    {joins}
                    CROSS JOIN (SELECT to_tsquery('simple', $7) AS query) query
                    {edge_where}
                    {main_filters}
                )
                SELECT *
                FROM (
                    SELECT * FROM self_matches
                    UNION ALL
                    SELECT * FROM edge_matches
                ) combined
                ORDER BY combined.rank
                    * POWER(0.999, GREATEST(0, COALESCE(
                        EXTRACT(DAYS FROM NOW() - combined.publication_date)::float, 0
                    ))) DESC
                LIMIT $3 OFFSET $4
            """
            count_q = f"""
                WITH self_matches AS (
                    SELECT 1 AS one
                    {joins}
                    CROSS JOIN (SELECT to_tsquery('simple', $5) AS query) query
                    WHERE tc.search_vector @@ query
                    {count_filters}
                ),
                edge_matches AS (
                    SELECT 1 AS one
                    {joins}
                    CROSS JOIN (SELECT to_tsquery('simple', $5) AS query) query
                    {edge_where}
                    {count_filters}
                )
                SELECT COUNT(*)
                FROM (
                    SELECT one FROM self_matches
                    UNION ALL
                    SELECT one FROM edge_matches
                    LIMIT {_RESULT_COUNT_CAP}
                ) capped
            """
        else:
            # rank * freshness decay: 0.999^days_old (~30% decay after 1 year, ~50% after 2)
            # NULL publication_date gets no decay (treated as age 0)
            # ts_rank rather than ts_rank_cd: cover-density ranking scans all positions
            # in the stopword-retaining vector and is ~10x slower on common terms.
            rank_sql = "ts_rank(tc.search_vector, query, 1)"
            order_clause = (
                f"{rank_sql}"
                " * POWER(0.999, GREATEST(0, COALESCE(EXTRACT(DAYS FROM NOW() - tc.publication_date)::float, 0)))"
                " DESC"
            )
            main_q = f"""
                SELECT {select_cols}, {rank_sql} AS rank
                {joins}
                CROSS JOIN (SELECT to_tsquery('simple', $7) AS query) query
                WHERE tc.search_vector @@ query
                {main_filters}
                ORDER BY {order_clause}
                LIMIT $3 OFFSET $4
            """
            count_q = f"""
                SELECT COUNT(*)
                FROM (
                    SELECT 1
                    {joins}
                    CROSS JOIN (SELECT to_tsquery('simple', $5) AS query) query
                    WHERE tc.search_vector @@ query
                    {count_filters}
                    LIMIT {_RESULT_COUNT_CAP}
                ) capped
            """

        rows, total_row = await asyncio.gather(
            pool.fetch(
                main_q,
                search_q,
                podcast_id,
                page_size,
                page_offset,
                date_from,
                date_to,
                plan.tsquery,
            ),
            pool.fetchrow(count_q, search_q, podcast_id, date_from, date_to, plan.tsquery),
        )
        total = total_row["count"] if total_row else 0
        return rows, total

    plan = parse_query(q)
    if plan.tsquery:
        rows, total = await run_search(q, plan, page_offset=offset)
    else:
        rows, total = [], 0

    corrected_query: str | None = None
    relaxed = False

    # Search the original query first. Only fall back to a spelling correction
    # if it found nothing, and keep the original query visible in the UI.
    if total == 0:
        candidate = await compat.acall("correct_query", pool, q)
        if candidate and candidate.lower() != q.lower():
            candidate_plan = parse_query(candidate)
            if candidate_plan.tsquery:
                c_rows, c_total = await run_search(candidate, candidate_plan, page_offset=offset)
                if c_total > 0:
                    rows, total = c_rows, c_total
                    corrected_query = candidate
                    plan = candidate_plan

    # Still nothing? Relax phrases/ANDs into prefix OR terms and label the
    # results as broader matches instead of returning an empty page.
    if total == 0:
        relaxed_plan = build_relaxed_plan(plan)
        if relaxed_plan and relaxed_plan.tsquery:
            r_rows, r_total = await run_search(q, relaxed_plan, page_offset=offset)
            if r_total > 0:
                rows, total = r_rows, r_total
                relaxed = True
                plan = relaxed_plan

    results = _format_search_rows(rows, plan.highlight)
    return SearchResponse(
        total=total,
        page=page,
        page_size=page_size,
        results=results,
        corrected_query=corrected_query,
        relaxed=relaxed,
    )
