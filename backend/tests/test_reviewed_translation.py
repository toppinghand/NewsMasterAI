"""原文核译独立于模型成功记录，所有材料、账本和读取接口均在隔离库验证。"""

from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException
import pytest

from backend.app import db, first_run, news_store, reviewed_translation as rt
from backend.tests import test_production_news as f

reader = f.reader


@pytest.fixture
def member(reader):
    first_run.init()
    title = "City council approves the new transit schedule"
    excerpt = "The new timetable starts on Monday."
    with db.write() as c:
        _, event_id = news_store.ingest(
            c,
            db.one(c, "SELECT * FROM sources WHERE id=2"),
            dict(
                title=title,
                url="https://example.org/schedule",
                summary=excerpt,
                published_at=db.now(),
                updated_at=None,
                author="",
                content="",
            ),
        )
        article_id = c.exec_driver_sql(
            "SELECT id FROM articles WHERE event_id=?", (event_id,)
        ).scalar_one()
        batch_id = c.exec_driver_sql(
            """INSERT INTO analysis_batches(token,state,max_micros,notify,created_at,credential_id,recovery_day)
            VALUES('review-test','done',1000,0,?,'fixture',date('now','+8 hours'))""",
            (db.now(),),
        ).lastrowid
        c.exec_driver_sql(
            "INSERT INTO analysis_members VALUES(?,?,1,'failed')", (batch_id, event_id)
        )
        c.exec_driver_sql(
            """INSERT INTO api_usage(work_key,model,tier,job_kind,event_id,created_at,finished_at,status,
                estimated_micros,actual_micros,error,batch_id) VALUES(?,'fixture',1,'event',?,?,?,'invalid',900,200,?,?)""",
            (
                f"event:{event_id}:1",
                event_id,
                db.now(),
                db.now(),
                "未知或无效来源",
                batch_id,
            ),
        )
    return dict(
        batch_id=batch_id,
        event_id=event_id,
        revision=1,
        article_id=article_id,
        source_fingerprint=rt.fingerprint(title, excerpt),
        title_zh="市议会批准公交新时刻表",
        summary_zh="新时刻表将从周一开始实施。",
    )


def test_idempotent_review_renders_in_reader_search_and_home_without_changing_model_outcome(
    reader, member
):
    eid = member["event_id"]
    evidence = rt.material(member["batch_id"], eid, 1, member["article_id"])
    assert evidence["source_fingerprint"] == member["source_fingerprint"]
    with db.read() as c:
        books = tuple(c.exec_driver_sql("SELECT * FROM api_usage").one())
        raw = tuple(c.exec_driver_sql("SELECT * FROM articles").one())
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(lambda _: rt.save(**member), [1, 2])
    assert a == b
    with pytest.raises(HTTPException, match="内容不同"):
        rt.save(**{**member, "title_zh": "经过修改的标题"})
    for event in (
        reader.get(f"/api/events/{eid}").json(),
        reader.get("/api/events").json()["items"][0],
        reader.get("/api/events?q=公交新时刻表").json()["items"][0],
        reader.get("/api/home-news").json()["focus"],
    ):
        assert (
            event["translation_source"] == "reviewed_source"
            and event["translation_label"] == "原文核译"
        )
        assert (event["title_zh"], event["summary_zh"]) == (
            member["title_zh"],
            member["summary_zh"],
        )
        assert (
            event["title"] == evidence["title"]
            and event["summary"] == evidence["excerpt"]
        )
        assert event["translation_source_url"] == evidence["url"]
        assert event["translation_article_id"] == member["article_id"]
    assert first_run.analysis_status(eid)["state"] == "failed"
    with db.read() as c:
        assert tuple(c.exec_driver_sql("SELECT * FROM api_usage").one()) == books
        assert tuple(c.exec_driver_sql("SELECT * FROM articles").one()) == raw
        assert (
            c.exec_driver_sql("SELECT count(*) FROM reviewed_translations").scalar()
            == 1
        )
        assert all(
            c.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar() == 0
            for table in ("ai_analyses", "jobs", "notifications")
        )


def test_rejects_wrong_revision_article_fingerprint_and_unsettled_or_unbound_usage(
    reader, member
):
    other = f.article("Independent trade summit opens", "summit")
    with db.read() as c:
        other_article = c.exec_driver_sql(
            "SELECT id FROM articles WHERE event_id=?", (other,)
        ).scalar_one()
    for changes in (
        {"revision": 2},
        {"article_id": other_article},
        {"source_fingerprint": "0" * 64},
        {"batch_id": 99999},
        {"title_zh": "English draft"},
    ):
        with pytest.raises(HTTPException):
            rt.save(**(member | changes))
    with db.write() as c:
        c.exec_driver_sql("UPDATE api_usage SET status='uncertain',actual_micros=NULL")
    with pytest.raises(HTTPException):
        rt.save(**member)
    with db.write() as c:
        c.exec_driver_sql("UPDATE api_usage SET status='invalid',actual_micros=200")
        c.exec_driver_sql("UPDATE analysis_batches SET recovery_day=NULL")
    with pytest.raises(HTTPException):
        rt.save(**member)
    with db.read() as c:
        assert not c.exec_driver_sql("SELECT 1 FROM reviewed_translations").first()


def test_source_changes_revision_and_later_success_take_precedence(reader, member):
    eid = member["event_id"]
    rt.save(**member)
    with db.write() as c:
        c.exec_driver_sql(
            "UPDATE articles SET summary=summary||' Correction.' WHERE id=?",
            (member["article_id"],),
        )
    assert "translation_source" not in reader.get(f"/api/events/{eid}").json()
    assert reader.get("/api/events?q=公交新时刻表").json()["total"] == 0
    with pytest.raises(HTTPException, match="重新核对"):
        rt.save(**member)
    with db.write() as c:
        c.exec_driver_sql(
            "UPDATE articles SET summary='The new timetable starts on Monday.'"
        )
        c.exec_driver_sql("UPDATE events SET revision=2 WHERE id=?", (eid,))
    assert "title_zh" not in reader.get(f"/api/events/{eid}").json()
    with db.write() as c:
        c.exec_driver_sql("UPDATE events SET revision=1 WHERE id=?", (eid,))
        c.exec_driver_sql(
            """INSERT INTO ai_analyses(work_key,event_id,revision,tier,model,result_json,sources_json,created_at,provenance)
               VALUES(?,?,1,1,'fixture','{"title_zh":"模型译文","summary_zh":"模型摘要"}','[]',?,'compatible')""",
            (f"event:{eid}:1", eid, db.now()),
        )
    result = reader.get(f"/api/events/{eid}").json()
    assert result["title_zh"] == "模型译文" and "translation_source" not in result
    assert reader.get("/api/events?q=公交新时刻表").json()["total"] == 0
    assert first_run.analysis_status(eid)["state"] == "complete"
    with pytest.raises(HTTPException):
        rt.save(**member)
