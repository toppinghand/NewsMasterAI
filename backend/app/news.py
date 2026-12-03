"""Local news API, archive search, personal preferences and source administration."""

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError

from . import db, news_related, news_quality, news_edits, news_health, reviewed_translation
from .workspace import DEFAULTS, SHANGHAI
from .news_catalog import CHANNELS
from .news_collect import collect, due_sources as due_sources, sources
from .news_net import public_target
from .news_store import dump, init as init

router = APIRouter()
router.include_router(news_edits.router)

# A date-only report sorts at the start of its Beijing date. No publication date
# means the reader sees the event's archive timestamp instead.
REPORT_TIME = """CASE WHEN published_precision='day' AND published_at IS NOT NULL
    THEN julianday(published_at,'+8 hours','start of day','-8 hours')
    ELSE julianday(coalesce(published_at,updated_at)) END"""


def table(conn, name):
    return bool(
        conn.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).scalar()
    )


def serialize(row, *, editorial=False):
    row = dict(row)
    for k, default in (("entities", []), ("tags", []), ("score_reasons", {})):
        row[k] = json.loads(row[k]) if row.get(k) else default
    row.pop("features", None)
    row["saved"] = bool(row["saved"])
    row["evidence_type"], row["evidence_basis"] = news_quality.evidence(
        row.pop("primary_kind", "media"), row["title"], row["summary"]
    )
    if "rank_score" in row:
        adjustment = row.pop("ai_delta", 0)
        if adjustment:
            row["score_reasons"]["AI 重要性校准"] = adjustment
        freshness = row.pop("freshness")
        preference = row.pop("preference_delta")
        if editorial:
            row["score_reasons"].pop("时效", None)
            row["score_reasons"].pop("兴趣", None)
        else:
            row["score_reasons"]["时效"] = freshness
            if preference:
                row["score_reasons"]["阅读偏好"] = preference
        row.pop("score_base")
        row["score"] = row.pop("rank_score")
    analysis = row.pop("ai_result", None)
    row["ai_evidence_types"] = []
    if analysis:
        data = json.loads(analysis)
        row["title_zh"] = data.get("title_zh") or ""
        row["summary_zh"] = data.get("summary_zh") or ""
        if any(c.get("kind") == "inference" for c in data.get("claims", []) if isinstance(c, dict)):
            row["ai_evidence_types"] = ["AI推测"]
    return row


