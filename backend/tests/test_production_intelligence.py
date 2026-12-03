"""生产入口的业务回归。所有模型与手机服务均留在测试进程内。"""

import json
from datetime import timedelta
import httpx
import pytest
from fastapi import HTTPException
from backend.app import db, credentials, intelligence as api
from backend.app import intelligence_ai as ai, intelligence_batches as batches
from backend.app import intelligence_catalog as catalog, intelligence_notifications as outbox
from backend.app import intelligence_store as ledger, intelligence_transport as transport
from backend.tests import test_intelligence as f

isolated = f.isolated


def visible(monkeypatch, names):
    monkeypatch.setenv("OPENAI_API_KEY", "catalog-local-qa")

    async def directory(method, url, headers=None, payload=None):
        assert method == "GET" and url == "https://api.openai.com/v1/models"
        return httpx.Response(200, json={"data": [{"id": model} for model in names]})

    monkeypatch.setattr(transport, "send_http", directory)
    return f.run(api.verify_models())


def test_official_recommendation_is_zero_cost_and_account_specific(isolated, monkeypatch):
    assert api.get_budget()["available_usd"] == 0 and api.get_budget()["settings"]["reserve_usd"] == 30
    assert api.get_budget()["settings"]["cycle_start"] == ledger.local_today().isoformat()
    assert not api.recommendations()["available"]
    visible(
        monkeypatch, ["gpt-6-luna", "gpt-6.2-sol", "gpt-6.2-astra", "unpriced-custom-id", "catalog-local-qa"]
    )
    assert "catalog-local-qa" not in api.get_models()["verified_models"]
    presets = [api.recommendations(m) for m in ("economy", "balanced", "quality")]
    assert all(p["available"] for p in presets)
    assert [t["model"] for t in presets[1]["tiers"]] == list(catalog.PREFERRED)
    assert [p["tiers"][0]["daily_limit"] for p in presets] == [100, 450, 700]
    assert all([tier["concurrency"] for tier in p["tiers"]] == [2, 1, 1] for p in presets)
    assert presets[1]["tiers"][2]["cache_write_price"] == 10
    saved = api.apply_recommendations(api.Profile(mode="balanced"))
    assert not saved["enabled"] and not api.get_budget()["usage"]
    with pytest.raises(HTTPException):
        api.put_models({"enabled": True})
    api.put_budget({"manual_remaining_usd": 100})
    assert api.put_models({"enabled": True})["backfill_queued"] == 0
    assert f.run(api.process_event(1))["status"] == "before_activation"
    assert f.run(api.process_digest(11, "weekly", "摘要"))["status"] == "before_activation"
    assert f.run(api.process_analysis_only(1))["status"] == "before_activation"
    assert api.get_budget()["usage"] == []
    monkeypatch.setenv("OPENAI_API_KEY", "replaced-local-qa")
    assert not api.get_models()["enabled"] and not api.get_models()["verified_models"]


def test_model_daily_usage_counts_reserved_retries_and_separate_briefings(isolated, monkeypatch):
    today = ledger.local_today()
    midnight = ledger.utc_midnight(today)
    yesterday = ledger.utc_midnight(today - timedelta(days=1))
    with db.write() as conn:
        cfg = ledger.settings(conn, "models")
        for tier, limit in zip(cfg["tiers"], (450, 40, 12)):
            tier["daily_limit"] = limit
        ledger.save(conn, "models", cfg, ["tiers"])
        conn.exec_driver_sql(
            """INSERT INTO api_usage(work_key,model,tier,job_kind,created_at,status,estimated_micros)
               VALUES('fixture','model',?,?,?,?,1)""",
            [(1, "event", yesterday, "settled"), (1, "event", midnight, "retryable"),
             (1, "event", midnight, "settled"), (1, "digest", midnight, "reserved"),
             (3, "history", midnight, "reserved"), (3, "test", midnight, "incompatible"),
             (3, "digest", midnight, "settled")],
        )
    assert api.get_models()["daily_usage"] == {
        "date": today.isoformat(), "tiers": [
            {"tier": 1, "used": 3, "limit": 450}, {"tier": 2, "used": 0, "limit": 40},
            {"tier": 3, "used": 2, "limit": 12, "digest": {"used": 1, "limit": 2}},
        ],
    }
    with db.write() as conn:
        cfg["tiers"][2]["daily_limit"] = 1
        ledger.save(conn, "models", cfg, ["tiers"])
    monkeypatch.setattr(ledger, "local_today", lambda: today + timedelta(days=1))
    next_day = api.get_models()["daily_usage"]
    assert next_day["date"] == (today + timedelta(days=1)).isoformat()
    assert [row["used"] for row in next_day["tiers"]] == [0, 0, 0]
    assert next_day["tiers"][2]["digest"] == {"used": 0, "limit": 1}


