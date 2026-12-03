"""用同一事件版本的中文分析或有出处的中文报道生成手机通知。"""

from datetime import datetime
import json
import re
from typing import NamedTuple

from . import db
from .intelligence_store import SHANGHAI
from .news_language import ACTIONS, GROUPS, has, norm


class NewsCopy(NamedTuple):
    title: str
    body: str
    url: str | None
    kind: str


def is_chinese(text):
    if not isinstance(text, str) or re.search(r"[\u3040-\u30ff\uac00-\ud7af]", text):
        return False
    han = len(re.findall(r"[\u3400-\u9fff]", text))
    words = re.findall(r"[a-zA-Z]+", text)
    return han >= max(2, len(words)) and not re.search(r"(?i)(?:\b[a-z]{2,}[ \t]+){4,}\b[a-z]{2,}", text)


def level(priority):
    return "【紧急】" if priority == "S" else "【重要】"


def source_name(source):
    name = source.get("name") or ""
    known = {
        "Times of Israel": "以色列时报",
        "CNA": "亚洲新闻台",
        "BBC": "英国广播公司",
        "The Guardian": "英国卫报",
        "Reuters": "路透社",
        "AP": "美联社",
        "GitHub": "开源项目发布页",
        "OpenAI News": "OpenAI 官方新闻",
    }
    publisher = name.split(" · ")[0]
    if publisher in known:
        return known[publisher]
    if is_chinese(publisher):
        return name if is_chinese(name) else publisher
    return {
        "official": "官方来源",
        "wire": "通讯社",
        "media": "新闻媒体",
        "research": "研究来源",
        "aggregator": "新闻聚合来源",
        "community": "社区来源",
    }.get(source.get("kind"), "原报道来源")


def provenance(source, confidence=""):
    parts = [confidence if is_chinese(confidence) else "", source_name(source)]
    for key, label in (("published_at", "发布"), ("updated_at", "更新")):
        value = source.get(key)
        if not value or (key == "updated_at" and value == source.get("published_at")):
            continue
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo:
                date_only = key == "published_at" and source.get("published_precision") != "instant"
                fmt = "%Y年%m月%d日" if date_only else "%m月%d日 %H:%M"
                parts.append(f"{label}于北京时间{stamp.astimezone(SHANGHAI):{fmt}}")
        except (TypeError, ValueError):
            continue
    return " · ".join(p for p in parts if p)


def cached(conn, key):
    row = db.one(
        conn,
        """SELECT result_json,sources_json FROM ai_analyses WHERE work_key=?
                       AND provenance IN ('openai','compatible')""",
        (key,),
    )
    if row:
        try:
            result, sources = (
                json.loads(row["result_json"]),
                json.loads(row["sources_json"]),
            )
            if (
                isinstance(result, dict)
                and isinstance(sources, list)
                and all(isinstance(s, dict) for s in sources)
            ):
                if (
                    sources
                    and type(result.get("importance")) is int
                    and 0 <= result["importance"] <= 100
                    and is_chinese(result.get("title_zh"))
                    and is_chinese(result.get("summary_zh"))
                ):
                    return result, sources
        except (TypeError, ValueError):
            pass
    return None, []


