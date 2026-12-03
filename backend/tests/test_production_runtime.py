"""隔离数据目录，实际使用本机 Credential Manager；所有凭据均为临时合成值。"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from backend.app import (
    credentials,
    db,
    first_run,
    local_session,
    maintenance,
    observations,
    windows_vault,
)
from backend.app.main import app, initialize
from backend.tests.test_workspace import article


@pytest.fixture
def operator(tmp_path, monkeypatch):
    monkeypatch.setenv("NEWSMASTER_NO_SCHEDULER", "1")
    monkeypatch.setenv("NEWSMASTER_ENV_FILE", str(tmp_path / "private.env"))
    for name in credentials.VARIABLE.values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(local_session, "belongs_to_operator", lambda peer, server: True)
    db.configure(tmp_path / "data")
    with TestClient(
        app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 51324)
    ) as client:
        client.headers["Origin"] = "http://127.0.0.1:8765"
        client.headers["X-NewsMaster-Token"] = client.get(
            "/api/connections/session"
        ).json()["token"]
        yield client
    for service in credentials.DEFAULT:
        windows_vault.remove(service)
    db.engine.dispose()


def test_secret_rotation_and_backup(operator):
    first, second = "synthetic-fixture-8849", "synthetic-replacement-0027"
    path = "/api/connections/openai"
    saved = operator.put(path, json={"key": first})
    assert (
        saved.is_success
        and saved.json()["source"] == "Windows 凭据管理器"
        and first not in saved.text
    )
    old = credentials.identity("openai")
    assert (
        credentials.secret("openai") == first
        and not operator.get("/api/models").json()["enabled"]
    )
    initialize()
    assert credentials.secret("openai") == first
    assert operator.put(path, json={"key": second}).is_success
    assert (
        credentials.identity("openai") != old and credentials.secret("openai") == second
    )
    assert not operator.get("/api/models").json()["verified_models"]
    assert operator.delete(path).json()["configured"] is False
    assert credentials.secret("openai") == ""
    for f in [maintenance.snapshot(), *db.DATA_DIR.glob("news.db*")]:
        contents = f.read_bytes()
        assert first.encode() not in contents and second.encode() not in contents


def test_source_priority_and_tombstone(operator, monkeypatch, tmp_path):
    (tmp_path / "private.env").write_text(
        "OPENAI_API_KEY=private-fake-0100\n", encoding="utf-8"
    )
    monkeypatch.setenv("OPENAI_API_KEY", "environment-fake-0200")
    path = "/api/connections/openai"
    assert credentials.secret("openai") == "environment-fake-0200"
    assert operator.get("/api/connections").json()["openai"]["sources"] == [
        "Windows 环境变量",
        "本机私有配置",
    ]
    assert operator.put(path, json={"key": "vault-fake-0300"}).is_success
    assert credentials.secret("openai") == "vault-fake-0300"
    assert operator.delete(path).json()["source"] == "已在本机停用"
    assert not credentials.secret("openai")


def test_unavailable_vault_never_downgrades_to_a_legacy_secret(operator, monkeypatch):
    def locked(service):
        raise OSError("test fixture")

    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-unused-fallback")
    monkeypatch.setattr(windows_vault, "read", locked)
    info = operator.get("/api/connections").json()["openai"]
    assert info["status"] == "error" and not info["configured"]
    assert credentials.secret("openai") == ""


def test_large_or_malformed_credential_input_is_private(operator):
    path = "/api/connections/openai"
    marker = "redaction-check-synthetic"
    for data in ('{"key":"' + marker, '{"key":"' + marker * 420 + '"}'):
        r = operator.put(
            path, content=data, headers={"Content-Type": "application/json"}
        )
        assert r.status_code == 422 and marker not in r.text
    wrong = operator.put(
        "/api/connections/bark",
        json={
            "base_url": "https://api.day.app/" + marker,
            "key": "different-synthetic",
            "confirm_third_party": True,
        },
    )
    assert wrong.status_code == 422 and marker not in wrong.text


@pytest.mark.parametrize(
    "base",
    [
        "http://api.openai.com",
        "https://127.0.0.1",
        "https://example.org/v1?auth=x",
        "https://example.org/fixture-secret",
    ],
)
def test_reject_address_privately(operator, base):
    r = operator.put(
        "/api/connections/openai",
        json={"base_url": base, "key": "fixture-secret", "confirm_third_party": True},
    )
    assert r.status_code == 422 and "fixture-secret" not in r.text
    assert not credentials.secret("openai")


def test_third_party_requires_separate_consent_and_key(operator, monkeypatch):
    async def public(base):
        return ("provider.example.org", "93.184.216.34", 443)

    monkeypatch.setattr(credentials, "public_target", public)
    path = "/api/connections/openai"
    assert operator.put(path, json={"key": "official-fixture-secret"}).is_success
    body = {
        "base_url": "https://provider.example.org/v1",
        "key": "official-fixture-secret",
    }
    assert operator.put(path, json=body).status_code == 409
    assert (
        operator.put(path, json=body | {"confirm_third_party": True}).status_code == 409
    )
    assert operator.put(
        path,
        json=body | {"confirm_third_party": True, "key": "provider-fixture-secret"},
    ).is_success
    assert not operator.get("/api/models").json()["enabled"]


def test_bark_binding_local_test_and_clear(operator, monkeypatch):
    async def public(base):
        return ("api.day.app", "93.184.216.34", 443)

    monkeypatch.setattr(credentials, "public_target", public)
    path = "/api/connections/bark"
    r = operator.put(path, json={"key": "https://api.day.app/fixture-bark-only"})
    assert (
        r.is_success
        and r.json()["base_url"] == "https://api.day.app"
        and "fixture-bark-only" not in r.text
    )
    assert credentials.secret("bark") == "fixture-bark-only"
    assert operator.post(path + "/test").json()["status"] == "local_checked"
    assert not operator.get("/api/notifications").json()["settings"]["enabled"]
    with db.read() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM notifications").scalar() == 0
    assert operator.delete(path).is_success


def test_operator_boundary_and_cookie_reuse(operator, monkeypatch):
    token = operator.headers["x-newsmaster-token"]
    assert operator.get("/api/connections/session").json()["token"] == token
    for headers in (
        {"Origin": "http://unrelated.example.org"},
        {"Sec-Fetch-Site": "cross-site"},
        {"X-NewsMaster-Token": ""},
    ):
        assert (
            operator.patch(
                "/api/onboarding", headers=headers, json={"step": 2}
            ).status_code
            == 403
        )
    for path in (
        "/api/events/10/merge",
        "/api/events/10/split",
        "/api/event-edits/1/undo",
        "/api/budget/renewal/confirm",
    ):
        assert (
            operator.post(path, headers={"X-NewsMaster-Token": ""}, json={}).status_code
            == 403
        )
    assert (
        operator.get(
            "/api/connections/session",
            headers={"Origin": "http://unrelated.example.org"},
        ).status_code
        == 403
    )
    assert (
        operator.get(
            "/api/connections", headers={"Host": "external.example.org"}
        ).status_code
        == 400
    )
    monkeypatch.setattr(local_session, "belongs_to_operator", lambda p, s: False)
    assert operator.get("/api/connections/session").status_code == 403


def test_peer_identity_fails_closed():
    assert not local_session.belongs_to_operator(
        SimpleNamespace(host="testclient", port=1), ("127.0.0.1", 8765)
    )
    assert not local_session.belongs_to_operator(None, ("127.0.0.1", 8765))


def test_onboarding_resume_and_no_paid_side_effect(operator):
    assert operator.patch(
        "/api/onboarding", json={"step": 7, "dismissed": True}
    ).is_success
    initialize()
    assert operator.get("/api/onboarding").json() == {
        "step": 7,
        "completed": False,
        "dismissed": True,
    }
    assert (
        operator.patch("/api/onboarding", json={"completed": True}).json()["step"] == 7
    )
    assert operator.patch("/api/onboarding", json={"step": 11}).status_code == 422
    assert not operator.get("/api/models").json()["enabled"]
    assert not operator.get("/api/analysis/backfills").json()["items"]


def test_provenance_survives_restart_and_revision(operator):
    eid = article()
    path = f"/api/analysis-status/{eid}"
    assert operator.get(path).json()["state"] == "no_key"
    operator.put("/api/connections/openai", json={"key": "fixture-status"})
    state = operator.get(path).json()
    assert (state["state"], state["label"]) == ("automatic_paused", "自动付费分析已暂停")
    with db.read() as c:
        rev = c.exec_driver_sql(
            "SELECT revision FROM events WHERE id=?", (eid,)
        ).scalar()
    for reason, label in (
        ("budget", "周期可用预算不足"),
        ("daily_budget", "今日常规预算不足"),
        ("batch_budget", "本批任务预算不足"),
        ("quota_exhausted", "平台报告 API 额度不足"),
        ("daily_limit", "模型每日调用次数已达上限"),
    ):
        first_run.note(eid, rev, {"status": reason})
        result = operator.get(path).json()
        assert (result["state"], result["reason"], result["label"]) == ("budget_paused", reason, label)
    with db.write() as c:
        c.exec_driver_sql(
            """INSERT INTO ai_analyses(work_key,event_id,revision,tier,model,result_json,sources_json,created_at)
        VALUES('only-test',?,?,1,'fixture','{}','[]',?)""",
            (eid, rev, db.now()),
        )
    analyzed = operator.get(path).json()
    assert analyzed["state"] == "legacy"
    assert analyzed["revision"] == rev and analyzed["analysis_id"] > 0
    with db.write() as c:
        c.exec_driver_sql("UPDATE ai_analyses SET provenance='adapter'")
    assert operator.get(path).json()["state"] == "adapter"
    with db.write() as c:
        c.exec_driver_sql("UPDATE events SET revision=revision+1 WHERE id=?", (eid,))
    updated = operator.get(path).json()
    assert updated["revision"] == rev + 1 and updated["analysis_id"] is None
    with db.write() as c:
        job_id = c.exec_driver_sql(
            """INSERT INTO jobs(job_key,kind,payload,status,attempts,due_at,created_at)
            VALUES(?,'event',?,'failed',4,?,?)""",
            (f"event:{eid}:{rev + 1}", f"[{eid},{rev + 1}]", db.now(), db.now()),
        ).lastrowid
    failure = operator.get(path).json()
    assert failure["state"] == "failed" and failure["job_id"] == job_id


def test_recent_task_limit_keeps_older_history(operator):
    with db.write() as c:
        for number in range(5):
            c.exec_driver_sql(
                """INSERT INTO analysis_batches(token,state,max_micros,notify,created_at,credential_id)
                   VALUES(?,'done',10000,0,?,'fixture')""",
                (f"recent-test-{number}", db.now()),
            )
    path = "/api/analysis/backfills"
    recent = operator.get(path, params={"limit": 3}).json()["items"]
    assert [batch["id"] for batch in recent] == [5, 4, 3]
    assert len(operator.get(path).json()["items"]) == 5


def test_real_sampler_persists_initial_and_incomplete_reports(operator):
    sampler = observations.Sampler()
    sampler.take()
    sampler.close()
    for hours in observations.WINDOWS:
        report = operator.get("/api/observations", params={"hours": hours}).json()
        assert report["status"] == "collecting" and report["observed_hours"] == 0
        assert report["sample_count"] == 1 and report["summary"]["rss_mib"] > 0
        assert report["summary"]["ai_success_pct"] is None
        assert operator.get(
            "/api/observations/history", params={"hours": hours}
        ).json()["items"]
    assert operator.get("/api/observations?hours=3").status_code == 422


def test_observation_window_does_not_bridge_downtime(operator):
    end = datetime(2026, 10, 20, tzinfo=timezone.utc)
    start = end - timedelta(hours=24)
    records = [
        ((start + timedelta(minutes=i)).isoformat(timespec="seconds"), "a")
        for i in range(0, 1441, 5)
    ]
    with db.write() as c:
        c.exec_driver_sql(
            """INSERT INTO observation_samples(at,run,rss,cpu,db_bytes,queue_depth,counts)
         VALUES(?,?,10,0,1,0,'{}')""",
            records,
        )
    assert observations.report(24, end)["status"] == "complete"
    with db.write() as c:
        c.exec_driver_sql(
            "DELETE FROM observation_samples WHERE at>? AND at<?",
            (records[10][0], records[15][0]),
        )
    report = observations.report(24, end)
    assert report["status"] == "gaps" and report["observed_hours"] < 24
    assert observations.report(72, end)["status"] == "collecting"


def test_same_supervisor_child_restart_is_counted(operator, monkeypatch):
    monkeypatch.setenv("NEWSMASTER_INSTANCE", "isolated-control-test")
    run = observations.start()
    observations.stop(run)
    observations.start()
    summary = observations.report(24)["summary"]
    assert summary["restarts"] == 1 and summary["recoveries"] == 1


def test_restore_keeps_lifetime_acceptance_spend_and_requires_new_balance(operator):
    from backend.app import intelligence_store

    operator.put("/api/connections/openai", json={"key": "only-isolated-restore"})
    checked = operator.put("/api/budget", json={"manual_remaining_usd": 100})
    assert checked.is_success and checked.json()["account_confirmed"]
    older = maintenance.snapshot()
    with db.write() as conn:
        conn.exec_driver_sql(
            """INSERT INTO api_usage
            (work_key,model,tier,job_kind,created_at,status,estimated_micros,actual_micros)
            VALUES('restore-a','test-only',1,'test',?,'success',650000,600000),
            ('restore-b','test-only',1,'test',?,'uncertain',100000,NULL)""",
            (db.now(), db.now()),
        )
    maintenance.restore(older)
    budget = operator.get("/api/budget").json()
    assert not budget["account_confirmed"] and budget["available_usd"] == 0
    with db.read() as conn:
        assert intelligence_store.test_usage(conn) == 700000
        assert conn.exec_driver_sql("SELECT count(*) FROM api_usage").scalar() == 0
    maintenance.restore(older)
    with db.read() as conn:
        assert intelligence_store.test_usage(conn) == 700000