def test_fallback_documentation_repricing_and_unknown_capability(isolated, monkeypatch):
    visible(monkeypatch, ["gpt-6.1-terra", "unpriced"])
    assert len(api.recommendations()["notes"]) == 3
    assert {t["model"] for t in api.recommendations()["tiers"]} == {"gpt-6.1-terra"}
    tiers = api.apply_recommendations(api.Profile())["tiers"]
    api.put_budget({"manual_remaining_usd": 100})
    tiers[0]["price_checked_at"] = (ledger.local_today() - timedelta(days=31)).isoformat()
    with pytest.raises(HTTPException, match="价格"):
        api.put_models({"tiers": tiers, "enabled": True})
    tiers[0].update(model="unpriced", price_checked_at=ledger.local_today().isoformat(), cached_price=0)
    with pytest.raises(HTTPException):
        api.put_models({"tiers": tiers})
    tiers[0]["cached_price"] = 0.05
    api.put_models({"tiers": tiers})
    with pytest.raises(HTTPException, match="自定义模型"):
        api.put_models({"enabled": True})

    async def fake(*args, **kwargs):
        return f.model_response()

    monkeypatch.setattr(transport, "send_http", fake)
    checked = f.run(api.paid_model_test(api.ModelTest(tier=1, event_id=1)))
    assert checked["status"] == "success" and checked["provenance"] == "adapter"
    assert api.get_models()["generation_trials"][0]["provenance"] == "adapter"
    with pytest.raises(HTTPException):
        api.put_models({"enabled": True})


def test_first_day_cap_platform_snapshot_and_usage_series(isolated, monkeypatch):
    tiers = f.configure(monkeypatch)
    assert api.get_budget()["daily_usd"] == 2
    with db.write() as c:
        ident = ledger.reserve(c, "regular", tiers[0]["model"], "event", 1, None, 1_900_000, tiers[0])
        ledger.finish(c, ident, "success", usage=(10, 1, 20, 5), actual=1_900_000)
    with pytest.raises(ledger.Gate, match="daily_budget"):
        with db.write() as c:
            ledger.reserve(c, "overflow", tiers[0]["model"], "event", 2, None, 100_001, tiers[0])
    budget = api.put_budget({"platform_spent_usd": 94.97})
    assert budget["available_usd"] == 0.03
    assert budget["first_day_remaining_usd"] == 0.1
    assert budget["totals"]["reasoning_tokens"] == 5 and budget["by_task"][0]["calls"] == 1
    assert budget["by_channel"][0]["cost_usd"] == 1.9 and budget["daily_series"][0]["cost_usd"] == 1.9
    assert budget["average_event_usd"] == 1.9 and budget["last_reconciled_at"]
    assert budget["cycles"][0]["cost_usd"] == 1.9


