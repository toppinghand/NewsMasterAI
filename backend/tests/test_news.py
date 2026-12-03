"""使用隔离目录、固定文章和 Mock 网络验证新闻流水线，不把样例写到生产档案。"""

import asyncio
import json

import pytest

from backend.app import db, news, news_collect, news_net, news_parse, news_store, workspace
from backend.app.news_language import feature, similarity
from backend.app.news_net import Download


@pytest.fixture
def archive(tmp_path):
    prior = db.DATA_DIR
    db.configure(tmp_path)
    workspace.init()
    news.init()
    yield
    db.configure(prior)


def story(title, url, summary="", at=None, **extra):
    return {
        "title": title,
        "url": url,
        "summary": summary,
        "published_at": at or db.now(),
        "updated_at": None,
        "content": "",
        "author": "",
        **extra,
    }


def insert(source_id, article):
    with db.write() as conn:
        source = db.one(conn, "SELECT * FROM sources WHERE id=?", (source_id,))
        return news_store.ingest(conn, source, article)[1]


def test_canonical_url():
    u = "https://NEWS.EXAMPLE.COM/item?id=41&utm_source=rss&fbclid=656&v=1#part"
    assert news_net.canonical_url(u) == "https://news.example.com/item?id=41&v=1"


@pytest.mark.parametrize(
    "bad",
    [
        "file:///C:/secret",
        "https://127.0.0.1/a",
        "https://[::ffff:127.0.0.1]/",
        "http://2130706433/",
        "http://[ff02::1]/",
        "https://169.254.169.254/",
        "https://service.local/",
        "http://localhost/",
        "https://good.com@127.0.0.1/",
        "https://example.org:8000/",
        "https://user:password@example.org/",
    ],
)
def test_reject_local_and_credential_urls(bad):
    assert not news_net.valid_url(bad)


def test_dns_all_records_must_be_public(monkeypatch):
    async def check():
        loop = asyncio.get_running_loop()

        async def resolved(*args, **kw):
            return [(2, 1, 6, "", ("8.8.8.8", 443)), (2, 1, 6, "", ("10.0.0.1", 443))]

        monkeypatch.setattr(loop, "getaddrinfo", resolved)
        with pytest.raises(ValueError):
            await news_net.public_target("https://mixed.example.org/")

    asyncio.run(check())


def test_refuses_local_redirect_before_second_request(monkeypatch):
    class Response:
        status_code = 302
        headers = {"location": "http://127.0.0.1/secret"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *unused):
            pass

    calls = []

    class Client:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *unused):
            pass

        def stream(self, *args, **kw):
            calls.append(args[1])
            return Response()

    monkeypatch.setattr(news_net.httpx, "AsyncClient", Client)
    with pytest.raises(ValueError):
        asyncio.run(news_net.download("https://8.8.8.8/"))
    assert len(calls) == 1


@pytest.mark.parametrize(
    "raw", [b"", b"<html>sign in</html>", b"<rss version='2.0'><channel></channel></rss>"]
)
def test_feed_empty_or_changed(raw):
    with pytest.raises(ValueError):
        news_parse.parse(raw, "rss", "https://example.org/feed", "fixture")


