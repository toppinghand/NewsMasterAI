"""中文通知从事件调度到发送领用的隔离回归。"""

from datetime import datetime, timedelta, timezone
import json

import pytest

from backend.app import db, intelligence as api, intelligence_ai as ai
from backend.app import intelligence_notice_text as wording
from backend.app import intelligence_notifications as outbox
from backend.app import intelligence_transport as transport
from backend.tests import test_intelligence as f

isolated = f.isolated
URL = "https://example.org/news"
HEADLINE = "State visit to China in a test announcement"
EXCERPT = "Officials have issued a public statement on the planned visit."


def original_only(score=76):
    with db.write() as conn:
        conn.exec_driver_sql(
            "UPDATE events SET title=?,summary=?,score=? WHERE id=1",
            (HEADLINE, EXCERPT, score),
        )
        conn.exec_driver_sql("UPDATE articles SET title=?,summary=? WHERE id=10", (HEADLINE, EXCERPT))


def published(monkeypatch, official=True):
    calls = []

    async def respond(method, url, headers=None, payload=None):
        calls.append(payload["model"])
        response = f.model_response()
        if official:
            response.extensions["newsmaster_public_https"] = True
        return response

    monkeypatch.setattr(transport, "send_http", respond)
    event, records = ai.event_material(1)
    assert f.run(api.analyze_material(event, records))["status"] == "success"
    return calls


def get_notice(key="event:1:1"):
    with db.read() as conn:
        return db.one(conn, "SELECT * FROM notifications WHERE notification_key=?", (key,))


def test_a_waits_for_existing_analysis_then_delivers_exact_revision_once(isolated, monkeypatch):
    f.configure(monkeypatch)
    original_only()

    async def busy(*args):
        return {"status": "concurrency", "retry_after_seconds": 15}

    analyze_material = api.analyze_material
    monkeypatch.setattr(api, "analyze_material", busy)
    with pytest.raises(api.RetryLater):
        f.run(api.process_event(1))
    first = get_notice()
    assert first["priority"] == "A" and first["copy_kind"] == "fallback"
    assert datetime.fromisoformat(first["chinese_deadline"]) - datetime.fromisoformat(
        first["created_at"]
    ) == timedelta(minutes=10)
    assert outbox.claim() is None and get_notice()["attempts"] == 0
    with pytest.raises(api.RetryLater):
        f.run(api.process_event(1))
    assert get_notice()["chinese_deadline"] == first["chinese_deadline"]
    # 通过系统现有的分析入口写入正式来源标记，收费和网络均由临时适配器隔离。
    monkeypatch.setattr(api, "analyze_material", analyze_material)
    event, records = ai.event_material(1)
    calls = published(monkeypatch)
    assert outbox.send_event(event, records) == "duplicate"
    item = outbox.claim()
    assert item["title"] == "【重要】测试公告" and "该机构公布了一项测试消息。" in item["body"]
    assert item["url"] == URL and item["attempts"] == 1 and item["chinese_deadline"] is None
    assert outbox.claim() is None and len(api.notifications()["items"]) == len(calls) == 1


def test_s_english_official_is_immediate_with_identified_fallback(isolated, monkeypatch):
    f.configure(monkeypatch)
    original_only(98)
    event, records = ai.event_material(1)
    outbox.send_event(event, records, immediate=True)
    assert get_notice()["chinese_deadline"] is None
    item = outbox.claim()
    assert item["priority"] == "S" and item["title"].startswith("【紧急】")
    assert "标题关键词" in item["title"] and "中国" in item["title"]
    assert HEADLINE not in item["title"] and EXCERPT not in item["body"]
    assert "暂未取得" in item["body"] and "示例机构" in item["body"] and item["url"] == URL


def test_a_expired_retry_uses_fallback_even_after_restart(isolated, monkeypatch):
    f.configure(monkeypatch)
    original_only()
    now = datetime.now(timezone.utc)
    outbox.enqueue("event:1:1", "[A] " + HEADLINE, EXCERPT, "A", URL)
    with db.write() as conn:
        conn.exec_driver_sql(
            """UPDATE notifications SET status='retry',created_at=?,chinese_deadline=?""",
            (
                (now - timedelta(minutes=11)).isoformat(),
                (now - timedelta(minutes=1)).isoformat(),
            ),
        )
    api.init()
    item = outbox.claim()
    assert item["copy_kind"] == "fallback" and "暂未取得" in item["body"]
    assert HEADLINE not in item["title"] and EXCERPT not in item["body"] and item["url"] == URL


@pytest.mark.parametrize("provenance", ["adapter", "legacy", "openai", "compatible"])
def test_tracking_uses_only_published_provenance_and_exact_version(isolated, monkeypatch, provenance):
    f.configure(monkeypatch)
    original_only()
    calls = published(monkeypatch, official=False)
    with db.write() as conn:
        conn.exec_driver_sql("UPDATE ai_analyses SET provenance=?", (provenance,))
    assert outbox.notify_tracking(20, 1) == "queued"
    item = get_notice()
    assert "追踪进展" in item["title"] and item["url"] == URL
    assert (item["copy_kind"] == "analysis") is (provenance in ("openai", "compatible"))
    assert ("该机构公布" in item["body"]) is (provenance in ("openai", "compatible"))
    with db.write() as conn:
        conn.exec_driver_sql("UPDATE events SET revision=2")
    assert outbox.notify_tracking(20, 1) == "queued"
    assert get_notice("event:1:2")["copy_kind"] == "fallback" and len(calls) == 1


