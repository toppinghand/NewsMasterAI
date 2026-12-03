"""第三方回归。沿用临时 SQLite 与本地供应商适配器。"""

from concurrent.futures import ThreadPoolExecutor
import json
import socket

import httpx
import pytest

from backend.app import db, intelligence as api, intelligence_ai as ai
from backend.app import intelligence_notifications as outbox, intelligence_store as ledger
from backend.app import intelligence_transport as transport
from backend.tests import test_intelligence as fixtures

isolated = fixtures.isolated


def test_shared_spend_after_balance_snapshot_limits_concurrent_reservations(isolated, monkeypatch):
    tier = fixtures.configure(monkeypatch)[2]
    api.put_budget({"external_spent_usd": 2, "manual_remaining_usd": 5.10})
    api.put_budget({"external_spent_usd": 2.07})

    def try_reserve(number):
        try:
            with db.write() as conn:
                ledger.reserve(conn, f"shared:{number}", tier["model"], "event", number, None, 20_000, tier)
        except ledger.Gate as exc:
            assert str(exc) == "budget"
            return False
        return True

    with ThreadPoolExecutor(8) as pool:
        wins = list(pool.map(try_reserve, range(24)))
    assert sum(wins) == 1
    assert api.get_budget()["available_usd"] == 0.01
    assert api.put_budget({"manual_remaining_usd": 5.12})["available_usd"] == 0.10
    assert api.put_budget({"external_spent_usd": 2.09})["available_usd"] == 0.08


def test_old_balance_without_external_baseline_stays_conservative(isolated):
    with db.write() as conn:
        cfg = ledger.settings(conn, "budget")
        cfg.pop("manual_external_baseline", None)
        cfg.update(external_spent_usd=2, manual_remaining_usd=6)
        ledger.save(conn, "budget", cfg, [])
    assert api.get_budget()["available_usd"] == 0
    assert api.put_budget({"manual_remaining_usd": 6})["available_usd"] == 1


def test_bark_total_timeout_after_dispatch_is_not_replayed(isolated, monkeypatch):
    fixtures.configure(monkeypatch)
    calls = []

    async def timeout(*args, **kwargs):
        calls.append(1)
        raise TimeoutError()

    monkeypatch.setattr(transport, "send_http", timeout)
    outbox.enqueue("deadline", "测试总超时", "测试正文", "S")
    assert fixtures.run(api.flush_notifications()) == ["uncertain"]
    with db.write() as conn:
        conn.exec_driver_sql("UPDATE notifications SET next_at=?", (db.now(),))
    assert fixtures.run(api.flush_notifications()) == []
    assert len(calls) == 1


def test_bark_public_link_dns_recovers_before_dispatch(isolated, monkeypatch):
    fixtures.configure(monkeypatch)
    attempts = []

    async def public_lookup(url):
        attempts.append(url)
        if len(attempts) == 1:
            raise socket.gaierror(socket.EAI_AGAIN, "temporary")
        return "example.org", "93.184.215.14", 443

    async def accepted(*args, **kwargs):
        return httpx.Response(200, json={"code": 200})

    monkeypatch.setattr(outbox, "public_target", public_lookup)
    monkeypatch.setattr(transport, "send_http", accepted)
    outbox.enqueue("dns", "隔离测试", "测试正文", "A", "https://example.org/news")
    assert fixtures.run(api.flush_notifications()) == ["retry"]
    with db.write() as conn:
        conn.exec_driver_sql("UPDATE notifications SET next_at=?", (db.now(),))
    assert fixtures.run(api.flush_notifications()) == ["sent"]
    assert api.notifications()["items"][0]["attempts"] == 2


@pytest.mark.parametrize("status_code", [400, 404, 422])
def test_unbilled_model_incompatibility_falls_back_once(isolated, monkeypatch, status_code):
    fixtures.configure(monkeypatch)
    calls = []

    async def respond(method, url, headers=None, payload=None):
        calls.append(payload["model"])
        if payload["model"] == "fixture-2":
            return httpx.Response(status_code)
        return fixtures.model_response()

    monkeypatch.setattr(transport, "send_http", respond)
    assert fixtures.run(api.process_event(1))["status"] == "success"
    assert fixtures.run(api.process_event(1))["status"] == "already_processed"
    assert calls == ["fixture-2", "fixture-1"]
    view = api.get_budget()
    assert [row["actual_usd"] for row in view["usage"]] == [0.00057, 0]
    assert view["held_usd"] == 0 and len(ai.analyses("event_id", 1)["items"]) == 1


