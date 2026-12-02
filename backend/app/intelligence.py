"""模型、预算与通知 API 及调度入口。真实付费、真实通知均需用户自行启用。"""

from datetime import date, datetime, timedelta, timezone
import json
import os
import re
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import db
from . import intelligence_ai as ai
from . import intelligence_store as ledger
from . import intelligence_transport as transport
from . import intelligence_notifications as outbox

router = APIRouter()
init = ledger.init
flush_notifications = outbox.flush_notifications
notify_system = outbox.notify_system
notify_tracking = outbox.notify_tracking


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Budget(ConfigModel):
    cycle_start: date
    cycle_end: date
    limit_usd: float = Field(gt=0, le=1_000_000)
    regular_usd: float = Field(ge=0, le=1_000_000)
    reserve_usd: float = Field(ge=0, le=1_000_000)
    buffer_usd: float = Field(ge=5, le=1_000_000)
    external_spent_usd: float = Field(ge=0, le=1_000_000)
    manual_remaining_usd: float | None = Field(default=None, ge=0, le=1_000_000)


class Tier(ConfigModel):
    tier: Literal[1, 2, 3]
    model: str = Field(max_length=160, pattern=r"^[A-Za-z0-9._:/-]*$")
    input_price: float = Field(ge=0, le=10000)
    cached_price: float = Field(ge=0, le=10000)
    output_price: float = Field(ge=0, le=10000)
    max_output_tokens: int = Field(ge=128, le=16000)
    daily_limit: int = Field(ge=0, le=20000)
    reasoning: Literal["", "none", "low", "medium", "high", "xhigh"] = ""


class ModelOptions(ConfigModel):
    enabled: bool
    base_url: str = Field(max_length=300)
    tiers: list[Tier]


class NotifyOptions(ConfigModel):
    enabled: bool
    quiet_start: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    quiet_end: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    break_quiet: bool
    daily_limit: int = Field(ge=0, le=200)
    s_score: int = Field(ge=0, le=100)
    a_score: int = Field(ge=0, le=100)


class Reconciliation(ConfigModel):
    actual_usd: float = Field(ge=0, le=1_000_000)


class ModelTest(ConfigModel):
    tier: Literal[1, 2, 3]
    event_id: int | None = Field(default=None, gt=0)


class RetryLater(RuntimeError):
    def __init__(self, seconds):
        super().__init__("模型请求稍后重试")
        self.retry_after_seconds = seconds


def merge(cls, old, changes):
    if set(changes) - set(cls.model_fields):
        raise HTTPException(422, "含未知或只读配置项")
    try:
        return cls.model_validate(
            {**{k: v for k, v in old.items() if k in cls.model_fields}, **changes}
        ).model_dump(mode="json")
    except ValidationError:
        raise HTTPException(422, "参数类型、数值范围或日期格式无效") from None


@router.get("/budget")
def get_budget():
    return ledger.budget_view()


@router.put("/budget")
def put_budget(changes: dict):
    with db.write() as conn:
        old = ledger.settings(conn, "budget")
        cfg = merge(Budget, old, changes)
        if (
            cfg["cycle_start"] >= cfg["cycle_end"]
            or cfg["limit_usd"] < cfg["regular_usd"] + cfg["reserve_usd"] + cfg["buffer_usd"]
        ):
            raise HTTPException(422, "请检查周期、常规预算、储备及安全缓冲总额")
        if (
            (cfg["cycle_start"], cfg["cycle_end"]) != (old["cycle_start"], old["cycle_end"])
            and old["manual_remaining_usd"] is not None
            and "manual_remaining_usd" not in changes
        ):
            cfg["manual_remaining_usd"] = None
        cfg["manual_spent_baseline"] = old["manual_spent_baseline"]
        cfg["manual_external_baseline"] = old.get("manual_external_baseline", 0)
        if "manual_remaining_usd" in changes:
            cfg["manual_spent_baseline"] = ledger.snapshot(conn, cfg)["spent"]
            cfg["manual_external_baseline"] = ledger.micros(cfg["external_spent_usd"])
        ledger.save(conn, "budget", cfg, changes.keys())
    return get_budget()


@router.get("/models")
def get_models():
    with db.read() as conn:
        cfg = ledger.settings(conn, "models")
    return {**cfg, "key_configured": bool(os.getenv("OPENAI_API_KEY"))}