def _query(
    conn,
    q,
    channel,
    page,
    limit,
    saved,
    scope,
    sort,
    kind,
    topic,
    tag,
    event_id=None,
    days=None,
    *,
    focus_window=None,
):
    where = []
    args = []
    has_ai = table(conn, "ai_analyses") and bool(
        conn.exec_driver_sql("SELECT 1 FROM ai_analyses LIMIT 1").scalar()
    )
    has_reviews = table(conn, "reviewed_translations") and bool(
        conn.exec_driver_sql("SELECT 1 FROM reviewed_translations LIMIT 1").scalar()
    )
    preferences = {}
    if table(conn, "app_settings"):
        preferences = {
            x[0]: json.loads(x[1])
            for x in conn.exec_driver_sql(
                "SELECT key,value FROM app_settings WHERE key IN ('blocked_topics','channel_weights')"
            )
        }
    weights = preferences.get("channel_weights", DEFAULTS["channel_weights"])
    if focus_window:
        where.append("""e.published_at>=? AND e.published_at<?
                       AND (e.published_precision='day' OR e.published_at<=?)""")
        args.extend(focus_window)
    if days is not None:
        if days not in (1, 7, 30):
            raise HTTPException(422, "时间范围支持最近 1、7 或 30 天")
        cutoff = datetime.fromisoformat(db.now()) - timedelta(days=days)
        where.append("e.updated_at>=?")
        args.append(cutoff.isoformat(timespec="seconds"))
    if event_id is None and scope == "all" and not any((q, channel, saved, tag, topic, kind)) and weights:
        where.append("""(coalesce(json_extract(?, '$.' || e.channel),1)>0
                       OR json_extract(e.score_reasons,'$.影响范围')>=18 OR json_extract(e.score_reasons,'$.重大官方消息')>0)""")
        args.append(dump(weights))
    if event_id is not None:
        where.append("e.id=?")
        args.append(event_id)
    if channel:
        where.append("e.channel=?")
        args.append(channel)
    if scope == "ai":
        where.append("e.channel='AI人工智能'")
    if scope == "history":
        where.append("e.read_at IS NOT NULL")
    if saved:
        where.append("e.saved=1")
    if topic:
        where.append("e.topic=?")
        args.append(topic)
    if tag:
        where.append("EXISTS (SELECT 1 FROM json_each(e.tags) WHERE value=?)")
        args.append(tag)
    if kind:
        where.append("""EXISTS(SELECT 1 FROM articles a JOIN sources s ON a.source_id=s.id
                     WHERE a.event_id=e.id AND s.kind=?)""")
        args.append(kind)
    phrase = (q or "").strip()
    if phrase:
        parts = re.findall(r"[\w.-]+", phrase, re.UNICODE)[:10]
        match = []
        if parts and all(len(p) >= 3 for p in parts):
            match.append("""e.id IN (SELECT a.event_id FROM article_fts f JOIN articles a ON a.id=f.rowid
                                    WHERE article_fts MATCH ?)""")
            args.append(" AND ".join('"' + p.replace('"', '""') + '"' for p in parts))
        else:
            match.append("""EXISTS(SELECT 1 FROM articles a WHERE a.event_id=e.id AND
                  (instr(lower(a.title),lower(?)) OR instr(lower(a.summary),lower(?)) OR instr(lower(a.content),lower(?))))""")
            args.extend([phrase] * 3)
        match.append("instr(lower(e.tags || e.entities || e.source_name),lower(?))")
        args.append(phrase)
        if has_ai:
            match.append("""EXISTS(SELECT 1 FROM ai_analyses z WHERE z.event_id=e.id AND z.revision=e.revision
               AND (instr(lower(json_extract(z.result_json,'$.title_zh')),lower(?)) OR instr(lower(json_extract(z.result_json,'$.summary_zh')),lower(?))))""")
            args.extend([phrase] * 2)
        if has_reviews:
            no_ai = """AND NOT EXISTS(SELECT 1 FROM ai_analyses z WHERE z.event_id=r.event_id
                    AND z.revision=r.revision)""" if has_ai else ""
            match.append(f"""EXISTS(SELECT 1 FROM current_reviewed_translations r WHERE r.event_id=e.id {no_ai}
                AND (instr(lower(r.title_zh),lower(?)) OR instr(lower(r.summary_zh),lower(?))))""")
            args.extend([phrase] * 2)
        where.append("(" + " OR ".join(match) + ")")
    if event_id is None and not (q or saved or scope == "history") and preferences.get("blocked_topics"):
        where.append("""(json_extract(e.score_reasons,'$.影响范围')>=18 OR NOT EXISTS(
          SELECT 1 FROM json_each(?) b WHERE b.value<>'' AND instr(lower(e.title||' '||e.summary||' '||e.topic||' '||e.entities),lower(b.value))))""")
        args.append(dump(preferences["blocked_topics"]))
    predicate = " WHERE " + " AND ".join(where) if where else ""
    total = conn.exec_driver_sql("SELECT COUNT(*) FROM events e" + predicate, tuple(args)).scalar()
    if not total:
        return {"items": [], "total": 0, "page": page, "limit": limit}
    provenance = "AND z.provenance IN ('openai','compatible')" if focus_window else ""
    ai_join = (
        f"""LEFT JOIN ai_analyses ai ON ai.id = (SELECT z.id FROM ai_analyses z
                WHERE z.event_id=e.id AND z.revision=e.revision {provenance} ORDER BY z.tier DESC,z.id DESC LIMIT 1)"""
        if has_ai
        else ""
    )
    ai = "ai.result_json" if has_ai else "NULL"
    freshness = """CASE WHEN e.published_at IS NULL AND NOT EXISTS(SELECT 1 FROM articles a WHERE a.event_id=e.id AND a.updated_at IS NOT NULL)
      THEN 0 WHEN julianday('now')-julianday(e.updated_at)<0.25 THEN 20 WHEN julianday('now')-julianday(e.updated_at)<1 THEN 16
      WHEN julianday('now')-julianday(e.updated_at)<3 THEN 10 WHEN julianday('now')-julianday(e.updated_at)<7 THEN 5 ELSE 0 END"""
    ranked = """CASE feedback WHEN 'dislike' THEN -18 WHEN 'like' THEN 4 ELSE 0 END
      +min(4,coalesce(eng.n,0))
      +cast(round((coalesce(json_extract(?, '$.' || e.channel),1)-1)*8) AS INTEGER)"""
    score_base = "e.score"
    rank = "score_base - coalesce(json_extract(score_reasons,'$.时效'),0) + freshness + preference_delta + ai_delta"
    order = {"recent": "updated_at DESC", "published": f"{REPORT_TIME} DESC"}.get(
        sort, "rank_score DESC, updated_at DESC"
    )
    if scope == "history":
        order = "read_at DESC"
    if focus_window:
        # score_for caps its stored total at 100. Recover its components before
        # removing time and interest, so two capped reports retain their factual differences.
        score_base = """(CASE WHEN e.score=100 AND json_type(e.score_reasons,'$.基础分')='integer'
            THEN (SELECT sum(value) FROM json_each(e.score_reasons) WHERE type IN ('integer','real'))
            ELSE e.score END - coalesce(json_extract(e.score_reasons,'$.时效'),0)
            - coalesce(json_extract(e.score_reasons,'$.兴趣'),0))"""
        rank = "score_base + ai_delta"
        order = f"rank_score DESC, {REPORT_TIME} DESC"
    records = db.rows(
        conn,
        f"""WITH engaged AS MATERIALIZED (
        SELECT channel,count(*) AS n FROM events INDEXED BY event_engaged WHERE saved OR feedback='like' GROUP BY channel
      ), filtered AS (
        SELECT e.*,(SELECT s.kind FROM articles a JOIN sources s ON s.id=a.source_id WHERE a.url=e.origin_url) AS primary_kind,
          {ai} AS ai_result,{freshness} AS freshness,{ranked} AS preference_delta,{score_base} AS score_base
        FROM events e {ai_join} LEFT JOIN engaged eng ON eng.channel=e.channel{predicate}
      ), adjusted AS (
        SELECT *, CASE WHEN json_type(ai_result,'$.importance')='integer' AND json_array_length(ai_result,'$.claims')>0
          THEN cast(round((json_extract(ai_result,'$.importance')-score_base)*0.15) AS INTEGER) ELSE 0 END AS ai_delta
        FROM filtered
      )
      SELECT *, min(100,max(0,{rank})) AS rank_score FROM adjusted
      ORDER BY {order},id DESC LIMIT ? OFFSET ?""",
        (dump(weights), *args, limit, (page - 1) * limit),
    )
    items = [serialize(r, editorial=bool(focus_window)) for r in records]
    if has_reviews:
        reviewed_translation.add_to_page(conn, items, has_ai=has_ai)
    return {
        "items": items,
        "total": total,
        "page": page,
        "limit": limit,
    }


