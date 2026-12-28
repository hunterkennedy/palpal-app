from analytics import _clean_id, _clean_ids, normalize_query


def test_normalize_query_rejects_pii_and_sensitive_patterns():
    assert normalize_query("email me at person@example.com") is None
    assert normalize_query("visit https://example.com/private") is None
    assert normalize_query("visit www.example.com") is None
    assert normalize_query("call 555-123-4567") is None
    assert normalize_query("account 1234567") is None


def test_normalize_query_normalizes_and_truncates():
    assert normalize_query("  Hello\x00   WORLD  ") == "hello world"
    long_query = "a" * 300
    normalized = normalize_query(long_query)
    assert normalized is not None
    assert len(normalized) == 200
    assert normalize_query("") is None


def test_clean_ids_bounds_and_deduplicates():
    assert _clean_id("  ") is None
    assert _clean_id("x" * 101) is None
    cleaned = _clean_ids(["one", "one", "two", "x" * 101, "three"])
    assert cleaned == ["one", "two", "three"]
