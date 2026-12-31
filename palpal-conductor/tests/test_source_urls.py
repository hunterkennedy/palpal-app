"""Tests for private feed/source URL encryption at rest."""

import base64
import json
from typing import Any

import pytest

import config
import db_migrations
import handlers
import job_queue
import main
import source_rebind
import source_urls
from tests.conftest import TEST_SOURCE_URL_ENCRYPTION_KEY
from tests.fakes import ConnectionPool, FakeConn, FakePool

VALID_KEY_HEX = TEST_SOURCE_URL_ENCRYPTION_KEY
VALID_KEY_BYTES = bytes.fromhex(VALID_KEY_HEX)
OTHER_KEY_HEX = "1f2e3d4c5b6a79880716253443526170f0e1d2c3b4a5968778695a4b3c2d1e0f"


# --------------------------------------------------------------------------- #
# Key parsing / resolution / config validation                                #
# --------------------------------------------------------------------------- #


def test_key_parsing_accepts_hex_standard_base64_and_urlsafe_base64():
    key = bytes([0xFB, 0xFF] + list(range(30)))  # produces +//-/_ differences in encodings
    encodings = [
        key.hex(),
        key.hex().upper(),
        base64.b64encode(key).decode("ascii"),
        base64.b64encode(key).decode("ascii").rstrip("="),
        base64.urlsafe_b64encode(key).decode("ascii"),
        base64.urlsafe_b64encode(key).decode("ascii").rstrip("="),
    ]
    for encoded in encodings:
        assert source_urls.parse_key(encoded) == key
    assert source_urls.parse_key(f"  {VALID_KEY_HEX}\n") == VALID_KEY_BYTES


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "short",
        "z" * 64,
        "00" * 32,  # all zero / weak
        "aa" * 32,  # repeated byte / weak
        "0123456789abcdef" * 2,  # repeated pattern / weak
        base64.b64encode(b"x" * 31).decode("ascii"),  # wrong length
        base64.b64encode(b"x" * 33).decode("ascii"),  # wrong length
        "changeme" * 8,
        "replace-with-a-real-key",
    ],
)
def test_key_parsing_rejects_missing_weak_and_invalid_keys(value):
    with pytest.raises(source_urls.SourceUrlKeyError):
        source_urls.parse_key(value)


