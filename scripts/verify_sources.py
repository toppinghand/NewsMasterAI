"""从项目根目录执行 python -m scripts.verify_sources。正常采集写入当前档案并生成验证报告。"""

import asyncio
from datetime import datetime, timedelta, timezone
from statistics import median
from pathlib import Path

from backend.app import db
from backend.app.news_collect import collect, sources
from backend.app.news_store import init


async def main():
    init()
    semaphore = asyncio.Semaphore(3)
    observed = {}

    async def verify(source):
        async with semaphore:
            r = await collect(source["id"], force=True)
            observed[source["id"]] = r
            print(
                source["id"],
                source["name"],
                r["status"],
                r["items"],
                r["added"],
                r.get("error", ""),
                flush=True,
            )

    await asyncio.gather(*(verify(s) for s in sources()))
    stamp = db.now()
    lines = [
        "# 公开新闻源实测",
        "",
        f"UTC 记录时间 {stamp}。实测使用本机生产采集入口及同一套 TLS、公开地址和限流规则。成功表示返回并解析真实新闻条目，304 表示服务器确认先前内容未变化。不同站点与订阅本身的时效另列，采集成功不等于该源持续发布新稿。",
        "",
        "|来源与接口|频道|建议检查间隔|本轮结果|最近成功 UTC|当前订阅条数|已收录最新发布时间 UTC|样本发稿间隔中位数|失败原因 / 访问限制|备用来源|",
        "|---|---|---:|---|---|---:|---|---|---|---|",
    ]
    with db.read() as c:
        totals = {
            k: c.exec_driver_sql(f"SELECT count(*) FROM {k}").scalar()
            for k in ("sources", "articles", "events")
        }
        newest = dict(
            c.exec_driver_sql(
                "SELECT source_id,max(COALESCE(published_at,updated_at)) FROM articles GROUP BY source_id"
            ).all()
        )
        sample_dates = {}
        for sid, when in c.exec_driver_sql(
            "SELECT DISTINCT source_id,published_at FROM articles WHERE published_at IS NOT NULL ORDER BY published_at"
        ):
            sample_dates.setdefault(sid, []).append(datetime.fromisoformat(when))
    success = 0
    recent = 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    for s in sources():
        result = observed[s["id"]]
        ok = result["status"] in ("ok", "unchanged")
        success += ok
        recent += bool(ok and newest.get(s["id"]) and newest[s["id"]] >= cutoff)
        restriction = s["last_error"] or (
            "免密公开 API，受 GitHub 访客频率限制" if "api.github.com" in s["url"] else "本次公开请求无需凭据"
        )
        dates = sample_dates.get(s["id"], [])[-60:]
        gaps = [(b - a).total_seconds() / 3600 for a, b in zip(dates, dates[1:]) if b > a]
        cadence = f"{median(gaps):.1f} 小时" if gaps else "样本不足"
        lines.append(
            f"|[{s['name']}]({s['url']})|{s['channel']}|{s['interval_minutes']} 分钟|{result['status']}|{s['last_success'] or '—'}|{s['last_count']}|{newest.get(s['id']) or '—'}|{cadence}|{restriction}|{s['fallback'] or '—'}|"
        )
    lines.extend(
        [
            "",
            f"本轮成功 {success}/{len(observed)} 个来源。其中 {recent} 个来源的档案包含过去30日内发表的报道。档案累计 {totals['articles']} 篇独立 URL 的报道，聚合为 {totals['events']} 个事件。",
            "",
            "发布者订阅入口可用于核对来源。 [中国新闻网](https://www.chinanews.com/rss/) · [人民网](https://politics.people.com.cn/ywkx/GB/368825/index.html) · [欧洲央行](https://www.ecb.europa.eu/home/html/rss.en.html) · [BBC](https://operations.bbc.co.uk/platform/feeds/NewsHeadlinesWorldEdition.htm)",
            "",
            "Reuters、AP 商业信息流未接入。系统记录可公开获取的订阅条目及其原文链接，识别注明的通讯社署名。精确原文时间缺失时保留空值；Anthropic 使用出版方提供的日期，published_precision=day。样本发稿间隔统计最近最多60个不同发稿时间，历史滞后源可查看最新时间。GDELT 搜索返回的是监测时间，不充当发布时间。GitHub 提交属于代码库动态，不代表正式产品发布。社区线索及未评审论文分别标记。",
        ]
    )
    location = Path(__file__).resolve().parents[1] / "docs" / "SOURCES.md"
    location.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{success}/{len(observed)} sources; {totals}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
