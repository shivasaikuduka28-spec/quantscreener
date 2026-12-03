import os
import tempfile

# Tests always run offline against the synthetic market, with a throwaway DB.
os.environ["DATA_MODE"] = "synthetic"
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="qs-test-"), "test.db")
for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "TELEGRAM_BOT_TOKEN", "NTFY_TOPIC", "SMTP_HOST", "WEBHOOK_URL"):
    os.environ[k] = ""
