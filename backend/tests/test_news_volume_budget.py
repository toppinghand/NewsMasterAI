from datetime import date, datetime, time, timedelta, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.app import db, intelligence as api, intelligence_store as ledger
from backend.app.intelligence_pacing import volume_weight
from backend.tests import test_intelligence as fixtures

isolated = fixtures.isolated


def test_pacing_only_preserves_balance_bound_to_original_credential(isolated, monkeypatch):
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    with TestClient(app) as client:
        monkeypatch.setenv("OPENAI_API_KEY", "fixture-original")
        initial = client.put("/api/budget", json={"manual_remaining_usd": 42, "platform_spent_usd": 9})
        assert initial.status_code == 200
        confirmed = initial.json()
        assert confirmed["account_confirmed"] and confirmed["available_usd"] == 37
        with db.read() as conn:
            stored = ledger.settings(conn, "budget")
        monkeypatch.setenv("OPENAI_API_KEY", "fixture-other")
        cycle = {"start": stored["cycle_start"], "end": stored["cycle_end"]}
        changed = client.put("/api/budget", json={"daily_pacing": "news_volume", "expected_cycle": cycle})
        assert changed.status_code == 200
        for view in (changed.json(), client.get("/api/budget").json()):
            assert view["settings"]["daily_pacing"] == "news_volume"
            assert not view["account_confirmed"] and view["available_usd"] == view["daily_usd"] == 0
        with db.read() as conn:
            assert ledger.settings(conn, "budget") == {**stored, "daily_pacing": "news_volume"}
        monkeypatch.setenv("OPENAI_API_KEY", "fixture-original")
        recovered = client.get("/api/budget").json()
        assert recovered["account_confirmed"] and recovered["available_usd"] == confirmed["available_usd"]
        assert recovered["last_reconciled_at"] == confirmed["last_reconciled_at"]


def insert_news(conn, day, hour, events):
    ts = datetime.combine(day, time(hour), ledger.SHANGHAI).astimezone(timezone.utc).isoformat()
    conn.exec_driver_sql(
        "INSERT INTO articles(event_id,collected_at) VALUES(?,?)", [(eid, ts) for eid in events]
    )


def test_pacing_compares_distinct_events_over_equal_beijing_hours(isolated):
    today = date(2026, 12, 3)
    with db.write() as conn:
        conn.exec_driver_sql("DELETE FROM articles")
        insert_news(conn, today - timedelta(days=5), 1, range(100))  # 首日集中导入
        for offset in (1, 2, 3):
            day = today - timedelta(days=offset)
            insert_news(conn, day, 1, range(10))
            insert_news(conn, day, 10, range(100))  # 截止整点及以后留给下一次计算
        insert_news(conn, today, 9, [10, 10])

        def measure():
            return volume_weight(conn, "news_volume", today, 10, ledger.SHANGHAI)

        assert measure() == {
            "mode": "news_volume",
            "applied": True,
            "baseline_days": 3,
            "today_events": 1,
            "typical_events": 10,
            "multiplier": 0.5,
        }
        insert_news(conn, today, 9, range(30))
        assert measure()["multiplier"] == 2
        assert not volume_weight(conn, "news_volume", today, 0, ledger.SHANGHAI)["applied"]
        conn.exec_driver_sql("DELETE FROM articles")
        assert measure()["multiplier"] == 1 and not measure()["applied"]


@pytest.mark.parametrize("weight, expected_usd", [(0.5, 13.2), (1.0, 22), (2.0, 33)])
def test_weighted_day_never_releases_reserve_or_counts_pending_twice(
    isolated, monkeypatch, weight, expected_usd
):
    fixtures.configure(monkeypatch)
    today = ledger.local_today()
    api.put_budget(
        {
            "cycle_start": (today - timedelta(days=1)).isoformat(),
            "cycle_end": (today + timedelta(days=3)).isoformat(),
            "regular_usd": 66,
            "reserve_usd": 5,
            "limit_usd": 76,
            "buffer_usd": 5,
            "manual_remaining_usd": 76,
            "daily_pacing": "news_volume",
        }
    )
    monkeypatch.setattr(ledger, "volume_weight", lambda *args: {"multiplier": weight})
    with db.write() as c:
        cfg = ledger.settings(c, "budget")
        cfg["first_enabled_day"] = (today - timedelta(days=1)).isoformat()
        assert ledger.snapshot(c, cfg)["daily"] == ledger.micros(expected_usd)
        c.exec_driver_sql(
            """INSERT INTO api_usage(work_key,model,tier,job_kind,created_at,status,estimated_micros)
               VALUES('pending','tier-1',1,'event',?,'reserved',?)""",
            (db.now(), ledger.micros(2)),
        )
        assert ledger.snapshot(c, cfg)["daily"] == ledger.micros(expected_usd) - ledger.micros(2)
