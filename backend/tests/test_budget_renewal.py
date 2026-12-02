from concurrent.futures import ThreadPoolExecutor
from datetime import date

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.app import credentials, db, intelligence as api, intelligence_store as ledger


@pytest.fixture
def station(tmp_path, monkeypatch):
    old_dir, old_engine = db.DATA_DIR, db.engine
    today = [date(2026, 1, 15)]
    identity = ["fixture-account"]
    monkeypatch.setattr(ledger, "local_today", lambda: today[0])
    monkeypatch.setattr(credentials, "identity", lambda service: identity[0])
    db.configure(tmp_path)
    api.init()
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    with TestClient(app) as client:
        yield client, today, identity
    db.engine.dispose()
    db.DATA_DIR, db.engine = old_dir, old_engine


def cycle(client, start, end, **changes):
    response = client.put("/api/budget", json={"cycle_start": start, "cycle_end": end, **changes})
    assert response.status_code == 200, response.text
    return response.json()


def preview(client):
    response = client.get("/api/budget/renewal")
    assert response.status_code == 200, response.text
    return response.json()


def confirm(client, draft, grant, **changes):
    return client.post(
        "/api/budget/renewal/confirm", json={"token": draft["token"], "grant_usd": grant, **changes}
    )


def test_preview_read_only_then_month_end_leap_day_and_manual_reanchor(station):
    client, today, _ = station
    cycle(client, "2027-12-31", "2028-01-31")
    with db.read() as conn:
        old = conn.exec_driver_sql("SELECT count(*) FROM intelligence_audit").scalar_one()
        old_cycles = conn.exec_driver_sql("SELECT count(*) FROM billing_cycles").scalar_one()
    draft = preview(client)
    assert not draft["due"] and draft["start"] == "2028-01-31" and draft["end"] == "2028-02-29"
    assert preview(client) == draft
    assert confirm(client, draft, 100).status_code == 409
    with db.read() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM intelligence_audit").scalar_one() == old
        assert conn.exec_driver_sql("SELECT count(*) FROM billing_cycles").scalar_one() == old_cycles
    today[0] = date(2028, 1, 31)
    assert confirm(client, draft, 100).status_code == 409
    assert confirm(client, preview(client), 100).status_code == 200
    leap_draft = preview(client)
    assert (leap_draft["start"], leap_draft["end"], leap_draft["anchor_day"]) == (
        "2028-02-29",
        "2028-03-31",
        31,
    )
    cycle(client, "2028-01-31", "2028-02-20")
    assert preview(client)["end"] == "2028-03-20"


def test_skips_unconfirmed_months_and_blocks_until_confirmed(station):
    client, today, _ = station
    cycle(client, "2025-11-30", "2025-12-31", manual_remaining_usd=100)
    today[0] = date(2026, 4, 17)
    before = client.get("/api/budget").json()
    assert not before["active"] and before["available_usd"] == 0
    draft = preview(client)
    assert (draft["due"], draft["start"], draft["end"], draft["skipped_cycles"]) == (
        True,
        "2026-03-31",
        "2026-04-30",
        3,
    )
    result = confirm(client, draft, 100).json()
    assert (
        result["active"]
        and result["available_usd"] == 95
        and result["settings"]["manual_remaining_usd"] == 100
    )
    assert len(result["cycles"]) == len(before["cycles"]) + 1
    assert not any(c["cycle_start"] in ("2025-12-31", "2026-01-31", "2026-02-28") for c in result["cycles"])
    assert confirm(client, draft, 110).status_code == 409


