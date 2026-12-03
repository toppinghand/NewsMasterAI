"""一级新闻翻译仅免次数；已确认的金额、批次和网络发送授权仍须逐次核对。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import timedelta
import json

from fastapi import HTTPException
import pytest

from backend.app import db, first_run, intelligence as api, intelligence_ai as ai
from backend.app import intelligence_store as ledger, intelligence_transport as transport
from backend.tests import test_intelligence as f

isolated = f.isolated
real_send = transport.send_http


def configure(monkeypatch, limit=450):
    tiers = f.configure(monkeypatch)
    for tier in tiers:
        tier["daily_limit"] = limit
    api.put_models({"tiers": tiers})
    return tiers


def reserve(tier, key, kind="event", amount=1000, batch=None, only=False):
    with db.write() as conn:
        return ledger.reserve(
            conn,
            key,
            tier["model"],
            kind,
            1,
            11 if kind == "digest" else None,
            amount,
            tier,
            batch,
            api.credentials.identity("openai"),
            tier1_only=only,
        )


def batch_for_event(recovery=None):
    first_run.init()
    with db.write() as conn:
        cfg = ledger.settings(conn, "models")
        batch = conn.exec_driver_sql(
            """INSERT INTO analysis_batches(token,state,max_micros,notify,
            created_at,credential_id,profile,recovery_day) VALUES(?,'running',500000,0,?,?,?,?)""",
            (
                "fixture-" + str(recovery),
                db.now(),
                cfg["verified_identity"],
                ai.catalog.signature(cfg),
                recovery,
            ),
        ).lastrowid
        conn.exec_driver_sql(
            "INSERT INTO analysis_members(batch_id,event_id,revision) VALUES(?,1,1)", (batch,)
        )
        if recovery:
            conn.exec_driver_sql(
                "INSERT INTO analysis_decisions VALUES(1,1,'daily_limit',?)", (recovery + "T10:20:00+08:00",)
            )
    return batch


def test_event_shows_why_automatic_analysis_skipped_after_authorization_returns(isolated, monkeypatch):
    configure(monkeypatch)
    first_run.init()
    api.put_models({"enabled": False})
    result = f.run(api.process_event(1))
    first_run.note(1, 1, result)
    paused = first_run.analysis_status(1)
    assert (paused["state"], paused["reason"], paused["label"]) == (
        "automatic_paused", "automatic_off", "自动付费分析已暂停",
    )
    api.put_models({"enabled": True})
    assert first_run.analysis_status(1)["label"] == "自动分析暂停时跳过"
    first_run.note(1, 1, {"status": "disabled"})
    assert first_run.analysis_status(1)["label"] == "当时未能启动 AI 分析"
    first_run.note(1, 1, f.run(api.process_event(1)))
    assert first_run.analysis_status(1)["reason"] == "before_activation"
    assert not api.get_budget()["usage"]


def test_legacy_settings_and_single_field_write_preserve_all_authorizations(isolated, monkeypatch):
    configure(monkeypatch)
    with db.write() as conn:
        cfg = ledger.settings(conn, "models")
        del cfg["tier1_budget_only"]
        conn.exec_driver_sql(
            "UPDATE intelligence_settings SET value=? WHERE name='models'", (json.dumps(cfg),)
        )
    assert api.get_models()["tier1_budget_only"] is False
    before = api.get_models()
    for value in ["true", 1, None]:
        with pytest.raises(HTTPException):
            api.put_models({"tier1_budget_only": value})
    result = api.put_models({"tier1_budget_only": True})
    assert result == {**before, "tier1_budget_only": True, "backfill_queued": 0}
    api.init()
    assert api.get_models()["tier1_budget_only"] and api.get_budget()["usage"] == []
    api.put_models({"enabled": False})
    assert api.put_models({"tier1_budget_only": False})["enabled"] is False


def test_after_450_only_tier_one_event_is_exempt(isolated, monkeypatch):
    tiers = configure(monkeypatch)
    with db.write() as conn:
        conn.exec_driver_sql(
            """INSERT INTO api_usage(work_key,model,tier,job_kind,created_at,status,estimated_micros,
            actual_micros) VALUES (?,'fixture-1',1,'event',?,'success',5,1)""",
            [(f"previous:{n}", db.now()) for n in range(450)],
        )
    with pytest.raises(ledger.Gate, match="daily_limit"):
        reserve(tiers[0], "event:1:1")
    api.put_models({"tier1_budget_only": True})
    with pytest.raises(ledger.Gate, match="daily_limit"):
        reserve(tiers[0], "event:1:1", "history", batch=batch_for_event())
    ident = reserve(tiers[0], "event:1:1")
    with db.write() as conn:
        assert conn.exec_driver_sql("SELECT budget_only FROM api_usage WHERE id=?", (ident,)).scalar() == 1
        ledger.finish(conn, ident, "success", actual=10)
    assert api.get_models()["daily_usage"]["tiers"][0] == {"tier": 1, "used": 451, "limit": 450}
    with pytest.raises(ledger.Gate, match="already_processed"):
        reserve(tiers[0], "event:1:1")
    with pytest.raises(ledger.Gate, match="daily_limit"):
        reserve(tiers[0], "test:1", "test")
    with pytest.raises(ledger.Gate, match="daily_limit"):
        reserve(tiers[0], "digest:11", "digest")


def test_zero_count_still_allows_only_regular_money_and_keeps_other_tiers_capped(isolated, monkeypatch):
    tiers = configure(monkeypatch, limit=0)
    api.put_models({"tier1_budget_only": True})
    for tier in tiers[1:]:
        with pytest.raises(ledger.Gate, match="daily_limit"):
            reserve(tier, "capped:" + str(tier["tier"]))

    # 首日最多 2 美元；已预留但尚未结算也必须阻止其他工作项占用同一笔预算。
    def attempt(i):
        try:
            return reserve(tiers[0], f"parallel:{i}", amount=1_000_000)
        except ledger.Gate as reason:
            return str(reason)

    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(attempt, range(9)))
    assert len([r for r in results if type(r) is int]) == 2 and results.count("daily_budget") == 7
    assert api.get_budget()["held_usd"] == 2
    api.put_budget({"manual_remaining_usd": 5})
    with pytest.raises(ledger.Gate, match="^budget$"):
        reserve(tiers[0], "buffer")


def test_unresolved_charge_from_previous_cycle_still_blocks_same_version(isolated, monkeypatch):
    tier = configure(monkeypatch, limit=0)[0]
    api.put_models({"tier1_budget_only": True})
    ident = reserve(tier, "event:1:1")
    prior = ledger.utc_midnight(ledger.local_today() - timedelta(days=1))
    with db.write() as conn:
        ledger.finish(conn, ident, "uncertain", error="已发送，待核对")
        conn.exec_driver_sql("UPDATE api_usage SET created_at=? WHERE id=?", (prior, ident))
    assert api.get_budget()["held_usd"] == 0
    with pytest.raises(ledger.Gate, match="already_processed"):
        reserve(tier, "event:1:1")
    with db.read() as conn:
        assert conn.exec_driver_sql("SELECT status FROM api_usage").scalar_one() == "uncertain"


def test_recovery_forces_tier_one_under_batch_cap_for_prior_day_decision(isolated, monkeypatch):
    configure(monkeypatch, limit=0)
    api.put_models({"tier1_budget_only": True})
    day = (ledger.local_today() - timedelta(days=1)).isoformat()
    batch = batch_for_event(day)
    _, records = ai.event_material(1)
    calls = []

    async def respond(method, url, headers=None, payload=None):
        calls.append(payload["model"])
        return f.model_response()

    monkeypatch.setattr(transport, "send_http", respond)

    async def run():
        return await ai.analyze(
            "event:1:1", 1, 1, None, records, 99, independent=4, batch_id=batch, tier1_only=True
        )

    with db.write() as conn:
        conn.exec_driver_sql("UPDATE analysis_batches SET max_micros=1 WHERE id=?", (batch,))
    assert f.run(run())["status"] == "batch_budget" and not calls
    with db.write() as conn:
        conn.exec_driver_sql("UPDATE analysis_batches SET max_micros=500000 WHERE id=?", (batch,))
    assert f.run(run())["status"] == "success" and calls == ["fixture-1"]
    usage = api.get_budget()["usage"][0]
    assert usage["tier"] == 1 and usage["batch_id"] == batch and usage["job_kind"] == "event"
    assert f.run(run())["status"] == "already_processed" and len(calls) == 1
    assert not api.notifications()["items"]


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ("policy", "tier1_budget_only_disabled"),
        ("pause", "batch_paused"),
        ("revision", "stale"),
        ("decision", "stale"),
        ("midnight", "budget"),
        ("balance", "budget"),
        ("cycle_end", "budget"),
        ("batch_budget", "batch_budget"),
        ("aged", "stale"),
    ],
)
def test_actual_transport_wait_rechecks_without_sending_or_charging(isolated, monkeypatch, change, status):
    configure(monkeypatch, limit=0)
    api.put_models({"tier1_budget_only": True})
    day = ledger.local_today()
    batch = batch_for_event(day.isoformat())
    _, records = ai.event_material(1)

    async def resolved(url):
        return ("example.org", "93.184.215.14", 443)

    @asynccontextmanager
    async def queued(service):
        if change == "policy":
            api.put_models({"tier1_budget_only": False})
        elif change == "balance":
            api.put_budget({"manual_remaining_usd": 5})
        elif change == "midnight":
            monkeypatch.setattr(ledger, "local_today", lambda: day + timedelta(days=1))
        elif change == "cycle_end":
            api.put_budget(
                {"cycle_start": (day - timedelta(days=2)).isoformat(), "cycle_end": day.isoformat()}
            )
        else:
            with db.write() as conn:
                if change == "pause":
                    conn.exec_driver_sql("UPDATE analysis_batches SET state='paused' WHERE id=?", (batch,))
                if change == "revision":
                    conn.exec_driver_sql("UPDATE events SET revision=2 WHERE id=1")
                if change == "decision":
                    conn.exec_driver_sql("UPDATE analysis_decisions SET state='invalid' WHERE event_id=1")
                if change == "batch_budget":
                    conn.exec_driver_sql("UPDATE analysis_batches SET max_micros=1 WHERE id=?", (batch,))
                if change == "aged":
                    conn.exec_driver_sql("UPDATE articles SET published_at='2001-01-01T00:00:00+00:00'")
        yield

    def forbidden(*args, **kwargs):
        pytest.fail("授权变化后不应创建 HTTP 请求")

    monkeypatch.setattr(transport, "send_http", real_send)
    monkeypatch.setattr(transport, "public_target", resolved)
    monkeypatch.setattr(transport, "outbound", queued)
    monkeypatch.setattr(transport, "getproxies", lambda: {})
    monkeypatch.setattr(transport, "proxy_bypass", lambda host: True)
    monkeypatch.setattr(transport.httpx.AsyncClient, "stream", forbidden)
    result = f.run(ai.analyze("event:1:1", 1, 1, None, records, 99, batch_id=batch, tier1_only=True))
    assert result["status"] == status
    with db.read() as conn:
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM api_usage").scalar_one() == 0
    assert not api.event_analyses(1)["items"] and not api.notifications()["items"]