def list_events(
    q="",
    channel="",
    page=1,
    limit=30,
    saved=False,
    scope="all",
    sort="score",
    kind="",
    topic="",
    tag="",
    days=None,
):
    with db.read() as conn:
        return _query(conn, q, channel, page, limit, saved, scope, sort, kind, topic, tag, days=days)


@router.get("/home-news")
def home_news():
    now = datetime.fromisoformat(db.now())
    midnight = now.astimezone(SHANGHAI).replace(hour=0, minute=0, second=0, microsecond=0)
    window = [
        t.astimezone(timezone.utc).isoformat(timespec="seconds")
        for t in (midnight, midnight + timedelta(days=1), now)
    ]
    with db.read() as conn:
        # Both sections must describe the same archive even if a collector commits between reads.
        conn.exec_driver_sql("BEGIN")
        options = dict(
            q="", channel="", page=1, saved=False, scope="all", sort="score", kind="", topic="", tag=""
        )
        candidates = _query(conn, limit=1, focus_window=window, **options)["items"]
        focus = candidates[0] if candidates else None
        highlights = _query(conn, limit=6, days=1, **options)["items"]
        period = "24h"
        if not highlights:
            highlights = _query(conn, limit=6, **options)["items"]
            period = "archive"
        chosen = [r for r in highlights if not focus or r["id"] != focus["id"]][:5]
        by_id = {r["id"]: r for r in chosen}
        if chosen:
            placeholders = ",".join("?" for _ in chosen)
            ordering = conn.exec_driver_sql(
                f"SELECT id FROM events WHERE id IN ({placeholders}) ORDER BY {REPORT_TIME} DESC,id DESC",
                tuple(by_id),
            )
            chosen = [by_id[eid] for (eid,) in ordering]
    return {
        "date": midnight.date().isoformat(),
        "focus": focus,
        "highlights": chosen,
        "highlights_period": period,
    }


