"""Editorial changes, provenance and observation use isolated archives and normal read/write APIs."""

import asyncio
import json
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.app import db, news, news_collect, news_quality, news_store, intelligence, workspace
from backend.app.news_net import Download


@pytest.fixture
def reader(tmp_path):
    prior = db.DATA_DIR
    db.configure(tmp_path)
    workspace.init()
    news.init()
    intelligence.init()
    app = FastAPI()
    app.include_router(news.router, prefix="/api")
    with TestClient(app) as api:
        yield api
    db.engine.dispose()
    db.engine = None
    db.DATA_DIR = prior


def article(title, slug, source=2, **overrides):
    with db.write() as conn:
        return news_store.ingest(
            conn,
            db.one(conn, "SELECT * FROM sources WHERE id=?", (source,)),
            dict(
                title=title,
                url="https://example.org/" + slug,
                summary="",
                published_at=db.now(),
                updated_at=None,
                author="",
                content="",
                **overrides,
            ),
        )[1]


def test_merge_preserves_prior_links_history_user_state_and_undo(reader):
    from backend.app import first_run

    first_run.init()
    a = article("Monetary policy decision", "policy")
    b = article("Interest rate update", "decision", 3)
    news.feedback(b, news.Feedback(action="save"))
    news.feedback(b, news.Feedback(action="tags", tags=["研究"]))
    with db.write() as c:
        c.exec_driver_sql("INSERT INTO analysis_decisions VALUES(?,1,'daily_budget',?)", (b, db.now()))
        rule = c.exec_driver_sql("""INSERT INTO tracking_rules(name,keywords,sources,interval_minutes,min_score,notify,enabled)
            VALUES('业务回归','[]','[]',15,0,0,1)""").lastrowid
        c.exec_driver_sql("INSERT INTO tracking_matches VALUES(?,?,1,?,'done')", (rule, b, db.now()))
        src_id = c.exec_driver_sql("SELECT id FROM articles WHERE event_id=?", (b,)).scalar()
    response = reader.post(f"/api/events/{a}/merge", json={"other_id": b, "reason": "同一场利率决议"})
    assert response.status_code == 200, response.text
    edit = response.json()["edit_id"]
    merged = reader.get(f"/api/events/{b}").json()
    assert merged["id"] == a and merged["saved"] and merged["tags"] == ["研究"]
    assert len(merged["timeline"]) == 2 and merged["editorial_history"][0]["reason"] == "同一场利率决议"
    assert reader.get(f"/api/articles/{src_id}/event").json() == {"event_id": a}
    with db.read() as c:
        assert (
            c.exec_driver_sql(
                """SELECT t.article_id FROM tracking_matches m JOIN event_timeline t ON
            t.event_id=m.event_id AND t.revision=m.revision WHERE m.rule_id=?""",
                (rule,),
            ).scalar()
            == src_id
        )
    # A later read alone is safe to carry through the undo.
    news.feedback(a, news.Feedback(action="read"))
    assert article("Separate development", "separate") > b
    assert reader.post(f"/api/event-edits/{edit}/undo", json={"reason": "重新核对来源"}).is_success
    assert not news.detail(a)["saved"] and news.detail(b)["saved"]
    assert news.detail(b)["revision"] == 1 and news.detail(a)["read_at"]
    with db.read() as c:
        assert (
            c.exec_driver_sql(
                "SELECT state FROM analysis_decisions WHERE event_id=? AND revision=1", (b,)
            ).scalar()
            == "daily_budget"
        )
    assert reader.get(f"/api/articles/{src_id}/event").json() == {"event_id": b}
    assert reader.post(f"/api/event-edits/{edit}/undo", json={"reason": "幂等重试"}).is_success


def test_split_keeps_frozen_digest_then_blocks_overwriting_changed_state(reader):
    a = article("OpenAI launches GPT-8.2 model", "a")
    assert article("OpenAI 发布 GPT-8.2 模型", "b", 3) == a
    from backend.app import briefings

    d = briefings.generate("morning", manual=True)
    frozen = briefings.detail(d)["items"]
    selected = news.detail(a)["articles"][0]["id"]
    r = reader.post(f"/api/events/{a}/split", json={"article_ids": [selected], "reason": "拆出独立公告"})
    assert r.is_success, r.text
    new = r.json()["other_id"]
    edit = r.json()["edit_id"]
    assert len(news.detail(a)["articles"]) == len(news.detail(new)["articles"]) == 1
    assert reader.get(f"/api/articles/{selected}/event").json()["event_id"] == new
    assert briefings.detail(d)["items"] == frozen
    news.feedback(new, news.Feedback(action="tags", tags=["后续手动更新"]))
    assert reader.post(f"/api/event-edits/{edit}/undo", json={"reason": "避免冲掉新状态"}).status_code == 409
    assert news.detail(new)["tags"] == ["后续手动更新"]
    with db.read() as c:
        assert not list(c.exec_driver_sql("PRAGMA foreign_key_check"))


