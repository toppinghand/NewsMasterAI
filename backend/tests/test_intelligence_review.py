"""跨模块回归，所有数据库、备份与记录均位于 pytest 临时目录。"""

import asyncio
from types import SimpleNamespace

import pytest

from backend.app import db, intelligence, maintenance, news, scheduler, workspace


@pytest.fixture
def archive(tmp_path, monkeypatch):
    old_engine, old_dir = db.engine, db.DATA_DIR
    db.configure(tmp_path / "data")
    for name in ("OPENAI_API_KEY", "BARK_DEVICE_KEY", "NEWSMASTER_HEARTBEAT_URL"):
        monkeypatch.delenv(name, raising=False)
    workspace.init()
    news.init()
    intelligence.init()
    with db.write() as c:
        c.exec_driver_sql("UPDATE sources SET enabled=0")
    yield
    db.engine.dispose()
    db.engine, db.DATA_DIR = old_engine, old_dir


def test_snapshot_checks_free_capacity_before_copy(archive, monkeypatch):
    monkeypatch.setattr(maintenance.shutil, "disk_usage", lambda path: SimpleNamespace(free=1))
    with pytest.raises(OSError, match="空间不足"):
        maintenance.snapshot()
    assert not list(maintenance.backup_dir().glob("*.partial"))
    assert not list(maintenance.backup_dir().glob("*.sqlite3"))
    with db.read() as c:
        assert c.exec_driver_sql("PRAGMA quick_check").scalar() == "ok"


def test_stale_tracking_match_cannot_send_later_revision(archive, monkeypatch):
    from backend.app.news_store import ingest

    now = db.now()
    with db.write() as c:
        source = db.one(c, "SELECT * FROM sources LIMIT 1")
        _, eid = ingest(
            c,
            source,
            {
                "url": "https://example.org/review",
                "title": "一次正常追踪测试",
                "summary": "隔离测试的文本",
                "published_at": now,
                "updated_at": None,
                "content": "",
                "author": "",
            },
        )
        c.exec_driver_sql(
            "INSERT INTO tracking_rules(name,keywords,sources,interval_minutes,min_score,notify,enabled) VALUES('test','[]','[]',10,0,1,1)"
        )
        c.exec_driver_sql(
            "INSERT INTO tracking_matches(rule_id,event_id,revision,at) VALUES(1,?,1,?)", (eid, now)
        )
        c.exec_driver_sql("UPDATE events SET revision=2 WHERE id=?", (eid,))
    calls = []
    monkeypatch.setattr(intelligence, "notify_tracking", lambda *args: calls.append(args))
    import json

    asyncio.run(scheduler.run_job({"kind": "track_notice", "payload": json.dumps([1, eid, 1])}))
    assert calls == []
