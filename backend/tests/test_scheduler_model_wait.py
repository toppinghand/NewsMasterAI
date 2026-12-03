"""验证模型等待与真正请求故障在持久队列、历史提醒中的区别。"""

import asyncio
import json

import httpx
import pytest

from backend.app import db, first_run, intelligence, maintenance, scheduler, workspace as ws
from backend.tests import test_intelligence as model_fixtures
from backend.tests import test_workspace as fixtures

local = fixtures.local
isolated = model_fixtures.isolated


def test_waits_do_not_spend_failure_attempts_and_then_complete(local, monkeypatch):
    eid = fixtures.article()
    states = ["retryable", "cooldown", *(["concurrency"] * 5), "success"]

    async def model(*args, **kwargs):
        return {"status": states.pop(0), "retry_after_seconds": 1800, "error": "服务端限流 HTTP 429"}

    monkeypatch.setattr(intelligence, "analyze_material", model)
    monkeypatch.setattr(intelligence.outbox, "send_event", lambda *a, **kw: None)
    with db.write() as c:
        ws.enqueue(c, f"event:{eid}:1", "event", [eid, 1])
    for reason in ["HTTP 429", "冷却", *(["等待模型并发空位"] * 5)]:
        task = scheduler.claim()
        asyncio.run(scheduler.execute(task))
        with db.write() as c:
            row = db.one(c, "SELECT * FROM jobs WHERE id=?", (task["id"],))
            assert (row["status"], row["attempts"]) == ("pending", 1)
            assert reason in row["error"] and row["due_at"] >= ws.later(1798)
            assert not c.exec_driver_sql("SELECT 1 FROM jobs WHERE kind='alarm'").first()
            c.exec_driver_sql("UPDATE jobs SET due_at=? WHERE id=?", (ws.later(-1), task["id"]))
    asyncio.run(scheduler.execute(scheduler.claim()))
    with db.read() as c:
        assert c.exec_driver_sql("SELECT status,attempts,error FROM jobs").one() == ("done", 2, "")
        assert c.exec_driver_sql("SELECT count(*) FROM audit_logs WHERE level='warning'").scalar() == 1


def test_terminal_failure_records_every_job_and_groups_safe_alerts(local, monkeypatch):
    with db.write() as c:
        for key, kind in [("a", "event"), ("b", "event"), ("c", "backup"), ("d", "collect")]:
            ws.enqueue(c, key, kind, [1])
        c.exec_driver_sql("UPDATE jobs SET attempts=3")

    async def fail(task):
        if task["kind"] == "event":
            intelligence.RetryLater.check({"status": "retryable", "error": "untrusted remote details"})
        if task["kind"] == "collect":
            raise scheduler.SourceRetry({"status": "failed", "error": "HTTP 503"})
        raise OSError("private backup path")

    monkeypatch.setattr(scheduler, "run_job", fail)
    for _ in range(4):
        item = scheduler.claim()
        assert item["kind"] != "alarm"
        asyncio.run(scheduler.execute(item))
        with db.write() as c:
            c.exec_driver_sql("UPDATE jobs SET due_at=? WHERE kind='alarm'", (ws.later(3600),))
    with db.read() as c:
        failures = db.rows(c, "SELECT kind,error FROM jobs WHERE status='failed'")
        assert len(failures) == 4
        assert {r["error"] for r in failures} == {"event · 模型请求暂时失败", "collect · HTTP 503", "backup · OSError"}
        alarms = [json.loads(r[0]) for r in c.exec_driver_sql("SELECT payload FROM jobs WHERE kind='alarm'")]
        assert len(alarms) == 2
        assert any("新闻分析重试后失败（模型请求暂时失败）" in msg for _, msg in alarms)
        assert any("数据备份重试后失败（文件或网络读写失败）" in msg for _, msg in alarms)
        assert c.exec_driver_sql("SELECT count(*) FROM audit_logs WHERE level='error'").scalar() == 4