def test_model_concurrency_settings_save_all_tiers_and_reject_overflow_atomically(isolated, monkeypatch):
    tiers = f.configure(monkeypatch)
    assert [tier["concurrency"] for tier in tiers] == [4, 4, 4]
    for limit in (8, 16):
        api.put_models({"tiers": [tier | {"concurrency": limit} for tier in tiers]})
        assert [tier["concurrency"] for tier in api.get_models()["tiers"]] == [limit] * 3

    before = api.get_models()
    invalid = [tier | {"concurrency": limit} for tier, limit in zip(tiers, (8, 17, 1))]
    with pytest.raises(HTTPException, match="并发上限") as exc:
        api.put_models({"tiers": invalid, "enabled": False})
    assert exc.value.status_code == 422
    assert api.get_models() == before


def test_all_three_tiers_can_hold_sixteen_reservations_each_within_budget(isolated, monkeypatch):
    config = f.configure(monkeypatch)
    tiers = [tier | {"concurrency": 16, "daily_limit": 100} for tier in config]
    api.put_models({"tiers": tiers})

    def reserve(tier, key, amount=100):
        with db.write() as conn:
            return ledger.reserve(conn, key, tier["model"], "event", 1, None, amount, tier)

    with pytest.raises(ledger.Gate, match="^budget$"):
        reserve(tiers[0], "too-expensive", 101 * ledger.SCALE)
    reservations = [
        reserve(tier, f"tier-{tier['tier']}-{n}")
        for n in range(16)
        for tier in tiers
    ]
    for tier in tiers:
        with pytest.raises(ledger.Gate, match="concurrency"):
            reserve(tier, f"tier-{tier['tier']}-17")
    with db.write() as conn:
        counts = conn.exec_driver_sql(
            "SELECT tier,count(*) FROM api_usage WHERE status='reserved' GROUP BY tier ORDER BY tier"
        ).all()
        assert counts == [(1, 16), (2, 16), (3, 16)]
        ledger.finish(conn, reservations[0], "rejected", actual=0)
    assert reserve(tiers[0], "tier-1-17") > reservations[-1]


def test_profile_input_ceiling_fallback_concurrency_and_usage(isolated, monkeypatch):
    tiers = f.configure(monkeypatch)
    tier = tiers[1] | {"max_input_tokens": 4096, "concurrency": 1, "allow_fallback": False}
    tiers[1] = tier
    api.put_models({"tiers": tiers})
    event, records = ai.event_material(1)
    records[0]["summary"] = "样本" * 5000
    payload, trimmed, _ = ai.make_request(tier, records, "基础摘要", 700)
    assert len(json.dumps(payload, ensure_ascii=False).encode()) + 1024 <= 4096
    assert len(trimmed[0]["summary"]) < len(records[0]["summary"])
    with db.write() as c:
        rid = ledger.reserve(c, "busy", tier["model"], "event", 1, None, 1000, tier)
    assert f.run(api.analyze_material(event, records))["status"] == "concurrency"
    with db.write() as c:
        ledger.finish(c, rid, "rejected", actual=0)
    calls = []

    async def reject(method, url, headers=None, payload=None):
        calls.append(payload)
        return httpx.Response(404)

    monkeypatch.setattr(transport, "send_http", reject)
    assert f.run(api.analyze_material(event, records))["status"] == "incompatible" and len(calls) == 1
    assert ai.route(85, 2, False, 1, 50, {}, mode="quality")[0] == 3
    assert ai.route(85, 2, False, 1, 50, {}, mode="economy")[0] == 2


def make_batch(max_usd=0.5, ids=None):
    choice = batches.Selection(hours=24, event_ids=ids or [], max_usd=max_usd)
    view = batches.preview(choice)
    assert view["estimated_input_tokens"] > 0
    assert 0 < view["min_usd"] <= view["max_estimated_usd"]
    request = choice.model_copy(update={"preview_token": view["preview_token"]})
    created = batches.create(request)
    assert batches.create(request)["id"] == created["id"]
    return created["id"]