@router.post("/budget/usage/{usage_id}/reconcile")
def reconcile(usage_id: int, body: Reconciliation):
    with db.write() as conn:
        row = db.one(conn, "SELECT status,created_at FROM api_usage WHERE id=?", (usage_id,))
        if not row:
            raise HTTPException(404, "未找到这笔请求")
        old_hold = row["status"] == "reserved" and datetime.fromisoformat(row["created_at"]) < datetime.now(
            timezone.utc
        ) - timedelta(minutes=5)
        if row["status"] != "uncertain" and not old_hold:
            raise HTTPException(409, "仅可对计费未知且不再执行的请求进行核对")
        conn.exec_driver_sql(
            "UPDATE api_usage SET status='reconciled',actual_micros=?,finished_at=?,error='' WHERE id=?",
            (ledger.micros(body.actual_usd), db.now(), usage_id),
        )
        conn.exec_driver_sql(
            "INSERT INTO intelligence_audit(section,created_at,fields) VALUES(?,?,?)",
            ("budget", db.now(), f"reconciled_usage_{usage_id}"),
        )
    return get_budget()


@router.put("/models")
def put_models(changes: dict):
    queued = 0
    with db.write() as conn:
        old = ledger.settings(conn, "models")
        cfg = merge(ModelOptions, old, changes)
        try:
            cfg["base_url"] = transport.verified_base(cfg["base_url"], "openai")
        except ValueError:
            raise HTTPException(422, "模型服务地址无效或未经本机私有配置授权") from None
        if sorted(t["tier"] for t in cfg["tiers"]) != [1, 2, 3]:
            raise HTTPException(422, "请分别配置三级模型")
        for t in cfg["tiers"]:
            if t["model"] and (
                t["input_price"] <= 0 or t["output_price"] <= 0 or t["cached_price"] > t["input_price"]
            ):
                raise HTTPException(422, "已选择模型须提供有效的输入、缓存及输出单价")
        same_base = cfg["base_url"] == old["base_url"]
        cfg["verified_models"] = old["verified_models"] if same_base else []
        cfg["verified_at"] = old["verified_at"] if same_base else None
        if cfg["enabled"]:
            names = {t["model"] for t in cfg["tiers"] if t["model"]}
            if not os.getenv("OPENAI_API_KEY") or not names or not names.issubset(cfg["verified_models"]):
                raise HTTPException(409, "启用前须配置密钥、核验账户模型列表，并填写可用模型及其真实价格")
        ledger.save(conn, "models", cfg, changes.keys())
        if cfg["enabled"] and not old["enabled"]:
            queued = queue_recent_analyses(conn)
    return {**get_models(), "backfill_queued": queued}


def queue_recent_analyses(conn):
    from .scheduler import MAX_QUEUE
    from .workspace import enqueue

    occupied = conn.exec_driver_sql(
        "SELECT count(*) FROM jobs WHERE status IN ('pending','running')"
    ).scalar_one()
    limit = min(50, max(0, MAX_QUEUE - occupied))
    if limit == 0:
        return 0
    candidates = db.rows(
        conn,
        """SELECT e.id,e.revision FROM events e
        WHERE EXISTS(SELECT 1 FROM articles a WHERE a.event_id=e.id AND julianday(coalesce(a.updated_at,a.published_at))
                     BETWEEN julianday('now','-36 hours') AND julianday('now'))
        AND NOT EXISTS(SELECT 1 FROM api_usage u WHERE u.work_key='event:'||e.id||':'||e.revision
                       AND u.status NOT IN ('retryable','incompatible'))
        AND NOT EXISTS(SELECT 1 FROM ai_analyses z WHERE z.event_id=e.id AND z.revision=e.revision)
        ORDER BY e.score DESC,e.updated_at DESC,e.id DESC LIMIT ?""",
        (limit,),
    )
    queued = 0
    for row in candidates:
        key = f"analysis-only:{row['id']}:{row['revision']}"
        if enqueue(conn, key, "analysis_only", [row["id"]]):
            queued += 1
        else:
            queued += conn.exec_driver_sql(
                """UPDATE jobs SET status='pending',attempts=0,due_at=?,
                finished_at=NULL,error='' WHERE job_key=? AND status IN ('done','failed')""",
                (db.now(), key),
            ).rowcount
    return queued


