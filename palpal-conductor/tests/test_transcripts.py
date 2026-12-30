import json
from typing import Any

import httpx
import pytest

import main
import migrate_transcripts
import transcripts
from tests.fakes import FakePool


def _sample_transcript():
    return {
        "language": "en",
        "segments": [
            {
                "start": 0.0,
                "end": 1.5,
                "text": "hello world",
                "words": [
                    {"word": " hello", "start": 0.0, "end": 0.7, "probability": 0.9},
                    {"word": " world", "start": 0.7, "end": 1.5, "probability": 0.8},
                ],
            },
            {"start": 1.5, "end": 3.5, "text": "again now"},
        ],
    }


def test_encode_decode_roundtrip_drops_duplicates_and_falls_back_to_segment_text():
    data, word_count, language = transcripts.encode_transcript(_sample_transcript())
    assert word_count == 4
    assert language == "en"
    assert b"probability" not in data  # compressed bytes should not contain JSON keys

    decoded = transcripts.decode_transcript(data, language=language)
    words = decoded["segments"][0]["words"]
    assert [word["word"] for word in words] == ["hello", "world", "again", "now"]
    assert words[0]["start"] == 0.0
    assert words[0]["end"] == 0.7
    assert words[2]["start"] == 1.5
    assert words[3]["end"] == 3.5


def test_encode_accepts_legacy_stringified_segments():
    payload = _sample_transcript()
    legacy = {"language": "en", "segments": json.dumps(payload["segments"])}
    data, word_count, language = transcripts.encode_transcript(legacy)
    assert word_count == 4
    assert language == "en"
    decoded = transcripts.decode_transcript(data, language=language)
    assert [w["word"] for w in decoded["segments"][0]["words"]] == [
        "hello",
        "world",
        "again",
        "now",
    ]


def test_encode_rejects_empty_or_malformed_transcripts():
    bad_cases: list[Any] = [
        None,
        {},
        {"segments": []},
        {"segments": [{"text": "   ", "start": 0, "end": 1}]},
        {"segments": [{"words": [{"word": "x", "start": "bad", "end": 1}]}]},
    ]
    for bad in bad_cases:
        with pytest.raises(transcripts.TranscriptFormatError):
            transcripts.encode_transcript(bad)

    data, _, _ = transcripts.encode_transcript(_sample_transcript())
    with pytest.raises(transcripts.TranscriptFormatError):
        transcripts.decode_transcript(data, format_name="unknown")
    with pytest.raises(transcripts.TranscriptFormatError):
        transcripts.decode_transcript(b"not gzip")


@pytest.mark.asyncio
async def test_worker_complete_strips_transcript_from_stored_result(monkeypatch):
    job_id = "00000000-0000-0000-0000-0000000000b1"
    pool = FakePool(fetchrow_results=[{"kind": "process", "payload": {}}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    monkeypatch.setenv("BLURB_API_KEY", "worker-secret")
    captured = {}

    async def fake_handler(_job_id, payload, result):
        captured["result"] = result

    monkeypatch.setattr(main, "handle_process_complete", fake_handler)
    body = {
        "publication_date": "2026-01-01",
        "duration_seconds": 12.5,
        "transcript": _sample_transcript(),
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://test"
    ) as client:
        res = await client.post(
            f"/worker/jobs/{job_id}/complete",
            json=body,
            headers={"X-API-Key": "worker-secret", "X-Worker-ID": "w1"},
        )
    assert res.status_code == 200
    assert captured["result"] == body
    update_sql, update_args = next(
        (sql, args) for sql, args in pool.fetchrow_calls if "UPDATE jobs" in sql
    )
    stored = json.loads(update_args[0])
    assert "transcript" not in stored
    assert stored == {"publication_date": "2026-01-01", "duration_seconds": 12.5}


@pytest.mark.asyncio
async def test_migrate_transcripts_uses_b2_then_job_fallback_and_strips_results():
    rows = [{"id": "ep-1"}, {"id": "ep-2"}, {"id": "ep-3"}]
    pool = FakePool(
        fetch_results=[rows],
        fetchrow_results=[
            {"transcript": _sample_transcript()},
            None,
        ],
        fetchval_results=[0],
        execute_result=lambda sql, args: "UPDATE 1" if "UPDATE jobs" in sql else "OK",
    )

    async def fake_download(episode_id):
        if episode_id == "ep-1":
            return _sample_transcript()
        return None

    stats = await migrate_transcripts.migrate_transcripts(pool, download_b2=fake_download)

    assert stats.candidates == 3
    assert stats.migrated_from_b2 == 1
    assert stats.migrated_from_job_result == 1
    assert stats.missing == ["ep-3"]
    assert stats.failed == []
    assert stats.jobs_stripped == 1

    upserts = [args for sql, args in pool.execute_calls if "INSERT INTO episode_transcripts" in sql]
    assert len(upserts) == 2
    assert {args[0] for args in upserts} == {"ep-1", "ep-2"}
    decoded = transcripts.decode_transcript(upserts[0][5], language=upserts[0][3])
    assert [w["word"] for w in decoded["segments"][0]["words"]] == [
        "hello",
        "world",
        "again",
        "now",
    ]
    cleanup = [sql for sql, _ in pool.execute_calls if "UPDATE jobs j" in sql]
    assert len(cleanup) == 1
    assert "episode_transcripts" in cleanup[0]


@pytest.mark.asyncio
async def test_migrate_transcripts_falls_back_when_b2_shape_is_invalid():
    pool = FakePool(
        fetch_results=[[{"id": "ep-1"}]],
        fetchrow_results=[{"transcript": _sample_transcript()}],
        fetchval_results=[0],
        execute_result=lambda sql, args: "UPDATE 1" if "UPDATE jobs" in sql else "OK",
    )

    async def fake_download(episode_id):
        return {"language": "en", "segments": "not a json array"}

    stats = await migrate_transcripts.migrate_transcripts(pool, download_b2=fake_download)
    assert stats.migrated_from_job_result == 1
    assert stats.migrated_from_b2 == 0
    assert stats.missing == []
    assert stats.failed == []


@pytest.mark.asyncio
async def test_migrate_transcripts_dry_run_does_not_write():
    pool = FakePool(
        fetch_results=[[{"id": "ep-1"}]],
        fetchval_results=[0],
    )

    async def fake_download(episode_id):
        return _sample_transcript()

    stats = await migrate_transcripts.migrate_transcripts(
        pool, download_b2=fake_download, dry_run=True
    )
    assert stats.dry_run is True
    assert stats.migrated_from_b2 == 1
    assert stats.jobs_stripped == 0
    assert pool.execute_calls == []
