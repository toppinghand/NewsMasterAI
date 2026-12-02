"""以北京时间确定简报窗口，快照保留当时版本和来源。"""

import html
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.policy import SMTP
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from . import db
from .news_store import confidence
from .workspace import DEFAULTS, SHANGHAI, StrictModel, audit, enqueue

router = APIRouter()
NAMES = {"morning": "全球早报", "evening": "全球晚报", "weekly": "一周观察"}
SLOTS = {"morning": (8, 0), "evening": (19, 30), "weekly": (10, 0)}


def scheduled_slots(start, end):
    day = start.astimezone(SHANGHAI).date()
    last = end.astimezone(SHANGHAI).date()
    while day <= last:
        for kind, (hour, minute) in SLOTS.items():
            instant = datetime(
                day.year, day.month, day.day, hour, minute, tzinfo=SHANGHAI
            )
            if (kind != "weekly" or day.weekday() == 6) and start < instant <= end:
                yield kind, instant
        day += timedelta(days=1)


def md_text(value):
    return (
        " ".join(str(value or "").split())
        .replace("[", "［")
        .replace("]", "］")
        .replace("<", "＜")
        .replace(">", "＞")
    )


def select_items(conn, kind, start, end):
    # 窗口及各来源依据实际发布时间。缺失发布时间的报道不参与定时简报。
    query = """WITH eligible AS (
      SELECT t.*, row_number() OVER
       (PARTITION BY t.event_id ORDER BY t.at DESC,t.revision DESC) AS rn
      FROM event_timeline t WHERE julianday(t.at)>julianday(?) AND julianday(t.at)<=julianday(?))
      SELECT e.id,e.score,e.channel,t.revision,t.title,t.summary,t.at AS progress_at,
      a.url,s.name AS source_name,s.kind AS source_kind,a.published_at,a.id AS article_id
      FROM eligible t JOIN events e ON e.id=t.event_id JOIN articles a ON a.id=t.article_id
      JOIN sources s ON s.id=a.source_id
      WHERE rn=1 AND coalesce(a.published_at,a.updated_at) IS NOT NULL
      AND (coalesce(json_extract(?, '$.' || e.channel),1)>0 OR json_extract(e.score_reasons,'$.影响范围')>=18
           OR json_extract(e.score_reasons,'$.重大官方消息')>0)
      ORDER BY e.score + round((max(coalesce(json_extract(?, '$.' || e.channel),1),
        CASE WHEN json_extract(e.score_reasons,'$.影响范围')>=18 OR json_extract(e.score_reasons,'$.重大官方消息')>0
        THEN 1 ELSE 0 END)-1)*8) DESC,t.at DESC LIMIT 160"""
    weights = conn.exec_driver_sql("SELECT value FROM app_settings WHERE key='channel_weights'").scalar() or json.dumps(DEFAULTS["channel_weights"], ensure_ascii=False)
    candidates = db.rows(conn, query, (start.isoformat(), end.isoformat(), weights, weights))
    if kind == "evening":
        morning = conn.exec_driver_sql(
            "SELECT items_json FROM digests WHERE kind='morning' AND slot=?",
            (end.astimezone(SHANGHAI).date().isoformat(),),
        ).scalar()
        cutoff = end.astimezone(SHANGHAI).replace(
            hour=8, minute=0, second=0, microsecond=0
        )
        if morning:
            morning_items = json.loads(morning)
        elif cutoff <= end:
            morning_items = select_items(
                conn, "morning", cutoff - timedelta(days=1), cutoff
            )
        else:
            morning_items = []
        covered = {item["id"]: item for item in morning_items}
        candidates = [
            item
            for item in candidates
            if item["id"] not in covered
            or item["revision"] > covered[item["id"]]["revision"]
        ]
    # 保留头条，同时给其他频道留下阅读位置。
    limit = 24 if kind == "weekly" else 15
    selected = list(candidates[:5])
    counts = {}
    for item in selected:
        counts[item["channel"]] = counts.get(item["channel"], 0) + 1
    for item in candidates[5:]:
        channel = item["channel"]
        if counts.get(channel, 0) < 3:
            selected.append(item)
            counts[channel] = counts.get(channel, 0) + 1
        if len(selected) >= limit:
            break
    used = {item["id"] for item in selected}
    selected.extend(item for item in candidates if item["id"] not in used)
    items = selected[:limit]
    for item in items:
        item["original_title"] = item["title"]
        item["original_summary"] = item["summary"]
        item["confidence"] = confidence(item["source_kind"], 1, item["title"])
        translation = db.one(
            conn,
            """SELECT result_json FROM ai_analyses WHERE event_id=? AND revision=?
            AND julianday(created_at)<=julianday(?) ORDER BY tier DESC,id DESC LIMIT 1""",
            (item["id"], item["revision"], end.isoformat()),
        )
        if translation:
            result = json.loads(translation["result_json"])
            item["title"] = result["title_zh"]
            item["summary"] = result["summary_zh"]
    return items