def test_reject_all_articles_or_running_jobs_and_no_partial_writes(reader):
    a = article("Storm closes regional roads", "storm")
    aid = news.detail(a)["articles"][0]["id"]
    assert (
        reader.post(f"/api/events/{a}/split", json={"article_ids": [aid], "reason": "全部"}).status_code
        == 422
    )
    b = article("Rail services resume", "rail")
    with db.write() as c:
        workspace.enqueue(c, "active:article", "analysis_only", [b])
    assert (
        reader.post(f"/api/events/{a}/merge", json={"other_id": b, "reason": "等待任务"}).status_code == 409
    )
    with db.read() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM news_event_edits").scalar() == 0
        assert c.exec_driver_sql("SELECT count(*) FROM events").scalar() == 2


def test_observation_counts_real_attempts_once_and_exposes_unknowns(reader, monkeypatch):
    replies = iter(
        [
            Download(
                200,
                {},
                b"<rss version='2.0'><channel><item><title>Observed headline</title><link>https://example.org/x</link></item></channel></rss>",
                "https://example.org/rss",
            ),
            Download(304, {}, b"", "https://example.org/rss"),
            Download(429, {"retry-after": "3600"}, b"", "https://example.org/rss"),
        ]
    )

    async def fake(*unused):
        return next(replies)

    monkeypatch.setattr(news_collect, "download", fake)
    assert [asyncio.run(news_collect.collect(2, True))["status"] for _ in range(4)] == [
        "ok",
        "unchanged",
        "failed",
        "backoff",
    ]
    rows = {s["id"]: s for s in reader.get("/api/sources/quality?days=1").json()["items"]}
    assert rows[2]["attempts"] == 3 and rows[2]["success_rate"] == pytest.approx(2 / 3)
    assert rows[2]["articles"] == 1 and rows[2]["latest_published_at"] is None
    assert rows[1]["attempts"] == 0 and rows[1]["success_rate"] is None


def test_archive_only_preference_explicit_archive_and_major_public_events(reader):
    minor = article("General market commentary", "ordinary", 10)
    major = article("Fed cuts rates by 25 basis points", "major", 10)
    with db.write() as c:
        c.exec_driver_sql(
            "INSERT OR REPLACE INTO app_settings VALUES('channel_weights',?)",
            (json.dumps({"全球财经": 0}, ensure_ascii=False),),
        )
    assert minor not in [e["id"] for e in news.list_events()["items"]]
    assert major in [e["id"] for e in news.list_events()["items"]]
    assert minor in [e["id"] for e in news.list_events(scope="archive")["items"]]
    assert news.list_events(q="commentary")["items"][0]["id"] == minor


def test_evidence_sources_and_three_times(reader):
    eid = article("Codex · 1.2.3", "release", 21, occurred_at="2026-01-01T00:00:00+00:00")
    item = news.detail(eid)["articles"][0]
    assert (
        item["evidence_type"] == "官方确认"
        and item["announced_at"] == item["published_at"]
        and item["occurred_at"] != item["published_at"]
    )
    assert news_quality.evidence("community", "I tested an image model")[0] == "用户实际体验"
    assert news_quality.evidence("media", "We benchmarked three new models")[0] == "独立评测"
    assert news_quality.evidence("official", "Rumored price change")[0] == "未经证实"


def test_pending_paused_history_member_prevents_regrouping(reader):
    a = article("First history member", "history-1")
    b = article("Other history member", "history-2", 3)
    with db.write() as c:
        ident = c.exec_driver_sql(
            "INSERT INTO analysis_batches(token,state,max_micros,notify,created_at,credential_id) "
            "VALUES('test','paused',0,0,?,'')",
            (db.now(),),
        ).lastrowid
        c.exec_driver_sql("INSERT INTO analysis_members VALUES(?,?,1,'pending')", (ident, b))
    assert (
        reader.post(f"/api/events/{a}/merge", json={"other_id": b, "reason": "核对两组报道"}).status_code
        == 409
    )


def test_bilingual_glosses_and_action_conflicts():
    from backend.app import news_lexical

    left = news_lexical.signature("Parliament approves airport railway construction proposal", "")
    right = news_lexical.signature("议会批准机场铁路建设提案", "")
    assert news_lexical.agreement(left, right) > 0
    veto = news_lexical.signature("Parliament rejects airport railway construction proposal", "")
    assert news_lexical.agreement(left, veto) == 0


def home_event(name, published, score, *, updated=None, precision="instant", reasons=None, feedback=""):
    with db.write() as c:
        return c.exec_driver_sql(
            """INSERT INTO events(title,summary,channel,region,topic,score,confidence,score_reasons,
            entities,features,created_at,updated_at,published_at,published_precision,source_name,origin_url,feedback)
            VALUES(?,'','全球要闻','','',?,'媒体报道',?,'[]','{}',?,?,?,?, '测试通讯社',?,?)""",
            (
                name,
                score,
                json.dumps(reasons or {}, ensure_ascii=False),
                db.now(),
                updated or published or db.now(),
                published,
                precision,
                "https://example.org/" + name,
                feedback,
            ),
        ).lastrowid


