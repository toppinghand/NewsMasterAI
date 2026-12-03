"""Isolated public-feed fixtures; the diagnostic never contacts a live upstream."""

import asyncio
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.app import db, news, news_collect, scheduler, workspace
from backend.app.news_net import Download

URL = "https://example.org/feed"
RSS = b"<rss version='2.0'><channel><title>Fixture</title><item><title>Test report</title><link>https://example.org/a</link></item></channel></rss>"


@pytest.fixture
def station(tmp_path, monkeypatch):
    old_dir, old_engine = db.DATA_DIR, db.engine
    clock = [datetime(2026, 5, 4, 12, tzinfo=timezone.utc)]

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)

    monkeypatch.setattr(news_collect, "datetime", Frozen)
    monkeypatch.setattr(db, "now", lambda: clock[0].isoformat(timespec="seconds"))
    monkeypatch.setattr(
        scheduler.maintenance, "space", lambda: dict(free_bytes=2**32, db_bytes=100, disk_budget_gb=8)
    )

    async def forbidden(*args, **kwargs):
        raise AssertionError("unexpected outbound request")

    monkeypatch.setattr(news_collect, "download", forbidden)
    db.configure(tmp_path)
    workspace.init()
    news.init()
    with db.write() as conn:
        conn.exec_driver_sql("UPDATE sources SET enabled=0,adapter='rss',interval_minutes=15,fallback=''")
    app = FastAPI()
    app.include_router(news.router, prefix="/api")
    with TestClient(app) as client:
        yield client, clock
    db.engine.dispose()
    db.DATA_DIR, db.engine = old_dir, old_engine


def configure(source_id, **changes):
    data = {"enabled": True, **changes}
    with db.write() as conn:
        conn.exec_driver_sql(
            "UPDATE sources SET " + ",".join(k + "=?" for k in data) + " WHERE id=?",
            (*data.values(), source_id),
        )


def summary(client):
    response = client.get("/api/sources/health")
    assert response.status_code == 200
    return response.json()


def jobs(kind):
    with db.read() as conn:
        return db.rows(conn, "SELECT * FROM jobs WHERE kind=? ORDER BY id", (kind,))


def test_timed_inventory_persists_and_excludes_disabled_sources(station):
    client, clock = station
    now = clock[0]
    configure(1)
    configure(
        2,
        last_success=(now - timedelta(hours=4)).isoformat(),
        next_fetch=(now + timedelta(hours=2)).isoformat(),
    )
    configure(
        3,
        last_success=(now - timedelta(hours=2)).isoformat(),
        next_fetch=(now - timedelta(minutes=40)).isoformat(),
    )
    configure(4, last_error="HTTP 429", failures=1, next_fetch=(now + timedelta(days=2)).isoformat())
    before = summary(client)
    assert before["last_checked_at"] is before["next_check_at"] is None
    assert before["counts"]["pending"] == 4 and not jobs("source_probe")
    scheduler.plan(now)
    checked = summary(client)
    rows = {r["id"]: r for r in checked["items"]}
    assert checked["counts"] == dict(
        enabled=4, disabled=len(rows) - 4, healthy=1, failed=1, stale=1, pending=1, recovered=0
    )
    assert rows[1]["state"] == "pending" and rows[2]["state"] == "healthy"
    assert rows[3]["probe_state"] == "queued" and rows[4]["probe_state"] == "waiting"
    assert rows[4]["next_probe_at"] == (now + timedelta(days=2)).isoformat()
    assert rows[5]["state"] == "disabled" and not rows[5]["checked_at"]
    assert len(jobs("source_probe")) == 1
    # Restart immediately after planning. Neither cadence nor the outstanding probe is reset.
    db.configure(db.DATA_DIR)
    workspace.init()
    news.init()
    clock[0] += timedelta(minutes=2)
    scheduler.plan(clock[0])
    assert summary(client)["last_checked_at"] == checked["last_checked_at"]
    assert len(jobs("source_probe")) == 1
    # Missed checks coalesce into one current audit, even after a multi-day outage.
    clock[0] += timedelta(days=2)
    scheduler.plan(clock[0])
    assert summary(client)["next_check_at"] == (clock[0] + timedelta(hours=6)).isoformat()


