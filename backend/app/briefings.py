"""以北京时间确定简报窗口，快照保留当时版本和来源。"""
import html
import json
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from . import db
from .workspace import SHANGHAI, StrictModel, audit, enqueue

router = APIRouter()
NAMES = {"morning":"全球早报","evening":"全球晚报","weekly":"一周观察"}
SLOTS = {"morning": (8,0),"evening": (19,30),"weekly": (10,0)}


def scheduled_slots(start, end):
    day = start.astimezone(SHANGHAI).date()
    last = end.astimezone(SHANGHAI).date()
    while day <= last:
        for kind,(hour,minute) in SLOTS.items():
            instant = datetime(day.year,day.month,day.day,hour,minute,tzinfo=SHANGHAI)
            if (kind != "weekly" or day.weekday()==6) and start < instant <= end:
                yield kind,instant
        day += timedelta(days=1)


def md_text(value):
    return " ".join(str(value or "").split()).replace("[","［").replace("]","］").replace("<","＜").replace(">","＞")


def select_items(conn,kind,start,end):
    # 窗口及各来源依据实际发布时间。缺失发布时间的报道不参与定时简报。
    query = """WITH eligible AS (
      SELECT a.*,s.name AS source_name, row_number() OVER
       (PARTITION BY a.event_id ORDER BY a.published_at DESC,a.id DESC) AS rn
      FROM articles a JOIN sources s ON s.id=a.source_id
      WHERE julianday(a.published_at) > julianday(?) AND julianday(a.published_at)<=julianday(?))
      SELECT e.id,e.score,e.channel,e.confidence,e.revision,a.title,
      a.summary,a.url,a.source_name,a.published_at,a.id AS article_id
      FROM eligible a JOIN events e ON e.id=a.event_id
      WHERE rn=1 ORDER BY e.score DESC,a.published_at DESC LIMIT 160"""
    candidates = db.rows(conn,query,(start.isoformat(),end.isoformat()))
    if kind == "evening":
        morning = conn.exec_driver_sql(
            "SELECT items_json FROM digests WHERE kind='morning' AND slot LIKE ? ORDER BY id DESC LIMIT 1",
            (end.astimezone(SHANGHAI).date().isoformat()+"%",)).scalar()
        covered = {item["id"]:item for item in json.loads(morning or "[]")}
        candidates = [item for item in candidates if item["id"] not in covered or
                      (item["revision"]>covered[item["id"]]["revision"] and item["article_id"]!=covered[item["id"]]["article_id"])]
    # 保留头条，同时给其他频道留下阅读位置。
    limit = 24 if kind=="weekly" else 15
    selected = list(candidates[:5])
    counts = {}
    for item in selected:
        counts[item["channel"]] = counts.get(item["channel"],0)+1
    for item in candidates[5:]:
        channel=item["channel"]
        if counts.get(channel,0)<3:
            selected.append(item)
            counts[channel]=counts.get(channel,0)+1
        if len(selected)>=limit:
            break
    used={item["id"] for item in selected}
    selected.extend(item for item in candidates if item["id"] not in used)
    return selected[:limit]