def test_preview_and_analysis_share_model_health_after_connection_failure(isolated, monkeypatch):
    f.configure(monkeypatch, existing=True)
    insert = """INSERT INTO api_usage
        (work_key,model,tier,job_kind,created_at,status,error,estimated_micros,actual_micros)
        VALUES(?,?,?,'event',?,?,?,?,0)"""
    with db.write() as conn:
        for tier, state, error in [(1, "retryable", "未能连接模型服务"), (2, "invalid", "无效响应")]:
            for i in range(4):
                conn.exec_driver_sql(
                    insert, (f"old:{tier}:{i}", f"fixture-{tier}", tier, db.now(), state, error, 1)
                )
    choice = batches.Selection(event_ids=[1], max_usd=0.25)
    assert batches.preview(choice)["model"] == "fixture-1"
    batch = make_batch(0.25, [1])

    async def okay(method, url, headers, payload):
        assert payload["model"] == "fixture-1"
        return f.model_response()

    monkeypatch.setattr(transport, "send_http", okay)
    assert f.run(api.process_analysis_only(1, batch, 1))["status"] == "success"
    with db.read() as conn:
        assert ai.history(conn)[1]["success_rate"] == 1
        assert ai.history(conn)[2]["success_rate"] == 0
        assert conn.exec_driver_sql("SELECT count(*) FROM api_usage WHERE status='retryable'").scalar() == 4


def test_history_preview_limits_pause_resume_and_cancellation(isolated, monkeypatch):
    f.configure(monkeypatch, existing=True)
    batch = make_batch()
    assert batches.control(batch, "pause")["status"] == "paused"
    assert f.run(api.process_analysis_only(1, batch, 1))["status"] == "batch_paused"
    assert not api.get_budget()["usage"]
    assert batches.control(batch, "resume")["status"] == "running"

    async def okay(*args, **kwargs):
        return f.model_response()

    monkeypatch.setattr(transport, "send_http", okay)
    assert f.run(api.process_analysis_only(1, batch, 1))["status"] == "success"
    row = batches.listing()["items"][0]
    assert row["status"] == "done" and row["spent_usd"] == 0.00057 and row["done"] == 1
    assert api.notifications()["items"] == []
    assert ai.analyses("event_id", 1)["items"][0]["provenance"] == "adapter"
    with db.write() as conn:
        conn.exec_driver_sql("UPDATE events SET revision=2 WHERE id=1")
    limited = make_batch(0.000001, [1])
    assert f.run(api.process_analysis_only(1, limited, 2))["status"] == "batch_budget"
    assert batches.control(limited, "cancel")["status"] == "cancelled"
    assert f.run(api.process_analysis_only(1, limited, 2))["status"] == "batch_paused"
    assert len(api.get_budget()["usage"]) == 1


@pytest.mark.parametrize("reason", ["insufficient_quota", "credit_balance_exhausted"])
def test_quota_exhaustion_is_not_retried_or_confused_with_rate_limit(isolated, monkeypatch, reason):
    f.configure(monkeypatch)

    async def quota(*args, **kwargs):
        return httpx.Response(
            429, json={"error": {"code": reason, "message": "sensitive remote information"}}
        )

    monkeypatch.setattr(transport, "send_http", quota)
    assert f.run(api.process_event(1))["status"] == "quota_exhausted"
    assert not api.get_models()["enabled"] and api.get_budget()["available_usd"] == 0
    assert api.get_budget()["held_usd"] == 0 and len(api.get_budget()["alerts"]) == 1
    assert f.run(api.process_event(1))["status"] == "disabled"
    assert "sensitive remote information" not in json.dumps(api.get_budget())


@pytest.mark.parametrize("inject", ["id", "output"])
def test_upstream_credentials_are_never_echoed(isolated, monkeypatch, inject):
    f.configure(monkeypatch)
    exposed = credentials.secret("openai")

    async def response(*args, **kwargs):
        data = f.sample_result()
        if inject == "output":
            data["summary_zh"] += " " + exposed
        body = f.model_response(data).json()
        body["id"] = exposed
        return httpx.Response(200, headers={"x-request-id": exposed}, json=body)

    monkeypatch.setattr(transport, "send_http", response)
    result = f.run(api.process_event(1))
    assert result["status"] == ("success" if inject == "id" else "invalid")
    assert exposed not in json.dumps([result, api.get_budget(), api.event_analyses(1)])
    assert api.get_budget()["usage"][0]["request_id"] is None