def generate(kind, at=None, manual=False):
    end = (at or datetime.now(timezone.utc)).astimezone(SHANGHAI)
    date_key = end.date().isoformat()
    slot = date_key
    start = end - timedelta(days=7 if kind == "weekly" else 1)
    if kind == "evening":
        start = end.replace(hour=0, minute=0, second=0, microsecond=0)
    with db.write() as conn:
        items = select_items(conn, kind, start, end)
        if manual:
            signature = json.dumps(
                [(i["id"], i["revision"], i["title"], i["summary"]) for i in items],
                ensure_ascii=False,
            )
            slot += (
                "-manual-"
                + hashlib.blake2b(signature.encode(), digest_size=8).hexdigest()
            )
        prior = db.one(
            conn, "SELECT id FROM digests WHERE kind=? AND slot=?", (kind, slot)
        )
        if prior:
            return prior["id"]
        title = f"{date_key} · {NAMES[kind]}"
        short = [
            f"# {title}",
            "",
            f"北京时间 {start:%m月%d日 %H:%M} 至 {end:%m月%d日 %H:%M}",
            "",
        ]
        full = short.copy()
        if not items:
            short.append("本地已采集的报道中，此时段暂无符合条件的新事件。")
            full.extend(short[-1:])
        else:
            for number, item in enumerate(items[:10], 1):
                safe_url = quote(item["url"], safe=":/?#@!$&'*+,;=%~-._")
                short.append(
                    f"{number}. [{md_text(item['title'])}]({safe_url}) · {md_text(item['source_name'])}"
                )
            sections = {}
            for item in items:
                sections.setdefault(item["channel"], []).append(item)
            for channel, group in sections.items():
                full.extend([f"## {md_text(channel)}", ""])
                for item in group:
                    safe_url = quote(item["url"], safe=":/?#@!$&'*+,;=%~-._")
                    full.extend(
                        [
                            f"### {md_text(item['title'])}",
                            md_text(item["summary"]) or "来源仅提供标题。",
                            f"[{md_text(item['source_name'])}]({safe_url}) · {md_text(item['published_at'])} · {md_text(item['confidence'])}",
                            "",
                        ]
                    )
            if kind == "weekly":
                research = [
                    x
                    for x in items
                    if any(term in x["channel"] for term in ("开源", "科学", "AI"))
                ]
                if research:
                    full.extend(
                        ["## 下周可继续跟踪的技术项目", ""]
                        + [
                            f"- {md_text(x['title'])}（{md_text(x['source_name'])}）"
                            for x in research[:4]
                        ]
                    )
        brief = "\n".join(short)
        body = "\n".join(full)
        result = conn.exec_driver_sql(
            "INSERT INTO digests(kind,slot,title,brief,body,items_json,created_at) VALUES(?,?,?,?,?,?,?)",
            (
                kind,
                slot,
                title,
                brief,
                body,
                json.dumps(items, ensure_ascii=False),
                db.now(),
            ),
        )
        digest_id = result.lastrowid
        timely = datetime.now(timezone.utc) - end <= timedelta(
            hours=24 if kind == "weekly" else 4
        )
        if items and timely and not manual:
            enqueue(
                conn, f"digest-analysis:{digest_id}", "digest_analysis", [digest_id]
            )
        audit(conn, f"已生成{NAMES[kind]}，包含 {len(items)} 个事件")
        return digest_id


