"""首次配置进度及当前报道的分析来源。"""

import json

from fastapi import APIRouter, HTTPException
from pydantic import Field

from . import credentials, db, metrics, workspace

router = APIRouter()
DEFAULT_PROGRESS = {"step": 1, "completed": False, "dismissed": False}
BUDGET_STATES = {
    "budget": ("周期可用预算不足", "本机账期的可用金额未能覆盖这次请求的预估费用。"),
    "daily_budget": ("今日常规预算不足", "今天分配给常规分析的美元预算未能覆盖这次请求。"),
    "daily_limit": (
        "模型每日调用次数已达上限",
        "这次分析可用的模型已用完当日调用次数。次数按北京时间每天零点重新计算。"
        "要分析这篇报道，可在有剩余次数时展开下方“按需分析此事件”。",
    ),
    "batch_budget": ("本批任务预算不足", "这次请求的预估费用将超过该批历史分析任务的预算上限。"),
    "quota_exhausted": ("平台报告 API 额度不足", "模型服务商返回了额度不足，请核对平台账户余额和账单。"),
}


class Progress(workspace.StrictModel):
    step: int = Field(default=1, ge=1, le=10)
    completed: bool = False
    dismissed: bool = False


def init():
    with db.write() as c:
        c.exec_driver_sql(
            """CREATE TABLE IF NOT EXISTS analysis_decisions(
            event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,revision INTEGER NOT NULL,
            state TEXT NOT NULL,at TEXT NOT NULL,PRIMARY KEY(event_id,revision))"""
        )


def _progress(c):
    raw = c.exec_driver_sql(
        "SELECT value FROM app_settings WHERE key='onboarding'"
    ).scalar()
    return DEFAULT_PROGRESS | (json.loads(raw) if raw else {})


@router.get("/onboarding")
def onboarding():
    with db.read() as c:
        return _progress(c)


@router.patch("/onboarding")
def update_onboarding(body: Progress):
    with db.write() as c:
        view = _progress(c) | body.model_dump(exclude_unset=True)
        c.exec_driver_sql(
            "INSERT OR REPLACE INTO app_settings(key,value) VALUES('onboarding',?)",
            (json.dumps(view),),
        )
    return view


def note(event_id, revision, result):
    if not result or not revision or result.get("translation_recovery"):
        return
    state = result.get("status")
    if state not in BUDGET_STATES.keys() | {
        "disabled",
        "stale",
        "unconfigured",
        "incompatible",
        "rejected",
        "invalid",
        "uncertain",
        "before_activation",
        "price_unverified",
        "unverified_model",
        "batch_paused",
        "model_health",
        "input_limit",
    }:
        return
    if state == "disabled" and result.get("reason") == "automatic_off":
        state = "automatic_off"
    with db.write() as c:
        changed = c.exec_driver_sql(
            """INSERT OR REPLACE INTO analysis_decisions(event_id,revision,state,at)
            SELECT id,revision,?,? FROM events WHERE id=? AND revision=?""",
            (state, db.now(), event_id, revision),
        )
    if changed.rowcount and state in BUDGET_STATES:
        metrics.count("budget_holds")


