"""Independent tests for archive revisions, AI topic routing and rolling search windows."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app import db, news, news_collect, news_parse, news_store, workspace
from backend.app.news_language import classify
from backend.app.news_net import Download


@pytest.fixture
def archive(tmp_path):
    previous = db.DATA_DIR
    db.configure(tmp_path)
    workspace.init()
    news.init()
    yield
    db.configure(previous)


def record(title, url, text="", published=None, updated=None):
    return dict(
        title=title,
        url="https://example.org/" + url,
        summary=text,
        published_at=published or db.now(),
        updated_at=updated,
        author="",
        content="",
    )


def ingest(article, source_id=15):
    with db.write() as conn:
        source = db.one(conn, "SELECT * FROM sources WHERE id=?", (source_id,))
        return news_store.ingest(conn, source, article)


def test_template_text_does_not_group_distinct_ai_products(archive):
    footer = "Find out what changed in this announcement and read more from our technology coverage of this company."
    _, first = ingest(record("OpenAI launches GPT-8", "first", footer))
    _, other = ingest(record("OpenAI launches Sora 3", "other", footer))
    _, same = ingest(record("OpenAI 发布 GPT-8", "translated", footer), 3)
    assert first != other and first == same
    assert news.detail(first)["independent_count"] == 1


def test_undated_replay_preserves_dated_revision_and_search(archive):
    old = record("Agency issues figures", "item", "Original estimate", "2026-02-01T10:00:00+00:00")
    new = {
        **old,
        "summary": "Revised figures are available for the twelve provinces.",
        "updated_at": "2026-02-02T10:00:00+00:00",
    }
    _, eid = ingest(old)
    ingest(new)
    assert ingest(old) == ("unchanged", eid)
    row = news.detail(eid)["articles"][0]
    assert (row["updated_at"], row["summary"]) == (new["updated_at"], new["summary"])
    assert news.list_events(q="provinces")["total"] == 1
    assert news.list_events(q="estimate")["total"] == 0


@pytest.mark.parametrize(
    ("headline", "topic"),
    [
        ("Google launches Gemini 3.5 Pro", "模型发布"),
        ("Meta releases Llama 5 model", "模型发布"),
        ("xAI cuts Grok API prices", "价格与额度"),
        ("OpenAI doubles usage limits", "价格与额度"),
        ("OpenAI releases GPT-8", "模型发布"),
        ("Qwen Code · v0.29.2", "开发工具"),
    ],
)
def test_ai_topics_in_global_technology(headline, topic):
    assert classify(headline, "", "全球科技") == ("AI人工智能", topic)


def test_same_bank_direction_and_basis_points_across_languages(archive):
    _, eid = ingest(record("Fed cuts rates by 25 bps", "english"), 2)
    assert ingest(record("美联储降息25个基点", "chinese"), 3)[1] == eid
    assert ingest(record("美联储加息25个基点", "other-direction"), 3)[1] != eid
    assert ingest(record("美联储降息50个基点", "other-size"), 3)[1] != eid


def test_non_ai_namesakes_avoid_industry_feed():
    assert classify("Gemini crypto exchange reports new trading volumes", "", "全球财经") == ("全球财经", "")
    assert classify("Gemini crypto exchange reports new trading volumes", "", "全球科技") == ("数字货币", "")
    assert classify("Zoo welcomes a baby llama", "", "全球要闻") == ("全球要闻", "")


@pytest.mark.parametrize(
    ("english", "portuguese", "same"),
    [
        ("Landslides close bridge in Florianópolis", "Deslizamentos em Florianópolis fecharam a ponte", True),
        ("Port reopens in Araucária after earthquake", "Porto em Araucária reabre após terremoto", True),
        ("Floods close airport in São Luís", "Enchentes fecham aeroporto em Sao Luis", True),
        ("Floods close bridge in Recife", "Enchentes em Curitiba fecham ponte", False),
        ("Floods close bridge in Recife", "Ponte em Recife reabre após enchentes", False),
        ("Floods close bridge in Recife", "Deslizamentos em Recife fecham ponte", False),
        ("Floods close bridge in Recife", "Enchentes em Recife fecham aeroporto", False),
        ("Floods close the airport in Manaus", "Enchentes em Manaus não fecham aeroporto", False),
        ("Floods close airport in Manaus", "Enchentes podem fechar aeroporto em Manaus", False),
        ("Floods close airport in Manaus", "Enchentes fecham aeroporto militar em Manaus", False),
        ("Floods close airport in Canada", "Enchentes em Canada fecham aeroporto", False),
    ],
)
def test_disaster_reports_match_only_clear_specific_updates(archive, english, portuguese, same):
    stamp = "2026-10-09T10:30:00+00:00"
    _, left = ingest(record(english, "english", published=stamp), 2)
    _, right = ingest(record(portuguese, "portuguese", published=stamp), 3)
    assert (left == right) is same


def test_disaster_grouping_skips_date_only_stale_and_ambiguous_updates(archive):
    first = "2026-10-09T10:00:00+00:00"
    _, brazil = ingest(record("Brazil floods close bridge in Palmela", "brazil", published=first), 2)
    _, portugal = ingest(record("Portugal floods close bridge in Palmela", "portugal", published=first), 3)
    assert brazil != portugal
    _, ambiguous = ingest(record("Enchentes em Palmela fecham ponte", "ambiguous", published=first), 3)
    assert ambiguous not in (brazil, portugal)
    dated = record("Floods close bridge in Natal", "dated", published=first)
    _, eid = ingest(dated, 2)
    pt = record("Enchentes em Natal fecham ponte", "day", published=first)
    assert ingest({**pt, "published_precision": "day"}, 3)[1] != eid
    assert (
        ingest({**pt, "url": "https://example.org/late", "published_at": "2026-10-10T10:00:01+00:00"}, 3)[1]
        != eid
    )
    assert ingest({**pt, "url": "https://example.org/missing", "published_at": None}, 3)[1] != eid


def test_v2_archive_gets_disruption_key_without_changing_reader_state(archive):
    _, eid = ingest(record("Floods close airport in Campinas", "english"), 2)
    news.feedback(eid, news.Feedback(action="save"))
    with db.write() as conn:
        conn.exec_driver_sql("DELETE FROM event_keys WHERE token LIKE 'd:%'")
        conn.exec_driver_sql("UPDATE events SET features=json_remove(features,'$.disruption')")
        conn.exec_driver_sql("DELETE FROM news_index_meta WHERE version=3")
    news.init()
    assert news.detail(eid)["revision"] == 1 and news.detail(eid)["saved"]
    assert ingest(record("Enchentes em Campinas fecham aeroporto", "portuguese"), 3)[1] == eid


def test_official_api_price_cut_triggers_major_change_score(archive):
    _, eid = ingest(record("xAI cuts Grok API prices", "price"))
    event = news.detail(eid)
    assert event["topic"] == "价格与额度"
    assert event["score"] >= 85 and event["score_reasons"]["重大官方消息"] > 0


def test_topic_migration_preserves_archive_and_reader_state(archive):
    _, eid = ingest(record("Google launches Gemini 3.5 Pro", "release"), 13)
    news.feedback(eid, news.Feedback(action="save"))
    with db.write() as conn:
        conn.exec_driver_sql("DELETE FROM news_index_meta WHERE version=2")
        conn.exec_driver_sql("UPDATE events SET channel='全球科技',topic='' WHERE id=?", (eid,))
    news.init()
    event = news.detail(eid)
    assert (event["channel"], event["topic"], event["revision"]) == ("AI人工智能", "模型发布", 1)
    assert event["saved"] and event["articles"][0]["url"].endswith("/release")
    assert news.list_events(q="Gemini", scope="ai", topic="模型发布")["total"] == 1


def test_search_rolling_window_excludes_old_rows_before_pagination(archive, monkeypatch):
    now = datetime(2026, 10, 2, 10, tzinfo=timezone.utc)
    monkeypatch.setattr(db, "now", lambda: now.isoformat(timespec="seconds"))
    for index, age in enumerate((0, 1, 6, 8, 30, 31)):
        stamp = (now - timedelta(days=age)).isoformat(timespec="seconds")
        ingest(record("OpenAI dossier " + str(index), str(index), published=stamp))
    app = FastAPI()
    app.include_router(news.router, prefix="/api")
    with TestClient(app) as client:
        for days, count in [(1, 2), (7, 3), (30, 5)]:
            response = client.get(
                "/api/events", params=dict(q="OpenAI", days=days, limit=1, page=count, sort="recent")
            )
            assert response.status_code == 200
            assert response.json()["total"] == count
            rows = response.json()["items"]
            assert len(rows) == 1 and rows[0]["title"] == "OpenAI dossier " + str(count - 1)
        assert client.get("/api/events?days=2").status_code == 422
        assert client.get("/api/events?q=OpenAI").json()["total"] == 6


def test_deepseek_individual_entries_preserve_dated_source_anchors():
    html = """<article><h2 id="时间-2026-10-17">时间: 2026-10-17</h2>
    <h3 id="search">开放自研搜索 API</h3><p>公开搜索接口。</p>
    <h3 id="model">DeepSeek 模型更新</h3><p>提供新版本。</p></article>
    <aside><h3 id="ignored">导航标题</h3></aside>"""
    entries = news_parse.parse(
        html.encode(), "deepseek_changes", "https://api-docs.deepseek.com/zh-cn/updates/", "DeepSeek"
    )
    assert [a["url"].split("#")[-1] for a in entries] == ["search", "model"]
    assert entries[1]["summary"] == "提供新版本。"
    assert entries[0]["published_precision"] == "day" and entries[0]["published_at"].startswith(
        "2026-10-16T16:"
    )


def test_xinhua_flash_and_wire_followup_are_one_reporting_agency(archive):
    title = "习近平向韩国当选总统李在明致贺电"
    _, eid = ingest(record(title, "wire", "新华社北京6月4日电 国家主席习近平致电李在明。"), 8)
    _, other = ingest(record(title, "flash", "新华社快讯：" + title + "。"), 8)
    assert eid == other
    assert news.detail(eid)["independent_count"] == 1
    with db.write() as conn:
        conn.exec_driver_sql("UPDATE articles SET agency='人民网' WHERE url='https://example.org/flash'")
        conn.exec_driver_sql(
            "UPDATE events SET independent_count=2,confidence='多来源报道' WHERE id=?", (eid,)
        )
        conn.exec_driver_sql("DELETE FROM news_index_meta WHERE version=2")
    news.init()
    event = news.detail(eid)
    assert event["independent_count"] == 1 and event["confidence"] == "媒体报道"


@pytest.mark.asyncio
async def test_failed_commit_preserves_cursor_and_replays_all_rows(archive, monkeypatch):
    url = "https://example.org/feed"
    rss = b"<rss version='2.0'><channel><title>Source</title><item><title>A</title><link>https://example.org/a</link></item><item><title>B</title><link>https://example.org/b</link></item></channel></rss>"

    async def download(*args, **kwargs):
        return Download(200, {"etag": '"batch"'}, rss, url)

    original = news_collect.ingest

    def failed_ingest(conn, source, article):
        if article["title"] == "B":
            raise OSError("isolated simulated write failure")
        return original(conn, source, article)

    monkeypatch.setattr(news_collect, "download", download)
    monkeypatch.setattr(news_collect, "ingest", failed_ingest)
    failure = await news_collect.collect(2, force=True)
    assert failure["status"] == "failed"
    backoff = await news_collect.collect(2)
    assert backoff["retry_at"] == failure["retry_at"] and backoff["error"] == failure["error"]
    with db.read() as conn:
        assert not conn.exec_driver_sql("SELECT count(*) FROM articles").scalar()
        assert not conn.exec_driver_sql("SELECT etag FROM sources WHERE id=2").scalar()
    monkeypatch.setattr(news_collect, "ingest", original)
    result = await news_collect.collect(2, force=True)
    assert result["added"] == 2
    assert (await news_collect.collect(2, force=True))["added"] == 0