def test_atom_time_content_and_html():
    raw = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
      <title>First report</title><link href="https://example.org/story?utm_medium=atom"/>
      <published>2025-01-02T06:00:00+08:00</published><updated>2025-01-02T11:00:00Z</updated>
      <content type="html">&lt;p&gt;Origin here&lt;/p&gt;&lt;script&gt;do evil()&lt;/script&gt;</content>
      </entry></feed>"""
    a = news_parse.parse(raw, "rss", "https://example.org/feed", "fixture")[0]
    assert a["published_at"] == "2025-01-01T22:00:00+00:00"
    assert a["updated_at"] == "2025-01-02T11:00:00+00:00"
    assert a["content"] == "Origin here" and a["url"] == "https://example.org/story"


def test_gdelt_seen_is_not_event_time():
    data = json.dumps(
        {
            "articles": [
                {"title": "Observed report", "url": "https://example.org/a", "seendate": "20260101T000000Z"}
            ]
        }
    ).encode()
    a = news_parse.parse(data, "gdelt", "https://example.org/feed", "fixture")[0]
    assert a["published_at"] is None and a["updated_at"] is None


@pytest.mark.parametrize(
    ("first", "second", "match"),
    [
        ("OpenAI launches GPT-8.2 model", "OpenAI 发布 GPT-8.2 模型", True),
        ("OpenAI launches GPT-8.2 model", "OpenAI 发布 GPT-8.3 模型", False),
        ("OpenAI launches GPT-8.2 model", "OpenAI raises prices for GPT-8.2", False),
        ("Google unveils Gemini 3.2 Pro in India", "谷歌在印度推出 Gemini 3.2 Pro", True),
        ("Google unveils Gemini 3.2 Pro", "Google unveils Gemini 3.2 Flash", False),
        ("Kim Jong Un meets Xi Jinping for talks", "习近平同金正恩会谈", True),
        ("Fed cuts rates by 25 bps at policy meeting", "Fed raises rates by 25 bps at policy meeting", False),
        (
            "Mars rover sends first image from ancient river basin",
            "First image from ancient river basin sent by Mars rover",
            True,
        ),
        (
            "Oil export prices rise as spring trade negotiations open",
            "OpenAI publishes new evaluation for language models",
            False,
        ),
        (
            "European parliament approves historic air pollution climate treaty",
            "European parliament approves historic air pollution climate treaty",
            True,
        ),
    ],
)
def test_labelled_headline_pairs(first, second, match):
    assert bool(similarity(feature(first), feature(second))) == match


def test_crosslanguage_revision_syndication_and_replay(archive):
    long_summary = "Reuters — Researchers released a reproducible benchmark protocol with public results and source code for external verification."
    a = story("OpenAI launches GPT-8.2 model", "https://example.org/1", long_summary, author="Reuters")
    eid = insert(2, a)
    b = story("OpenAI 发布 GPT-8.2 模型", "https://another.example.org/2", long_summary, author="Reuters")
    assert insert(3, b) == eid
    assert insert(3, b) == eid
    e = news.detail(eid)
    assert (
        e["revision"] == 1
        and e["source_count"] == 2
        and e["independent_count"] == 1
        and e["occurred_at"] is None
    )
    a["summary"] += (
        " Later, 25 university labs independently published new measurements and feedback on their trial results."
    )
    a["updated_at"] = db.now()
    assert insert(2, a) == eid
    assert news.detail(eid)["revision"] == 2
    assert len(news.detail(eid)["timeline"]) == 2


def test_templated_paid_teaser_separate(archive):
    teaser = (
        "会员专享内容，订阅后即可阅读全文并享受编辑精心挑选的内容。要继续阅读，请在发布者官网获取会员权益。"
        * 3
    )
    e1 = insert(14, story("在雨天记录城市里的树木", "https://example.org/a", teaser))
    e2 = insert(14, story("更方便的软件解压工具", "https://example.org/b", teaser))
    assert e1 != e2


def test_git_commit_shas_dont_merge(archive):
    a = story(
        "DeepSeek · Update README.md",
        "https://github.com/deepseek-ai/example/commit/0123456789",
        "Update README",
    )
    b = {**a, "url": a["url"][:-1] + "a"}
    assert insert(22, a) != insert(22, b)


def test_distinct_interview_target(archive):
    e = insert(11, story("Piero Cipollone: Interview with The Banker", "https://example.org/b"))
    assert insert(11, story("Piero Cipollone: Interview with The Asian Banker", "https://example.org/a")) != e


def test_dates_stale_and_rumor(archive):
    a = story(
        "Community rumor about model pricing",
        "https://example.org/r",
        "Speculation",
        at="2020-04-01T00:00:00+00:00",
    )
    eid = insert(27, a)
    e = news.detail(eid)
    assert e["confidence"] == "未经证实" and e["independent_count"] == 0 and e["score_reasons"]["时效"] == 0
    assert e["articles"][0]["collected_at"] > e["updated_at"] and e["occurred_at"] is None


def test_read_save_tag_search_weights_and_blocked(archive):
    eid = insert(
        13,
        story(
            "GPU pipeline capacity update",
            "https://example.org/tech",
            "Read the full accelerator code. 异构计算",
        ),
    )
    news.feedback(eid, news.Feedback(action="save"))
    news.feedback(eid, news.Feedback(action="read"))
    news.feedback(eid, news.Feedback(action="tags", tags=["研究入口", "研究入口"]))
    assert news.list_events(q="异构", saved=True, scope="history", tag="研究入口")["items"][0]["id"] == eid
    assert news.list_events(q="accelerator")["total"] == 1
    old = news.detail(eid)["score"]
    with db.write() as c:
        c.exec_driver_sql(
            "INSERT OR REPLACE INTO app_settings VALUES(?,?)", ("channel_weights", '{"全球科技":2}')
        )
        c.exec_driver_sql("INSERT OR REPLACE INTO app_settings VALUES(?,?)", ("blocked_topics", '["GPU"]'))
    assert news.list_events()["total"] == 0 and news.list_events(saved=True)["total"] == 1
    assert news.detail(eid)["score"] > old
    for bad in ('" OR 1=1 --', "NEAR(example*)", "*"):
        news.list_events(q=bad)


def test_stale_versions_not_restored(archive):
    a = story(
        "Published event", "https://example.org/item", "Old wording", updated_at="2025-10-01T00:00:00+00:00"
    )
    i = insert(1, a)
    a["summary"] = (
        "New measurements reach 200 units in each of the 12 new provinces across the southern half."
    )
    a["updated_at"] = "2026-10-01T00:00:00+00:00"
    insert(1, a)
    insert(1, {**a, "summary": "Old snapshot", "updated_at": "2025-09-01T00:00:00+00:00"})
    assert news.detail(i)["articles"][0]["summary"] == a["summary"]


def test_fetch_429_recovery_empty_and_replay(archive, monkeypatch):
    async def limited(*args):
        return Download(429, {"retry-after": "900"}, b"", "https://example.org/rss")

    monkeypatch.setattr(news_collect, "download", limited)
    first = asyncio.run(news.collect(1))
    assert first["status"] == "failed" and first["error"] == "HTTP 429"
    assert asyncio.run(news.collect(1, force=True))["status"] == "backoff"
    # Continue at the real retry deadline rather than bypassing the stored upstream hold.
    monkeypatch.setattr(db, "now", lambda: first["retry_at"])

    async def broken(*args):
        raise TimeoutError()

    monkeypatch.setattr(news_collect, "download", broken)
    assert asyncio.run(news.collect(1, force=True))["status"] == "failed"
    raw = b"""<rss version="2.0"><channel><title>test</title><item><title>A genuine item in fixture</title>
      <link>https://example.org/story</link><pubDate>Mon, 02 Mar 2026 11:00:00 GMT</pubDate></item></channel></rss>"""

    async def okay(*args):
        return Download(200, {"etag": "test"}, raw, "https://example.org/rss")

    monkeypatch.setattr(news_collect, "download", okay)
    assert asyncio.run(news.collect(1, force=True))["added"] == 1

    async def same(url, headers):
        assert headers["If-None-Match"] == "test"
        return Download(304, {}, b"", url)

    monkeypatch.setattr(news_collect, "download", same)
    assert asyncio.run(news.collect(1, force=True))["status"] == "unchanged"
    assert len(news.detail(1)["timeline"]) == 1