def test_active_probe_recovers_and_immediately_archives_new_article_in_one_fetch(station, monkeypatch):
    client, clock = station
    configure(1, last_error="HTTP 502", failures=2, etag='"old"')
    scheduler.plan(clock[0])
    calls = []

    async def reply(url, headers):
        calls.append(headers)
        return Download(200, {"etag": '"new"'}, RSS, URL)

    monkeypatch.setattr(news_collect, "download", reply)
    item = scheduler.claim()
    assert item["kind"] == "source_probe" and jobs("collect") == []
    asyncio.run(scheduler.execute(item))
    row = summary(client)["items"][0]
    assert row["state"] == "healthy" and row["recovered_at"] == db.now() and row["issue_since"] is None
    assert row["probe_state"] == "none" and row["next_probe_at"] is None
    assert summary(client)["counts"]["recovered"] == 1
    with db.read() as conn:
        assert (
            conn.exec_driver_sql("SELECT count(*) FROM articles WHERE url='https://example.org/a'").scalar()
            == 1
        )
        assert conn.exec_driver_sql("SELECT count(*) FROM events").scalar() == 1
        assert conn.exec_driver_sql("SELECT etag FROM sources WHERE id=1").scalar() == '"new"'
        assert conn.exec_driver_sql("SELECT attempts FROM source_fetch_days").scalar() == 1
    assert not jobs("event") and not jobs("alarm") and len(calls) == 1
    assert asyncio.run(news.collect(1, probe=True))["status"] == "superseded"
    clock[0] += timedelta(minutes=16)
    assert asyncio.run(news.collect(1))["added"] == 0
    assert calls == [{"If-None-Match": '"old"'}, {"If-None-Match": '"new"'}]
    row = summary(client)["items"][0]
    assert row["last_success_at"] == db.now() and row["last_verified_at"] != row["last_success_at"]


@pytest.mark.parametrize("status", [403, 429, 503])
def test_retry_after_survives_restart_manual_requests_pause_and_interval_edits(station, monkeypatch, status):
    client, clock = station
    configure(1, last_error="HTTP 502", failures=1)
    scheduler.plan(clock[0])
    calls = []

    async def reply(*args, **kwargs):
        calls.append(1)
        return Download(status, {"retry-after": str(40 * 86400)}, b"", URL)

    monkeypatch.setattr(news_collect, "download", reply)
    asyncio.run(scheduler.execute(scheduler.claim()))
    wait = summary(client)["items"][0]
    assert wait["state"] == "failed" and wait["probe_state"] == "waiting"
    assert wait["next_probe_at"] == (clock[0] + timedelta(days=40)).isoformat()
    db.configure(db.DATA_DIR)
    news.init()
    for change in ({"interval_minutes": 5}, {"enabled": False}, {"enabled": True}):
        assert client.patch("/api/sources/1", json=change).is_success
        if change.get("enabled") is False:
            assert summary(client)["items"][0]["state"] == "disabled"
    clock[0] += timedelta(days=31)
    scheduler.plan(clock[0])
    assert 1 not in news.due_sources() and asyncio.run(news.collect(1, force=True))["status"] == "backoff"
    assert len(calls) == 1 and len(jobs("source_probe")) == 1
    assert summary(client)["items"][0]["next_probe_at"] == wait["next_probe_at"]


