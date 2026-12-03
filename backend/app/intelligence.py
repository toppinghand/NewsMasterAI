"""模型、预算与通知 API 及调度入口。真实付费、真实通知均需用户自行启用。"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import re
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import db, credentials, intelligence_catalog as catalog
from . import intelligence_ai as ai
from . import intelligence_store as ledger
from . import intelligence_transport as transport
from . import intelligence_notifications as outbox
from . import intelligence_notice_text as notice_text
from . import intelligence_renewal as renewal
from . import intelligence_batches as batches
from .metrics import MAX_MODEL_CONCURRENCY

router = APIRouter()
router.include_router(batches.router)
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
    daily_pacing: Literal["even", "news_volume"] = "even"
    reserve_usd: float = Field(ge=0, le=1_000_000)
    buffer_usd: float = Field(ge=5, le=1_000_000)
    external_spent_usd: float = Field(ge=0, le=1_000_000)
    manual_remaining_usd: float | None = Field(default=None, ge=0, le=1_000_000)
    platform_spent_usd: float | None = Field(default=None, ge=0, le=1_000_000)


class RenewalConfirmation(ConfigModel):
    token: str = Field(pattern=r"^[a-f0-9]{64}$", max_length=64)
    grant_usd: Decimal = Field(gt=0, le=1_000_000, decimal_places=2)
    remaining_usd: Decimal | None = Field(default=None, ge=0, le=1_000_000, decimal_places=2)


class Tier(ConfigModel):
    tier: Literal[1, 2, 3]
    model: str = Field(max_length=160, pattern=r"^[A-Za-z0-9._:/-]*$")
    input_price: float = Field(ge=0, le=10000)
    cached_price: float = Field(ge=0, le=10000)
    output_price: float = Field(ge=0, le=10000)
    max_output_tokens: int = Field(ge=128, le=16000)
    daily_limit: int = Field(ge=0, le=20000)
    reasoning: Literal["", "none", "low", "medium", "high", "xhigh", "max"] = ""
    max_input_tokens: int = Field(default=12000, ge=4096, le=64000)
    timeout_seconds: int = Field(default=60, ge=5, le=120)
    retries: int = Field(default=2, ge=0, le=2)
    concurrency: int = Field(default=4, ge=1, le=MAX_MODEL_CONCURRENCY)
    allow_fallback: bool = True
    price_checked_at: date | None = None
    cache_write_price: float | None = Field(default=None, gt=0, le=20000)


class ModelOptions(ConfigModel):
    enabled: bool
    tier1_budget_only: bool = Field(default=False, strict=True)
    base_url: str = Field(max_length=300)
    tiers: list[Tier]
    mode: Literal["economy", "balanced", "quality"] = "balanced"


class NotifyOptions(ConfigModel):
    enabled: bool
    quiet_start: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    quiet_end: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    break_quiet: bool
    daily_limit: int = Field(ge=0, le=200)
    s_score: int = Field(ge=0, le=100)
    a_score: int = Field(ge=0, le=100)
    a_mode: Literal["immediate", "digest"] = "immediate"


class Reconciliation(ConfigModel):
    actual_usd: float = Field(ge=0, le=1_000_000)


class ModelTest(ConfigModel):
    tier: Literal[1, 2, 3]
    event_id: int | None = Field(default=None, gt=0)


Mode = Literal["economy", "balanced", "quality"]


class Profile(ConfigModel):
    mode: Mode = "balanced"


@router.get("/models/recommendations")
def recommendations(mode: Mode = "balanced"):
    return catalog.recommend(get_models(), mode, ledger.local_today())


@router.post("/models/recommendations/apply")
def apply_recommendations(body: Profile):
    profile = recommendations(body.mode)
    if not profile["available"]:
        raise HTTPException(409, profile["notes"][0])
    return put_models({"mode": body.mode, "tiers": profile["tiers"], "enabled": False})


class RetryLater(RuntimeError):
    @classmethod
    def check(cls, result):
        if result["status"] in {"retryable", "cooldown", "concurrency"}:
            raise cls(result)

    def __init__(self, result):
        state = result["status"]
        self.attempted = state == "retryable"
        self.exhausted = state == "retries_exhausted"
        self.retry_after_seconds = result.get("retry_after_seconds", 120)
        # 只记录本地定义的原因。远端错误文本可能含请求内容或凭据。
        reason = {
            "concurrency": "等待模型并发空位，本轮未发起请求",
            "cooldown": "等待模型请求冷却，本轮未发起请求",
            "retryable": "模型请求暂时失败",
            "retries_exhausted": "模型请求暂时失败",
        }[state]
        if (self.attempted or self.exhausted) and result.get("error") in ai.PUBLIC_RETRY_ERRORS:
            reason = result["error"]
        if self.exhausted:
            reason = f"已达模型重试上限，上次原因：{reason}"
        super().__init__(reason)


def merge(cls, old, changes):
    if set(changes) - set(cls.model_fields):
        raise HTTPException(422, "含未知或只读配置项")
    try:
        return cls.model_validate(
            {**{k: v for k, v in old.items() if k in cls.model_fields}, **changes}
        ).model_dump(mode="json")
    except ValidationError as exc:
        if cls is ModelOptions and any(
            issue["loc"][-1:] == ("concurrency",)
            for issue in exc.errors(include_input=False, include_url=False, include_context=False)
        ):
            raise HTTPException(422, f"各级模型的并发上限须为 1～{MAX_MODEL_CONCURRENCY} 的整数") from None
        raise HTTPException(422, "参数类型、数值范围或日期格式无效") from None


@router.get("/budget")
def get_budget():
    return ledger.budget_view()


def _save_budget(conn, old, changes, identity, draft=None):
    cfg = old | merge(Budget, old, changes)
    if draft is None and changes.keys() == {"daily_pacing"}:
        # 分配策略与账户核对独立；余额是否可用仍由快照所属凭据决定。
        ledger.save(conn, "budget", {**old, "daily_pacing": cfg["daily_pacing"]}, changes)
        return
    distributable = max(0, Decimal(str(cfg["limit_usd"])) - Decimal(str(cfg["buffer_usd"])))
    allocated = Decimal(str(cfg["regular_usd"])) + Decimal(str(cfg["reserve_usd"]))
    if cfg["cycle_start"] >= cfg["cycle_end"] or allocated > distributable:
        raise HTTPException(422, "请检查周期、常规预算、储备及安全缓冲总额")
    changed_cycle = (cfg["cycle_start"], cfg["cycle_end"]) != (old["cycle_start"], old["cycle_end"])
    changed_account = old["manual_account_identity"] != identity
    if draft:
        cfg["renewal_anchor_day"] = draft["anchor_day"]
        cfg["renewal_weights"] = [draft["regular_weight"], draft["reserve_weight"]]
    else:
        if cfg["cycle_end"] != old["cycle_end"]:
            cfg["renewal_anchor_day"] = date.fromisoformat(cfg["cycle_end"]).day
        if any(cfg[k] != old[k] for k in ("regular_usd", "reserve_usd")):
            cfg["renewal_weights"] = None
    if changed_cycle or changed_account:
        if "manual_remaining_usd" not in changes:
            cfg.update(
                manual_remaining_usd=None,
                last_reconciled_at=None,
                manual_account_identity="",
                manual_spent_baseline=0,
                manual_external_baseline=0,
            )
        if "platform_spent_usd" not in changes:
            cfg["platform_spent_usd"] = None
    if cfg["platform_spent_usd"] is None:
        cfg.update(platform_checked_at=None, platform_local_baseline=0, platform_external_baseline=0)
    elif "platform_spent_usd" in changes:
        cfg["platform_local_baseline"] = ledger.snapshot(conn, cfg)["spent"]
        cfg["platform_external_baseline"] = ledger.micros(cfg["external_spent_usd"])
        cfg["platform_checked_at"] = db.now()
    if "manual_remaining_usd" in changes:
        cfg["manual_spent_baseline"] = ledger.snapshot(conn, cfg)["spent"]
        cfg["manual_external_baseline"] = ledger.micros(cfg["external_spent_usd"])
        cfg["last_reconciled_at"] = db.now() if cfg["manual_remaining_usd"] is not None else None
        cfg["provider_blocked_at"] = None
        cfg["manual_account_identity"] = identity
    ledger.record_cycle(conn, cfg)
    ledger.save(conn, "budget", cfg, [*changes, "renewal_confirmed"] if draft else changes)


@router.put("/budget")
def put_budget(changes: dict):
    with db.write() as conn:
        old = ledger.settings(conn, "budget")
        if "expected_cycle" in changes:
            changes = dict(changes)
            expected = changes.pop("expected_cycle")
            if not isinstance(expected, dict) or set(expected) != {"start", "end"}:
                raise HTTPException(422, "原账期需包含 start 和 end 两个日期")
            if expected != {"start": old["cycle_start"], "end": old["cycle_end"]}:
                raise HTTPException(409, "当前账期已变更，请刷新后重新编辑")
        _save_budget(conn, old, changes, credentials.identity("openai"))
    return get_budget()


@router.get("/budget/renewal")
def budget_renewal():
    with db.read() as conn:
        return renewal.draft(conn, ledger.settings(conn, "budget"), credentials.identity("openai"))


@router.post("/budget/renewal/confirm")
def confirm_budget_renewal(body: RenewalConfirmation):
    with db.write() as conn:
        old = ledger.settings(conn, "budget")
        identity = credentials.identity("openai")
        draft = renewal.draft(conn, old, identity)
        if body.token != draft["token"]:
            raise HTTPException(409, "续期草稿已变更，请刷新后重新核对")
        if not draft["due"]:
            raise HTTPException(409, "当前账期尚未结束")
        if not identity:
            raise HTTPException(409, "请先在本机连接设置中配置本次续期对应的模型账户")
        remaining = body.grant_usd if body.remaining_usd is None else body.remaining_usd
        if remaining > body.grant_usd:
            raise HTTPException(422, "本期可用余额不能超过实际到账金额")
        regular, reserve = renewal.allocation(body.grant_usd, draft["regular_weight"], draft["reserve_weight"])
        changes = {
            "cycle_start": draft["start"],
            "cycle_end": draft["end"],
            "limit_usd": body.grant_usd,
            "regular_usd": regular,
            "reserve_usd": reserve,
            "buffer_usd": 5,
            "manual_remaining_usd": remaining,
            "external_spent_usd": 0,
            "platform_spent_usd": None,
        }
        _save_budget(conn, old, changes, identity, draft)
    return get_budget()


@router.get("/models")
def get_models():
    with db.read() as conn:
        cfg = ledger.settings(conn, "models")
        cfg["generation_trials"] = db.rows(
            conn,
            "SELECT model,reasoning,verified_at,provenance FROM model_trials WHERE credential_id=?",
            (credentials.identity("openai"),),
        )
        # Match reserve(): every recorded attempt counts; only tier-three digests have a separate limit.
        today = ledger.local_today()
        counts = {
            (tier, digest): used for tier, digest, used in conn.exec_driver_sql(
                """SELECT tier,(tier=3 AND job_kind='digest') AS digest,count(*)
                   FROM api_usage WHERE created_at>=? GROUP BY tier,digest""",
                (ledger.utc_midnight(today),),
            )
        }
        usage = []
        for settings in cfg["tiers"]:
            tier, limit = settings["tier"], settings["daily_limit"]
            row = {"tier": tier, "used": counts.get((tier, False), 0), "limit": limit}
            if tier == 3:
                row["digest"] = {"used": counts.get((tier, True), 0), "limit": min(2, limit)}
            usage.append(row)
        cfg["daily_usage"] = {"date": today.isoformat(), "tiers": usage}
    bound = credentials.identity("openai")
    cfg["base_url"] = credentials.service_base("openai")
    if not bound or cfg.get("verified_identity") != bound:
        cfg.update(enabled=False, verified_models=[], verified_at=None)
    cfg.pop("verified_identity", None)
    return {**cfg, "key_configured": bool(credentials.secret("openai"))}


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
    if changes.keys() == {"tier1_budget_only"}:
        value = changes["tier1_budget_only"]
        if type(value) is not bool:
            raise HTTPException(422, "一级翻译预算模式须为布尔值")
        with db.write() as conn:
            old = ledger.settings(conn, "models")
            if old["tier1_budget_only"] != value:
                ledger.save(conn, "models", {**old, "tier1_budget_only": value}, changes.keys())
        return {**get_models(), "backfill_queued": 0}
    with db.write() as conn:
        old = ledger.settings(conn, "models")
        cfg = merge(ModelOptions, old, changes)
        base, key, fingerprint = credentials.binding("openai")
        if "base_url" in changes and cfg["base_url"] != base:
            raise HTTPException(422, "请先在连接设置中绑定此服务地址和凭据")
        cfg["base_url"] = base
        if sorted(t["tier"] for t in cfg["tiers"]) != [1, 2, 3]:
            raise HTTPException(422, "请分别配置三级模型")
        for t in cfg["tiers"]:
            if transport.secrets_in(t["model"], (key, credentials.secret("bark"))):
                raise HTTPException(422, "模型字段含敏感内容，请重新选择")
            if t["model"] and (
                t["input_price"] <= 0
                or t["output_price"] <= 0
                or not 0 < t["cached_price"] <= t["input_price"]
            ):
                raise HTTPException(422, "已选择模型须提供有效的输入、缓存及输出单价")
            if t["model"] in catalog.RATES and base == ledger.OPENAI_BASE:
                if catalog.fresh(catalog.VERSION, ledger.local_today()) and any(
                    (t[field] or 0) < rate
                    for field, rate in zip(
                        ("input_price", "cached_price", "output_price", "cache_write_price"),
                        catalog.RATES[t["model"]],
                    )
                ):
                    raise HTTPException(
                        422, "官方标准服务单价低于有效价目表或缺少缓存写入单价，请重新应用推荐"
                    )
                if t["reasoning"] and t["reasoning"] not in catalog.capabilities(t["model"])["reasoning"]:
                    raise HTTPException(422, "官方模型不支持所选推理等级")
        same_base = cfg["base_url"] == old["base_url"] and old.get("verified_identity") == fingerprint
        cfg["verified_models"] = old["verified_models"] if same_base else []
        cfg["verified_at"] = old["verified_at"] if same_base else None
        cfg["verified_identity"] = fingerprint if same_base else ""
        cfg["article_watermark"] = old["article_watermark"]
        cfg["digest_watermark"] = old["digest_watermark"]
        if cfg["enabled"]:
            names = {t["model"] for t in cfg["tiers"] if t["model"]}
            if not key or not names or not names.issubset(cfg["verified_models"]):
                raise HTTPException(409, "启用前须配置密钥、核验账户模型列表，并填写可用模型及其真实价格")
            if any(
                t["model"] and not catalog.fresh(t["price_checked_at"], ledger.local_today())
                for t in cfg["tiers"]
            ):
                raise HTTPException(409, "请核实单价及日期，价格记录有效期为30天")
            if any(t["model"] and not t["cache_write_price"] for t in cfg["tiers"]):
                raise HTTPException(409, "请确认缓存写入费率；按普通输入计费时填写输入价")
            if any(t["model"] and not ledger.compatible(conn, cfg, t) for t in cfg["tiers"]):
                raise HTTPException(409, "自定义模型或兼容端点须先用所选推理参数通过独立授权的结构化生成测试")
            if not old["enabled"]:
                if not ledger.snapshot(conn)["account_confirmed"]:
                    raise HTTPException(409, "请先在费用中心核对实际周期和账户余额")
                cfg["article_watermark"] = conn.exec_driver_sql(
                    "SELECT coalesce(max(id),0) FROM articles"
                ).scalar_one()
                cfg["digest_watermark"] = conn.exec_driver_sql(
                    "SELECT coalesce(max(id),0) FROM digests"
                ).scalar_one()
                conn.exec_driver_sql("DELETE FROM activation_versions")
                conn.exec_driver_sql("INSERT INTO activation_versions SELECT id,revision FROM events")
                budget = ledger.settings(conn, "budget")
                if not budget["first_enabled_day"]:
                    budget["first_enabled_day"] = ledger.local_today().isoformat()
                    ledger.save(conn, "budget", budget, ["first_enabled_day"])
        elif old["enabled"]:
            conn.exec_driver_sql("UPDATE analysis_batches SET state='paused' WHERE state='running'")
        ledger.save(conn, "models", cfg, changes.keys())
    return {**get_models(), "backfill_queued": 0}


@router.post("/models/verify")
async def verify_models():
    base, key, fingerprint = credentials.binding("openai")
    if not key:
        raise HTTPException(409, "请先在本机连接设置中保存 OpenAI 密钥")
    try:
        base = transport.verified_base(base, "openai")
        res = await transport.send_http("GET", base + "/models", {"Authorization": "Bearer " + key})
        if res.status_code != 200:
            if res.status_code in (401, 403):
                with db.write() as conn:
                    if fingerprint == credentials.identity("openai"):
                        current = ledger.settings(conn, "models")
                        current.update(
                            enabled=False, verified_models=[], verified_identity="", verified_at=None
                        )
                        ledger.save(conn, "models", current, ["directory_denied"])
                        conn.exec_driver_sql(
                            "UPDATE analysis_batches SET state='paused' WHERE state='running'"
                        )
            raise HTTPException(502, f"模型列表请求失败 HTTP {res.status_code}")
        data = res.json()["data"]
        private = (key, credentials.secret("bark"))
        names = sorted(
            {
                m["id"]
                for m in data
                if isinstance(m, dict)
                and isinstance(m.get("id"), str)
                and re.fullmatch("[A-Za-z0-9._:/-]{1,160}", m["id"])
                and not transport.secrets_in(m["id"], private)
            }
        )
        if not names:
            raise ValueError("empty")
    except (httpx.HTTPError, OSError, ValueError, TypeError, KeyError):
        raise HTTPException(502, "模型列表不可用，请检查密钥、网络和服务端点") from None
    with db.write() as conn:
        fresh = ledger.settings(conn, "models")
        if credentials.binding("openai")[2] != fingerprint:
            raise HTTPException(409, "核验过程中服务地址发生更改，请重试")
        fresh.update(
            verified_models=names, verified_at=db.now(), verified_identity=fingerprint, base_url=base
        )
        if any(t["model"] and t["model"] not in names for t in fresh["tiers"]):
            fresh["enabled"] = False
        ledger.save(conn, "models", fresh, ["verified_models"])
    return get_models()


@router.get("/notifications")
def notifications():
    return outbox.notifications_view()


@router.post("/models/test")
async def paid_model_test(body: ModelTest):
    expected_identity = credentials.identity("openai")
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
    key = f"test:{expected_identity[:16]}:{tier['model']}:{tier['reasoning']}:{event_id}:{event['revision']}"
    try:
        payload, sources, estimate = ai.make_request(
            tier,
            records,
            "以这份公开资料验收中文摘要、事实类型和来源。",
            min(1000, tier["max_output_tokens"]),
        )
    except ValueError:
        raise HTTPException(422, "当前输入上限不足以容纳有效来源，请调整上限") from None
    try:
        with db.write() as conn:
            ident = ledger.reserve(
                conn,
                key,
                tier["model"],
                "test",
                event_id,
                None,
                estimate,
                tier,
                expected_identity=expected_identity,
            )
    except ledger.Gate as exc:
        errors = {
            "already_processed": "同一模型与事件版本已经测试或留有待核对请求",
            "test_budget": "会超过本机累计 1 美元验收预算",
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
        expected_identity=expected_identity,
    )
    return {**result, "model": tier["model"], "event_id": event_id, "sources": sources}


@router.put("/notifications/settings")
def put_notifications(changes: dict):
    with db.write() as conn:
        old = ledger.settings(conn, "notifications")
        cfg = merge(NotifyOptions, old, changes)
        if cfg["s_score"] < cfg["a_score"]:
            raise HTTPException(422, "S 级阈值必须大于或等于 A 级阈值")
        if cfg["enabled"] and not credentials.secret("bark"):
            raise HTTPException(409, "请先在本机连接设置中保存 Bark 设备凭据")
        if old["enabled"] and not cfg["enabled"]:
            conn.exec_driver_sql("""UPDATE notifications SET status='cancelled',error='用户关闭了外发'
                                  WHERE status IN ('queued','retry','batch_wait')""")
        cfg["enabled_identity"] = credentials.identity("bark") if cfg["enabled"] else ""
        ledger.save(conn, "notifications", cfg, changes.keys())
    return notifications()


@router.post("/notifications/test")
async def test_push():
    from .intelligence_notice_text import is_chinese

    key = "test:" + uuid4().hex
    with db.read() as conn:
        row = db.one(
            conn,
            "SELECT title,url FROM articles WHERE published_at IS NOT NULL ORDER BY published_at DESC,id DESC LIMIT 1",
        )
    url = row["url"] if row and outbox.valid_url(row["url"]) else None
    body = "这是你主动发送的通知测试。"
    if url:
        body += "点开链接可查看原始报道。"
        if is_chinese(row["title"]):
            body += "\n" + row["title"][:100]
    status = outbox.enqueue(
        key,
        "NewsMasterAI · 测试通知",
        body,
        "A",
        url,
    )
    if status != "queued":
        raise HTTPException(409, "请先保存 Bark 设备凭据")
    with db.read() as conn:
        ident = conn.exec_driver_sql(
            "SELECT id FROM notifications WHERE notification_key=?", (key,)
        ).scalar_one()
    item = outbox.claim(ident)
    status = await outbox.deliver(item, outbox.BarkProvider()) if item else "queued"
    return {"id": ident, "status": status}


@router.post("/notifications/{ident}/confirm-receipt")
def confirm_receipt(ident: int):
    with db.write() as conn:
        row = db.one(conn, "SELECT status,device_confirmed_at FROM notifications WHERE id=?", (ident,))
        if not row or row["status"] != "sent":
            raise HTTPException(409, "只能确认已获 Bark 服务端回执的通知")
        stamp = row["device_confirmed_at"] or db.now()
        conn.exec_driver_sql("UPDATE notifications SET device_confirmed_at=? WHERE id=?", (stamp, ident))
    return {"id": ident, "device_confirmed_at": stamp}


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
    if result["status"] in ("budget", "daily_budget", "quota_exhausted"):
        with db.write() as conn:
            conn.exec_driver_sql(
                """INSERT OR IGNORE INTO budget_alerts(day,reason,created_at,body) VALUES(?,?,?,?)""",
                (
                    ledger.local_today().isoformat(),
                    result["status"],
                    db.now(),
                    "预算已暂停本次付费分析，继续本地处理",
                ),
            )
        notify_system(
            "budget:" + ledger.local_today().isoformat(),
            "本机预算或当日常规配额已用尽，新闻采集与本地筛选继续运行。",
        )
    wait = result["status"] in ("retryable", "cooldown", "concurrency")
    if result["status"] == "already_processed":
        with db.read() as conn:
            wait = outbox.analysis_pending(conn, f"event:{event_id}:{event['revision']}")
    outbox.send_event(event, records, result.get("result"), wait=wait)
    RetryLater.check(result)
    return result


async def process_analysis_only(event_id: int, batch_id=None, revision=None):
    if not batch_id or not revision:
        return {"status": "before_activation"}
    return await batches.process(event_id, batch_id, revision)


async def analyze_material(event, records, batch_id=None):
    event_id = event["id"]
    conflict = ai.disagreement(records)
    return await ai.analyze(
        f"event:{event_id}:{event['revision']}",
        event["revision"],
        event_id,
        None,
        records,
        event["score"],
        conflict,
        independent=event.get("independent_count", 1),
        batch_id=batch_id,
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
    # 本地简报独立于云端生成。无凭据时仍可阅读或收到本地标题。
    result = await ai.analyze(f"digest:{digest_id}", 1, None, digest_id, records, 95)
    with db.read() as conn:
        copy = notice_text.digest_copy(conn, digest_id, kind, members)
        waiting = result["status"] in ("retryable", "concurrency", "cooldown") or (
            result["status"] == "already_processed" and outbox.analysis_pending(conn, f"digest:{digest_id}")
        )
    outbox.enqueue(
        f"digest:{digest_id}", copy.title, copy.body, "A", copy.url, update_translation=True,
        copy_kind=copy.kind, wait=waiting,
    )
    RetryLater.check(result)
    return result


def fence_after_restore(conn, test_floor_micros=0):
    budget = ledger.settings(conn, "budget")
    budget["test_carry_micros"] += max(0, test_floor_micros - ledger.test_usage(conn))
    budget.update(
        manual_remaining_usd=None,
        manual_spent_baseline=0,
        manual_external_baseline=0,
        manual_account_identity="",
        last_reconciled_at=None,
        platform_spent_usd=None,
        platform_local_baseline=0,
        platform_external_baseline=0,
        platform_checked_at=None,
    )
    ledger.save(conn, "budget", budget, ["restore_reconciliation_required", "test_carry_micros"])
    if conn.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE name='analysis_batches'").first():
        conn.exec_driver_sql("UPDATE analysis_batches SET state='paused' WHERE state='running'")
    for key in ("models", "notifications"):
        cfg = ledger.settings(conn, key)
        cfg["enabled"] = False
        ledger.save(conn, key, cfg, ["restore_disabled"])
    conn.exec_driver_sql(
        """UPDATE api_usage SET status='uncertain',error='备份恢复，计费待核对' WHERE status='reserved'"""
    )
    conn.exec_driver_sql(
        """UPDATE notifications SET status='cancelled',error='备份恢复，旧队列已关闭' WHERE status IN ('queued','retry','batch_wait')"""
    )
    conn.exec_driver_sql(
        """UPDATE notifications SET status='uncertain',error='备份恢复，送达待核对' WHERE status='sending'"""
    )
