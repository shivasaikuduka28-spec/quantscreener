import os
import tempfile

import httpx
import pytest

# Tests always run offline against the synthetic market, with a throwaway DB.
os.environ["DATA_MODE"] = "synthetic"
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="qs-test-"), "test.db")
for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "TELEGRAM_BOT_TOKEN", "NTFY_TOPIC", "SMTP_HOST", "WEBHOOK_URL"):
    os.environ[k] = ""


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Real connections fail at once, so a test can't hang on, or depend on, a
    server. Mock transports and the app's own test client are not affected."""
    def refuse(self, request):
        raise httpx.ConnectError(f"the tests are offline: {request.url.host}")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