@router.get("/events")
def event_list(
    q: str = Query("", max_length=200),
    channel: str = "",
    page: int = Query(1, ge=1, le=100000),
    limit: int = Query(30, ge=1, le=200),
    saved: bool = False,
    scope: str = "all",
    sort: str = "score",
    kind: str = "",
    topic: str = "",
    tag: str = "",
    days: int | None = None,
):
    return list_events(q, channel, page, limit, saved, scope, sort, kind, topic, tag, days)


def resolve_event(conn, event_id):
    target = conn.exec_driver_sql("SELECT target_id FROM event_aliases WHERE old_id=?", (event_id,)).scalar()
    return target or event_id


@router.get("/events/{event_id}")
def detail(event_id: int):
    with db.read() as conn:
        event_id = resolve_event(conn, event_id)
        info = _query(conn, "", "", 1, 1, False, "all", "score", "", "", "", event_id)["items"]
        if not info:
            raise HTTPException(404, "事件不存在")
        item = info[0]
        item["articles"] = db.rows(
            conn,
            """SELECT a.id,a.source_id,a.title,a.url,a.summary,a.content,a.agency,a.author,
           a.published_at,a.published_precision,a.occurred_at,a.updated_at,a.collected_at,s.name AS source_name,s.kind,s.adapter FROM articles a
           JOIN sources s ON s.id=a.source_id WHERE a.event_id=? ORDER BY coalesce(a.updated_at,a.published_at,a.collected_at) DESC""",
            (event_id,),
        )
        provenance = db.rows(
            conn,
            """SELECT af.article_id,s.name FROM article_feeds af
            JOIN articles a ON a.id=af.article_id JOIN sources s ON s.id=af.source_id
            WHERE a.event_id=? ORDER BY af.first_seen""",
            (event_id,),
        )
        seen = {}
        for feed in provenance:
            seen.setdefault(feed["article_id"], []).append(feed["name"])
        for article in item["articles"]:
            article["observed_via"] = seen.get(article["id"], [article["source_name"]])
            article["evidence_type"], article["evidence_basis"] = news_quality.evidence(
                article["kind"], article["title"], article["summary"]
            )
            article["announced_at"] = news_quality.announced(article, article.pop("adapter"), article["kind"])
            article["announced_precision"] = (
                article["published_precision"] if article["announced_at"] else None
            )
        item["timeline"] = db.rows(
            conn,
            """SELECT article_id,revision,at,title,summary FROM event_timeline
           WHERE event_id=? ORDER BY at DESC,revision DESC""",
            (event_id,),
        )
        item["related"] = news_related.related_index.related(conn, event_id, 5)
        item["editorial_history"] = db.rows(
            conn,
            """SELECT id,action,target_id,other_id,reason,created_at,undone_at,undo_reason
                              FROM news_event_edits WHERE target_id=? OR other_id=? ORDER BY id DESC""",
            (event_id, event_id),
        )
        return item


class Feedback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["save", "unsave", "read", "like", "dislike", "clear", "tags"]
    tags: list[str] = Field(default_factory=list, max_length=24)