@router.get("/analysis-status/{event_id}")
def analysis_status(event_id: int):
    from . import intelligence_store

    with db.read() as c:
        event = db.one(c, "SELECT id,revision FROM events WHERE id=?", (event_id,))
        if not event:
            raise HTTPException(404, "事件不存在")
        rev = event["revision"]
        key = f"event:{event_id}:{rev}"
        invalid = db.one(
            c, """SELECT id,error,validation_json FROM api_usage WHERE work_key=? AND status='invalid'
                  ORDER BY id DESC LIMIT 1""", (key,),
        )
        analyzed = db.one(
            c,
            "SELECT id,model,provenance FROM ai_analyses WHERE event_id=? AND revision=? ORDER BY id DESC LIMIT 1",
            (event_id, rev),
        )

        def _result(state, label, detail):
            return {
                "state": state, "label": label, "detail": detail,
                "revision": rev, "analysis_id": analyzed["id"] if analyzed else None,
                "validation_failure": {
                    "usage_id": invalid["id"],
                    "reason": invalid["error"] or "模型结果未通过校验",
                    "issue": json.loads(invalid["validation_json"]) if invalid["validation_json"] else None,
                } if invalid else None,
            }

        if analyzed:
            provenance = analyzed.get("provenance", "legacy")
            if provenance == "adapter":
                return _result("adapter", "测试适配器", "这份结果来自测试适配器。")
            if provenance in ("openai", "compatible"):
                return _result(
                    "complete",
                    "AI 分析完成",
                    ("OpenAI" if provenance == "openai" else "兼容接口")
                    + " 实际生成 · "
                    + analyzed["model"],
                )
            return _result(
                "legacy",
                "历史生成记录 · 来源待核",
                "旧数据未保存传输来源，可以回看引文。",
            )
        usage = db.one(
            c,
            "SELECT id,status,error,actual_micros FROM api_usage WHERE work_key=? ORDER BY id DESC LIMIT 1",
            (key,),
        )
        if usage and usage["status"] in (
            "invalid",
            "rejected",
            "incompatible",
            "uncertain",
            "reconciled",
        ):
            if usage["status"] == "invalid":
                if c.exec_driver_sql("""SELECT 1 FROM analysis_batches b JOIN analysis_members m ON m.batch_id=b.id
                    WHERE b.retry_usage_id=? AND b.state='running' AND m.event_id=? AND m.revision=?
                    AND m.state='pending'""", (usage["id"], event_id, rev)).first():
                    return _result("waiting", "等待付费重试", "已确认本次费用，正在等待模型处理。")
                reason = usage["error"] or "模型结果未通过校验"
                detail = f"请求 {usage['id']} · {reason}。"
                if (usage["actual_micros"] or 0) > 0:
                    detail += "展开「按需分析此事件」可核对费用并手动重试。"
                return {**_result("failed", "AI 分析失败", detail), "failed_usage_id": usage["id"]}
            return _result(
                "failed",
                "AI 分析失败",
                "当前版本没有通过校验的结果。请在费用中心查看请求记录及待核费用。",
            )
        if not credentials.secret("openai"):
            return _result(
                "no_key",
                "未配置密钥 · 本地处理",
                "页面展示来源提供的标题、摘要和本地规则结果。",
            )
        models = intelligence_store.settings(c, "models")
        decision = c.exec_driver_sql(
            "SELECT state FROM analysis_decisions WHERE event_id=? AND revision=?",
            (event_id, rev),
        ).scalar()
        pending = c.exec_driver_sql(
            """SELECT kind FROM jobs WHERE kind IN ('analysis_only','event') AND
            status IN ('pending','running') AND json_extract(payload,'$[0]')=?
            AND ((kind='analysis_only' AND json_extract(payload,'$[2]')=? AND EXISTS(
            SELECT 1 FROM analysis_batches b WHERE b.id=json_extract(jobs.payload,'$[1]') AND b.state='running'))
            OR (kind='event' AND json_extract(payload,'$[1]')=? AND ?)) LIMIT 1""",
            (event_id, rev, rev, int(models["enabled"])),
        ).scalar()
        if (usage and usage["status"] == "reserved") or pending:
            return _result(
                "waiting", "等待 AI 分析", "当前版本在队列中或等待服务重试。"
            )
        if decision in BUDGET_STATES:
            label, detail = BUDGET_STATES[decision]
            return {**_result("budget_paused", label, detail), "reason": decision}
        job = db.one(
            c,
            """SELECT id FROM jobs WHERE status='failed' AND
            (job_key=? OR (kind='analysis_only' AND json_extract(payload,'$[0]')=?
                AND json_extract(payload,'$[2]')=?))
            ORDER BY id DESC LIMIT 1""",
            (f"event:{event_id}:{rev}", event_id, rev),
        )
        if job:
            detail = f"任务 {job['id']} 已停止。可在系统运维查看该任务的原因。"
            if usage and usage["status"] == "retryable":
                detail = "最近一次模型请求暂时失败。" + detail
            return {**_result("failed", "分析任务已停止", detail), "job_id": job["id"]}
        if decision == "before_activation":
            return {
                **_result(
                    "automatic_paused", "收录早于本次授权",
                    "这版报道在启用自动分析前已收录。自动分析从授权后新到的报道或新进展开始。",
                ),
                "reason": decision,
            }
        if decision in ("automatic_off", "disabled") or (not decision and not models["enabled"]):
            if not models["enabled"]:
                label = "自动付费分析已暂停"
                detail = "当前自动付费授权已关闭。本机已完成采集、分类和评分，页面显示来源原文。"
            elif decision == "automatic_off":
                label = "自动分析暂停时跳过"
                detail = "处理这版报道时自动付费授权已关闭。授权现已恢复，只自动处理新到的报道或新进展。"
            else:
                label = "当时未能启动 AI 分析"
                detail = "当时的记录显示自动授权或模型连接不可用，未记录具体是哪一项。当前自动付费授权已开启。"
            return {**_result("automatic_paused", label, detail), "reason": decision or "disabled"}
        return _result(
            "local", "本地处理", "标题和摘要来自报道；分类、评分及聚类由本地规则完成。"
        )