def test_real_model_retry_limit_keeps_reason_and_does_not_send_again(isolated, monkeypatch):
    first_run.init()
    tiers = model_fixtures.configure(monkeypatch)
    intelligence.put_models({"tiers": [tier | {"retries": 0} for tier in tiers]})
    calls = []

    async def rate_limit(*args, **kwargs):
        calls.append(1)
        return httpx.Response(429, headers={"retry-after": "1800"})

    monkeypatch.setattr(intelligence.transport, "send_http", rate_limit)
    with db.write() as c:
        ws.enqueue(c, "event:1:1", "event", [1, 1])
    task = scheduler.claim()
    asyncio.run(scheduler.execute(task))
    with db.write() as c:
        assert c.exec_driver_sql("SELECT status,attempts FROM jobs WHERE id=?", (task["id"],)).one() == ("pending", 1)
        c.exec_driver_sql("UPDATE jobs SET due_at=? WHERE id=?", (ws.later(-1), task["id"]))
    asyncio.run(scheduler.execute(scheduler.claim()))
    with db.read() as c:
        row = db.one(c, "SELECT status,attempts,error,finished_at,due_at FROM jobs WHERE id=?", (task["id"],))
        assert (row["status"], row["attempts"]) == ("failed", 1)
        assert row["due_at"] <= row["finished_at"] <= db.now()
        assert "已达模型重试上限" in row["error"] and "HTTP 429" in row["error"]
        assert c.exec_driver_sql("SELECT status,actual_micros FROM api_usage").one() == ("retryable", 0)
        assert c.exec_driver_sql("SELECT count(*) FROM jobs WHERE kind='alarm'").scalar() == 1
    assert calls == [1]


@pytest.mark.parametrize(
    "notice_state,usage,expected",
    [
        ("queued", "none", "cancelled"),
        ("queued", "prior_revision", "cancelled"),
        ("queued", "current_revision", "queued"),
        ("queued", "changed_revision", "queued"),
        ("queued", "previous_attempt", "queued"),
        ("sent", "none", "sent"),
        ("sending", "none", "sending"),
        ("retry", "none", "retry"),
    ],
)
def test_legacy_correction_uses_evidence_and_never_replays(local, notice_state, usage, expected):
    eid = fixtures.article()
    stamp = db.now()
    key = f"event:{eid}:2"
    with db.write() as c:
        c.exec_driver_sql("UPDATE events SET revision=? WHERE id=?", (3 if usage == "changed_revision" else 2, eid))
        ws.enqueue(c, key, "event", [eid, 2])
        job = c.exec_driver_sql("SELECT id FROM jobs WHERE job_key=?", (key,)).scalar_one()
        c.exec_driver_sql("UPDATE jobs SET status='failed',attempts=4,error='event · RetryLater' WHERE id=?", (job,))
        ws.enqueue(c, f"failed:{job}", "alarm", [f"job-{job}", "旧提醒"])
        notice_key = f"system:{scheduler.instant(stamp).astimezone(ws.SHANGHAI).date()}:job-{job}"
        c.exec_driver_sql(
            """INSERT INTO notifications(notification_key,priority,title,body,status,created_at,next_at,attempts)
            VALUES(?,'A','旧提醒','测试',?,?,?,?)""",
            (notice_key, notice_state, stamp, stamp, int(usage == "previous_attempt")),
        )
        if usage in ("prior_revision", "current_revision"):
            c.exec_driver_sql(
                """INSERT INTO api_usage(work_key,model,tier,job_kind,event_id,created_at,status,estimated_micros)
                VALUES(?,'fixture',1,'event',?,?,'retryable',0)""",
                (key if usage == "current_revision" else f"event:{eid}:1", eid, ws.later(-86400)),
            )
    maintenance.reconcile_legacy_model_waits()
    maintenance.reconcile_legacy_model_waits()
    with db.read() as c:
        assert c.exec_driver_sql("SELECT status FROM notifications").scalar_one() == expected
        row = db.one(c, "SELECT status,error,attempts FROM jobs WHERE id=?", (job,))
        assert row["status"] == "failed" and row["attempts"] == 4
        corrected = usage not in ("current_revision", "changed_revision")
        assert ("未发起模型请求" in row["error"]) == corrected
        assert c.exec_driver_sql("SELECT count(*) FROM audit_logs WHERE message LIKE '订正 %'").scalar() == int(corrected)
        assert c.exec_driver_sql("SELECT status FROM jobs WHERE kind='alarm'").scalar() == ("done" if corrected else "pending")
    response = local.get("/api/ops", params={"job_id": job}).json()["jobs"]
    assert len(response) == 1 and response[0]["id"] == job and response[0]["error"] == row["error"]
    if corrected:
        assert response[0]["finished_at"]
        assert local.post(f"/api/ops/retry/{job}").is_success
        assert local.get("/api/ops", params={"job_id": job}).json()["jobs"][0]["finished_at"] is None
    assert local.get("/api/ops?job_id=999999").json()["jobs"] == []
    assert local.get("/api/ops?job_id=0").status_code == 422
    assert local.get("/api/ops?job_id=9223372036854775808").status_code == 422