def test_bark_summary_and_device_ack_are_distinct(isolated, monkeypatch):
    f.configure(monkeypatch)
    api.put_notifications({"a_mode": "digest"})
    for ident in (1, 2):
        outbox.enqueue(f"event:{ident}:1", f"新闻{ident}", "摘要", "A")
    assert outbox.claim() is None
    with db.write() as conn:
        conn.exec_driver_sql("UPDATE notifications SET next_at=?", (db.now(),))

    async def bark(method, url, headers=None, payload=None):
        assert (
            payload["level"] == "active" and "2 条" in payload["title"] and payload["group"] == "NewsMasterAI"
        )
        return httpx.Response(200, json={"code": 200})

    monkeypatch.setattr(transport, "send_http", bark)
    assert f.run(api.flush_notifications()) == ["sent"]
    rows = api.notifications()["items"]
    accepted = next(r for r in rows if r["status"] == "sent")
    assert accepted["requested_at"] and accepted["sent_at"] and not accepted["device_confirmed_at"]
    assert len([r for r in rows if r["status"] == "grouped"]) == 2
    assert api.confirm_receipt(accepted["id"])["device_confirmed_at"]
    with pytest.raises(HTTPException):
        api.confirm_receipt(rows[-1]["id"])


def test_parallel_history_members_respect_one_shared_batch_ceiling(isolated, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    tiers = f.configure(monkeypatch, existing=True)
    with db.write() as conn:
        for ident in range(2, 13):
            conn.exec_driver_sql(
                "INSERT INTO events SELECT ?,title,summary,channel,score,confidence,updated_at,revision FROM events WHERE id=1",
                (ident,),
            )
            conn.exec_driver_sql(
                "INSERT INTO articles SELECT ?,?,source_id,title,url,summary,published_at,collected_at,NULL FROM articles WHERE id=10",
                (ident + 100, ident),
            )
    batch = make_batch(0.05)
    tier = tiers[1]

    def reserve(eid):
        try:
            with db.write() as conn:
                ledger.reserve(
                    conn, f"event:{eid}:1", tier["model"], "history", eid, None, 20000, tier, batch
                )
        except ledger.Gate as reason:
            assert str(reason) == "batch_budget"
            return False
        return True

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(reserve, range(1, 13))) == 2
    assert batches.listing()["items"][0]["held_usd"] == 0.04


def test_batch_reopens_database_after_transient_error_without_duplicate_charge(isolated, monkeypatch):
    f.configure(monkeypatch, existing=True)
    batch = make_batch()
    statuses = [httpx.Response(429), f.model_response()]

    async def respond(*args, **kwargs):
        return statuses.pop(0)

    monkeypatch.setattr(transport, "send_http", respond)
    with pytest.raises(api.RetryLater):
        f.run(api.process_analysis_only(1, batch, 1))
    assert api.get_budget()["held_usd"] == 0
    db.configure(db.DATA_DIR)
    api.init()
    with db.write() as conn:
        conn.exec_driver_sql("UPDATE api_usage SET retry_at=NULL")
    assert f.run(api.process_analysis_only(1, batch, 1))["status"] == "success"
    assert f.run(api.process_analysis_only(1, batch, 1))["status"] == "already_processed"
    assert not statuses and batches.listing()["items"][0]["spent_usd"] == 0.00057