def test_old_event_uses_original_revision_snapshot_and_link(isolated, monkeypatch):
    f.configure(monkeypatch)
    with db.write() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE event_timeline(event_id INTEGER,revision INTEGER,article_id INTEGER,title TEXT,summary TEXT)"
        )
        conn.exec_driver_sql(
            "INSERT INTO event_timeline VALUES (1,1,10,?,?)",
            ("机构公布调查结果", EXCERPT),
        )
        conn.exec_driver_sql("UPDATE events SET revision=2,title='不能借用新版'")
        conn.exec_driver_sql("UPDATE articles SET title='新版的另一则报道'")
    outbox.enqueue("event:1:1", "[A] " + HEADLINE, EXCERPT, "A", URL)
    item = outbox.claim()
    assert item["title"] == "【重要】机构公布调查结果" and item["url"] == URL
    assert "暂无可核验的中文摘要" in item["body"] and "示例机构" in item["body"]
    assert EXCERPT not in item["body"] and "新版" not in item["title"]


def test_legacy_batch_and_digest_cannot_replay_english_or_adapter(isolated, monkeypatch):
    f.configure(monkeypatch)
    original_only()
    published(monkeypatch, official=False)
    outbox.enqueue("event:1:1", "[A] " + HEADLINE, EXCERPT, "A", URL)
    old = get_notice()
    with db.write() as conn:
        conn.exec_driver_sql("UPDATE notifications SET status='grouped'")
        conn.exec_driver_sql("ALTER TABLE digests ADD COLUMN kind TEXT")
        conn.exec_driver_sql(
            "UPDATE digests SET kind='weekly',items_json=?",
            (
                json.dumps(
                    [
                        {
                            "id": 1,
                            "revision": 1,
                            "article_id": 10,
                            "url": URL,
                            "original_title": HEADLINE,
                            "title": "冒充正式分析的内容",
                        }
                    ]
                ),
            ),
        )
    outbox.enqueue(f"batch:{old['id']}", "重要新闻汇总 · 2 条", HEADLINE + "\n" + EXCERPT, "A", URL)
    outbox.enqueue("digest:11", "Weekly News", EXCERPT, "A", URL)
    batch, digest = outbox.claim(), outbox.claim()
    assert "2 条" in batch["title"] and "部分报道" in batch["body"] and HEADLINE not in batch["body"]
    assert digest["title"] == "【重要】周报" and "本期收录 1 条" in digest["body"] and digest["url"] == URL
    assert "冒充" not in digest["body"] and EXCERPT not in digest["body"]


def test_ready_item_after_fifty_waiting_translations_is_claimed(isolated, monkeypatch):
    f.configure(monkeypatch)
    now = datetime.now(timezone.utc)
    stamp = (now - timedelta(seconds=1)).isoformat(timespec="seconds")
    deadline = (now + timedelta(minutes=2)).isoformat(timespec="seconds")
    with db.write() as conn:
        identity = api.credentials.identity("bark")
        conn.exec_driver_sql(
            """INSERT INTO notifications(notification_key,title,body,priority,status,created_at,
            next_at,dispatch_identity,copy_kind,chinese_deadline) VALUES(?,?,?,'A','queued',?,?,?,'fallback',?)""",
            [(f"event:{n}:1", HEADLINE, EXCERPT, stamp, stamp, identity, deadline) for n in range(100, 156)],
        )
    outbox.enqueue("system:test", "已就绪的提醒", "可以投递。", "A")
    item = outbox.claim()
    assert item["notification_key"] == "system:test" and item["attempts"] == 1
    with db.read() as conn:
        assert (
            conn.exec_driver_sql(
                "SELECT sum(attempts) FROM notifications WHERE notification_key LIKE 'event:%'"
            ).scalar()
            == 0
        )


def test_chinese_selection_and_timestamp_precision():
    assert not wording.is_chinese("摘要 An extensive foreign news headline without a translation")
    assert not wording.is_chinese("ユーザー向けの重要記事")
    assert wording.is_chinese("微软发布 GPT-5 模型更新")
    assert ai.clean_text("中文 Open Standards for AI Safety and Governance", 200, chinese=True)
    source = {
        "name": "示例新闻",
        "published_at": "2026-12-01T20:30:00+00:00",
        "published_precision": "instant",
    }
    assert "北京时间12月02日 04:30" in wording.provenance(source)
    assert "04:30" not in wording.provenance({**source, "published_precision": "day"})
    assert "北京时间" not in wording.provenance({**source, "published_at": "2026-12-01T20:30:00"})