@router.post("/events/{event_id}/feedback")
def feedback(event_id: int, data: Feedback):
    mapping = {
        "save": ("saved", 1),
        "unsave": ("saved", 0),
        "read": ("read_at", db.now()),
        "like": ("feedback", "like"),
        "dislike": ("feedback", "dislike"),
        "clear": ("feedback", ""),
    }
    if data.action == "tags":
        if any(len(x.strip()) > 40 for x in data.tags):
            raise HTTPException(422, "单个标签最多40个字符")
        key, value = "tags", dump(list(dict.fromkeys(x.strip() for x in data.tags if x.strip())))
    else:
        key, value = mapping[data.action]
    with db.write() as conn:
        event_id = resolve_event(conn, event_id)
        if not conn.exec_driver_sql(f"UPDATE events SET {key}=? WHERE id=?", (value, event_id)).rowcount:
            raise HTTPException(404, "事件不存在")
    return {"ok": True, "id": event_id}


@router.get("/channels")
def channels():
    return {"items": CHANNELS}


@router.get("/sources")
def get_sources():
    return {"items": sources()}


@router.get("/sources/quality")
def source_quality(days: int = Query(30, ge=1, le=365)):
    return news_quality.report(days)


@router.get("/sources/health")
def source_health():
    return news_health.report()


Kinds = Literal["official", "media", "wire", "community", "research", "aggregator"]


class SourceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=8, max_length=2048)
    channel: str = "全球要闻"
    kind: Kinds = "media"
    interval_minutes: int = Field(15, ge=5, le=10080)


class SourceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    interval_minutes: int | None = Field(None, ge=5, le=10080)


@router.post("/sources", status_code=201)
async def add_source(data: SourceInput):
    if data.channel not in CHANNELS or not data.name.strip():
        raise HTTPException(422, "请填写来源名并选择已有频道")
    if re.search(r"(?i)[?&](?:key|token|access_token|secret|api_?key|signature|password)=", data.url):
        raise HTTPException(422, "新闻源地址仅支持无需凭据的公开订阅")
    try:
        await public_target(data.url)
    except (OSError, ValueError, TimeoutError):
        raise HTTPException(422, "来源须为可解析的公网 HTTP(S) 订阅地址")
    try:
        with db.write() as conn:
            ident = conn.exec_driver_sql(
                """INSERT INTO sources(name,url,channel,kind,interval_minutes)
                 VALUES(?,?,?,?,?)""",
                (data.name.strip(), data.url.strip(), data.channel, data.kind, data.interval_minutes),
            ).lastrowid
    except IntegrityError:
        raise HTTPException(409, "已有相同地址的新闻源")
    return {"id": ident, "ok": True}


@router.patch("/sources/{source_id}")
def update_source(source_id: int, data: SourceSettings):
    changes = data.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(422, "请选择需要修改的选项")
    # Preserve upstream Retry-After when changing frequency or resuming a source.
    cols = ",".join(k + "=?" for k in changes)
    with db.write() as conn:
        old = db.one(conn, "SELECT enabled FROM sources WHERE id=?", (source_id,))
        if not old:
            raise HTTPException(404, "新闻源不存在")
        if "enabled" in changes and changes["enabled"] != bool(old["enabled"]):
            conn.exec_driver_sql(
                """UPDATE source_checks SET state='pending',reason=?,probe_state='none',
                   next_probe_at=NULL,issue_since=NULL WHERE source_id=?""",
                ("重新启用，等待采集核验" if changes["enabled"] else "来源已停用", source_id),
            )
            if not changes["enabled"]:
                conn.exec_driver_sql("UPDATE sources SET lease_key=NULL WHERE id=?", (source_id,))
        count = conn.exec_driver_sql(
            f"""UPDATE sources SET {cols},next_fetch=CASE WHEN retry_after_until>? OR
           last_error LIKE '%HTTP 429%' OR last_error LIKE '%限流%' OR last_error='HTTP 503'
           THEN next_fetch ELSE '' END WHERE id=?""",
            (*changes.values(), db.now(), source_id),
        ).rowcount
        if not count:
            raise HTTPException(404, "新闻源不存在")
    return {"ok": True}


@router.post("/sources/{source_id}/collect")
async def manual_collect(source_id: int):
    return await collect(source_id, force=True)