def generate(kind, at=None, manual=False):
    end = (at or datetime.now(timezone.utc)).astimezone(SHANGHAI)
    date_key = end.date().isoformat()
    slot = date_key if not manual else date_key + "-manual-" + end.strftime("%H%M")
    start = end-timedelta(days=7 if kind=="weekly" else 1)
    if kind=="evening":
        start=end.replace(hour=0,minute=0,second=0,microsecond=0)
    with db.write() as conn:
        prior=db.one(conn,"SELECT id FROM digests WHERE kind=? AND slot=?",(kind,slot))
        if prior:
            return prior["id"]
        items=select_items(conn,kind,start,end)
        title=f"{date_key} · {NAMES[kind]}"
        short=[f"# {title}","",f"北京时间 {start:%m月%d日 %H:%M} 至 {end:%m月%d日 %H:%M}",""]
        full=short.copy()
        if not items:
            short.append("本地已采集的报道中，此时段暂无符合条件的新事件。")
            full.extend(short[-1:])
        else:
            for number,item in enumerate(items[:10],1):
                safe_url=quote(item["url"],safe=":/?#@!$&'*+,;=%~-._")
                short.append(f"{number}. [{md_text(item['title'])}]({safe_url}) · {md_text(item['source_name'])}")
            sections={}
            for item in items:
                sections.setdefault(item["channel"],[]).append(item)
            for channel,group in sections.items():
                full.extend([f"## {md_text(channel)}",""])
                for item in group:
                    safe_url=quote(item["url"],safe=":/?#@!$&'*+,;=%~-._")
                    full.extend([f"### {md_text(item['title'])}",
                      md_text(item["summary"]) or "来源仅提供标题。",
                      f"[{md_text(item['source_name'])}]({safe_url}) · {md_text(item['published_at'])} · {md_text(item['confidence'])}",""])
            if kind=="weekly":
                research=[x for x in items if any(term in x["channel"] for term in ("开源","科学","AI"))]
                if research:
                    full.extend(["## 下周可继续跟踪的技术项目",""]+[f"- {md_text(x['title'])}（{md_text(x['source_name'])}）" for x in research[:4]])
        brief="\n".join(short)
        body="\n".join(full)
        result=conn.exec_driver_sql("INSERT INTO digests(kind,slot,title,brief,body,items_json,created_at) VALUES(?,?,?,?,?,?,?)",
                                    (kind,slot,title,brief,body,json.dumps(items,ensure_ascii=False),db.now()))
        digest_id=result.lastrowid
        if items:
            enqueue(conn,f"digest-analysis:{digest_id}","digest_analysis",[digest_id])
        audit(conn,f"已生成{NAMES[kind]}，包含 {len(items)} 个事件")
        return digest_id


class DigestRequest(StrictModel):
    kind:Literal["morning","evening","weekly"]


@router.post("/digests",status_code=201)
def create(body:DigestRequest):
    return detail(generate(body.kind,manual=True))


@router.get("/digests")
def listing():
    with db.read() as conn:
        return {"items":db.rows(conn,"""SELECT id,kind,title,brief,created_at,slot,json_array_length(items_json) AS event_count
                         FROM digests ORDER BY slot DESC,id DESC LIMIT 150""")}


@router.get("/digests/{digest_id}")
def detail(digest_id:int):
    with db.read() as conn:
        row=db.one(conn,"SELECT * FROM digests WHERE id=?",(digest_id,))
    if not row:
        raise HTTPException(404,"简报不存在")
    row["items"]=json.loads(row.pop("items_json"))
    return row


@router.get("/digests/{digest_id}/export")
def export(digest_id:int,format:Literal["md","html"]="md",edition:Literal["brief","full"]="full"):
    row=detail(digest_id)
    content=row["brief" if edition=="brief" else "body"]
    mime="text/markdown"
    if format=="html":
        sections=[]
        for line in content.splitlines():
            if line.startswith("#"):
                heading=min(3,len(line)-len(line.lstrip("#")))
                sections.append(f"<h{heading}>{html.escape(line[heading:].strip())}</h{heading}>")
            elif line:
                sections.append(f"<p>{html.escape(line)}</p>")
        links="".join(f'<li><a href="{html.escape(x["url"],quote=True)}" rel="noreferrer">{html.escape(x["title"])}</a></li>' for x in row["items"] if x["url"].startswith(("https://","http://")))
        content='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>'+html.escape(row["title"])+'</title><style>body{max-width:46rem;margin:3rem auto;padding:1rem;line-height:1.7;font-family:system-ui}p{overflow-wrap:anywhere}</style><main>'+"".join(sections)+"<h2>报道来源</h2><ul>"+links+"</ul></main></html>"
        mime="text/html"
    return Response(content,media_type=mime,headers={"Content-Disposition":f'attachment; filename="newsmaster-{digest_id}-{edition}.{format}"'})