class DigestRequest(StrictModel):
    kind: Literal["morning", "evening", "weekly"]


@router.post("/digests", status_code=201)
def create(body: DigestRequest):
    return detail(generate(body.kind, manual=True))


@router.get("/digests")
def listing():
    with db.read() as conn:
        return {
            "items": db.rows(
                conn,
                """SELECT id,kind,title,brief,created_at,slot,json_array_length(items_json) AS event_count
                         FROM digests ORDER BY CASE WHEN instr(slot,'-manual-')>0
                           THEN julianday(created_at)
                           ELSE julianday(substr(slot,1,10)||'T'||CASE kind
                             WHEN 'morning' THEN '08:00' WHEN 'weekly' THEN '10:00'
                             ELSE '19:30' END||':00+08:00') END DESC,id DESC LIMIT 150""",
            )
        }


@router.get("/digests/{digest_id}")
def detail(digest_id: int):
    with db.read() as conn:
        row = db.one(conn, "SELECT * FROM digests WHERE id=?", (digest_id,))
    if not row:
        raise HTTPException(404, "简报不存在")
    row["items"] = json.loads(row.pop("items_json"))
    return row


def html_line(line, sources):
    """仅将快照中的已知原文链接还原为可点击的出处。"""
    parts = []
    start = 0
    for match in re.finditer(r"\[([^\[\]]+)\]\(([^)\s]+)\)", line):
        url = sources.get(match[2])
        if url is None:
            continue
        parts.append(html.escape(line[start : match.start()]))
        parts.append(
            f'<a href="{html.escape(url, quote=True)}" rel="noreferrer">{html.escape(match[1])}</a>'
        )
        start = match.end()
    return "".join(parts) + html.escape(line[start:])


@router.get("/digests/{digest_id}/export")
def export(
    digest_id: int,
    format: Literal["md", "html", "eml"] = "md",
    edition: Literal["brief", "full"] = "full",
):
    row = detail(digest_id)
    content = row["brief" if edition == "brief" else "body"]
    mime = "text/markdown"
    if format in {"html", "eml"}:
        plain = content
        source_items = row["items"][:10] if edition == "brief" else row["items"]
        sources = {
            quote(item["url"], safe=":/?#@!$&'*+,;=%~-._"): item["url"]
            for item in source_items
            if item["url"].startswith(("https://", "http://"))
        }
        sections = []
        for line in content.splitlines():
            if line.startswith("#"):
                heading = min(3, len(line) - len(line.lstrip("#")))
                sections.append(
                    f"<h{heading}>{html.escape(line[heading:].strip())}</h{heading}>"
                )
            elif line:
                sections.append(f"<p>{html_line(line, sources)}</p>")
        links = "".join(
            f'<li><a href="{html.escape(x["url"], quote=True)}" rel="noreferrer">{html.escape(x["title"])}</a></li>'
            for x in source_items
            if x["url"].startswith(("https://", "http://"))
        )
        content = (
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>'
            + html.escape(row["title"])
            + "</title><style>body{max-width:46rem;margin:3rem auto;padding:1rem;line-height:1.7;font-family:system-ui}p{overflow-wrap:anywhere}</style><main>"
            + "".join(sections)
            + "<h2>报道来源</h2><ul>"
            + links
            + "</ul></main></html>"
        )
        mime = "text/html"
        if format == "eml":
            message = EmailMessage(policy=SMTP)
            message["Subject"] = row["title"]
            message["X-Unsent"] = "1"
            message.set_content(plain)
            message.add_alternative(content, subtype="html")
            content = message.as_bytes()
            mime = "message/rfc822"
    return Response(
        content,
        media_type=mime,
        headers={
            "Content-Disposition": f'attachment; filename="newsmaster-{digest_id}-{edition}.{format}"'
        },
    )