def test_home_focus_uses_beijing_publication_date_and_editorial_importance(reader, monkeypatch):
    monkeypatch.setattr(db, "now", lambda: "2026-12-03T04:00:00+00:00")
    # Different published scores can include different amounts for age and interests.
    winner = home_event("earlier", "2026-12-02T16:00:00+00:00", 77, reasons={"时效": 5}, feedback="dislike")
    home_event("later-liked", db.now(), 98, reasons={"时效": 20, "兴趣": 12}, feedback="like")
    home_event("yesterday-updated", "2026-12-02T15:59:59+00:00", 99, updated=db.now())
    home_event("undated", None, 100)
    home_event("future", "2026-12-03T04:00:01+00:00", 100)
    home_event("tomorrow", "2026-12-03T16:00:00+00:00", 100)
    response = reader.get("/api/home-news")
    assert response.is_success, response.text
    result = response.json()
    assert result["date"] == "2026-12-03" and result["focus"]["id"] == winner
    assert result["focus"]["score"] == 72
    assert "时效" not in result["focus"]["score_reasons"]
    assert result["highlights_period"] == "24h" and winner not in [r["id"] for r in result["highlights"]]


def test_home_focus_day_precision_and_deterministic_ties(reader, monkeypatch):
    # Sources that give a calendar date may store its UTC or Beijing midnight.
    monkeypatch.setattr(db, "now", lambda: "2026-12-02T17:00:00+00:00")
    home_event("china-date", "2026-12-02T16:00:00+00:00", 70, precision="day")
    same_day = home_event("utc-date", "2026-12-03T00:00:00+00:00", 70, precision="day")
    assert reader.get("/api/home-news").json()["focus"]["id"] == same_day
    exact = home_event("time-known", db.now(), 70)
    assert reader.get("/api/home-news").json()["focus"]["id"] == exact


def test_home_shortlists_before_sorting_and_keeps_publication_sort_separate(reader, monkeypatch):
    monkeypatch.setattr(db, "now", lambda: "2026-12-03T04:00:00+00:00")
    winner = home_event("top", db.now(), 96)
    updated = "2026-12-03T03:30:00+00:00"
    best = home_event("oldest-best", "2026-12-02T18:00:00+00:00", 80, updated=updated)
    middle = home_event("middle", "2026-12-02T20:00:00+00:00", 70, updated=updated)
    tied1 = home_event("tie-1", "2026-12-03T01:00:00+00:00", 60, updated=updated)
    tied2 = home_event("tie-2", "2026-12-03T01:00:00+00:00", 55, updated=updated)
    undated = home_event("collection-date", None, 76, updated="2026-12-03T00:30:00+00:00")
    latest = home_event("latest-low", "2026-12-03T03:45:00+00:00", 20, updated=updated)
    home = reader.get("/api/home-news").json()
    assert home["focus"]["id"] == winner
    assert [r["id"] for r in home["highlights"]] == [tied2, tied1, undated, middle, best]
    assert reader.get("/api/events?sort=published&limit=1&page=2").json()["items"][0]["id"] == latest
    published = reader.get("/api/events?sort=published").json()["items"]
    assert [r["id"] for r in published] == [winner, latest, tied2, tied1, undated, middle, best]
    assert reader.get("/api/events?sort=recent").json()["items"][-1]["id"] == undated


def test_home_empty_today_keeps_historical_highlights(reader, monkeypatch):
    monkeypatch.setattr(db, "now", lambda: "2026-12-03T04:00:00+00:00")
    assert reader.get("/api/home-news").json()["focus"] is None
    old = home_event("previous", "2026-11-20T00:00:00+00:00", 96)
    home = reader.get("/api/home-news").json()
    assert home["focus"] is None and home["highlights_period"] == "archive"
    assert [e["id"] for e in home["highlights"]] == [old]


def test_home_focus_only_calibrates_from_current_attributed_analysis(reader, monkeypatch):
    monkeypatch.setattr(db, "now", lambda: "2026-12-03T04:00:00+00:00")
    trusted = home_event("trusted", db.now(), 64)
    simulated = home_event("simulated", db.now(), 68)
    outdated = home_event("prior-revision", db.now(), 68)
    with db.write() as c:
        result = json.dumps({"importance": 100, "claims": [{"kind": "reported", "source_ids": [1]}]})
        for eid, rev, source in [
            (trusted, 1, "openai"),
            (simulated, 1, "simulated"),
            (outdated, 2, "openai"),
        ]:
            c.exec_driver_sql(
                """INSERT INTO ai_analyses(work_key,event_id,revision,tier,model,result_json,sources_json,
                created_at,provenance) VALUES(?,?,?,1,'fixture',?,'[]',?,?)""",
                (str(eid), eid, rev, result, db.now(), source),
            )
    focus = reader.get("/api/home-news").json()["focus"]
    assert focus["id"] == trusted and focus["score"] == 69