def test_cache_write_and_reasoning_only_billed_once_and_global_test_cap(isolated, monkeypatch):
    tiers = f.configure(monkeypatch)
    tiers[1]["cache_write_price"] = 2.5
    api.put_models({"tiers": tiers})

    async def reply(*args, **kwargs):
        data = f.model_response().json()
        data["usage"]["input_tokens_details"]["cache_write_tokens"] = 5
        return httpx.Response(200, json=data)

    monkeypatch.setattr(transport, "send_http", reply)
    assert f.run(api.process_event(1))["status"] == "success"
    row = api.get_budget()["usage"][0]
    assert row["cache_write_tokens"] == 5 and row["reasoning_tokens"] == 10 and row["actual_usd"] == 0.000573
    assert row["provenance"] == "adapter"
    with db.write() as conn:
        conn.exec_driver_sql("""INSERT INTO api_usage(work_key,model,tier,job_kind,created_at,status,estimated_micros,actual_micros)
            VALUES('old-test','prior-model',1,'test','2000-01-01T00:00:00+00:00','success',990000,990000)""")
    with pytest.raises(ledger.Gate, match="test_budget"):
        with db.write() as conn:
            ledger.reserve(conn, "more-tests", tiers[0]["model"], "test", 1, None, 20000, tiers[0])


def test_restore_requires_fresh_balance_and_preserves_lifetime_test_cost(isolated, monkeypatch):
    tier = f.configure(monkeypatch)[0]
    api.put_budget({"platform_spent_usd": 3})

    def reserve_test(conn, name, amount):
        return ledger.reserve(conn, name, tier["model"], "test", 1, None, amount, tier)

    with db.write() as conn:
        legacy = ledger.settings(conn, "budget")
        legacy.pop("test_carry_micros")
        ledger.save(conn, "budget", legacy, [])
        assert ledger.test_usage(conn) == 0
        settled = reserve_test(conn, "settled", 120_000)
        ledger.finish(conn, settled, "success", actual=100_000)
        reserve_test(conn, "pending", 50_000)
        assert ledger.test_usage(conn) == 150_000
        api.fence_after_restore(conn, 800_000)
        api.fence_after_restore(conn, 800_000)
        assert ledger.test_usage(conn) == 800_000
        assert ledger.settings(conn, "budget")["test_carry_micros"] == 650_000
        with pytest.raises(ledger.Gate, match="^budget$"):
            reserve_test(conn, "blocked-before-reconciliation", 1)

    budget = api.get_budget()
    assert not budget["account_confirmed"] and budget["available_usd"] == 0
    assert budget["settings"]["manual_remaining_usd"] is None and budget["last_reconciled_at"] is None
    assert budget["platform_spent_usd"] is None and budget["platform_checked_at"] is None
    assert not api.get_models()["enabled"] and not api.notifications()["settings"]["enabled"]
    with pytest.raises(HTTPException) as error:
        api.put_budget({"test_carry_micros": 0})
    assert error.value.status_code == 422

    api.put_budget({"manual_remaining_usd": 100})
    with db.write() as conn:
        with pytest.raises(ledger.Gate, match="test_budget"):
            reserve_test(conn, "over", 200_001)
        reserve_test(conn, "within", 200_000)
        assert ledger.test_usage(conn) == 1_000_000
        api.fence_after_restore(conn)
        assert ledger.test_usage(conn) == 1_000_000
    assert not api.get_budget()["account_confirmed"]


def test_substantive_update_after_activation_and_revoked_directory(isolated, monkeypatch):
    f.configure(monkeypatch, existing=True)
    assert f.run(api.process_event(1))["status"] == "before_activation"
    with db.write() as conn:
        conn.exec_driver_sql("UPDATE events SET revision=2 WHERE id=1")

    async def okay(*args, **kwargs):
        return f.model_response()

    monkeypatch.setattr(transport, "send_http", okay)
    assert f.run(api.process_event(1))["status"] == "success"

    async def unauthorized(*args, **kwargs):
        return httpx.Response(401)

    monkeypatch.setattr(transport, "send_http", unauthorized)
    with pytest.raises(HTTPException):
        f.run(api.verify_models())
    assert api.get_models()["verified_models"] == [] and not api.get_models()["enabled"]
