"""独立验收的队列恢复、归档保护和简报阅读回归。"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import IntegrityError

from backend.app import briefings, db, maintenance, scheduler, workspace as ws
from backend.tests import test_workspace as fixtures

local = fixtures.local
article = fixtures.article


def test_wake_collects_before_freezing_missed_digest(local):
    morning = datetime.now(ws.SHANGHAI).replace(
        hour=8, minute=0, second=0, microsecond=0
    )
    slot = morning - timedelta(days=1)
    wake = slot + timedelta(minutes=15)
    article("上期归档", published=(slot - timedelta(days=4)).isoformat())
    with db.write() as c:
        for key in ("last_tick", "digest_cursor"):
            ws.mark(c, key, (slot - timedelta(minutes=15)).isoformat())
        c.exec_driver_sql("UPDATE sources SET enabled=(id=1)")
    scheduler.plan(wake.astimezone(timezone.utc))
    first = scheduler.claim()
    assert first["kind"] == "collect"
    # 其他 worker 也须等这一批补采提交。恢复后的公开源可以携带错过窗口里的报道。
    concurrent = scheduler.claim()
    assert not concurrent or concurrent["kind"] != "digest"
    fresh = article(
        "补采的隔夜新闻",
        url="https://example.org/overnight",
        published=(slot - timedelta(hours=2)).isoformat(),
    )
    with db.write() as c:
        c.exec_driver_sql("UPDATE jobs SET status='done' WHERE id=?", (first["id"],))
    digest = scheduler.claim()
    assert digest["kind"] == "digest"
    asyncio.run(scheduler.execute(digest))
    row = briefings.detail(briefings.listing()["items"][0]["id"])
    assert [item["id"] for item in row["items"]] == [fresh]


def test_reclaimed_worker_cannot_overwrite_new_attempt(local, monkeypatch):
    with db.write() as c:
        ws.enqueue(c, "lease-check", "alarm", ["x", "业务模拟"])
    expired = scheduler.claim()
    with db.write() as c:
        c.exec_driver_sql("UPDATE jobs SET lease_until=?", (ws.later(-60),))
    owner = scheduler.claim()

    async def business_failure(item):
        raise OSError("simulated temporary failure")

    monkeypatch.setattr(scheduler, "run_job", business_failure)
    asyncio.run(scheduler.execute(expired))
    with db.read() as c:
        row = db.one(c, "SELECT status,attempts FROM jobs WHERE id=?", (owner["id"],))
        assert row == {"status": "running", "attempts": 2}
    asyncio.run(scheduler.execute(owner))
    with db.read() as c:
        assert (
            c.exec_driver_sql(
                "SELECT status FROM jobs WHERE id=?", (owner["id"],)
            ).scalar()
            == "pending"
        )


def test_pending_analysis_survives_archive_cleanup(local):
    old = article("待分析的过期报道", published=ws.later(-400 * 86400))
    article("近期报道", url="https://example.org/now")
    with db.write() as c:
        ws.enqueue(c, "old-analysis", "analysis_only", [old])
    assert maintenance.preview_retention(365)["eligible"] == 0


def test_source_retry_after_is_honored_by_job_queue(local, monkeypatch):
    from backend.app import news_collect
    from backend.app.news_net import Download

    async def throttled(*_):
        return Download(429, {"retry-after": "1800"}, b"", "https://example.org/rss")

    monkeypatch.setattr(news_collect, "download", throttled)
    with db.write() as c:
        ws.enqueue(c, "throttled", "collect", [1])
    first = scheduler.claim()
    asyncio.run(scheduler.execute(first))
    with db.write() as c:
        source_due = c.exec_driver_sql(
            "SELECT next_fetch FROM sources WHERE id=1"
        ).scalar()
        job = db.one(
            c, "SELECT due_at,status,attempts FROM jobs WHERE id=?", (first["id"],)
        )
        assert job["status"] == "pending" and job["due_at"] >= source_due
        # 模拟旧版本已安排的提前重试。
        c.exec_driver_sql(
            "UPDATE jobs SET due_at=? WHERE id=?", (ws.later(-1), first["id"])
        )
    asyncio.run(scheduler.execute(scheduler.claim()))
    with db.read() as c:
        job = db.one(
            c, "SELECT due_at,status,attempts FROM jobs WHERE id=?", (first["id"],)
        )
        assert (
            job["status"] == "pending"
            and job["attempts"] == 1
            and job["due_at"] >= source_due
        )


def test_sleep_backfill_does_not_block_forever_on_a_slow_feed(local):
    with db.write() as c:
        ws.enqueue(c, "slow-feed", "collect", [1])
        source_job_id = c.exec_driver_sql("SELECT id FROM jobs").scalar()
        ws.enqueue(c, "due-digest", "digest", ["morning", db.now(), source_job_id])
        c.exec_driver_sql(
            "UPDATE jobs SET created_at=? WHERE kind='digest'", (ws.later(-300),)
        )
    assert scheduler.claim()["kind"] == "digest"


def test_atomic_write_failure_restores_previous_values(local):
    with pytest.raises(IntegrityError), db.write() as c:
        ws.mark(c, "partial", "uncommitted")
        c.exec_driver_sql(
            "INSERT INTO health_records(key,value) VALUES('partial','duplicate')"
        )
    with db.read() as c:
        assert (
            c.exec_driver_sql(
                "SELECT value FROM health_records WHERE key='partial'"
            ).scalar()
            is None
        )


def test_exported_html_uses_clickable_in_text_sources(local):
    article(title="来源标题与链接")
    row = local.post("/api/digests", json={"kind": "morning"}).json()
    for edition in ("brief", "full"):
        html = local.get(
            f"/api/digests/{row['id']}/export?format=html&edition={edition}"
        ).text
        assert 'href="https://example.org/story"' in html
        assert "](https://example.org/story)" not in html


def test_digest_history_orders_actual_editions(local):
    # 缓慢补生成昨日简报时，创建时间可能晚于今天的正式早报。
    now = datetime.now(ws.SHANGHAI).replace(hour=19, minute=30, second=0, microsecond=0)
    earlier_manual = briefings.generate(
        "morning", now - timedelta(hours=10), manual=True
    )
    with db.write() as c:
        c.exec_driver_sql(
            "UPDATE digests SET created_at=? WHERE id=?",
            (
                (now - timedelta(hours=10)).astimezone(timezone.utc).isoformat(),
                earlier_manual,
            ),
        )
    evening = briefings.generate("evening", now)
    briefings.generate("evening", now - timedelta(days=1))
    assert [r["id"] for r in briefings.listing()["items"]][:2] == [
        evening,
        earlier_manual,
    ]
