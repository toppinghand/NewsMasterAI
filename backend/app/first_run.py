"""首次配置进度及当前报道的分析来源。"""

import json

from fastapi import APIRouter, HTTPException
from pydantic import Field

from . import credentials, db, metrics, workspace

router = APIRouter()
DEFAULT_PROGRESS = {"step": 1, "completed": False, "dismissed": False}
BUDGET_STATES = {
    "budget",
    "daily_budget",
    "daily_limit",
    "batch_budget",
    "quota_exhausted",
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
    if not result or not revision:
        return
    state = result.get("status")
    if state not in BUDGET_STATES | {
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
        analyzed = db.one(
            c,
            "SELECT id,model,provenance FROM ai_analyses WHERE event_id=? AND revision=? ORDER BY id DESC LIMIT 1",
            (event_id, rev),
        )

        def _result(state, label, detail):
            return {
                "state": state, "label": label, "detail": detail,
                "revision": rev, "analysis_id": analyzed["id"] if analyzed else None,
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
            "SELECT status FROM api_usage WHERE work_key=? ORDER BY id DESC LIMIT 1",
            (f"event:{event_id}:{rev}",),
        )
        if usage and usage["status"] in (
            "invalid",
            "rejected",
            "incompatible",
            "uncertain",
            "reconciled",
        ):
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
        if decision in BUDGET_STATES:
            return _result(
                "budget_paused",
                "因预算或日限暂停",
                "当前版本保留了采集与本地分析，可以到费用中心查看额度。",
            )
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
        return _result(
            "local", "本地处理", "标题和摘要来自报道；分类、评分及聚类由本地规则完成。"
        )
