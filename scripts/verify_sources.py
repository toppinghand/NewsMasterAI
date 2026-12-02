"""从项目根目录执行 python -m scripts.verify_sources。正常采集写入当前档案并生成验证报告。"""

import argparse
import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from statistics import median
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.app import db
from backend.app.news_collect import collect, sources
from backend.app.news_store import init
from backend.app.news_quality import report as quality_report


def json_report(location, started, finished, observed):
    with db.read() as conn:
        totals = {
            t: conn.exec_driver_sql("SELECT count(*) FROM " + t).scalar()
            for t in ("sources", "articles", "events", "article_feeds", "event_timeline")
        }
        channels = db.rows(
            conn, "SELECT channel,count(*) AS events FROM events GROUP BY channel ORDER BY events DESC"
        )
        multi = db.rows(
            conn,
            """SELECT title,source_count,independent_count,score,origin_url FROM events
                                 WHERE independent_count>1 ORDER BY score DESC,id LIMIT 5""",
        )
        results = []
        for s in sources():
            row = {k: s[k] for k in ("id", "name", "url", "channel", "kind")}
            row.update({k: v for k, v in observed[s["id"]].items() if k != "event_ids"})
            row["newest"] = db.one(
                conn,
                """SELECT a.title,a.url,a.published_at FROM article_feeds f
                                   JOIN articles a ON a.id=f.article_id WHERE f.source_id=?
                                   ORDER BY a.published_at DESC,a.id DESC LIMIT 1""",
                (s["id"],),
            )
            results.append(row)
    payload = dict(
        started=started,
        finished=finished,
        totals=totals,
        channel_counts=channels,
        multi_source_examples=multi,
        results=results,
        quality=quality_report(30),
    )
    location.parent.mkdir(parents=True, exist_ok=True)
    location.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


async def main(json_path=None):
    init()
    started = db.now()
    semaphore = asyncio.Semaphore(3)
    observed = {}

    async def verify(source):
        async with semaphore:
            tic = time.monotonic()
            r = await collect(source["id"], force=True)
            observed[source["id"]] = {**r, "seconds": round(time.monotonic() - tic, 2)}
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
    if json_path is not None:
        json_report(json_path, started, stamp, observed)
        return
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
    lines.extend(
        [
            "",
            """## 指定候选与替代入口

新华网采用公开国际频道中直接链接的文章，每 15 分钟最多核验三个当前标题和原页面的 publishdate。只精确到日，原文中缺失的摘要留空。初始对照核验发现，新华网官方老 RSS 目录中的中文国际、时政 XML 返回 2022 年 12 月的链接，英文 World/China RSS 首项为 2018 年，均不作为实时新闻使用。商业供稿服务另需订阅。中新网、人民网转载中明确署名的新华社报道保留其通讯社归属。[新华网国际频道](https://www.news.cn/world/) · [官方 RSS 目录](https://www.xinhuanet.com/english/rss/) · [新华社供稿服务](https://www.news.cn/xinhuashe/ggjs.htm)

Reuters 与 AP 的内容分发 API 需要相应许可，本次未开通。国际覆盖使用联合国、BBC、Sky、NPR 及亚非拉媒体；经其他公开源取得且标注通讯社的报道显示署名。Hacker News 主站异常时保留其公开 Algolia 索引入口，CoinDesk 对应 Cointelegraph。两者均在目录中分别显示自己的访问状态。[Reuters 内容分发](https://reutersagency.com/content-delivery-platforms/content-delivery) · [AP Media API](https://developer.ap.org/ap-media-api/)

AI 公司消息根据入口分级。OpenAI、Google DeepMind、Anthropic 有官方新闻入口。DeepSeek 中文 API 更新日志按出版方日期和独立段落链接收录。Qwen Code、Kimi Code、智谱 ZCode 记录仓库标记为正式发布的版本。代码提交、xAI SDK 和各家工具的版本只能证明对应项目的变化。Meta 新闻室、一般媒体和社区消息分别保留出处。""",
        ]
    )
    location = Path(__file__).resolve().parents[1] / "docs" / "SOURCES.md"
    location.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{success}/{len(observed)} sources; {totals}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--isolated-json",
        metavar="PATH",
        type=Path,
        help="从临时空库实测所有内置源，将逐源结果写入指定 JSON 文件",
    )
    args = parser.parse_args()
    if args.isolated_json:
        with TemporaryDirectory(prefix="newsmaster-source-audit-") as archive:
            db.configure(archive)
            try:
                asyncio.run(main(args.isolated_json))
            finally:
                db.engine.dispose()
    else:
        asyncio.run(main())