def test_single_lease_and_restart_expiry(archive, monkeypatch):
    async def check():
        enter = asyncio.Event()
        finish = asyncio.Event()

        async def slow(url, headers):
            enter.set()
            await finish.wait()
            return Download(304, {}, b"", url)

        monkeypatch.setattr(news_collect, "download", slow)
        task = asyncio.create_task(news.collect(2))
        await enter.wait()
        assert (await news.collect(2, force=True))["status"] == "busy"
        finish.set()
        await task

    asyncio.run(check())
    with db.write() as c:
        c.exec_driver_sql(
            "UPDATE sources SET next_fetch='',lease_until='2001-01-01T00:00:00+00:00' WHERE id=2"
        )
    assert 2 in news.due_sources()


def test_parser_accepts_only_byte_stream(monkeypatch):
    original = news_parse.feedparser.parse

    def controlled(stream):
        assert hasattr(stream, "read")
        return original(stream)

    monkeypatch.setattr(news_parse.feedparser, "parse", controlled)
    with pytest.raises(ValueError):
        news_parse.parse(b"not an RSS feed", "rss", "https://example.org/feed", "fixture")


def test_explicit_event_module_time_is_separate(archive):
    raw = b"""<rss version="2.0" xmlns:ev="http://purl.org/rss/1.0/modules/event/"><channel><item>
    <title>Conference proceedings</title><link>https://example.org/proceedings</link>
    <pubDate>Wed, 18 Nov 2026 11:10:00 GMT</pubDate><ev:startdate>2026-11-16T09:00:00+08:00</ev:startdate>
    </item></channel></rss>"""
    a = news_parse.parse(raw, "rss", "https://example.org/feed", "fixture")[0]
    assert a["updated_at"] is None
    assert a["occurred_at"] == "2026-11-16T01:00:00+00:00"
    eid = insert(1, a)
    assert news.detail(eid)["occurred_at"] != news.detail(eid)["published_at"]


