"""今日漏译补救只在隔离库和本机模型模拟器中验证。"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from fastapi import HTTPException
import httpx
import pytest

from backend.app import (
    db,
    first_run,
    intelligence as api,
    intelligence_batches as batches,
)
from backend.app import (
    intelligence_store as ledger,
    scheduler,
    translation_recovery as recovery,
)
from backend.tests import test_intelligence as f

isolated = f.isolated


@pytest.fixture
def ready(isolated, monkeypatch):
    first_run.init()
    f.configure(monkeypatch)
    api.put_models({"tier1_budget_only": True})
    with db.write() as c:
        c.exec_driver_sql(
            "UPDATE events SET score=60,title='A test announcement',summary='Fixture report only'"
        )
    first_run.note(1, 1, {"status": "daily_limit"})


def variant(
    c,
    eid,
    *,
    title="Sample publication",
    summary="An official source report",
    score=60,
    day=None,
):
    stamp = db.now()
    c.exec_driver_sql(
        "INSERT INTO events VALUES(?,?,?,'AI人工智能',?,'官方发布',?,1)",
        (eid, title, summary, score, stamp),
    )
    c.exec_driver_sql(
        """INSERT INTO articles VALUES(?,?,1,?,?,?, ?,?,NULL)""",
        (eid + 100, eid, title, f"https://example.org/{eid}", summary, stamp, stamp),
    )
    c.exec_driver_sql(
        "INSERT INTO analysis_decisions(event_id,revision,state,at) VALUES(?,1,'daily_limit',?)",
        (eid, day or stamp),
    )


def test_preview_selects_current_beijing_day_low_tier_and_safe_versions(ready):
    with db.write() as c:
        variant(
            c,
            2,
            title="机构公布测试消息",
            summary="正文已经中文发布，读者能够直接阅读。",
        )
        variant(c, 3, title="机构公布测试消息")
        variant(c, 4, score=90)
        variant(c, 5, day=ledger.utc_midnight(ledger.local_today() - timedelta(days=1)))
        variant(c, 6, day=ledger.utc_midnight(ledger.local_today() + timedelta(days=1)))
        variant(c, 7)
        c.exec_driver_sql("UPDATE events SET revision=2 WHERE id=7")
        for eid, state, actual in [
            (8, "uncertain", None),
            (9, "invalid", 300),
            (10, "reserved", None),
        ]:
            variant(c, eid)
            c.exec_driver_sql(
                """INSERT INTO api_usage(work_key,model,tier,job_kind,event_id,created_at,status,estimated_micros,actual_micros)
                VALUES(?,'fixture-1',1,'event',?,?,?,400,?)""",
                (f"event:{eid}:1", eid, db.now(), state, actual),
            )
        variant(c, 11, summary="")
        variant(c, 12)
        c.exec_driver_sql(
            "UPDATE articles SET published_at='2001-02-03T01:00:00+00:00' WHERE event_id=12"
        )
        variant(c, 13)
        c.exec_driver_sql(
            "UPDATE analysis_decisions SET state='daily_budget' WHERE event_id=13"
        )
    view = recovery.preview()
    assert (
        view["decisions"] == 10 and view["tier"] == 1 and view["model"] == "fixture-1"
    )
    assert [m["event_id"] for m in view["members"]] == [1, 3, 11]
    assert view["excluded"] == {
        "chinese_available": 1,
        "other_tier": 1,
        "no_longer_eligible": 4,
        "stale": 1,
    }
    with db.read() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM analysis_batches").scalar() == 0


def test_preview_rechecks_eligibility_budget_and_operator_mode(ready):
    view = recovery.preview()
    with db.write() as c:
        c.exec_driver_sql("UPDATE events SET revision=2 WHERE id=1")
    with pytest.raises(HTTPException, match="变化"):
        recovery.start(view["preview_token"])
    with db.write() as c:
        c.exec_driver_sql("UPDATE events SET revision=1 WHERE id=1")
    api.put_models({"tier1_budget_only": False})
    with pytest.raises(HTTPException, match="启用"):
        recovery.start(recovery.preview()["preview_token"])
    api.put_models({"tier1_budget_only": True})
    api.put_budget({"manual_remaining_usd": 0})
    with pytest.raises(HTTPException, match="预算"):
        recovery.start(recovery.preview()["preview_token"])
    with db.read() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM analysis_batches").scalar() == 0


def test_one_authorization_and_one_tier_one_request_preserve_original_date_and_do_not_notify(
    ready, monkeypatch
):
    with db.read() as c:
        before = c.exec_driver_sql(
            "SELECT published_at,updated_at,collected_at FROM articles WHERE id=10"
        ).one()
        decision = c.exec_driver_sql(
            "SELECT state,at FROM analysis_decisions WHERE event_id=1"
        ).one()
    preview = recovery.preview()
    with ThreadPoolExecutor(max_workers=2) as pool:
        one, two = pool.map(
            recovery.start, [preview["preview_token"], preview["preview_token"]]
        )
    assert (
        one["id"] == two["id"]
        and one["notify"] == 0
        and one["max_usd"] == preview["max_usd"]
    )
    assert recovery.preview()["count"] == 0
    models = []

    async def send(method, url, headers=None, payload=None):
        assert method == "POST" and url.endswith("/responses")
        models.append(payload["model"])
        return f.model_response()

    monkeypatch.setattr(api.transport, "send_http", send)
    asyncio.run(scheduler.execute(scheduler.claim()))
    status = recovery.status(one["id"])
    assert (
        status["status"] == "done"
        and status["done"] == 1
        and status["members"][0]["job_status"] == "done"
    )
    assert (
        asyncio.run(api.process_analysis_only(1, one["id"], 1))["status"]
        == "already_processed"
    )
    with db.read() as c:
        assert (
            c.exec_driver_sql(
                "SELECT published_at,updated_at,collected_at FROM articles WHERE id=10"
            ).one()
            == before
        )
        assert (
            c.exec_driver_sql(
                "SELECT state,at FROM analysis_decisions WHERE event_id=1"
            ).one()
            == decision
        )
        assert c.exec_driver_sql(
            "SELECT work_key,tier,job_kind,batch_id FROM api_usage"
        ).one() == ("event:1:1", 1, "event", one["id"])
        assert c.exec_driver_sql("SELECT event_id,revision FROM ai_analyses").one() == (
            1,
            1,
        )
        assert c.exec_driver_sql("SELECT count(*) FROM notifications").scalar() == 0
    assert models == ["fixture-1"]


def test_frozen_previous_day_still_runs_if_fresh_and_cannot_replay_changed_scope(
    ready, monkeypatch
):
    previous = ledger.local_today() - timedelta(days=1)
    with db.write() as c:
        variant(c, 2)
    ident = recovery.start(recovery.preview()["preview_token"])["id"]
    # 已冻结同一日的两项授权，跨日后原始记录与批次日期仍一致。
    with db.write() as c:
        c.exec_driver_sql(
            "UPDATE analysis_batches SET recovery_day=? WHERE id=?",
            (str(previous), ident),
        )
        c.exec_driver_sql(
            "UPDATE analysis_decisions SET at=?", (ledger.utc_midnight(previous),)
        )
        c.exec_driver_sql("UPDATE events SET revision=2 WHERE id=2")
    called = []

    async def send(method, url, headers=None, payload=None):
        called.append(payload["model"])
        return f.model_response()

    monkeypatch.setattr(api.transport, "send_http", send)
    assert asyncio.run(api.process_analysis_only(1, ident, 1))["status"] == "success"
    assert (
        asyncio.run(api.process_analysis_only(2, ident, 1))["status"]
        == "no_longer_eligible"
    )
    state = recovery.status(ident)
    assert (state["done"], state["skipped"], state["status"]) == (1, 1, "done")
    assert called == ["fixture-1"]


def test_real_retry_after_survives_restart_without_background_notification(
    ready, monkeypatch
):
    ident = recovery.start(recovery.preview()["preview_token"])["id"]
    calls = []

    async def send(method, url, headers=None, payload=None):
        calls.append(payload["model"])
        return (
            httpx.Response(429, headers={"retry-after": "1800"})
            if len(calls) == 1
            else f.model_response()
        )

    monkeypatch.setattr(api.transport, "send_http", send)
    task = scheduler.claim()
    asyncio.run(scheduler.execute(task))
    assert recovery.status(ident)["members"][0]["job_status"] == "pending"
    batches.control(ident, "pause")
    assert (
        asyncio.run(api.process_analysis_only(1, ident, 1))["status"] == "batch_paused"
    )
    batches.control(ident, "resume")
    with db.write() as c:
        c.exec_driver_sql(
            "UPDATE api_usage SET retry_at=? WHERE batch_id=?", (db.now(), ident)
        )
        c.exec_driver_sql("UPDATE jobs SET due_at=? WHERE id=?", (db.now(), task["id"]))
    asyncio.run(scheduler.execute(scheduler.claim()))
    with db.read() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM notifications").scalar() == 0
    assert recovery.status(ident)["done"] == 1 and calls == ["fixture-1", "fixture-1"]


def test_partially_affordable_batch_can_finish_cheaper_article_then_resume(
    ready, monkeypatch
):
    with db.write() as c:
        variant(
            c, 2, summary="Long public evidence for a more expensive article. " * 35
        )
    preview = recovery.preview()
    cheap, expensive = [m["max_micros"] for m in preview["members"]]
    assert 0 < cheap < expensive
    original = ledger.snapshot
    monkeypatch.setattr(
        ledger, "snapshot", lambda c, **kw: {**original(c, **kw), "daily": cheap}
    )
    calls = []

    async def reply(*args, **kwargs):
        calls.append(1)
        return f.model_response()

    monkeypatch.setattr(api.transport, "send_http", reply)
    ident = recovery.start(preview["preview_token"])["id"]
    assert (
        asyncio.run(api.process_analysis_only(2, ident, 1))["status"] == "daily_budget"
    )
    assert recovery.status(ident)["status"] == "running"
    assert asyncio.run(api.process_analysis_only(1, ident, 1))["status"] == "success"
    view = recovery.status(ident)
    assert (view["status"], view["done"], view["pending"]) == ("paused", 1, 1)
    assert view["members"][1]["state"] == "waiting_daily_budget" and calls == [1]
    assert recovery.preview()["count"] == 0
    monkeypatch.setattr(ledger, "snapshot", original)
    batches.control(ident, "resume")
    assert recovery.status(ident)["members"][1]["state"] == "pending"


def test_terminal_batch_error_is_visible_and_resumable_without_external_alert(ready, monkeypatch):
    ident = recovery.start(recovery.preview()["preview_token"])["id"]
    with db.write() as c:
        c.exec_driver_sql("UPDATE jobs SET attempts=3 WHERE kind='analysis_only'")

    async def fail(*args):
        raise RuntimeError("fixture")

    monkeypatch.setattr(scheduler, "run_job", fail)
    asyncio.run(scheduler.execute(scheduler.claim()))
    view = recovery.status(ident)
    assert view["status"] == "paused" and view["members"][0]["job_status"] == "failed"
    with db.read() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM jobs WHERE kind='alarm'").scalar() == 0
        assert c.exec_driver_sql("SELECT count(*) FROM audit_logs WHERE level='error'").scalar() > 0
    assert batches.control(ident, "resume")["pending"] == 1
    assert recovery.status(ident)["members"][0]["job_status"] == "pending"