def test_get_key_reads_env_and_secret_file(monkeypatch, tmp_path):
    monkeypatch.setenv("SOURCE_URL_ENCRYPTION_KEY", VALID_KEY_HEX)
    monkeypatch.delenv("SOURCE_URL_ENCRYPTION_KEY_FILE", raising=False)
    assert source_urls.get_key() == VALID_KEY_BYTES

    key_file = tmp_path / "source_url_encryption_key"
    key_file.write_text(
        base64.urlsafe_b64encode(VALID_KEY_BYTES).decode("ascii") + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SOURCE_URL_ENCRYPTION_KEY_FILE", str(key_file))
    monkeypatch.setenv("SOURCE_URL_ENCRYPTION_KEY", OTHER_KEY_HEX)
    # File wins over env.
    assert source_urls.get_key() == VALID_KEY_BYTES

    monkeypatch.setenv("SOURCE_URL_ENCRYPTION_KEY_FILE", str(tmp_path / "missing"))
    with pytest.raises(source_urls.SourceUrlKeyError, match="SOURCE_URL_ENCRYPTION_KEY_FILE"):
        source_urls.get_key()


def test_get_key_rejects_missing_env(monkeypatch):
    monkeypatch.delenv("SOURCE_URL_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("SOURCE_URL_ENCRYPTION_KEY_FILE", raising=False)
    with pytest.raises(source_urls.MissingSourceUrlKeyError, match="SOURCE_URL_ENCRYPTION_KEY"):
        source_urls.get_key()


def _config_base():
    return {
        "DATABASE_URL": "postgresql://palpal:realpassword123@localhost:5432/palpal",
        "CONDUCTOR_ADMIN_KEY": "a" * 20,
        "BLURB_API_KEY": "b" * 20,
        "SOURCE_URL_ENCRYPTION_KEY": VALID_KEY_HEX,
        "B2_DISABLED": "true",
    }


def test_startup_config_validates_source_url_key_env_and_file(tmp_path):
    config.validate_startup_config(_config_base())

    base = _config_base()
    base.pop("SOURCE_URL_ENCRYPTION_KEY")
    with pytest.raises(RuntimeError, match="SOURCE_URL_ENCRYPTION_KEY"):
        config.validate_startup_config(base)

    with pytest.raises(RuntimeError, match="SOURCE_URL_ENCRYPTION_KEY"):
        config.validate_startup_config({**_config_base(), "SOURCE_URL_ENCRYPTION_KEY": "short"})

    with pytest.raises(RuntimeError, match="SOURCE_URL_ENCRYPTION_KEY"):
        config.validate_startup_config({**_config_base(), "SOURCE_URL_ENCRYPTION_KEY": "00" * 32})

    key_file = tmp_path / "key"
    key_file.write_text(VALID_KEY_HEX + "\n", encoding="utf-8")
    file_base = _config_base()
    file_base.pop("SOURCE_URL_ENCRYPTION_KEY")
    file_base["SOURCE_URL_ENCRYPTION_KEY_FILE"] = str(key_file)
    config.validate_startup_config(file_base)

    with pytest.raises(RuntimeError, match="SOURCE_URL_ENCRYPTION_KEY"):
        config.validate_startup_config(
            {**base, "SOURCE_URL_ENCRYPTION_KEY_FILE": str(tmp_path / "missing")}
        )


# --------------------------------------------------------------------------- #
# Authenticated encryption primitives                                         #
# --------------------------------------------------------------------------- #


def test_encrypt_decrypt_roundtrip_uses_random_nonce_and_prefix():
    plaintext = "https://feeds.example/private/rss?token=top-secret"
    first = source_urls.encrypt(plaintext, "test:context")
    second = source_urls.encrypt(plaintext, "test:context")

    assert first.startswith("enc:v1:")
    assert second.startswith("enc:v1:")
    assert first != second
    assert plaintext not in first
    assert source_urls.decrypt(first, "test:context") == plaintext
    assert source_urls.decrypt(second, "test:context") == plaintext


def test_decrypt_passes_through_legacy_plaintext_without_key(monkeypatch):
    monkeypatch.delenv("SOURCE_URL_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("SOURCE_URL_ENCRYPTION_KEY_FILE", raising=False)
    legacy = "https://feeds.example/legacy?token=old"
    assert source_urls.decrypt(legacy, "any:context") == legacy
    assert source_urls.decrypt_job_payload("job-1", {"url": legacy}) == {"url": legacy}
    with pytest.raises(source_urls.MissingSourceUrlKeyError):
        source_urls.encrypt(legacy, "any:context")


def test_decrypt_rejects_tampering_wrong_key_and_wrong_context(monkeypatch):
    plaintext = "https://feeds.example/private?token=t"
    encrypted = source_urls.encrypt(plaintext, "jobs.payload:job-1:url")

    # Flip a ciphertext byte while keeping valid base64.
    raw = bytearray(base64.b64decode(encrypted[len(source_urls.CIPHERTEXT_PREFIX) :]))
    raw[-1] ^= 0x01
    tampered = source_urls.CIPHERTEXT_PREFIX + base64.b64encode(bytes(raw)).decode("ascii")
    with pytest.raises(source_urls.SourceUrlDecryptError, match="authentication"):
        source_urls.decrypt(tampered, "jobs.payload:job-1:url")

    with pytest.raises(source_urls.SourceUrlDecryptError, match="authentication"):
        source_urls.decrypt(encrypted, "jobs.payload:job-2:url")

    monkeypatch.setenv("SOURCE_URL_ENCRYPTION_KEY", OTHER_KEY_HEX)
    with pytest.raises(source_urls.SourceUrlDecryptError, match="authentication"):
        source_urls.decrypt(encrypted, "jobs.payload:job-1:url")

    with pytest.raises(source_urls.SourceUrlDecryptError, match="malformed"):
        source_urls.decrypt("enc:v1:not-valid-base64!!", "ctx")
    with pytest.raises(source_urls.SourceUrlDecryptError, match="Unsupported"):
        source_urls.decrypt("enc:v2:abc", "ctx")


def test_source_url_context_prevents_row_swapping():
    url = "https://feeds.example/private?token=t"
    first = source_urls.encrypt_source_url(url, "source-1")
    second = source_urls.encrypt_source_url(url, "source-2")
    assert first != second
    assert source_urls.decrypt_source_url(first, "source-1") == url
    assert source_urls.decrypt_source_url(second, "source-2") == url
    with pytest.raises(source_urls.SourceUrlDecryptError):
        source_urls.decrypt_source_url(first, "source-2")


def test_job_payload_and_result_url_fields_encrypt_recursively_and_idempotently():
    job_id = "job-1"
    payload = {
        "source_id": "src-1",
        "site": "rss",
        "url": "https://feeds.example/private?token=a",
        "current_url": "https://feeds.example/old?token=b",
        "source_url": "https://feeds.example/source?token=c",
        "title": "keep plaintext",
        "nested": {
            "feed_url": "https://feeds.example/feed?token=d",
            "icon": {"url": "https://img.example/icon.png"},
            "items": [{"thumbnail_url": "https://img.example/thumb.png"}],
        },
    }
    stored = source_urls.encrypt_job_payload(job_id, payload)
    serialized = json.dumps(stored)
    for secret_url in (
        "token=a",
        "token=b",
        "token=c",
        "feed?token=d",
        "icon.png",
        "thumb.png",
    ):
        assert secret_url not in serialized
    assert stored["source_id"] == "src-1"
    assert stored["title"] == "keep plaintext"
    assert all(
        value.startswith("enc:v1:")
        for value in (
            stored["url"],
            stored["current_url"],
            stored["source_url"],
            stored["nested"]["feed_url"],
            stored["nested"]["icon"]["url"],
            stored["nested"]["items"][0]["thumbnail_url"],
        )
    )
    # Idempotent: re-encrypting does not double-encrypt.
    assert source_urls.encrypt_job_payload(job_id, stored) == stored
    assert source_urls.decrypt_job_payload(job_id, stored) == payload

    # Ciphertext cannot be swapped between fields because AAD includes the path.
    swapped = dict(stored)
    swapped["url"], swapped["current_url"] = swapped["current_url"], swapped["url"]
    with pytest.raises(source_urls.SourceUrlDecryptError):
        source_urls.decrypt_job_payload(job_id, swapped)

    # Ciphertext cannot be moved to another job row.
    with pytest.raises(source_urls.SourceUrlDecryptError):
        source_urls.decrypt_job_payload("job-2", stored)

    result = {
        "entries": [{"video_id": "v1", "title": "ok"}],
        "from": {"site": "rss", "url": "https://old.example/feed?token=x"},
        "to": {"site": "rss", "url": "https://new.example/feed?token=y"},
    }
    stored_result = source_urls.encrypt_job_result(job_id, result)
    assert "token=x" not in json.dumps(stored_result)
    assert "token=y" not in json.dumps(stored_result)
    assert stored_result["entries"] == result["entries"]
    assert source_urls.decrypt_job_result(job_id, stored_result) == result
    assert source_urls.encrypt_job_result(job_id, stored_result) == stored_result


def test_url_field_walker_handles_mixed_case_digits_and_url_arrays():
    job_id = "00000000-0000-0000-0000-0000000000aa"
    payload = {
        "URL": "https://feeds.example/one?token=a",
        "Feed_Url": ["https://feeds.example/two?token=b", "https://feeds.example/three?token=c"],
        "source2_url": {"nested_url": ["https://feeds.example/four?token=d"]},
        "items": [{"Thumb_URL": "https://img.example/five.png"}],
        "keep": "plain",
    }
    stored = source_urls.encrypt_job_payload(job_id, payload)
    serialized = json.dumps(stored)
    for secret in ("token=a", "token=b", "token=c", "token=d", "five.png"):
        assert secret not in serialized
    assert stored["keep"] == "plain"
    assert all(value.startswith("enc:v1:") for value in stored["Feed_Url"])
    assert stored["source2_url"]["nested_url"][0].startswith("enc:v1:")
    assert source_urls.decrypt_job_payload(job_id, stored) == payload


def test_plaintext_url_sql_pattern_matches_is_url_field_semantics():
    import re

    pattern = re.compile(source_urls._PLAINTEXT_URL_JSON_PATTERN)
    matching_json = [
        json.dumps({"url": "https://feeds.example/a"}),
        json.dumps({"URL": "https://feeds.example/a"}),
        json.dumps({"Feed_Url": "https://feeds.example/a"}),
        json.dumps({"source2_url": "https://feeds.example/a"}),
        json.dumps({"feed_url": ["https://feeds.example/a"]}),
    ]
    for raw in matching_json:
        assert pattern.search(raw), raw
    encrypted = source_urls.encrypt("https://feeds.example/a", "test:ctx")
    assert pattern.search(json.dumps({"feed_url": [encrypted, "https://feeds.example/b"]}))
    assert not pattern.search(json.dumps({"url": encrypted}))
    assert not pattern.search(json.dumps({"urls": ["https://feeds.example/a"]}))
    assert not pattern.search(json.dumps({"pending_url": None}))


def test_uuid_aad_contexts_are_canonicalized_case_insensitively():
    job_upper = "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE"
    job_lower = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    source_upper = "ABCDEF01-2345-6789-ABCD-EF0123456789"
    source_lower = source_upper.lower()
    assert source_urls.source_url_context(job_upper) == source_urls.source_url_context(job_lower)
    assert source_urls.source_url_context("source-1") == "sources.url:source-1"

    encrypted_payload = source_urls.encrypt_job_payload(
        job_upper, {"url": "https://feeds.example/job?token=t"}
    )
    assert source_urls.decrypt_job_payload(job_lower, encrypted_payload) == {
        "url": "https://feeds.example/job?token=t"
    }
    encrypted_result = source_urls.encrypt_job_result(
        job_lower, {"to": {"url": "https://feeds.example/result?token=r"}}
    )
    assert source_urls.decrypt_job_result(job_upper, encrypted_result) == {
        "to": {"url": "https://feeds.example/result?token=r"}
    }

    encrypted_source = source_urls.encrypt_source_url(
        "https://feeds.example/source?token=s", source_upper
    )
    assert (
        source_urls.decrypt_source_url(encrypted_source, source_lower)
        == "https://feeds.example/source?token=s"
    )


# --------------------------------------------------------------------------- #
# Backfill                                                                    #
# --------------------------------------------------------------------------- #


def _has_plaintext_url(value):
    def _url_value_has_plaintext(item):
        if isinstance(item, str):
            return not source_urls.is_encrypted(item)
        if isinstance(item, list):
            return any(_url_value_has_plaintext(sub) for sub in item)
        if isinstance(item, dict):
            return _has_plaintext_url(item)
        return False

    if isinstance(value, dict):
        for key, item in value.items():
            if source_urls.is_url_field(key):
                if _url_value_has_plaintext(item):
                    return True
            elif _has_plaintext_url(item):
                return True
        return False
    if isinstance(value, list):
        return any(_has_plaintext_url(item) for item in value)
    return False


class InMemoryBackfillConn:
    """Minimal asyncpg-like fake implementing the backfill SQL shapes."""

    def __init__(self, sources, jobs, *, already_encrypted_source=None):
        self.sources = dict(sources)
        self.jobs = {
            job_id: {"payload": payload, "result": result}
            for job_id, (payload, result) in jobs.items()
        }
        self.settings: dict[str, str] = {}
        self.execute_calls = []
        self.fetch_calls = []
        self.fetchval_calls = []
        self.lock_calls = []
        self.unlock_calls = []
        if already_encrypted_source:
            self.sources.update(already_encrypted_source)

    async def fetchval(self, sql, *args):
        self.fetchval_calls.append((sql, args))
        if "FROM settings" in sql:
            return 1 if args and args[0] in self.settings else None
        return None

    async def fetch(self, sql, *args):
        self.fetch_calls.append((sql, args))
        if "FROM sources" in sql:
            _pattern, last_id, limit = args
            rows = [
                {"id": source_id, "url": url}
                for source_id, url in sorted(self.sources.items())
                if not url.startswith("enc:v1:") and (last_id is None or source_id > last_id)
            ]
            return rows[:limit]
        if "FROM jobs" in sql and "payload::text" in sql:
            _pattern, last_id, limit = args
            rows = [
                {"id": job_id, "payload": job["payload"]}
                for job_id, job in sorted(self.jobs.items())
                if _has_plaintext_url(job["payload"]) and (last_id is None or job_id > last_id)
            ]
            return rows[:limit]
        if "FROM jobs" in sql and "result::text" in sql:
            _pattern, last_id, limit = args
            rows = [
                {"id": job_id, "result": job["result"]}
                for job_id, job in sorted(self.jobs.items())
                if job["result"] is not None
                and _has_plaintext_url(job["result"])
                and (last_id is None or job_id > last_id)
            ]
            return rows[:limit]
        return []

    async def execute(self, sql, *args):
        self.execute_calls.append((sql, args))
        if "pg_advisory_unlock" in sql:
            self.unlock_calls.append(args)
            return True
        if "pg_advisory_lock" in sql:
            self.lock_calls.append(args)
            return "SELECT 1"
        if "INSERT INTO settings" in sql:
            key, value = args
            self.settings[key] = value
            return "INSERT 0 1"
        if "UPDATE sources" in sql:
            source_ids, old_urls, new_urls = args
            changed = 0
            for source_id, old_url, new_url in zip(source_ids, old_urls, new_urls, strict=False):
                if self.sources.get(source_id) == old_url:
                    self.sources[source_id] = new_url
                    changed += 1
            return f"UPDATE {changed}"
        if "SET payload" in sql:
            job_ids, old_payloads, payloads = args
            changed = 0
            for job_id, old_payload, payload in zip(job_ids, old_payloads, payloads, strict=False):
                if self.jobs[job_id]["payload"] == json.loads(old_payload):
                    self.jobs[job_id]["payload"] = json.loads(payload)
                    changed += 1
            return f"UPDATE {changed}"
        if "SET result" in sql:
            job_ids, old_results, results = args
            changed = 0
            for job_id, old_result, result in zip(job_ids, old_results, results, strict=False):
                if self.jobs[job_id]["result"] == json.loads(old_result):
                    self.jobs[job_id]["result"] = json.loads(result)
                    changed += 1
            return f"UPDATE {changed}"
        return "OK"

    def transaction(self):
        conn = self

        class _Tx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *args):
                return False

        return _Tx()


class InMemoryBackfillPool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        conn = self.conn

        class _Acquire:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *args):
                return False

        return _Acquire()


@pytest.mark.asyncio
async def test_backfill_encrypts_plaintext_rows_in_batches_and_is_idempotent(caplog):
    sources = {
        "s1": "https://feed.example/one?token=aaa",
        "s2": "https://feed.example/two?token=bbb",
        "s3": "https://feed.example/three?token=ccc",
    }
    already_encrypted = source_urls.encrypt_source_url(
        "https://feed.example/already?token=ddd", "s4"
    )
    jobs = {
        "j1": (
            {
                "source_id": "s1",
                "site": "rss",
                "url": "https://feed.example/job?token=eee",
                "current_url": "https://feed.example/current?token=fff",
                "title": "keep",
            },
            {"entries": [], "icon": {"url": "https://img.example/icon.png"}},
        ),
        "j2": (
            {"episode_id": "e1", "site": "rss", "url": "https://feed.example/job2?token=ggg"},
            {
                "from": {"url": "https://feed.example/from?token=hhh"},
                "to": {"url": "https://feed.example/to?token=iii"},
            },
        ),
        "j3": (
            {"episode_id": "e2", "site": "youtube"},
            {"entries": [{"title": "no urls"}]},
        ),
    }
    conn = InMemoryBackfillConn(sources, jobs, already_encrypted_source={"s4": already_encrypted})
    pool = InMemoryBackfillPool(conn)

    with caplog.at_level("INFO", logger="source_urls"):
        first = await source_urls.backfill_encrypted_urls(pool, batch_size=2)

    assert first == {"sources_urls": 3, "job_payload_urls": 2, "job_result_urls": 2}
    assert all(value.startswith("enc:v1:") for value in conn.sources.values())
    assert conn.sources["s4"] == already_encrypted
    for source_id, plaintext in (
        ("s1", "https://feed.example/one?token=aaa"),
        ("s2", "https://feed.example/two?token=bbb"),
        ("s3", "https://feed.example/three?token=ccc"),
    ):
        assert source_urls.decrypt_source_url(conn.sources[source_id], source_id) == plaintext

    stored_payload = conn.jobs["j1"]["payload"]
    assert stored_payload["title"] == "keep"
    assert "token=eee" not in json.dumps(stored_payload)
    assert "token=fff" not in json.dumps(stored_payload)
    assert source_urls.decrypt_job_payload("j1", stored_payload) == jobs["j1"][0]
    stored_result = conn.jobs["j1"]["result"]
    assert stored_result["entries"] == []
    assert "icon.png" not in json.dumps(stored_result)
    assert source_urls.decrypt_job_result("j1", stored_result) == jobs["j1"][1]
    assert "token=hhh" not in json.dumps(conn.jobs["j2"]["result"])
    assert source_urls.decrypt_job_result("j2", conn.jobs["j2"]["result"]) == jobs["j2"][1]
    assert conn.jobs["j3"]["payload"] == jobs["j3"][0]
    assert conn.jobs["j3"]["result"] == jobs["j3"][1]

    assert "https://" not in caplog.text
    assert VALID_KEY_HEX not in caplog.text

    assert conn.settings[source_urls.BACKFILL_MARKER_KEY] == source_urls.BACKFILL_MARKER_VALUE
    assert conn.lock_calls == [(source_urls.BACKFILL_LOCK_KEY,)]
    assert conn.unlock_calls == [(source_urls.BACKFILL_LOCK_KEY,)]
    assert source_urls.BACKFILL_LOCK_KEY != db_migrations.MIGRATION_LOCK_KEY

    execute_count = len(conn.execute_calls)
    second = await source_urls.backfill_encrypted_urls(pool, batch_size=2)
    assert second == {"sources_urls": 0, "job_payload_urls": 0, "job_result_urls": 0}
    assert len(conn.execute_calls) == execute_count


@pytest.mark.asyncio
async def test_backfill_mixed_case_arrays_marker_and_force_override(monkeypatch):
    sources = {"s1": "https://feed.example/one?token=a"}
    jobs: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
        "j1": (
            {
                "URL": "https://feed.example/direct?token=b",
                "Feed_Url": [
                    "https://feed.example/array1?token=c",
                    "https://feed.example/array2?token=d",
                ],
                "source2_url": {"nested_url": ["https://feed.example/nested?token=e"]},
            },
            {"entries": []},
        )
    }
    conn = InMemoryBackfillConn(sources, jobs)
    pool = InMemoryBackfillPool(conn)

    first = await source_urls.backfill_encrypted_urls(pool, batch_size=1)
    assert first == {"sources_urls": 1, "job_payload_urls": 1, "job_result_urls": 0}
    assert "token=b" not in json.dumps(conn.jobs["j1"]["payload"])
    assert "token=c" not in json.dumps(conn.jobs["j1"]["payload"])
    assert "token=d" not in json.dumps(conn.jobs["j1"]["payload"])
    assert "token=e" not in json.dumps(conn.jobs["j1"]["payload"])
    assert source_urls.BACKFILL_MARKER_KEY in conn.settings

    # Already complete: subsequent startup returns immediately without scanning.
    execute_count = len(conn.execute_calls)
    assert await source_urls.backfill_encrypted_urls(pool, batch_size=1) == {
        "sources_urls": 0,
        "job_payload_urls": 0,
        "job_result_urls": 0,
    }
    assert len(conn.execute_calls) == execute_count

    # A new plaintext row is skipped while the marker exists, unless forced.
    conn.sources["s2"] = "https://feed.example/new?token=f"
    skipped = await source_urls.backfill_encrypted_urls(pool, batch_size=1)
    assert skipped["sources_urls"] == 0
    assert conn.sources["s2"].startswith("https://")

    monkeypatch.setenv(source_urls.FORCE_BACKFILL_ENV, "1")
    forced = await source_urls.backfill_encrypted_urls(pool, batch_size=1)
    assert forced["sources_urls"] == 1
    assert source_urls.decrypt_source_url(conn.sources["s2"], "s2") == (
        "https://feed.example/new?token=f"
    )
    assert source_urls.BACKFILL_MARKER_KEY in conn.settings


