"""显式历史任务。预览绑定事件版本、凭据、模型和上限，工作项共用事件账本。"""

import hashlib
import json
import time

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from typing import Annotated, Literal

from . import db, credentials, intelligence_ai as ai, intelligence_store as ledger
from . import intelligence_notifications as outbox
from .workspace import enqueue

router = APIRouter(prefix="/analysis/backfills")


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    hours: Literal[6, 24, 36] = 6
    event_ids: list[int] = Field(default_factory=list, max_length=50)
    max_usd: float = Field(gt=0, le=100)
    notify: bool = False
    preview_token: str = Field(default="", max_length=100)


def candidates(conn, request):
    sql = """SELECT e.id,e.revision,e.score FROM events e WHERE
        NOT EXISTS (SELECT 1 FROM ai_analyses a WHERE a.event_id=e.id AND a.revision=e.revision)
        AND NOT EXISTS (SELECT 1 FROM analysis_members m JOIN analysis_batches b ON b.id=m.batch_id
          WHERE m.event_id=e.id AND m.revision=e.revision AND (m.state='pending' OR m.state LIKE 'waiting_%')
          AND b.state IN ('running','paused'))
        AND NOT EXISTS (SELECT 1 FROM api_usage u WHERE u.work_key='event:'||e.id||':'||e.revision
            AND u.status NOT IN ('retryable','incompatible'))"""
    if request.event_ids:
        if any(i <= 0 for i in request.event_ids):
            raise HTTPException(422, "事件编号必须是正整数")
        ids = sorted(set(request.event_ids))
        sql += " AND e.id IN (" + ",".join("?" for _ in ids) + ")"
        args = tuple(ids)
    else:
        sql += """ AND EXISTS (SELECT 1 FROM articles a WHERE a.event_id=e.id AND
            julianday(coalesce(a.updated_at,a.published_at)) BETWEEN julianday('now',?) AND julianday('now'))"""
        args = (f"-{request.hours} hours",)
    return db.rows(conn, sql + " ORDER BY e.score DESC,e.id DESC LIMIT 50", args)


def estimate(conn, request, stamp):
    cfg = ledger.settings(conn, "models")
    bound = credentials.identity("openai")
    tiers = [
        t
        for t in cfg["tiers"]
        if t["model"] in cfg["verified_models"]
        and ai.catalog.fresh(t["price_checked_at"], ledger.local_today())
        and t["cache_write_price"]
        and ledger.compatible(conn, cfg, t)
        and t["daily_limit"] > 0
    ]
    if not bound or bound != cfg["verified_identity"] or not tiers:
        raise HTTPException(409, "请核验当前账户模型并确认有效费率")
    rows = candidates(conn, request)
    health = ai.history(conn)
    total_in = total_out = upper = optimistic = 0
    names = []
    selected = []
    for row in rows:
        event, materials = ai.event_material(row["id"], conn)
        if not materials:
            continue
        levels = ai.route(
            row["score"],
            event.get("independent_count", 1),
            ai.disagreement(materials),
            2,
            100,
            health,
            mode=cfg["mode"],
        )
        eligible = [tier for level in levels for tier in tiers if tier["tier"] == level]
        if not eligible:
            continue
        tier = eligible[0]
        payload, _, item_cost = ai.make_request(
            tier, materials, ai.EVENT_MODES[tier["tier"]], tier["max_output_tokens"]
        )
        # Conservative ceiling across permitted fallbacks, including different per-tier input limits.
        possible = eligible if tier["allow_fallback"] else [tier]
        upper += max(
            ai.make_request(t, materials, ai.EVENT_MODES[t["tier"]], t["max_output_tokens"])[2]
            for t in possible
        )
        estimated_in = (len(json.dumps(payload, ensure_ascii=False).encode()) + 1024) // 3
        total_in += estimated_in
        optimistic += ledger.price(estimated_in, 0, min(128, tier["max_output_tokens"]), tier)
        total_out += tier["max_output_tokens"]
        names.append(tier["model"])
        selected.append([row["id"], row["revision"], item_cost])
    signature = json.dumps(
        [
            stamp,
            bound,
            cfg["mode"],
            tiers,
            request.hours,
            request.event_ids,
            request.max_usd,
            request.notify,
            selected,
        ],
        sort_keys=True,
        ensure_ascii=False,
    ).encode()
    token = f"{stamp}." + hashlib.sha256(signature).hexdigest()
    return {
        "count": len(selected),
        "model": ", ".join(dict.fromkeys(names)),
        "estimated_input_tokens": total_in,
        "estimated_output_tokens": total_out,
        "min_usd": optimistic / ledger.SCALE,
        "max_estimated_usd": upper / ledger.SCALE,
        "max_usd": request.max_usd,
        "preview_token": token,
    }, selected