@pytest.mark.parametrize(("initial_enabled", "remaining", "available"), [(True, 80, 73), (False, None, 83)])
def test_prior_period_holds_stay_separate_and_new_spending_is_counted(
    station, initial_enabled, remaining, available
):
    client, today, _ = station
    cycle(
        client,
        "2025-12-31",
        "2026-01-31",
        external_spent_usd=7,
        manual_remaining_usd=30,
        platform_spent_usd=20,
    )
    with db.write() as conn:
        models = ledger.settings(conn, "models")
        models["enabled"] = initial_enabled
        ledger.save(conn, "models", models, ["enabled"])
        budget = ledger.settings(conn, "budget")
        budget["first_enabled_day"], budget["test_carry_micros"] = "2025-12-31", 450_000
        ledger.save(conn, "budget", budget, ["test_carry_micros", "first_enabled_day"])
        for name, day, state, estimate, actual, kind in [
            ("old", "2026-01-28", "uncertain", 100_000, None, "test"),
            ("spent", "2026-02-01", "success", 12_000_000, 10_000_000, "event"),
            ("new", "2026-02-01", "reserved", 2_000_000, None, "event"),
        ]:
            conn.exec_driver_sql(
                """INSERT INTO api_usage(work_key,model,tier,job_kind,created_at,status,estimated_micros,actual_micros)
                   VALUES(?,'fixture',1,?,?,?,?,?)""",
                (name, kind, day + "T00:00:00+00:00", state, estimate, actual),
            )
    today[0] = date(2026, 2, 2)
    response = confirm(
        client, preview(client), 100, **({"remaining_usd": remaining} if remaining is not None else {})
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["spent_usd"] == 10 and result["held_usd"] == 2 and result["available_usd"] == available
    assert result["settings"]["external_spent_usd"] == 0 and result["platform_checked_at"] is None
    assert result["platform_spent_usd"] is None and result["account_confirmed"]
    with db.read() as conn:
        current = ledger.settings(conn, "budget")
        assert current["manual_spent_baseline"] == 10_000_000 and current["manual_external_baseline"] == 0
        assert current["platform_local_baseline"] == current["platform_external_baseline"] == 0
        assert (
            current["first_enabled_day"] == "2025-12-31"
            and current["manual_account_identity"] == "fixture-account"
        )
        assert ledger.settings(conn, "models")["enabled"] is initial_enabled
        assert ledger.test_usage(conn) == 550_000
        assert (
            conn.exec_driver_sql("SELECT status FROM api_usage WHERE work_key='old'").scalar_one()
            == "uncertain"
        )


def test_stale_editor_concurrent_confirm_and_changed_credentials(station):
    client, today, identity = station
    cycle(client, "2025-12-31", "2026-01-31")
    today[0] = date(2026, 1, 31)
    old_editor = {"start": "2025-12-31", "end": "2026-01-31"}
    draft = preview(client)
    identity[0] = ""
    assert confirm(client, draft, 100).status_code == 409
    assert confirm(client, preview(client), 100).status_code == 409
    identity[0] = "replacement-fixture"
    assert confirm(client, draft, 100).status_code == 409
    draft = preview(client)
    today[0] = date(2026, 2, 1)
    assert confirm(client, draft, 100).status_code == 409
    draft = preview(client)
    assert (
        client.put("/api/budget", json={"expected_cycle": old_editor, "regular_usd": 55}).status_code == 200
    )
    assert confirm(client, draft, 100).status_code == 409
    draft = preview(client)
    with ThreadPoolExecutor(2) as pool:
        statuses = sorted(pool.map(lambda n: confirm(client, draft, n).status_code, (100, 120)))
    assert statuses == [200, 409]
    current = client.get("/api/budget").json()
    assert (
        client.put("/api/budget", json={"expected_cycle": old_editor, "manual_remaining_usd": 5}).status_code
        == 409
    )
    assert client.get("/api/budget").json() == current


def test_cents_and_fixed_buffer_with_unusual_legacy_ratio(station):
    client, today, _ = station
    cycle(client, "2025-12-31", "2026-01-31", limit_usd=5.006, regular_usd=0.006, reserve_usd=0)
    today[0] = date(2026, 1, 31)
    draft = preview(client)
    assert draft["regular_usd"] == draft["reserve_usd"] == 0 and draft["previous_limit_usd"] == 5.006
    assert draft["suggested_grant_usd"] == 5
    for grant, more in [
        (0, {}),
        (5.001, {}),
        (1_000_001, {}),
        (5, {"remaining_usd": 6}),
        (6, {"remaining_usd": -1}),
    ]:
        assert confirm(client, draft, grant, **more).status_code == 422
    assert preview(client) == draft
    assert confirm(client, draft, 5, remaining_usd=0).json()["available_usd"] == 0
    assert preview(client)["regular_weight"] == 0.006
    cycle(client, "2026-01-31", "2026-02-28", regular_usd=1, reserve_usd=1, limit_usd=7)
    today[0] = date(2026, 2, 28)
    result = confirm(client, preview(client), 5.01).json()["settings"]
    assert (result["regular_usd"], result["reserve_usd"], result["buffer_usd"]) == (0.01, 0, 5)
    # 手动将两类额度均置零时，下一期重新使用默认比例。
    cycle(client, "2026-02-28", "2026-03-31", regular_usd=0, reserve_usd=0)
    today[0] = date(2026, 3, 31)
    draft = preview(client)
    assert (draft["regular_weight"], draft["reserve_weight"]) == (65, 30)


def test_small_grant_keeps_all_funds_in_buffer(station):
    client, today, _ = station
    cycle(client, "2025-12-31", "2026-01-31")
    today[0] = date(2026, 1, 31)
    result = confirm(client, preview(client), 4.99).json()
    assert result["account_confirmed"] and result["available_usd"] == result["daily_usd"] == 0
    cfg = result["settings"]
    assert cfg["limit_usd"] == cfg["manual_remaining_usd"] == 4.99
    assert cfg["regular_usd"] == cfg["reserve_usd"] == 0 and cfg["buffer_usd"] == 5
    assert client.put("/api/budget", json={"regular_usd": 0.01}).status_code == 422
    draft = preview(client)
    assert draft["regular_usd"] == draft["reserve_usd"] == 0
