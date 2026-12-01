"""隔离数据库测试。新闻内容仅为测试构造，不会写入阅读库。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import sqlite3
import time

from fastapi.testclient import TestClient
import pytest

from backend.app import (
    briefings,
    db,
    intelligence,
    maintenance,
    news_store,
    scheduler,
    workspace as ws,
)
from backend.app.main import app, initialize


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("NEWSMASTER_NO_SCHEDULER", "1")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("BARK_DEVICE_KEY", raising=False)
    directory = tmp_path / "data"
    db.configure(directory)
    initialize()
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield client
    db.engine.dispose()


def article(
    title="晨间测试项目开放",
    source_id=1,
    url="https://example.org/story",
    published=None,
):
    stamp = published or db.now()
    with db.write() as c:
        source = db.one(c, "SELECT * FROM sources WHERE id=?", (source_id,))
        _, eid = news_store.ingest(
            c,
            source,
            {
                "title": title,
                "url": url,
                "summary": "用于验证归档与追踪的数据样本。",
                "content": "",
                "published_at": stamp,
                "updated_at": None,
                "author": "",
            },
        )
    return eid


def test_tracking_boolean_sources_pause(local):
    a = article()
    rule = local.post(
        "/api/tracking",
        json={"name": "测试追踪", "keywords": ["晨间+项目", "备选"], "sources": [1]},
    ).json()
    path = f"/api/tracking/{rule['id']}"
    assert [r["id"] for r in local.get(path + "/events").json()["items"]] == [a]
    assert local.patch(path, json={"enabled": False}).json()["enabled"] is False
    assert local.patch(
        path, json={"enabled": True, "keywords": ["无匹配词"]}
    ).is_success
    assert local.get(path + "/events").json()["items"] == []
    assert local.patch(path, json={"keywords": ["x+"]}).status_code == 422
    assert local.delete(path).is_success
    assert local.get(path + "/events").status_code == 404


def test_foreign_source_rule(local):
    assert (
        local.post(
            "/api/tracking", json={"name": "无效", "keywords": ["词"], "sources": [999]}
        ).status_code
        == 422
    )


def test_config_validation_and_persistence(local):
    assert local.patch("/api/settings", json={"disk_budget_gb": 0}).status_code == 422
    assert (
        local.patch(
            "/api/settings", json={"channel_weights": {"全球科技": 3}}
        ).status_code
        == 422
    )
    assert local.patch(
        "/api/settings",
        json={"channel_weights": {"全球科技": 1.2}, "blocked_topics": ["归档词"]},
    ).is_success
    initialize()
    assert local.get("/api/settings").json()["blocked_topics"] == ["归档词"]


def test_cross_origin_and_invalid_host(local):
    assert (
        local.get("/api/health", headers={"Host": "external.example.com"}).status_code
        == 400
    )
    assert (
        local.post(
            "/api/ops/backup", headers={"Origin": "https://unrelated.example"}
        ).status_code
        == 403
    )
    assert (
        local.post(
            "/api/digests",
            content="kind=weekly",
            headers={"Content-Type": "text/plain"},
        ).status_code
        == 403
    )
    assert local.get("/api/missing").status_code == 404
    assert local.get("/api/health").headers["X-Frame-Options"] == "DENY"


def test_keyboard_reading_api_empty(local):
    assert local.get("/api/events").json()["total"] == 0
    assert local.get("/api/digests").json() == {"items": []}
    assert local.get("/api/dashboard").json()["counts"]["articles"] == 0


def test_digest_evidence_and_safe_exports(local):
    article(title="<script>测试新闻</script>")
    d = local.post("/api/digests", json={"kind": "weekly"}).json()
    assert d["items"][0]["url"] == "https://example.org/story"
    assert "https://example.org/story" in d["body"]
    assert local.post("/api/digests", json={"kind": "weekly"}).json()["id"] == d["id"]
    for fmt in ("md", "html"):
        r = local.get(f"/api/digests/{d['id']}/export", params={"format": fmt})
        assert r.is_success and "attachment" in r.headers["content-disposition"]
        assert "<script>" not in r.text
    assert local.get(f"/api/digests/{d['id']}/export?edition=brief").text == d["brief"]
    from email import policy
    from email.parser import BytesParser

    response = local.get(f"/api/digests/{d['id']}/export?format=eml")
    msg = BytesParser(policy=policy.default).parsebytes(response.content)
    assert msg["X-Unsent"] == "1" and msg["To"] is None and msg["Subject"] == d["title"]
    assert (
        "https://example.org/story"
        in msg.get_body(preferencelist=("html",)).get_content()
    )


def test_cross_day_slots_and_weekly(local):
    start = datetime(2026, 11, 28, 18, 0, tzinfo=ws.SHANGHAI)
    end = datetime(2026, 11, 29, 20, 0, tzinfo=ws.SHANGHAI)
    slots = sorted((at, kind) for kind, at in briefings.scheduled_slots(start, end))
    assert [kind for _, kind in slots] == ["evening", "morning", "weekly", "evening"]
    assert list(briefings.scheduled_slots(end, end)) == []


def test_evening_omits_unchanged_morning(local):
    day = datetime.now(ws.SHANGHAI).replace(hour=8, minute=0, second=0, microsecond=0)
    a = article(
        published=(day - timedelta(hours=1)).astimezone(timezone.utc).isoformat()
    )
    morning = briefings.detail(briefings.generate("morning", day))
    assert morning["items"][0]["id"] == a
    evening = briefings.detail(briefings.generate("evening", day + timedelta(hours=11)))
    assert evening["items"] == []


def test_catchup_idempotent_after_sleep(local):
    article()
    moment = datetime.now(timezone.utc)
    with db.write() as c:
        for key in ("digest_cursor", "last_tick"):
            ws.mark(c, key, (moment - timedelta(days=2)).isoformat())
    scheduler.plan(moment)
    with db.read() as c:
        count = c.exec_driver_sql(
            "SELECT count(*) FROM jobs WHERE kind='digest'"
        ).scalar()
        assert count >= 4
        assert c.exec_driver_sql(
            "SELECT value FROM health_records WHERE key='last_wake'"
        ).scalar()
    scheduler.plan(moment + timedelta(seconds=70))
    with db.read() as c:
        assert (
            c.exec_driver_sql("SELECT count(*) FROM jobs WHERE kind='digest'").scalar()
            == count
        )


def test_concurrent_claim_unique_and_expired_lease(local):
    with db.write() as c:
        ws.enqueue(c, "x", "alarm", ["x", "测试"])
        assert not ws.enqueue(c, "x", "alarm", ["x", "测试"])
    with ThreadPoolExecutor(max_workers=6) as executor:
        claims = list(executor.map(lambda _: scheduler.claim(), range(12)))
    claimed = [r for r in claims if r]
    assert len(claimed) == 1
    with db.write() as c:
        c.exec_driver_sql("UPDATE jobs SET lease_until=?", (ws.later(-3),))
    assert scheduler.claim()["attempts"] == 2


@pytest.mark.asyncio
async def test_task_failure_recovery_and_retry(local, monkeypatch):
    with db.write() as c:
        ws.enqueue(c, "flaky", "alarm", ["key", "msg"])
        c.exec_driver_sql("UPDATE jobs SET attempts=3")
    item = scheduler.claim()

    async def broken(_):
        raise OSError("sensitive-service-detail")

    original = scheduler.run_job
    monkeypatch.setattr(scheduler, "run_job", broken)
    await scheduler.execute(item)
    with db.read() as c:
        failed = db.one(c, "SELECT * FROM jobs WHERE id=?", (item["id"],))
    assert failed["status"] == "failed" and "sensitive" not in failed["error"]
    assert local.post(f"/api/ops/retry/{item['id']}").is_success
    monkeypatch.setattr(scheduler, "run_job", original)
    await scheduler.execute(scheduler.claim())
    assert local.post(f"/api/ops/retry/{item['id']}").status_code == 409


def test_sqlite_lock_waits(local):
    with ThreadPoolExecutor(max_workers=1) as executor:
        with db.write() as c:
            ws.mark(c, "first", "ok")
            future = executor.submit(ws.record, "随后写入")
            time.sleep(0.15)
            assert not future.done()
        future.result(timeout=5)
    assert any(
        item["message"] == "随后写入" for item in local.get("/api/ops").json()["logs"]
    )


def test_backup_restore_reverts_settings(local):
    article()
    local.patch("/api/settings", json={"blocked_topics": ["快照点"]})
    response = local.post("/api/ops/backup").json()
    path = maintenance.backup_dir() / response["name"]
    local.patch("/api/settings", json={"blocked_topics": ["稍后值"]})
    protected = maintenance.restore(path)
    assert protected.is_file() and local.get("/api/settings").json()[
        "blocked_topics"
    ] == ["快照点"]
    assert local.get("/api/dashboard").json()["counts"]["articles"] == 1
    assert not local.get("/api/models").json()["enabled"]
    assert not local.get("/api/notifications").json()["settings"]["enabled"]


def test_invalid_backup_preserves_original(local, tmp_path):
    article()
    invalid = tmp_path / "foreign.sqlite3"
    with sqlite3.connect(invalid) as c:
        c.execute("create table unrelated(id)")
    with pytest.raises(ValueError):
        maintenance.restore(invalid)
    assert local.get("/api/dashboard").json()["counts"]["articles"] == 1


def test_retention_requires_confirmation_and_protects_evidence(local):
    old = ws.later(-400 * 86400)
    first = article("老归档一号", 1, "https://example.org/one", old)
    second = article("重要旧闻二号", 1, "https://example.org/two", old)
    article("近期", 1, "https://example.org/current")
    local.post(
        f"/api/events/{second}/feedback", json={"action": "save"}
    ).raise_for_status()
    assert local.get("/api/ops/retention?days=365").json()["eligible"] == 1
    assert local.post("/api/ops/retention", json={"days": 365}).status_code == 409
    result = local.post(
        "/api/ops/retention", json={"days": 365, "confirm": True}
    ).json()
    assert (
        result["removed"] == 1
        and (maintenance.backup_dir() / result["backup"]).is_file()
    )
    assert local.get(f"/api/events/{first}").status_code == 404
    assert local.get(f"/api/events/{second}").json()["saved"]


def test_restore_marker_blocks_side_effects_after_interruption(local):
    from backend.app import intelligence_store as ledger

    with db.write() as c:
        for switch in ("models", "notifications"):
            cfg = ledger.settings(c, switch)
            cfg["enabled"] = True
            ledger.save(c, switch, cfg, ["enabled"])
    (db.DATA_DIR / "restore.pending").touch()
    initialize()
    assert not (db.DATA_DIR / "restore.pending").exists()
    assert (
        not intelligence.get_models()["enabled"]
        and not intelligence.notifications()["settings"]["enabled"]
    )


def test_evening_keeps_substantive_same_url_update(local):
    morning = datetime.now(ws.SHANGHAI).replace(
        hour=8, minute=0, second=0, microsecond=0
    )
    earlier = (morning - timedelta(hours=1)).astimezone(timezone.utc).isoformat()
    eid = article(published=earlier)
    assert (
        briefings.detail(briefings.generate("morning", morning))["items"][0]["id"]
        == eid
    )
    later = (morning + timedelta(hours=5)).astimezone(timezone.utc).isoformat()
    with db.write() as c:
        c.exec_driver_sql(
            "UPDATE articles SET updated_at=?,summary='第二次公布追加计划。' WHERE event_id=?",
            (later, eid),
        )
        c.exec_driver_sql(
            "UPDATE events SET revision=2,updated_at=? WHERE id=?", (later, eid)
        )
        c.exec_driver_sql(
            """INSERT INTO event_timeline(event_id,article_id,revision,at,title,summary)
          SELECT event_id,id,2,?,title,summary FROM articles WHERE event_id=?""",
            (later, eid),
        )
    evening = briefings.detail(
        briefings.generate("evening", morning + timedelta(hours=11))
    )
    assert evening["items"][0]["revision"] == 2 and "追加计划" in evening["body"]
    # 模拟系统在晚间第一次补早报时所能看到的数据。
    with db.write() as c:
        c.exec_driver_sql("UPDATE events SET confidence='官方发布' WHERE id=?", (eid,))
        c.exec_driver_sql("DELETE FROM digests WHERE kind='morning'")
        c.exec_driver_sql("UPDATE sources SET kind='media' WHERE id=1")
    retro = briefings.detail(briefings.generate("morning", morning))
    assert (
        retro["items"][0]["revision"] == 1
        and retro["items"][0]["confidence"] == "媒体报道"
    )
    assert "追加计划" not in retro["body"]


def test_tracking_only_matches_text_from_selected_sources(local):
    eid = article("特定关键词", 1)
    with db.write() as c:
        original = db.one(c, "SELECT * FROM articles WHERE event_id=?", (eid,))
        original.update(
            id=original["id"] + 1,
            title="其他文章",
            url="https://example.org/other",
            source_id=2,
        )
        cols = list(original)
        c.exec_driver_sql(
            f"INSERT INTO articles({','.join(cols)}) VALUES({','.join('?' for _ in cols)})",
            tuple(original.values()),
        )
        c.exec_driver_sql(
            "INSERT INTO article_feeds VALUES(?,?,?)", (original["id"], 2, db.now())
        )
    rule = local.post(
        "/api/tracking",
        json={"name": "限制来源", "keywords": ["特定关键词"], "sources": [2]},
    ).json()
    assert local.get(f"/api/tracking/{rule['id']}/events").json()["items"] == []


def test_rule_rename_preserves_old_matches_and_version_text(local):
    event = article()
    rule = local.post(
        "/api/tracking", json={"name": "项目", "keywords": ["项目"], "notify": True}
    ).json()
    with db.write() as c:
        c.exec_driver_sql(
            "UPDATE tracking_matches SET at=?,notice_state='pending' WHERE rule_id=?",
            (ws.later(-40 * 86400), rule["id"]),
        )
        c.exec_driver_sql(
            "UPDATE events SET revision=2,title='第二版事件' WHERE id=?", (event,)
        )
        c.exec_driver_sql(
            """INSERT INTO event_timeline(event_id,article_id,revision,at,title,summary)
             SELECT event_id,id,2,?,'第二版事件','增量' FROM articles WHERE event_id=?""",
            (db.now(), event),
        )
        c.exec_driver_sql(
            "INSERT INTO tracking_matches(rule_id,event_id,revision,at) VALUES(?,?,2,?)",
            (rule["id"], event, db.now()),
        )
    patch = {k: rule[k] for k in ws.Rule.model_fields}
    patch["name"] = "新名称"
    local.patch(f"/api/tracking/{rule['id']}", json=patch).raise_for_status()
    history = local.get(f"/api/tracking/{rule['id']}/events").json()["items"]
    assert [(e["matched_revision"], e["title"]) for e in history] == [
        (2, "第二版事件"),
        (1, "晨间测试项目开放"),
    ]
    assert all(e["source_name"] and e["origin_url"] for e in history)
    with db.read() as c:
        assert (
            c.exec_driver_sql(
                "SELECT notice_state FROM tracking_matches WHERE rule_id=? AND revision=1",
                (rule["id"],),
            ).scalar()
            == "pending"
        )
