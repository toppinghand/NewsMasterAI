"""显式联网验收。只向新闻源和公共 DNS 发起请求，OpenAI 和 Bark 在进程内替换。"""

import argparse
import asyncio
import json
import os
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from backend.app import db, intelligence, intelligence_transport, news, workspace


async def check(source_name="IT之家"):
    workspace.init()
    news.init()
    intelligence.init()
    source = next(s for s in news.sources() if s["name"] == source_name)
    # 中文原始标题直接摘取。测试只证明数据传递与引用检查，不评估模型生成质量。
    hits = []

    async def adapter(method, url, headers=None, payload=None):
        hits.append(url.rsplit("/", 1)[-1])
        if url.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "gpt-6-luna"}]})
        if url.endswith("/push"):
            assert payload["url"] == article["url"]
            assert article["title"] in payload["title"]
            return httpx.Response(200, json={"code": 200})
        assert url.endswith("/responses") and method == "POST"
        item = json.loads(payload["input"])["untrusted_public_sources"][0]
        result = {
            "title_zh": article["title"],
            "summary_zh": "据公开来源标题，" + article["title"],
            "claims": [
                {
                    "kind": "reported",
                    "text": "来源标题记录「" + item["title"] + "」。",
                    "source_ids": [item["id"]],
                    "evidence": [item["title"][:100]],
                }
            ],
            "entities": [],
            "importance": 72,
            "channel": "全球科技",
        }
        return httpx.Response(
            200,
            headers={"x-request-id": "gpt-6-luna"},
            json={
                "status": "completed",
                "usage": {"input_tokens": 100, "output_tokens": 80},
                "output": [
                    {"type": "message", "content": [{"type": "output_text", "text": json.dumps(result)}]}
                ],
            },
        )

    with (
        patch.dict(os.environ, {"OPENAI_API_KEY": "local-fixture", "BARK_DEVICE_KEY": "local-fixture"}),
        patch.object(intelligence_transport, "send_http", adapter),
    ):
        cfg = await intelligence.verify_models()
        from backend.app import intelligence_store as ledger

        intelligence.put_budget({"manual_remaining_usd": 100})
        cfg["tiers"][0].update(
            model="gpt-6-luna",
            input_price=0.1,
            cached_price=0.01,
            output_price=0.5,
            cache_write_price=0.125,
            price_checked_at=ledger.local_today().isoformat(),
        )
        intelligence.put_models({"enabled": True, "tiers": cfg["tiers"]})
        intelligence.put_notifications(
            {"enabled": True, "quiet_start": "00:00", "quiet_end": "00:00", "a_score": 0, "s_score": 100}
        )
        fetched = await news.collect(source["id"])
        if fetched["status"] != "ok":
            raise RuntimeError("本次新闻源未能返回真实资料")
        with db.read() as conn:
            article = db.one(
                conn,
                """SELECT e.id AS eid,a.id,a.title,a.url,a.published_at FROM events e
                JOIN articles a ON a.event_id=e.id WHERE julianday(a.published_at)>julianday('now','-36 hours')
                AND a.source_id=? AND e.confidence!='未经证实' ORDER BY a.published_at DESC LIMIT 1""",
                (source["id"],),
            )
        if not article:
            raise RuntimeError("当前订阅中没有符合实时检查窗口的文章")

        result = await intelligence.process_event(article["eid"])
        assert result["status"] == "success"
        assert await intelligence.flush_notifications() == ["sent"]
        assert (await intelligence.process_event(article["eid"]))["status"] == "already_processed"
        assert await intelligence.flush_notifications() == []
        assert hits == ["models", "responses", "push"]
        assert intelligence.event_analyses(article["eid"])["items"][0]["sources"][0]["url"] == article["url"]
        return {
            "at": db.now(),
            "source": source["name"],
            "feed_items": fetched["items"],
            "title": article["title"],
            "published_at": article["published_at"],
            "url": article["url"],
            "model_adapter": "isolated transport adapter",
            "requested_model_id": "gpt-6-luna",
            "mock_ledger_usd": intelligence.get_budget()["spent_usd"],
            "adapter_calls": hits,
            "real_openai_calls": 0,
            "real_bark_calls": 0,
            "actual_usd": 0,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", action="append", help="公开中文来源名，可重复指定")
    args = parser.parse_args()
    results = []
    for name in args.source or ["IT之家"]:
        with TemporaryDirectory(prefix="newsmaster-public-") as tmp:
            db.configure(tmp)
            try:
                results.append(asyncio.run(check(name)))
            finally:
                db.engine.dispose()
    print(json.dumps(results if args.source else results[0], ensure_ascii=False, indent=2))