@router.post("/preview")
def preview(request: Selection):
    with db.read() as conn:
        try:
            result, _ = estimate(conn, request, int(time.time()))
        except ValueError:
            raise HTTPException(422, "候选材料超过该层输入限制，请重新配置或缩小选择") from None
    return result


def queue_members(conn, batch_id):
    from .scheduler import MAX_QUEUE

    members = db.rows(
        conn, "SELECT * FROM analysis_members WHERE batch_id=? AND state='pending'", (batch_id,)
    )
    occupied = conn.exec_driver_sql(
        "SELECT count(*) FROM jobs WHERE status IN ('pending','running')"
    ).scalar_one()
    active = conn.exec_driver_sql(
        """SELECT count(*) FROM jobs WHERE kind='analysis_only' AND status IN ('pending','running')
        AND json_extract(payload,'$[1]')=?""",
        (batch_id,),
    ).scalar_one()
    if occupied + len(members) - active > MAX_QUEUE:
        raise HTTPException(409, "后台队列正在处理其他任务，请稍后提交或恢复")
    for member in members:
        key = f"history:{batch_id}:{member['event_id']}:{member['revision']}"
        if not enqueue(conn, key, "analysis_only", [member["event_id"], batch_id, member["revision"]]):
            conn.exec_driver_sql(
                """UPDATE jobs SET status='pending',attempts=0,due_at=?,error='',finished_at=NULL
                WHERE job_key=? AND status IN ('done','failed')""",
                (db.now(), key),
            )


@router.post("")
def create(request: Selection):
    try:
        stamp = int(request.preview_token.split(".", 1)[0])
    except ValueError:
        raise HTTPException(409, "请先预览本次补分析") from None
    if not 0 <= time.time() - stamp <= 900:
        raise HTTPException(409, "预览已过期，请重新预览")
    with db.write() as conn:
        prior = conn.exec_driver_sql(
            "SELECT id FROM analysis_batches WHERE token=?", (request.preview_token,)
        ).scalar()
        if prior:
            return batch_view(conn, prior)
        info, rows = estimate(conn, request, stamp)
        if info["preview_token"] != request.preview_token or not rows:
            raise HTTPException(409, "候选集或模型配置已变化，或当前没有待处理事件")
        if ledger.snapshot(conn)["available"] <= 0:
            raise HTTPException(409, "账户余额尚未确认或预算不足")
        cfg = ledger.settings(conn, "notifications")
        if request.notify and (not cfg["enabled"] or cfg["enabled_identity"] != credentials.identity("bark")):
            raise HTTPException(409, "请先启用已绑定的 Bark 设备，或关闭本批次通知")
        ident = conn.exec_driver_sql(
            """INSERT INTO analysis_batches(token,state,max_micros,notify,created_at,credential_id,profile)
           VALUES(?,'running',?,?,?,?,?)""",
            (
                request.preview_token,
                ledger.micros(request.max_usd),
                request.notify,
                db.now(),
                credentials.identity("openai"),
                ai.catalog.signature(ledger.settings(conn, "models")),
            ),
        ).lastrowid
        for eid, rev, _ in rows:
            conn.exec_driver_sql(
                "INSERT INTO analysis_members(batch_id,event_id,revision) VALUES(?,?,?)", (ident, eid, rev)
            )
        queue_members(conn, ident)
        return batch_view(conn, ident)


def batch_view(conn, ident):
    row = db.one(
        conn,
        """SELECT id,state AS status,max_micros/1000000.0 max_usd,notify,created_at,recovery_day
         FROM analysis_batches WHERE id=?""",
        (ident,),
    )
    if not row:
        raise HTTPException(404, "找不到补分析任务")
    counts = db.one(
        conn,
        """SELECT count(*) total,coalesce(sum(state='done'),0) done,
        coalesce(sum(state='failed'),0) failed,coalesce(sum(state LIKE 'skipped_%'),0) skipped,
        coalesce(sum(state='pending' OR state LIKE 'waiting_%'),0) pending FROM analysis_members WHERE batch_id=?""",
        (ident,),
    )
    cost = db.one(
        conn,
        """SELECT coalesce(sum(actual_micros),0)/1000000.0 spent_usd,
        coalesce(sum(CASE WHEN status IN ('uncertain','reserved') THEN estimated_micros ELSE 0 END),0)/1000000.0 held_usd
        FROM api_usage WHERE batch_id=?""",
        (ident,),
    )
    return row | counts | cost


@router.get("")
def listing(limit: Annotated[int, Query(ge=1, le=50)] = 50):
    with db.read() as conn:
        return {
            "items": [
                batch_view(conn, r[0])
                for r in conn.exec_driver_sql("SELECT id FROM analysis_batches ORDER BY id DESC LIMIT ?", (limit,))
            ]
        }