@router.post("/models/verify")
async def verify_models():
    cfg = get_models()
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        raise HTTPException(409, "请在本机私有配置中设置 OPENAI_API_KEY 并重新启动")
    try:
        base = transport.verified_base(cfg["base_url"], "openai")
        res = await transport.send_http("GET", base + "/models", {"Authorization": "Bearer " + key})
        if res.status_code != 200:
            raise HTTPException(502, f"模型列表请求失败 HTTP {res.status_code}")
        data = res.json()["data"]
        names = sorted(
            {
                m["id"]
                for m in data
                if isinstance(m, dict)
                and isinstance(m.get("id"), str)
                and re.fullmatch("[A-Za-z0-9._:/-]{1,160}", m["id"])
            }
        )
        if not names:
            raise ValueError("empty")
    except (httpx.HTTPError, OSError, ValueError, TypeError, KeyError):
        raise HTTPException(502, "模型列表不可用，请检查密钥、网络和服务端点") from None
    with db.write() as conn:
        fresh = ledger.settings(conn, "models")
        if fresh["base_url"] != base:
            raise HTTPException(409, "核验过程中服务地址发生更改，请重试")
        fresh.update(verified_models=names, verified_at=db.now())
        if any(t["model"] and t["model"] not in names for t in fresh["tiers"]):
            fresh["enabled"] = False
        ledger.save(conn, "models", fresh, ["verified_models"])
    return get_models()


@router.get("/notifications")
def notifications():
    return outbox.notifications_view()


@router.post("/models/test")
async def paid_model_test(body: ModelTest):
    cfg = get_models()
    tier = next(t for t in cfg["tiers"] if t["tier"] == body.tier)
    if not cfg["key_configured"] or not tier["model"] or tier["model"] not in cfg["verified_models"]:
        raise HTTPException(409, "请先核验并保存该级模型、价格及凭据")
    event_id = body.event_id
    if event_id is None:
        with db.read() as conn:
            event_id = conn.exec_driver_sql("""SELECT event_id FROM articles WHERE published_at IS NOT NULL
                AND julianday(published_at)<=julianday('now') ORDER BY published_at DESC, id DESC LIMIT 1""").scalar()
    event, records = ai.event_material(event_id) if event_id else (None, [])
    if not records:
        raise HTTPException(404, "没有可供验收的公开报道")
    key = f"test:{tier['model']}:{event_id}:{event['revision']}"
    payload, sources, estimate = ai.make_request(
        tier, records, "以这份公开资料验收中文摘要、事实类型和来源。", min(1000, tier["max_output_tokens"])
    )
    try:
        with db.write() as conn:
            ident = ledger.reserve(conn, key, tier["model"], "test", event_id, None, estimate, tier)
    except ledger.Gate as exc:
        errors = {
            "already_processed": "同一模型与事件版本已经测试或留有待核对请求",
            "test_budget": "会超过本周期 1 美元测试预算",
            "cooldown": "请等限流冷却后重试",
            "daily_limit": "该级模型已到当日上限",
            "budget": "当前可用授权预算不足",
        }
        raise HTTPException(409, errors.get(str(exc), "当前配置禁止该次测试")) from None
    result = await ai.execute(
        ident,
        key,
        event["revision"],
        event_id,
        None,
        tier,
        payload,
        sources,
        cfg["base_url"],
        publish=False,
    )
    return {**result, "model": tier["model"], "event_id": event_id, "sources": sources}


@router.put("/notifications/settings")
def put_notifications(changes: dict):
    with db.write() as conn:
        old = ledger.settings(conn, "notifications")
        cfg = merge(NotifyOptions, old, changes)
        if cfg["s_score"] < cfg["a_score"]:
            raise HTTPException(422, "S 级阈值必须大于或等于 A 级阈值")
        if cfg["enabled"] and not os.getenv("BARK_DEVICE_KEY"):
            raise HTTPException(409, "请在本机私有配置中设置 BARK_DEVICE_KEY 并重新启动")
        if old["enabled"] and not cfg["enabled"]:
            conn.exec_driver_sql("""UPDATE notifications SET status='cancelled',error='用户关闭了外发'
                                  WHERE status IN ('queued','retry')""")
        ledger.save(conn, "notifications", cfg, changes.keys())
    return notifications()


@router.post("/notifications/test")
async def test_push():
    key = "test:" + uuid4().hex
    status = outbox.enqueue(key, "NewsMasterAI · 测试通知", "已从本机新闻工作台发起 Bark 测试。", "A")
    if status != "queued":
        raise HTTPException(409, "启用 Bark 并配置设备密钥后可发送真实测试通知")
    with db.read() as conn:
        ident = conn.exec_driver_sql(
            "SELECT id FROM notifications WHERE notification_key=?", (key,)
        ).scalar_one()
    item = outbox.claim(ident)
    status = await outbox.deliver(item, outbox.BarkProvider()) if item else "queued"
    return {"id": ident, "status": status}


@router.get("/events/{event_id}/analysis")
def event_analyses(event_id: int):
    return ai.analyses("event_id", event_id)


@router.get("/digests/{digest_id}/analysis")
def digest_analyses(digest_id: int):
    return ai.analyses("digest_id", digest_id)