@pytest.mark.parametrize("status_code,state", [(401, "rejected"), (403, "rejected"), (500, "uncertain")])
def test_auth_failure_and_unknown_charge_never_launch_fallback(isolated, monkeypatch, status_code, state):
    fixtures.configure(monkeypatch)
    calls = []

    async def respond(method, url, headers=None, payload=None):
        calls.append(payload["model"])
        return httpx.Response(status_code)

    monkeypatch.setattr(transport, "send_http", respond)
    assert fixtures.run(api.process_event(1))["status"] == state
    assert fixtures.run(api.process_event(1))["status"] == "already_processed"
    assert calls == ["fixture-2"]
    assert (api.get_budget()["held_usd"] > 0) == (state == "uncertain")


@pytest.mark.parametrize("status_code", [502, 504])
def test_bark_inconclusive_gateway_response_is_held(isolated, monkeypatch, status_code):
    fixtures.configure(monkeypatch)

    async def gateway(*args, **kwargs):
        return httpx.Response(status_code)

    monkeypatch.setattr(transport, "send_http", gateway)
    outbox.enqueue("gateway", "投递测试", "测试正文", "A")
    assert fixtures.run(api.flush_notifications()) == ["uncertain"]


def test_manual_push_does_not_consume_automatic_news_quota(isolated, monkeypatch):
    fixtures.configure(monkeypatch)
    api.put_notifications({"daily_limit": 1})

    async def accepted(*args, **kwargs):
        return httpx.Response(200, json={"code": 200})

    monkeypatch.setattr(transport, "send_http", accepted)
    assert fixtures.run(api.test_push())["status"] == "sent"
    notice = api.notifications()["items"][0]
    assert notice["body"] == "这是你主动发送的通知测试。点开链接可查看原始报道。"
    assert notice["url"] == "https://example.org/news"
    outbox.enqueue("official", "官方新闻", "已核实的公告", "S")
    outbox.enqueue("another", "另一条新闻", "摘要", "A")
    assert fixtures.run(api.flush_notifications()) == ["sent"]
    assert outbox.claim() is None
    assert {r["title"]: r["status"] for r in api.notifications()["items"]}["另一条新闻"] == "queued"


@pytest.mark.parametrize("initial_score", [86, 100])
def test_completed_translation_updates_unsent_alert_only(isolated, monkeypatch, initial_score):
    fixtures.configure(monkeypatch)
    event, articles = ai.event_material(1)
    event.update(
        score=initial_score,
        title="An official release",
        summary="Original language excerpt",
    )
    assert outbox.send_event(event, articles, immediate=True) == "queued"
    analysis = {**fixtures.sample_result(), "importance": 70}

    async def accepted(*args, **kwargs):
        response = fixtures.model_response(analysis)
        response.extensions["newsmaster_public_https"] = True
        return response

    monkeypatch.setattr(transport, "send_http", accepted)
    assert fixtures.run(api.analyze_material(event, articles))["status"] == "success"
    assert outbox.send_event(event, articles, analysis) == "duplicate"
    item = outbox.claim()
    assert item["title"] == "【紧急】测试公告" and "该机构公布了一项测试消息。" in item["body"]
    with db.write() as conn:
        conn.exec_driver_sql("UPDATE notifications SET status='sent',sent_at=?", (db.now(),))
    changed = {**fixtures.sample_result(), "title_zh": "另一个标题"}
    with db.write() as conn:
        conn.exec_driver_sql(
            "UPDATE ai_analyses SET result_json=? WHERE work_key='event:1:1'",
            (json.dumps(changed),),
        )
    assert outbox.send_event(event, articles, changed) == "duplicate"
    assert api.notifications()["items"][0]["title"] == item["title"]