def event_copy(event, sources, priority, result=None, tracking=False):
    source = next(
        (s for s in sources if s.get("kind") == "official"),
        sources[0] if sources else {},
    )
    tag = level(priority) + ("追踪进展 · " if tracking else "")
    if result and is_chinese(result.get("title_zh")) and is_chinese(result.get("summary_zh")):
        cited = {i for c in result.get("claims", []) if isinstance(c, dict) for i in c.get("source_ids", [])}
        source = next((s for s in sources if s.get("id") in cited), source)
        title, summary, kind = result["title_zh"], result["summary_zh"], "analysis"
    else:
        localized = next((s for s in sources if is_chinese(s.get("title"))), None)
        if not localized:
            localized = next((s for s in sources if is_chinese(s.get("summary"))), None)
        if localized:
            source = localized
        elif is_chinese(event.get("title")) or is_chinese(event.get("summary")):
            origin = event.get("origin_url")
            if origin:
                source = next(
                    (s for s in sources if s.get("url") == origin),
                    {
                        "name": event.get("source_name"),
                        "url": origin,
                        "published_at": event.get("published_at"),
                        "published_precision": event.get("published_precision"),
                    },
                )
            else:
                # 旧快照未保存原始出处时，不把事件标题归属给列表里的另一家新闻来源。
                source = {"name": "事件记录", "url": source.get("url")}
        record = localized or event
        title, summary = record.get("title"), record.get("summary")
        if is_chinese(title):
            kind = "source"
            if not is_chinese(summary):
                summary = "已有中文标题，暂无可核验的中文摘要，可打开原文查看。"
        elif is_chinese(summary):
            title = re.split(r"[。！？\n]", summary, maxsplit=1)[0][:72]
            kind = "source"
        else:
            channel = event.get("channel")
            title = (channel if is_chinese(channel) else "新闻") + " · 外文报道"
            summary = "暂未取得这条报道的可靠中文标题和摘要。可打开原文查看。"
            original = norm(source.get("title") or event.get("title"))
            names = [
                name
                for name, terms in GROUPS.items()
                if is_chinese(name) and any(has(original, t) for t in terms)
            ]
            topics = [
                term
                for term in ("访问", "会谈", "停火", "地震", "选举", "降息", "加息")
                if any(has(original, alias) for alias in ACTIONS[term])
            ]
            anchors = (names + topics)[:4]
            if anchors:
                title = "外文报道 · 标题关键词：" + "、".join(anchors)
            kind = "fallback"
    meta = provenance(source, event.get("confidence", ""))
    return NewsCopy(tag + title.strip(), meta + "\n" + summary.strip(), source.get("url"), kind)


def digest_copy(conn, digest_id, kind, members):
    name = {"morning": "早报", "evening": "晚报", "weekly": "周报"}.get(kind, "新闻简报")
    member_ids = [m.get("article_id") for m in members if isinstance(m, dict) and m.get("article_id")][:60]
    if member_ids:
        known = {
            r["id"]: r
            for r in db.rows(
                conn,
                f"SELECT id,url,title FROM articles WHERE id IN ({','.join('?' for _ in member_ids)})",
                tuple(member_ids),
            )
        }
        members = [
            m
            for m in members
            if isinstance(m, dict)
            and m.get("url")
            and known.get(m.get("article_id"), {}).get("url") == m["url"]
        ]
    else:
        members = []
    first = next((m.get("url") for m in members if m.get("url")), None)
    saved, sources = cached(conn, f"digest:{digest_id}")
    summary = (saved or {}).get("summary_zh")
    if is_chinese(summary):
        cited = {i for claim in saved["claims"] for i in claim["source_ids"]}
        link = next(
            (s.get("url") for s in sources if s.get("id") in cited and s.get("url")),
            first,
        )
        return NewsCopy(level("A") + name, summary[:750], link, "analysis")
    titles = []
    for item in members:
        raw = item.get("original_title")
        if not raw and item.get("title") == known[item["article_id"]]["title"]:
            raw = item.get("title")
        title = raw
        if item.get("id") and item.get("revision"):
            analyzed, _ = cached(conn, f"event:{item['id']}:{item['revision']}")
            title = (analyzed or {}).get("title_zh") or raw
        if is_chinese(title) and title not in titles:
            if not titles:
                first = item["url"]
            titles.append(title)
            if len(titles) >= 3:
                break
    if titles:
        return NewsCopy(level("A") + name, "\n".join(titles)[:750], first, "source")
    body = (
        f"本期收录 {len(members)} 条报道，暂未取得可核验的中文摘要，可查看简报和原文。"
        if members
        else "本期暂无可核验的新增报道。"
    )
    return NewsCopy(level("A") + name, body, first, "fallback")