@router.post("/{ident}/{action}")
def control(ident: int, action: Literal["pause", "resume", "cancel"]):
    with db.write() as conn:
        current = batch_view(conn, ident)
        if current["status"] in ("cancelled", "done"):
            raise HTTPException(409, "此任务已经结束")
        state = {"pause": "paused", "resume": "running", "cancel": "cancelled"}[action]
        if action == "resume":
            owner, profile = conn.exec_driver_sql(
                "SELECT credential_id,profile FROM analysis_batches WHERE id=?", (ident,)
            ).one()
            if owner != credentials.identity("openai") or profile != ai.catalog.signature(
                ledger.settings(conn, "models")
            ):
                raise HTTPException(409, "连接或模型配置已更换，请重新预览并授权")
        conn.exec_driver_sql("UPDATE analysis_batches SET state=? WHERE id=?", (state, ident))
        if action == "resume":
            if current["recovery_day"]:
                conn.exec_driver_sql(
                    "UPDATE analysis_members SET state='pending' WHERE batch_id=? AND state LIKE 'waiting_%'", (ident,)
                )
            queue_members(conn, ident)
        return batch_view(conn, ident)


def settle_batch(conn, batch_id):
    conn.exec_driver_sql(
        """UPDATE analysis_batches SET state=CASE WHEN EXISTS(
        SELECT 1 FROM analysis_members WHERE batch_id=? AND state LIKE 'waiting_%') THEN 'paused' ELSE 'done' END
        WHERE id=? AND state='running' AND NOT EXISTS(
        SELECT 1 FROM analysis_members WHERE batch_id=? AND state='pending')""",
        (batch_id, batch_id, batch_id),
    )


async def process(event_id, batch_id, revision):
    with db.read() as conn:
        item = db.one(
            conn,
            """SELECT b.state,b.credential_id,b.notify,b.recovery_day,m.state member FROM analysis_batches b
            JOIN analysis_members m ON m.batch_id=b.id WHERE b.id=? AND m.event_id=? AND m.revision=?""",
            (batch_id, event_id, revision),
        )
    recovery_day = item and item["recovery_day"]
    mark = {"translation_recovery": True} if recovery_day else {}
    if item and item["member"] != "pending":
        return {"status": "already_processed", **mark}
    if not item or item["state"] != "running":
        return {"status": "batch_paused", **mark}
    if item["credential_id"] != credentials.identity("openai"):
        if recovery_day:
            with db.write() as conn:
                conn.exec_driver_sql("UPDATE analysis_batches SET state='paused' WHERE id=? AND state='running'", (batch_id,))
        return {"status": "batch_paused", **mark}
    from .intelligence import analyze_material, RetryLater

    if recovery_day:
        from . import translation_recovery

        result = await translation_recovery.analyze_member(event_id, revision, batch_id, recovery_day)
    else:
        event, rows = ai.event_material(event_id)
        if not event or event["revision"] != revision:
            result = {"status": "changed"}
        else:
            result = await analyze_material(event, rows, batch_id=batch_id)
    result.update(mark)
    RetryLater.check(result)
    with db.write() as conn:
        state = result["status"]
        if recovery_day and state in ("batch_budget", "budget", "daily_budget"):
            conn.exec_driver_sql(
                """UPDATE analysis_members SET state=? WHERE batch_id=? AND event_id=? AND state='pending'""",
                ("waiting_" + state, batch_id, event_id),
            )
            settle_batch(conn, batch_id)
            return result
        if state in (
            "batch_budget",
            "budget",
            "daily_budget",
            "batch_paused",
            "disabled",
            "price_unverified",
            "daily_limit",
        ) or (recovery_day and state in ("tier1_budget_only_disabled", "quota_exhausted")):
            paused = conn.exec_driver_sql(
                "UPDATE analysis_batches SET state='paused' WHERE id=? AND state='running'", (batch_id,)
            ).rowcount
            if paused and recovery_day:
                from .workspace import audit

                audit(conn, f"一级补译批次 {batch_id} 已暂停（{state}）")
            return result
        success = bool(
            conn.exec_driver_sql(
                "SELECT 1 FROM ai_analyses WHERE event_id=? AND revision=?", (event_id, revision)
            ).first()
        )
        member_state = "done" if success else "failed"
        if recovery_day and not success and state in (
            "changed", "stale", "before_activation", "no_longer_eligible", "other_tier", "chinese_available",
        ):
            member_state = "skipped_" + state
        conn.exec_driver_sql(
            "UPDATE analysis_members SET state=? WHERE batch_id=? AND event_id=?",
            (member_state, batch_id, event_id),
        )
        permitted = conn.exec_driver_sql(
            "SELECT notify FROM analysis_batches WHERE id=? AND state='running'", (batch_id,)
        ).scalar()
        settle_batch(conn, batch_id)
    if not recovery_day and permitted and result.get("result"):
        outbox.send_event(event, rows, result["result"])
    return result