def test_adopts_pending_collection_and_ignores_cancelled_or_replaced_probes(station, monkeypatch):
    client, clock = station
    configure(1, last_error="HTTP 504", failures=1)
    with db.write() as conn:
        workspace.enqueue(conn, "existing", "collect", [1])
    scheduler.plan(clock[0])
    assert not jobs("source_probe") and summary(client)["items"][0]["probe_state"] == "queued"

    async def reply(*args, **kwargs):
        return Download(200, {}, RSS, URL)

    monkeypatch.setattr(news_collect, "download", reply)
    asyncio.run(scheduler.execute(scheduler.claim()))
    assert summary(client)["counts"]["recovered"] == 1 and len(jobs("collect")) == 1
    configure(2, last_error="HTTP 502", failures=1)
    clock[0] += timedelta(hours=6)
    scheduler.plan(clock[0])
    assert jobs("source_probe")

    async def pause_in_flight(*args, **kwargs):
        news.update_source(2, news.SourceSettings(enabled=False))
        return Download(200, {"etag": "discard-me"}, RSS, URL)

    monkeypatch.setattr(news_collect, "download", pause_in_flight)
    assert asyncio.run(news.collect(2, probe=True))["status"] == "paused"
    with db.read() as conn:
        assert conn.exec_driver_sql("SELECT etag FROM sources WHERE id=2").scalar() != "discard-me"
    assert summary(client)["items"][1]["state"] == "disabled"


def test_http_200_with_invalid_feed_never_counts_as_recovered(station, monkeypatch):
    client, clock = station
    configure(1, last_error="HTTP 404", failures=2)
    scheduler.plan(clock[0])

    async def invalid(*args, **kwargs):
        return Download(200, {}, b"<html><body>not a feed</body></html>", URL)

    monkeypatch.setattr(news_collect, "download", invalid)
    asyncio.run(scheduler.execute(scheduler.claim()))
    assert summary(client)["items"][0]["state"] == "failed" and summary(client)["counts"]["recovered"] == 0
    assert not jobs("alarm") and len(jobs("source_probe")) == 1


def test_legacy_rate_limit_migrates_before_edits_or_requests(station):
    client, clock = station
    until = (clock[0] + timedelta(days=2)).isoformat()
    with db.write() as conn:
        conn.exec_driver_sql("ALTER TABLE sources DROP COLUMN retry_after_until")
        for sid, reason in ((1, "HTTP 429"), (2, "HTTP 403 访客访问限流"), (3, "HTTP 503")):
            conn.exec_driver_sql(
                "UPDATE sources SET enabled=1,last_error=?,next_fetch=? WHERE id=?", (reason, until, sid)
            )
    news.init()
    for sid in (1, 2, 3):
        for change in ({"enabled": False}, {"interval_minutes": 5}, {"enabled": True}):
            assert client.patch(f"/api/sources/{sid}", json=change).is_success
        result = asyncio.run(news.collect(sid, force=True))
        assert result["status"] == "backoff" and result["retry_at"] == until
    scheduler.plan(clock[0])
    assert not jobs("source_probe") and summary(client)["counts"]["failed"] == 3


def test_valid_304_can_restore_health_without_creating_an_article(station, monkeypatch):
    client, clock = station
    earlier = (clock[0] - timedelta(hours=3)).isoformat()
    configure(1, last_success=earlier, next_fetch=earlier, etag='"seen"')
    scheduler.plan(clock[0])

    async def unchanged(url, headers):
        assert headers == {"If-None-Match": '"seen"'}
        return Download(304, {}, b"", URL)

    monkeypatch.setattr(news_collect, "download", unchanged)
    asyncio.run(scheduler.execute(scheduler.claim()))
    row = summary(client)["items"][0]
    assert row["state"] == "healthy" and row["last_success_at"] == row["last_verified_at"] == db.now()
    with db.read() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM articles").scalar() == 0
        assert conn.exec_driver_sql("SELECT unchanged FROM source_fetch_days WHERE source_id=1").scalar() == 1


def test_inflight_pause_discards_result_but_preserves_new_upstream_hold(station, monkeypatch):
    client, clock = station
    configure(1, last_error="HTTP 502", failures=2)
    scheduler.plan(clock[0])

    async def pause_then_limit(*args, **kwargs):
        news.update_source(1, news.SourceSettings(enabled=False))
        return Download(429, {"retry-after": "86400"}, b"", URL)

    monkeypatch.setattr(news_collect, "download", pause_then_limit)
    asyncio.run(scheduler.execute(scheduler.claim()))
    assert summary(client)["items"][0]["state"] == "disabled"
    news.update_source(1, news.SourceSettings(enabled=True))
    clock[0] += timedelta(hours=2)
    assert asyncio.run(news.collect(1, force=True))["status"] == "backoff"