@pytest.mark.asyncio
async def test_backfill_failure_does_not_mark_complete_and_unlocks(caplog):
    class FailingConn(InMemoryBackfillConn):
        async def execute(self, sql, *args):
            if "UPDATE sources" in sql:
                raise RuntimeError("disk full")
            return await super().execute(sql, *args)

    conn = FailingConn({"s1": "https://feed.example/x?token=a"}, {})
    pool = InMemoryBackfillPool(conn)
    with pytest.raises(RuntimeError, match="disk full"):
        await source_urls.backfill_encrypted_urls(pool, batch_size=1)
    assert source_urls.BACKFILL_MARKER_KEY not in conn.settings
    assert conn.unlock_calls == [(source_urls.BACKFILL_LOCK_KEY,)]


@pytest.mark.asyncio
async def test_backfill_optimistic_guard_skips_concurrently_modified_row(caplog):
    class RacingConn(InMemoryBackfillConn):
        async def execute(self, sql, *args):
            if "SET payload" in sql:
                # Simulate another writer changing the row after it was read.
                self.jobs["j1"]["payload"] = {"url": "https://other.example/updated?token=other"}
                self.execute_calls.append((sql, args))
                return "UPDATE 0"
            return await super().execute(sql, *args)

    conn = RacingConn(
        {},
        {"j1": ({"url": "https://feed.example/old?token=old"}, None)},
    )
    pool = InMemoryBackfillPool(conn)
    with caplog.at_level("WARNING", logger="source_urls"):
        counts = await source_urls.backfill_encrypted_urls(pool, batch_size=1)

    assert counts["job_payload_urls"] == 0
    assert conn.jobs["j1"]["payload"] == {"url": "https://other.example/updated?token=other"}
    assert source_urls.BACKFILL_MARKER_KEY not in conn.settings
    update_sql = next(sql for sql, _ in conn.execute_calls if "SET payload" in sql)
    assert "j.payload = v.old_payload::jsonb" in update_sql
    assert any("concurrently modified" in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
async def test_backfill_handles_full_scan_across_many_batches():
    sources = {f"s{i:03d}": f"https://feed.example/{i}?token={i}" for i in range(40)}
    jobs = {
        f"j{i:03d}": (
            {"feed_url": [f"https://feed.example/j{i}?token={i}"]},
            {"icon": {"url": f"https://img.example/{i}.png"}},
        )
        for i in range(40)
    }
    conn = InMemoryBackfillConn(sources, jobs)
    pool = InMemoryBackfillPool(conn)
    counts = await source_urls.backfill_encrypted_urls(pool, batch_size=3)
    assert counts == {"sources_urls": 40, "job_payload_urls": 40, "job_result_urls": 40}
    assert all(url.startswith("enc:v1:") for url in conn.sources.values())
    assert source_urls.BACKFILL_MARKER_KEY in conn.settings


# --------------------------------------------------------------------------- #
# Job write/read boundaries                                                   #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_create_job_encrypts_payload_url_and_decrypts_for_worker(monkeypatch):
    pool = FakePool(fetchrow_results=[{"id": "returned-id"}])
    monkeypatch.setattr(job_queue.db, "get_pool", lambda: pool)
    plaintext_url = "https://feeds.example/private?token=secret"
    await job_queue._create_job(
        "discover",
        {"source_id": "src-1", "site": "rss", "url": plaintext_url, "title": "keep"},
        source_id="src-1",
    )
    sql, args = pool.fetchrow_calls[0]
    assert "INSERT INTO jobs" in sql
    job_id, kind, stored_payload, episode_id, source_id = args
    assert kind == "discover" and episode_id is None and source_id == "src-1"
    assert stored_payload["url"].startswith("enc:v1:")
    assert "token=secret" not in json.dumps(stored_payload)
    assert stored_payload["title"] == "keep"
    assert source_urls.decrypt_job_payload(job_id, stored_payload)["url"] == plaintext_url

    # The worker claim route decrypts payload before returning it to blurb.
    claim_pool = FakePool(
        fetchrow_results=[{"id": job_id, "kind": "discover", "payload": stored_payload}]
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: claim_pool)
    monkeypatch.setattr(main.compat, "call", lambda name, *a, **kw: False)

    async def noop_heartbeat(*args, **kwargs):
        return None

    monkeypatch.setattr(main.worker_status, "record_heartbeat", noop_heartbeat)
    claimed = await main.worker_next_job(_key="worker-key", x_worker_id=None)
    assert claimed["id"] == job_id
    assert claimed["payload"]["url"] == plaintext_url
    assert "enc:v1:" not in json.dumps(claimed["payload"])


@pytest.mark.asyncio
async def test_worker_complete_encrypts_stored_result_but_hands_handler_plaintext(monkeypatch):
    job_id = "00000000-0000-0000-0000-0000000000a1"
    plaintext_url = "https://feeds.example/private?token=secret"
    stored_payload = source_urls.encrypt_job_payload(
        job_id, {"source_id": "src-1", "site": "rss", "url": plaintext_url}
    )
    pool = FakePool(fetchrow_results=[{"kind": "discover", "payload": stored_payload}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    monkeypatch.setenv("BLURB_API_KEY", "worker-secret")
    captured = {}

    async def fake_handler(_job_id, payload, result):
        captured["payload"] = payload
        captured["result"] = result

    monkeypatch.setattr(main, "handle_discover_complete", fake_handler)

    import httpx

    result_body = {
        "entries": [{"video_id": "v1", "title": "ok"}],
        "source_url": plaintext_url,
        "icon": {"url": "https://img.example/icon.png", "content_type": "image/png"},
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://test"
    ) as client:
        res = await client.post(
            f"/worker/jobs/{job_id}/complete",
            json=result_body,
            headers={"X-API-Key": "worker-secret", "X-Worker-ID": "w1"},
        )
    assert res.status_code == 200
    assert res.json() == {"status": "accepted", "kind": "discover"}

    # Handler got plaintext payload/result.
    assert captured["payload"]["url"] == plaintext_url
    assert captured["result"] == result_body

    update_sql, update_args = next(
        (sql, args) for sql, args in pool.fetchrow_calls if "UPDATE jobs" in sql
    )
    stored_result_json = update_args[0]
    assert "token=secret" not in stored_result_json
    assert "icon.png" not in stored_result_json
    stored_result = json.loads(stored_result_json)
    assert stored_result["entries"] == [{"video_id": "v1", "title": "ok"}]
    assert "icon" not in stored_result
    expected_stored = {key: value for key, value in result_body.items() if key != "icon"}
    assert source_urls.decrypt_job_result(job_id, stored_result) == expected_stored


@pytest.mark.asyncio
async def test_worker_fail_hands_handler_decrypted_payload(monkeypatch):
    job_id = "00000000-0000-0000-0000-0000000000a2"
    plaintext_url = "https://feeds.example/private?token=secret"
    stored_payload = source_urls.encrypt_job_payload(
        job_id, {"episode_id": "ep-1", "site": "rss", "url": plaintext_url}
    )
    pool = FakePool(fetchrow_results=[{"kind": "process", "payload": stored_payload}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    monkeypatch.setenv("BLURB_API_KEY", "worker-secret")
    captured = {}

    async def fake_fail(_job_id, payload, error, error_type):
        captured["payload"] = payload
        captured["error"] = error

    monkeypatch.setattr(main, "handle_process_fail", fake_fail)
    import httpx

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://test"
    ) as client:
        res = await client.post(
            f"/worker/jobs/{job_id}/fail",
            json={"error": "boom", "error_type": "other"},
            headers={"X-API-Key": "worker-secret", "X-Worker-ID": "w1"},
        )
    assert res.status_code == 200
    assert captured["payload"]["url"] == plaintext_url
    assert captured["error"] == "boom"


@pytest.mark.asyncio
async def test_summarize_dry_run_encrypts_rebind_plan_urls(monkeypatch):
    job_id = "00000000-0000-0000-0000-0000000000a3"
    pool = FakePool()
    monkeypatch.setattr(handlers.db, "get_pool", lambda: pool)

    plan: dict[str, Any] = {
        "kind": "source_rebind",
        "source_id": "src-1",
        "from": {"site": "rss", "url": "https://old.example/feed?token=old"},
        "to": {
            "site": "rss",
            "url": "https://new.example/feed?token=new",
            "name": "New",
            "enabled": True,
            "filters": {},
        },
        "entries": [],
        "matches": [],
        "entry_count": 0,
        "matched": 0,
        "would_add": 0,
        "would_orphan": 0,
        "ambiguous_count": 0,
    }

    async def fake_build(*args, **kwargs):
        return dict(plan)

    monkeypatch.setattr(handlers, "build_reconcile_plan", fake_build)
    payload = {"reconcile": True, "dry_run": True}
    source = {"id": "src-1", "url": "https://old.example/feed?token=old", "filters": {}}
    await handlers._summarize_dry_run(job_id, source, [], payload)

    sql, args = pool.execute_calls[0]
    assert "UPDATE jobs SET result" in sql
    stored = args[0]
    assert stored["from"]["url"].startswith("enc:v1:")
    assert "token=old" not in json.dumps(stored)
    assert "token=new" not in json.dumps(stored)
    decrypted = source_urls.decrypt_job_result(job_id, stored)
    assert decrypted["from"]["url"] == plan["from"]["url"]
    assert decrypted["to"]["url"] == plan["to"]["url"]


@pytest.mark.asyncio
async def test_apply_source_rebind_decrypts_preview_and_encrypts_new_source_url(monkeypatch):
    job_id = "00000000-0000-0000-0000-0000000000a4"
    source_id = "00000000-0000-0000-0000-0000000000b1"
    old_url = "https://old.example/feed?token=old"
    new_url = "https://www.patreon.com/api/rss/u/1/feed?token=new"

    payload = {
        "reconcile": True,
        "dry_run": True,
        "current_url": old_url,
    }
    plan = {
        "kind": "source_rebind",
        "source_id": source_id,
        "from": {"site": "rss", "url": old_url},
        "to": {
            "site": "rss",
            "url": new_url,
            "name": "PAL Patreon RSS",
            "enabled": True,
            "filters": {},
        },
        "entries": [],
        "matches": [],
        "metadata": {},
        "matched": 0,
        "would_orphan": 0,
    }
    conn = FakeConn(
        fetchrow_results=[
            {
                "id": job_id,
                "kind": "discover",
                "status": "completed",
                "payload": source_urls.encrypt_job_payload(job_id, payload),
                "result": source_urls.encrypt_job_result(job_id, plan),
                "created_at": None,
                "finished_at": None,
            },
            {
                "id": source_id,
                "podcast_id": "pal",
                "name": "Old RSS",
                "site": "rss",
                "url": source_urls.encrypt_source_url(old_url, source_id),
                "enabled": True,
                "filters": {},
            },
        ],
        fetchval_results=[None, None, None],
        execute_result="UPDATE 1",
    )
    monkeypatch.setattr(source_rebind.db, "get_pool", lambda: ConnectionPool(conn))
    monkeypatch.setattr(source_rebind.caches, "bust_podcasts_cache", lambda: None)

    async def fake_apply_discovery_results(*args, **kwargs):
        return [], 0

    monkeypatch.setattr(source_rebind, "apply_discovery_results", fake_apply_discovery_results)

    counts = await source_rebind.apply_source_rebind(source_id, job_id, auto_queue=False)
    assert counts["source_id"] == source_id
    update_sql, update_args = next(
        (sql, args) for sql, args in conn.execute_calls if "UPDATE sources" in sql
    )
    assert "url = $3" in update_sql
    stored_url = update_args[2]
    assert stored_url.startswith("enc:v1:")
    assert "token=new" not in stored_url
    assert source_urls.decrypt_source_url(stored_url, source_id) == new_url
    assert update_args[6] == "patreon"

    chunk_sync = [
        (sql, args)
        for sql, args in conn.execute_calls
        if "UPDATE transcript_chunks" in sql and "FROM episodes" in sql
    ]
    assert len(chunk_sync) == 1
    assert chunk_sync[0][1] == (source_id, "patreon", "PAL Patreon RSS")


# --------------------------------------------------------------------------- #
# Admin response / redaction checks                                           #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_admin_podcast_list_decrypts_source_url(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY", "admin-secret")
    plaintext_url = "https://feeds.example/private?token=secret"
    import httpx

    pool = FakePool(
        fetch_results=[
            [
                {
                    "id": "pal",
                    "display_name": "PAL",
                    "enabled": True,
                    "display_order": 1,
                    "priority": 0,
                    "source_count": 1,
                    "total": 0,
                    "discovered": 0,
                    "downloading": 0,
                    "processed": 0,
                    "failed": 0,
                    "orphaned": 0,
                    "blacklisted": 0,
                }
            ],
            [
                {
                    "id": "s1",
                    "podcast_id": "pal",
                    "name": "RSS",
                    "site": "rss",
                    "url": source_urls.encrypt_source_url(plaintext_url, "s1"),
                    "enabled": True,
                    "filters": {},
                    "episode_count": 0,
                    "processed": 0,
                    "problems": 0,
                    "last_discover_status": None,
                    "last_discover_at": None,
                    "last_discover_error": None,
                }
            ],
        ]
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://test"
    ) as client:
        res = await client.get("/admin/podcasts", headers={"Authorization": "Bearer admin-secret"})
    assert res.status_code == 200
    body = res.json()
    assert body[0]["sources"][0]["url"] == plaintext_url
    assert "enc:v1:" not in json.dumps(body)


@pytest.mark.asyncio
async def test_admin_job_detail_redacts_encrypted_payload_and_result_urls(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY", "admin-secret")
    job_id = "00000000-0000-0000-0000-0000000000a5"
    plaintext_url = "https://feeds.example/private?token=secret"
    encrypted_payload = source_urls.encrypt_job_payload(
        job_id, {"site": "rss", "url": plaintext_url, "title": "keep"}
    )
    encrypted_result = source_urls.encrypt_job_result(
        job_id,
        {
            "from": {"url": "https://old.example/feed"},
            "to": {"url": "https://new.example/feed"},
            "entries": [{"title": "ok"}],
        },
    )
    row = {
        "id": job_id,
        "kind": "discover",
        "status": "completed",
        "error": None,
        "error_type": None,
        "created_at": None,
        "claimed_at": None,
        "finished_at": None,
        "attempts": 1,
        "priority": 0,
        "claimed_by_worker": "worker-1",
        "progress": {},
        "progress_at": None,
        "payload": encrypted_payload,
        "has_result": True,
        "dry_run_result": encrypted_result,
        "episode_id": None,
        "episode_title": None,
        "episode_podcast": None,
        "source_id": None,
        "source_name": None,
        "source_podcast": None,
    }
    pool = FakePool(fetchrow_results=[row], fetch_results=[[]])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    import httpx

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://test"
    ) as client:
        res = await client.get(
            f"/admin/jobs/{job_id}", headers={"Authorization": "Bearer admin-secret"}
        )
    assert res.status_code == 200
    body = res.json()
    assert body["payload"]["url"] == "[redacted]"
    assert body["payload"]["title"] == "keep"
    assert body["dry_run_result"]["from"]["url"] == "[redacted]"
    assert body["dry_run_result"]["to"]["url"] == "[redacted]"
    assert body["dry_run_result"]["entries"][0]["title"] == "ok"
    serialized = json.dumps(body)
    assert "enc:v1:" not in serialized
    assert "token=secret" not in serialized
