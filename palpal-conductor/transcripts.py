"""Compact, compressed raw transcript storage in Postgres.

Whisper results are large JSON documents with repeated keys, duplicated segment
text and per-word probabilities. Re-chunking only needs the ordered word stream
(text + start/end timestamps), so that is what we keep durably in the
``episode_transcripts`` table as gzip-compressed JSON arrays.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import math
from typing import Any

FORMAT_WORDS_V1 = "words-v1"
CODEC_GZIP = "gzip"

_UPSERT_SQL = """
    INSERT INTO episode_transcripts (
        episode_id, format, codec, language, word_count, data
    ) VALUES ($1::uuid, $2, $3, $4, $5, $6)
    ON CONFLICT (episode_id) DO UPDATE SET
        format = EXCLUDED.format,
        codec = EXCLUDED.codec,
        language = EXCLUDED.language,
        word_count = EXCLUDED.word_count,
        data = EXCLUDED.data,
        updated_at = NOW()
"""


class TranscriptFormatError(ValueError):
    """Raised when a transcript cannot be compacted or decoded."""


def _finite_float(value: Any, field: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise TranscriptFormatError(f"invalid transcript {field}") from exc
    if not math.isfinite(result):
        raise TranscriptFormatError(f"non-finite transcript {field}")
    return result


def _normalize_segments(segments: Any) -> list:
    # Legacy B2 objects stored the segments array as a JSON string rather than
    # a JSON array; accept both (and a second layer of stringification).
    for _ in range(2):
        if isinstance(segments, str):
            try:
                segments = json.loads(segments)
            except ValueError as exc:
                raise TranscriptFormatError("transcript segments is not valid JSON") from exc
        else:
            break
    if not isinstance(segments, list):
        raise TranscriptFormatError("transcript segments must be a list")
    return segments


def flatten_segments(segments: Any) -> list[dict[str, Any]]:
    """Flatten Whisper segments into an ordered word stream.

    Mirrors the fallback used when a segment has no word-level timestamps:
    split its text and synthesize evenly-spaced timings across the segment.
    """
    words: list[dict[str, Any]] = []
    for seg in _normalize_segments(segments):
        if not isinstance(seg, dict):
            raise TranscriptFormatError("transcript segment must be an object")
        seg_words = seg.get("words") or []
        if seg_words:
            if not isinstance(seg_words, list):
                raise TranscriptFormatError("transcript segment words must be a list")
            for word in seg_words:
                if not isinstance(word, dict) or not isinstance(word.get("word"), str):
                    raise TranscriptFormatError("transcript word entry is malformed")
                words.append(
                    {
                        "word": word["word"],
                        "start": _finite_float(word.get("start"), "word start"),
                        "end": _finite_float(word.get("end"), "word end"),
                    }
                )
            continue

        text = seg.get("text") or ""
        if not isinstance(text, str):
            raise TranscriptFormatError("transcript segment text must be a string")
        text_words = text.split()
        if not text_words:
            continue
        start = _finite_float(seg.get("start"), "segment start")
        end = _finite_float(seg.get("end"), "segment end")
        duration = (end - start) / len(text_words)
        for index, word in enumerate(text_words):
            words.append(
                {
                    "word": word,
                    "start": start + index * duration,
                    "end": start + (index + 1) * duration,
                }
            )
    return words


def encode_transcript(transcript: dict) -> tuple[bytes, int, str]:
    """Encode a Whisper transcript dict into compact compressed bytes.

    Returns ``(data, word_count, language)``.
    """
    if not isinstance(transcript, dict):
        raise TranscriptFormatError("transcript must be an object")
    segments = transcript.get("segments", [])
    words = flatten_segments(segments)
    if not words:
        raise TranscriptFormatError("transcript has no words")

    language = transcript.get("language")
    if not isinstance(language, str):
        language = ""
    compact = {
        "v": 1,
        "w": [[word["word"].strip(), word["start"], word["end"]] for word in words],
    }
    raw = json.dumps(compact, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    data = gzip.compress(raw, compresslevel=6, mtime=0)
    return data, len(words), language


def decode_transcript(
    data: bytes,
    *,
    format_name: str = FORMAT_WORDS_V1,
    codec: str = CODEC_GZIP,
    language: str = "",
) -> dict[str, Any]:
    """Decode compact stored bytes back into a transcript dict."""
    if format_name != FORMAT_WORDS_V1:
        raise TranscriptFormatError(f"unsupported transcript format: {format_name!r}")
    if codec != CODEC_GZIP:
        raise TranscriptFormatError(f"unsupported transcript codec: {codec!r}")
    try:
        raw = gzip.decompress(bytes(data))
        doc = json.loads(raw.decode("utf-8"))
    except (OSError, EOFError, UnicodeDecodeError, ValueError) as exc:
        raise TranscriptFormatError("stored transcript is corrupt") from exc
    if not isinstance(doc, dict) or doc.get("v") != 1:
        raise TranscriptFormatError("stored transcript has an unsupported document version")
    entries = doc.get("w")
    if not isinstance(entries, list) or not entries:
        raise TranscriptFormatError("stored transcript has no words")

    words: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, list) or len(entry) != 3 or not isinstance(entry[0], str):
            raise TranscriptFormatError("stored transcript word entry is malformed")
        words.append(
            {
                "word": entry[0],
                "start": _finite_float(entry[1], "word start"),
                "end": _finite_float(entry[2], "word end"),
            }
        )
    return {
        "language": language or "",
        "segments": [
            {
                "start": words[0]["start"],
                "end": words[-1]["end"],
                "words": words,
            }
        ],
    }


async def encode_transcript_in_thread(transcript: dict) -> tuple[bytes, int, str]:
    """Off-loop encoding helper for async callers."""
    return await asyncio.to_thread(encode_transcript, transcript)


async def save_encoded_transcript(
    conn,
    episode_id: str,
    *,
    data: bytes,
    word_count: int,
    language: str = "",
    format_name: str = FORMAT_WORDS_V1,
    codec: str = CODEC_GZIP,
) -> None:
    await conn.execute(
        _UPSERT_SQL,
        episode_id,
        format_name,
        codec,
        language,
        word_count,
        data,
    )


async def save_transcript(conn, episode_id: str, transcript: dict) -> int:
    data, word_count, language = await encode_transcript_in_thread(transcript)
    await save_encoded_transcript(
        conn,
        episode_id,
        data=data,
        word_count=word_count,
        language=language,
    )
    return word_count


async def load_transcript(conn, episode_id: str) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        """
        SELECT format, codec, language, data
        FROM episode_transcripts
        WHERE episode_id = $1::uuid
        """,
        episode_id,
    )
    if not row:
        return None
    return await asyncio.to_thread(
        decode_transcript,
        bytes(row["data"]),
        format_name=row["format"],
        codec=row["codec"],
        language=row["language"] or "",
    )
