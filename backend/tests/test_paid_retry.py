import json

from fastapi import HTTPException
import pytest

from backend.app import db, first_run, intelligence as api, intelligence_batches as batches
from backend.app import intelligence_transport as transport
from backend.tests import test_intelligence as fixtures

isolated = fixtures.isolated


def record(status="invalid", cost=9432):
    with db.write() as conn:
        return conn.exec_driver_sql(
            """INSERT INTO api_usage
            (work_key,event_id,tier,model,job_kind,created_at,finished_at,status,estimated_micros,actual_micros,error)
            VALUES ('event:1:1',1,2,'fixture-2','event',?,?,?,?,?,'未知或无效来源')""",
            (db.now(), db.now(), status, 20000, cost),
        ).lastrowid


def test_manual_confirmation_preserves_both_charges(isolated, monkeypatch):
    fixtures.configure(monkeypatch)
    prior = record()
    choice = batches.Selection(event_ids=[1], max_usd=0.25)
    view = batches.preview(choice)
    assert view["count"] == 1 and view["paid_retry"] == {
        "event_id": 1,
        "revision": 1,
        "usage_id": prior,
        "charged_usd": 0.009432,
        "reason": "未知或无效来源",
    }
    assert batches.preview(batches.Selection(hours=36, max_usd=1))["count"] == 0
    request = choice.model_copy(update={"preview_token": view["preview_token"]})
    for wrong in (None, prior + 1):
        with pytest.raises(HTTPException, match="确认付费重试"):
            batches.create(request.model_copy(update={"confirmed_retry_usage_id": wrong}))
    confirmed = request.model_copy(update={"confirmed_retry_usage_id": prior})
    batch = batches.create(confirmed)
    assert batches.create(confirmed)["id"] == batch["id"]
    assert batch["max_usd"] == view["max_estimated_usd"]
    assert batches.preview(choice)["count"] == 0
    assert first_run.analysis_status(1)["state"] == "waiting"

    sent = []

    async def response(method, url, headers, payload):
        sent.append(json.loads(payload["input"])["allowed_source_ids"])
        return fixtures.model_response()

    monkeypatch.setattr(transport, "send_http", response)
    assert fixtures.run(api.process_event(1))["status"] == "already_processed"
    assert fixtures.run(batches.process(1, batch["id"], 1))["status"] == "success"
    assert fixtures.run(batches.process(1, batch["id"], 1))["status"] == "already_processed"
    assert sent == [[10]]
    assert first_run.analysis_status(1)["validation_failure"] == {
        "usage_id": prior, "reason": "未知或无效来源", "issue": None,
    }
    assert "已有分析结果" in batches.preview(choice)["exclusions"][0]["reason"]
    with db.read() as conn:
        original, retry = db.rows(conn, "SELECT * FROM api_usage ORDER BY id")
        assert (original["id"], original["status"], original["actual_micros"]) == (prior, "invalid", 9432)
        assert original["work_key"] == retry["work_key"] and retry["actual_micros"] > 0
        assert retry["batch_id"] == batch["id"]


@pytest.mark.parametrize("original_by_budget,enabled,expected", [
    (True, True, "success"), (False, True, "daily_limit"), (True, False, "daily_limit")
])
def test_confirmed_tier_one_retry_honors_original_budget_mode(isolated, monkeypatch, original_by_budget, enabled, expected):
    tiers = fixtures.configure(monkeypatch, tier_ids=(1,))
    tiers[0]["daily_limit"] = 1
    api.put_models({"tiers": tiers, "tier1_budget_only": enabled})
    prior = record()
    with db.write() as conn:
        conn.exec_driver_sql("UPDATE events SET score=65 WHERE id=1")
        conn.exec_driver_sql("UPDATE api_usage SET tier=1,model='fixture-1',budget_only=? WHERE id=?",
                             (int(original_by_budget), prior))
    choice = batches.Selection(event_ids=[1], max_usd=0.25)
    view = batches.preview(choice)
    batch = batches.create(choice.model_copy(update={
        "preview_token": view["preview_token"], "confirmed_retry_usage_id": prior,
    }))
    calls = []

    async def response(*args):
        calls.append(1)
        return fixtures.model_response()

    monkeypatch.setattr(transport, "send_http", response)
    assert fixtures.run(batches.process(1, batch["id"], 1))["status"] == expected
    assert len(calls) == (1 if expected == "success" else 0)
    if expected == "success":
        with db.read() as conn:
            assert tuple(conn.exec_driver_sql("SELECT job_kind,budget_only FROM api_usage WHERE batch_id=?", (batch["id"],)).one()) == ("history", 1)


@pytest.mark.parametrize(
    "status,cost", [("uncertain", None), ("reserved", None), ("reconciled", 100), ("rejected", 0)]
)
def test_mixed_ledger_never_authorizes_paid_retry(isolated, monkeypatch, status, cost):
    fixtures.configure(monkeypatch)
    record()
    record(status, cost)
    view = batches.preview(batches.Selection(event_ids=[1, 98765], max_usd=1))
    assert view["count"] == 0 and not view["paid_retry"]
    assert len(view["exclusions"]) == 2


def test_retry_failure_needs_new_confirmation_and_amount_limit(isolated, monkeypatch):
    fixtures.configure(monkeypatch)
    prior = record()
    choice = batches.Selection(event_ids=[1], max_usd=0.000001)

    def confirm(choice):
        view = batches.preview(choice)
        return choice.model_copy(
            update={"preview_token": view["preview_token"], "confirmed_retry_usage_id": prior}
        )

    with pytest.raises(HTTPException, match="低于"):
        batches.create(confirm(choice))
    choice = choice.model_copy(update={"max_usd": 0.25})
    stale = confirm(choice)
    batch = batches.create(stale)

    async def invalid(*args):
        return fixtures.model_response({**fixtures.sample_result(), "claims": []})

    monkeypatch.setattr(transport, "send_http", invalid)
    assert fixtures.run(batches.process(1, batch["id"], 1))["status"] == "invalid"
    assert batches.create(stale)["id"] == batch["id"]
    fresh = batches.preview(choice)
    assert fresh["paid_retry"]["usage_id"] != prior and fresh["paid_retry"]["reason"] == "缺少可回溯的说法"
    with pytest.raises(HTTPException, match="确认付费重试"):
        batches.create(confirm(choice))


@pytest.mark.parametrize("change", ["version", "uncertain"])
def test_change_after_confirmation_blocks_dispatch(isolated, monkeypatch, change):
    fixtures.configure(monkeypatch)
    prior = record()
    choice = batches.Selection(event_ids=[1], max_usd=0.25)
    view = batches.preview(choice)
    request = choice.model_copy(
        update={"preview_token": view["preview_token"], "confirmed_retry_usage_id": prior}
    )
    batch = batches.create(request)
    if change == "version":
        with db.write() as conn:
            conn.exec_driver_sql("UPDATE events SET revision=2 WHERE id=1")
    else:
        record("uncertain", None)

    async def unexpected(*args):
        pytest.fail("已变化的授权不应发出请求")

    monkeypatch.setattr(transport, "send_http", unexpected)
    result = fixtures.run(batches.process(1, batch["id"], 1))
    assert result["status"] in ("changed", "already_processed")
    with db.read() as conn:
        assert (
            conn.exec_driver_sql("SELECT count(*) FROM api_usage WHERE batch_id=?", (batch["id"],)).scalar()
            == 0
        )