def test_same_link_carries_separate_feed_provenance(archive):
    a = story("Coincident source URL", "https://example.org/canonical", "Public record")
    n = insert(1, a)
    assert insert(2, a) == n
    e = news.detail(n)
    assert e["revision"] == 1 and len(e["articles"]) == 1
    assert len(e["articles"][0]["observed_via"]) == 2


def test_current_revision_verified_ai_adjustment(archive):
    from backend.app import intelligence_store as ledger

    ledger.init()
    eid = insert(
        1, story("Tokyo cabinet approves new research funding", "https://example.org/report", "Public record")
    )
    before = news.detail(eid)
    payload = {
        "title_zh": "测试中文标题",
        "summary_zh": "测试摘要",
        "importance": 95,
        "claims": [
            {"kind": "reported", "text": "有来源报道", "source_ids": [1], "evidence": ["Public record"]}
        ],
    }
    with db.write() as c:
        c.exec_driver_sql(
            """INSERT INTO ai_analyses(work_key,event_id,revision,tier,model,result_json,sources_json,created_at)
            VALUES('fixture',?,1,1,'fixture',?,'[]',?)""",
            (eid, json.dumps(payload), db.now()),
        )
    updated = news.detail(eid)
    assert updated["title_zh"] == payload["title_zh"] and updated["score"] > before["score"]
    assert updated["score_reasons"]["AI 重要性校准"] > 0
    with db.write() as c:
        c.exec_driver_sql("UPDATE events SET revision=2 WHERE id=?", (eid,))
    assert news.detail(eid).get("title_zh") is None


def test_same_publisher_syndication(archive):
    s = "This is an official engineering note explaining the publicly announced improvement to video generation capabilities."
    a = story("Google unveils Gemini 3.2 Pro", "https://deepmind.google/blog/item", s)
    b = story("Google unveils Gemini 3.2 Pro", "https://blog.google/technology/item", s)
    eid = insert(16, a)
    assert insert(17, b) == eid
    assert news.detail(eid)["independent_count"] == 1 and news.detail(eid)["source_count"] == 2


def test_official_flagship_s_and_minor_update_does_not_interrupt(archive):
    launch = insert(15, story("OpenAI launches GPT-8.2 flagship model", "https://example.org/flagship"))
    minor = insert(21, story("Codex · v0.100.1 hotfix", "https://example.org/hotfix"))
    policy = insert(7, story("规范地震预警信息第三方播发服务", "https://example.org/policy"))
    assert news.detail(launch)["score"] >= 85
    assert news.detail(minor)["score"] < 85
    assert news.detail(policy)["score_reasons"]["影响范围"] < 18


def test_related_entities_keep_different_releases_separate(archive):
    a = insert(15, story("OpenAI launches GPT-8.2", "https://example.org/a"))
    b = insert(15, story("OpenAI launches GPT-8.3", "https://example.org/b"))
    assert a != b
    linked = news.detail(a)["related"]
    assert linked[0]["id"] == b and "OpenAI" in linked[0]["shared"]


def test_subscription_change_emergency_and_explainer_scores(archive):
    policy = insert(
        15, story("OpenAI changes ChatGPT Plus subscription pricing", "https://example.org/change")
    )
    handbook = insert(
        15, story("Understanding your ChatGPT Plus plan and usage limits", "https://example.org/help")
    )
    emergency = insert(
        1, story("Government declares national state of emergency", "https://example.org/emergency")
    )
    assert news.detail(policy)["score"] >= 85 and news.detail(emergency)["score"] >= 85
    assert news.detail(handbook)["score_reasons"]["重大官方消息"] == 0


def test_xinhua_metadata_comes_from_article(archive, monkeypatch):
    url = "https://www.news.cn/world/20261201/" + "e" * 32 + "/c.html"
    data = f'<a href="{url}">真实新闻标题（隔离测试）</a><a href="/world/">栏目页</a>'.encode()
    rows = news_parse.parse(data, "xinhua", "https://www.news.cn/world/", "新华网")
    assert len(rows) == 1 and rows[0]["published_at"] is None

    async def metadata(*args):
        return Download(200, {}, b'<meta name="publishdate" content="2026-11-28">', url)

    monkeypatch.setattr(news_collect, "download", metadata)
    asyncio.run(news_collect._xinhua_metadata(rows))
    assert rows[0]["published_at"] == "2026-11-27T16:00:00+00:00" and rows[0]["published_precision"] == "day"
