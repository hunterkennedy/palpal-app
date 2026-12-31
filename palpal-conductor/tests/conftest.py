import sys
from pathlib import Path

import pytest

# Allow running pytest from the repo root as well as palpal-conductor/.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Fixed CI/test-only AES-256-GCM key (64 hex chars = 32 random bytes).
TEST_SOURCE_URL_ENCRYPTION_KEY = (
    "8f8ca92fdc3ca3e249c03cce9bf0a030afbe071f75906c28d9700afb40b6142d"  # gitleaks:allow
)


@pytest.fixture(autouse=True)
def _test_source_url_encryption_key(monkeypatch):
    monkeypatch.setenv("SOURCE_URL_ENCRYPTION_KEY", TEST_SOURCE_URL_ENCRYPTION_KEY)
    monkeypatch.delenv("SOURCE_URL_ENCRYPTION_KEY_FILE", raising=False)
    # Existing route tests use fake hostnames (feed.example, ...) that cannot
    # resolve offline; production defaults to fail-closed DNS validation.
    monkeypatch.setenv("ALLOW_UNRESOLVED_RSS_HOSTS", "true")