async def process_event(event_id: int):
    event, records = ai.event_material(event_id)
    if not event or not ai.recent_sources(records):
        return {"status": "stale"}
    outbox.send_event(event, records, immediate=True)
    result = await analyze_material(event, records)
    if result["status"] in ("budget", "daily_budget"):
        notify_system(
            "budget:" + ledger.local_today().isoformat(),
            "本机预算或当日常规配额已用尽，新闻采集与本地筛选继续运行。",
        )
    outbox.send_event(event, records, result.get("result"))
    if result["status"] in ("retryable", "cooldown"):
        raise RetryLater(result.get("retry_after_seconds", 120))
    return result


async def process_analysis_only(event_id: int):
    event, records = ai.event_material(event_id)
    if not event or not ai.recent_sources(records):
        return {"status": "stale"}
    result = await analyze_material(event, records)
    if result["status"] in ("retryable", "cooldown"):
        raise RetryLater(result.get("retry_after_seconds", 120))
    return result


async def analyze_material(event, records):
    event_id = event["id"]
    conflict = any(
        re.search(r"\b(denies|disputed|disagrees|conflict)\b|否认|争议|反驳", r["title"], re.I)
        for r in records
    )
    return await ai.analyze(
        f"event:{event_id}:{event['revision']}",
        event["revision"],
        event_id,
        None,
        records,
        event["score"],
        conflict,
        independent=event.get("independent_count", 1),
    )


async def process_digest(digest_id: int, kind: str, body: str):
    # 根据简报快照中的报道标识定位来源，标题和 Markdown 中的链接不能注入资料。
    with db.read() as conn:
        digest = db.one(conn, "SELECT * FROM digests WHERE id=?", (digest_id,))
        if not digest:
            return {"status": "no_digest"}
        if digest.get("slot"):
            scheduled = date.fromisoformat(digest["slot"][:10])
            if (ledger.local_today() - scheduled).days > 1:
                return {"status": "archived"}
        members = json.loads(digest["items_json"])
        ids = list(dict.fromkeys(i["article_id"] for i in members if i.get("article_id")))[:60]
        entries = (
            db.rows(
                conn,
                f"""SELECT a.id,a.title,a.url,a.summary,a.published_at,s.name,s.kind
          FROM articles a JOIN sources s ON s.id=a.source_id WHERE a.id IN ({",".join("?" for _ in ids)})""",
                tuple(ids),
            )
            if ids
            else []
        )
        by_id = {r["id"]: r for r in entries}
        records = []
        for item in members:
            article = by_id.get(item.get("article_id"))
            if not article or item.get("url") != article["url"]:
                continue
            title = item.get("original_title") or item.get("title")
            if not title:
                continue
            # 旧版已翻译的简报可能没有原文摘要。用可追溯的快照标题即可。
            summary = (
                item.get("original_summary", "") if item.get("original_title") else item.get("summary", "")
            )
            records.append(
                {
                    **article,
                    "title": title,
                    "summary": summary,
                    "published_at": item.get("published_at"),
                    "name": item.get("source_name") or article["name"],
                    "kind": item.get("source_kind") or article["kind"],
                }
            )
    names = {"morning": "早报", "evening": "晚报", "weekly": "周报"}
    name = names.get(kind, kind)
    # 本地简报独立于云端生成。无凭据时仍可阅读或收到本地标题。
    result = await ai.analyze(f"digest:{digest_id}", 1, None, digest_id, records, 95)
    summary = (
        (result.get("result") or {}).get("summary_zh")
        or "；".join(r["title"] for r in records[:3])
        or "本时段暂无可核验原文的新增报道。"
    )
    outbox.enqueue(
        f"digest:{digest_id}",
        f"NewsMasterAI · {name}",
        summary[:750],
        "A",
        records[0]["url"] if records else None,
    )
    if result["status"] in ("retryable", "cooldown"):
        raise RetryLater(result.get("retry_after_seconds", 120))
    return result


def fence_after_restore(conn):
    for key in ("models", "notifications"):
        cfg = ledger.settings(conn, key)
        cfg["enabled"] = False
        ledger.save(conn, key, cfg, ["restore_disabled"])
    conn.exec_driver_sql(
        """UPDATE api_usage SET status='uncertain',error='备份恢复，计费待核对' WHERE status='reserved'"""
    )
    conn.exec_driver_sql(
        """UPDATE notifications SET status='cancelled',error='备份恢复，旧队列已关闭' WHERE status IN ('queued','retry')"""
    )
    conn.exec_driver_sql(
        """UPDATE notifications SET status='uncertain',error='备份恢复，送达待核对' WHERE status='sending'"""
    )
