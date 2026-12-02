"""Isolated NewsMasterAI application for browser tests. Never loads the private .env."""
import os
import sys
import tempfile
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main():
    with tempfile.TemporaryDirectory(prefix="newsmaster-ui-test-") as temp:
        os.environ.update(NEWSMASTER_DATA_DIR=str(Path(temp) / "data"),
                          NEWSMASTER_ENV_FILE=str(Path(temp) / "no-private-config"),
                          NEWSMASTER_NO_SCHEDULER="1", NEWSMASTER_INSTANCE="playwright-isolated-fixture")
        for key in ("OPENAI_API_KEY", "BARK_DEVICE_KEY"):
            os.environ.pop(key, None)
        from backend.app import db, news_store, windows_vault
        from backend.app.main import app, initialize
        initialize()
        with db.write() as conn:
            source = db.one(conn, "SELECT * FROM sources WHERE kind='official' ORDER BY id LIMIT 1")
            sample = {"title": "界面测试 · 模型发版记录", "summary": "用于浏览器验收的合成测试记录。",
                      "content": "这段采集正文仅用于本地界面测试。", "url": "https://example.org/news/ui-fixture",
                      "author": "", "published_at": db.now(), "updated_at": db.now()}
            news_store.ingest(conn, source, sample)
        if os.getenv("NEWSMASTER_TEST_STATIC_ROOT"):
            db.ROOT = Path(os.environ["NEWSMASTER_TEST_STATIC_ROOT"]).resolve()
        try:
            uvicorn.run(app, host="127.0.0.1", port=18765, access_log=False)
        finally:
            for service in ("openai", "bark"):
                windows_vault.remove(service)


if __name__ == "__main__":
    main()
