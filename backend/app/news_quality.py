"""Observed fetch outcomes and source attribution indicators. Missing samples stay unknown."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from statistics import median
from urllib.parse import urlsplit

from . import db
from .workspace import SHANGHAI

DDL = """CREATE TABLE IF NOT EXISTS source_fetch_days(
    source_id INTEGER NOT NULL REFERENCES sources(id), day TEXT NOT NULL,
    attempts INTEGER NOT NULL,successes INTEGER NOT NULL,unchanged INTEGER NOT NULL,
    items INTEGER NOT NULL,added INTEGER NOT NULL,updated INTEGER NOT NULL,PRIMARY KEY(source_id,day))"""


def observe(conn, source_id, success=False, unchanged=False, items=0, added=0, updated=0):
    conn.exec_driver_sql(
        """INSERT INTO source_fetch_days VALUES(?,?,1,?,?,?,?,?)
        ON CONFLICT(source_id,day) DO UPDATE SET attempts=attempts+1,successes=successes+excluded.successes,
        unchanged=unchanged+excluded.unchanged,items=items+excluded.items,added=added+excluded.added,
        updated=updated+excluded.updated""",
        (
            source_id,
            datetime.fromisoformat(db.now()).astimezone(SHANGHAI).date().isoformat(),
            int(success),
            int(unchanged),
            items,
            added,
            updated,
        ),
    )


def evidence(kind, title, summary=""):
    from .news_language import RUMOR

    sample = (title + " " + (summary or "")[:260]).casefold()
    if RUMOR.search(title):
        return "社区传闻" if kind == "community" else "未经证实", "标题明确含未证实措辞"
    if kind == "official":
        if any(
            role in sample
            for role in (
                "chief executive",
                " ceo",
                "president",
                "chair",
                "governor",
                "行长",
                "主席",
                "首席执行官",
                "董事长",
                "总裁",
                "负责人",
            )
        ) and any(
            w in sample for w in ("address by", "remarks by", "speech by", "讲话全文", "演讲全文", "署名文章")
        ):
            return "负责人公开发言", "机构直接刊登讲话或署名发言，同时给出领导职务，具体身份可查原文"
        return "官方确认", "该报道来自标记为机构官方的入口，仅确认机构自己的表述"
    if kind == "research":
        return "研究预印本", "来自研究入口，独立性与同行评审情况须查原文"
    if kind == "community":
        if any(
            w in sample
            for w in ("i tried", "i tested", "my experience", "i built", "我实测", "我的体验", "我试了")
        ):
            return "用户实际体验", "社区作者自述体验，未由平台独立复核"
        return "社区传闻", "社区讨论尚无独立核实"
    if kind == "aggregator":
        return "聚合线索", "聚合索引提供链接，核对原始出版方"
    if any(
        w in sample
        for w in ("tested independently", "we benchmarked", "we tested", "独立评测", "我们的测试", "横向实测")
    ):
        return "独立评测", "报道明确声明自行评测，方法与样本须查原文"
    return "可信媒体报道", "依据配置的媒体或通讯社入口，仍保留原始出处"


def announced(article, adapter, kind):
    if kind == "official" and adapter in {
        "release",
        "github_latest",
        "github_stable_list",
        "anthropic",
        "deepseek_changes",
    }:
        return article["published_at"]
    return None


def report(days):
    now = datetime.now(timezone.utc)
    local_start = now.astimezone(SHANGHAI).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(
        days=days - 1
    )
    start = local_start.date().isoformat()
    with db.read() as conn:
        sources = db.rows(
            conn,
            "SELECT id,name,kind,url,channel,fallback,last_success,last_error,next_fetch FROM sources ORDER BY id",
        )
        totals = {
            r["source_id"]: r
            for r in db.rows(
                conn,
                """SELECT source_id,sum(attempts) attempts,sum(successes) successes,
            sum(unchanged) unchanged FROM source_fetch_days WHERE day>=? GROUP BY source_id""",
                (start,),
            )
        }
        rows = db.rows(
            conn,
            """SELECT f.source_id,a.title,a.url,a.agency,a.published_at,f.first_seen,e.region,e.channel,e.score,
            (SELECT count(*) FROM article_feeds x WHERE x.article_id=a.id)>1 OR
            EXISTS(SELECT 1 FROM articles x WHERE x.event_id=a.event_id AND x.source_id<>f.source_id) AS shared
            FROM article_feeds f JOIN articles a ON a.id=f.article_id JOIN events e ON e.id=a.event_id
            WHERE f.first_seen>=?""",
            (local_start.astimezone(timezone.utc).isoformat(timespec="seconds"),),
        )
    grouped = defaultdict(list)
    for r in rows:
        grouped[r["source_id"]].append(r)
    for source in sources:
        sid = source["id"]
        stats = totals.get(sid, {})
        entries = grouped[sid]
        dated = [e for e in entries if e["published_at"]]
        lags = [
            (
                datetime.fromisoformat(e["first_seen"]) - datetime.fromisoformat(e["published_at"])
            ).total_seconds()
            / 3600
            for e in dated
        ]
        attributed = []
        for e in entries:
            domain = (urlsplit(e["url"]).hostname or "").removeprefix("www.")
            origin = (urlsplit(source["url"]).hostname or "").removeprefix("www.")
            if source["kind"] in ("media", "wire", "official", "research"):
                own = e["agency"] in (domain, origin) or (
                    domain == "github.com" and e["agency"].startswith("GitHub / ")
                )
                if e["agency"] in ("中新社", "新华社", "人民网", "Google"):
                    own = any(
                        d in domain
                        for d in {
                            "中新社": ["chinanews.com"],
                            "新华社": ["news.cn", "xinhuanet.com"],
                            "人民网": ["people.com.cn"],
                            "Google": ["google"],
                        }[e["agency"]]
                    )
                attributed.append(own)
        count = len(entries)
        attempts = stats.get("attempts", 0)
        source.update(
            attempts=attempts,
            successes=stats.get("successes", 0),
            unchanged=stats.get("unchanged", 0),
            success_rate=stats["successes"] / attempts if attempts else None,
            articles=count,
            latest_published_at=max((e["published_at"] for e in dated), default=None),
            dated_articles=len(dated),
            median_lag_hours=round(median([v for v in lags if v >= 0]), 2)
            if any(v >= 0 for v in lags)
            else None,
            duplicate_ratio=sum(e["shared"] for e in entries) / count if count else None,
            attributed_original_ratio=sum(attributed) / len(attributed) if attributed else None,
            mean_score=round(sum(e["score"] for e in entries) / count, 1) if count else None,
            regions=dict(Counter(e["region"] for e in entries)),
            channels=dict(Counter(e["channel"] for e in entries)),
        )
    return {"days": days, "since": start, "items": sources}
