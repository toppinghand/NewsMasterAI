"""一致性快照、容量、任务和运行记录。"""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from typing import Annotated
import uuid

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from . import db
from .workspace import audit, settings

router = APIRouter()
PREFIX = "newsmaster-"
BACKUP_RE = re.compile(r"newsmaster-\d{8}-\d{6}-[0-9a-f]{8}\.sqlite3$")


def backup_dir():
    dest = db.DATA_DIR.parent / "backups"
    dest.mkdir(parents=True, exist_ok=True)
    return dest


def inspect_snapshot(conn):
    if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("数据库完整性校验失败")
    if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("数据库包含无效外键引用")
    if conn.execute("PRAGMA user_version").fetchone()[0] != 1:
        raise ValueError("备份版本与当前程序不兼容")
    names = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if not {
        "jobs",
        "digests",
        "app_settings",
        "events",
        "articles",
        "sources",
        "intelligence_settings",
        "api_usage",
        "notifications",
    }.issubset(names):
        raise ValueError("缺少 NewsMasterAI 数据表")


def snapshot():
    target = backup_dir() / (
        PREFIX
        + datetime.now().strftime("%Y%m%d-%H%M%S-")
        + uuid.uuid4().hex[:8]
        + ".sqlite3"
    )
    temp = target.with_suffix(".partial")
    try:
        with closing(
            sqlite3.connect(
                (db.DATA_DIR / "news.db").as_uri() + "?mode=ro", uri=True, timeout=12
            )
        ) as source:
            required = (
                source.execute("PRAGMA page_count").fetchone()[0]
                * source.execute("PRAGMA page_size").fetchone()[0]
            )
            if shutil.disk_usage(target.parent).free < required + 256 * 1024 * 1024:
                raise OSError("备份目标空间不足，需容纳整个快照并保留 256 MiB")
            with closing(sqlite3.connect(temp)) as copy:
                source.backup(copy, pages=256, sleep=0.04)
                inspect_snapshot(copy)
                copy.execute("PRAGMA journal_mode=DELETE")
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return target


def _test_floor(marker):
    if not marker.exists():
        return 0
    value = marker.read_text(encoding="ascii").strip()
    if value in ("", "1"):  # 兼容旧版唯一的恢复标志。
        return 0
    data = json.loads(value)
    floor = data["test_floor_micros"]
    if type(floor) is not int or floor < 0:
        raise ValueError("快照恢复标记的验收预算无效")
    return floor


def restore(path):
    """调用者须占有单实例锁。本地旧库在还原前保留单独快照。"""
    path = Path(path).resolve(strict=True)
    target = db.DATA_DIR / "news.db"
    if path == target.resolve() or not path.is_file():
        raise ValueError("应选择独立的数据库快照文件")
    safety = None
    marker = db.DATA_DIR / "restore.pending"
    floor = _test_floor(marker)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
        inspect_snapshot(source)
        if target.exists():
            safety = snapshot()
            from . import intelligence_store

            with db.read() as conn:
                floor = max(floor, intelligence_store.test_usage(conn))
        db.DATA_DIR.mkdir(parents=True, exist_ok=True)
        pending = marker.with_suffix(".next")
        with pending.open("w", encoding="ascii") as fence:
            json.dump({"test_floor_micros": floor}, fence)
            fence.flush()
            os.fsync(fence.fileno())
        os.replace(pending, marker)
        with closing(sqlite3.connect(target, timeout=12)) as dest:
            source.backup(dest)
            inspect_snapshot(dest)
    finish_restore()
    return safety


def validate_file(path):
    path = Path(path).resolve(strict=True)
    if path == (db.DATA_DIR / "news.db").resolve() or not path.is_file():
        raise ValueError("应选择独立的数据库快照文件")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
        inspect_snapshot(source)


def finish_restore():
    marker = db.DATA_DIR / "restore.pending"
    if not marker.exists():
        return
    floor = _test_floor(marker)
    # 启动时也检查该标志。覆盖数据后突然断电，不会在下次启动时重放外发。
    with db.write() as c:
        from . import intelligence

        intelligence.fence_after_restore(c, test_floor_micros=floor)
        audit(c, "已恢复快照；重新启用外部调用前请核对账户余额与推送历史")
    marker.unlink(missing_ok=True)


def reconcile_legacy_model_waits():
    """旧版把未取得模型并发空位算成请求失败。仅订正能从账本及原告警键确证的记录。"""
    with db.write() as c:
        matches = c.exec_driver_sql(
            """SELECT j.id,alarm.id FROM jobs j
            JOIN events e ON e.id=json_extract(j.payload,'$[0]') AND e.revision=json_extract(j.payload,'$[1]')
            JOIN jobs alarm ON alarm.job_key='failed:'||j.id AND alarm.kind='alarm'
                AND json_extract(alarm.payload,'$[0]')='job-'||j.id AND alarm.created_at>=j.created_at
            WHERE j.kind='event' AND j.status='failed' AND j.attempts=4 AND j.error='event · RetryLater'
              AND j.job_key='event:'||e.id||':'||e.revision
              AND NOT EXISTS(SELECT 1 FROM api_usage u WHERE u.work_key=j.job_key
                  OR (u.event_id=e.id AND u.created_at>=j.created_at))
              AND NOT EXISTS(SELECT 1 FROM ai_analyses a WHERE a.event_id=e.id
                  AND (a.revision=e.revision OR a.created_at>=j.created_at))"""
        ).all()
        if not matches:
            return
        corrected = "event · 旧版将等待模型并发空位计作失败，未发起模型请求；可按需手动重试"
        withdrawn = "旧版并发等候误报，已停止发送"
        cancelled = 0
        for job_id, alarm_id in matches:
            c.exec_driver_sql(
                """UPDATE jobs SET error=?,finished_at=coalesce(finished_at,(SELECT created_at FROM jobs WHERE id=?))
                WHERE id=?""", (corrected, alarm_id, job_id),
            )
            c.exec_driver_sql(
                """UPDATE jobs SET status='done',finished_at=?,lease_until=NULL,claim_token=NULL,error=?
                WHERE id=? AND status='pending' AND attempts=0""",
                (db.now(), withdrawn, alarm_id),
            )
            cancelled += c.exec_driver_sql(
                """UPDATE notifications SET status='cancelled',error=?
                WHERE notification_key='system:'||date(created_at,'+8 hours')||':job-'||?
                  AND created_at>=(SELECT created_at FROM jobs WHERE id=?)
                  AND status='queued' AND attempts=0 AND claimed_at IS NULL AND requested_at IS NULL
                  AND sent_at IS NULL AND device_confirmed_at IS NULL""",
                (withdrawn, job_id, alarm_id),
            ).rowcount
        audit(c, f"订正 {len(matches)} 项旧版模型并发等候误报，撤回 {cancelled} 条尚未发送的提醒")


def space():
    db_bytes = sum(
        p.stat().st_size for p in db.DATA_DIR.glob("news.db*") if p.is_file()
    )
    disk = shutil.disk_usage(db.DATA_DIR)
    return {
        "db_bytes": db_bytes,
        "free_bytes": disk.free,
        "disk_budget_gb": settings()["disk_budget_gb"],
    }


def backups():
    files = sorted(
        (
            p
            for p in backup_dir().glob("newsmaster-*.sqlite3")
            if BACKUP_RE.fullmatch(p.name)
        ),
        reverse=True,
    )
    return [
        {
            "name": p.name,
            "bytes": p.stat().st_size,
            "created_at": datetime.fromtimestamp(
                p.stat().st_mtime, timezone.utc
            ).isoformat(),
        }
        for p in files
    ]


def prune():
    config = settings()
    removed = 0
    threshold = datetime.now(timezone.utc) - timedelta(days=config["backup_keep_days"])
    for entry in backups()[2:]:
        if datetime.fromisoformat(entry["created_at"]) < threshold:
            (backup_dir() / entry["name"]).unlink(missing_ok=True)
            removed += 1
    with db.write() as c:
        # 只清理运行记录，阅读归档、额度账本和用户配置长期保留。
        c.exec_driver_sql(
            "DELETE FROM jobs WHERE status='done' AND julianday(finished_at)<julianday('now','-14 day')"
        )
        c.exec_driver_sql(
            "DELETE FROM audit_logs WHERE julianday(at)<julianday('now','-60 day')"
        )
        c.exec_driver_sql("PRAGMA optimize")
    return removed


@router.get("/ops")
def operations(job_id: Annotated[int | None, Query(gt=0, le=2**63 - 1)] = None):
    with db.read() as c:
        fields = "id,kind,status,attempts,due_at,error,created_at,finished_at"
        if job_id is None:
            jobs = db.rows(
                c,
                f"""SELECT {fields} FROM jobs WHERE id IN (SELECT id FROM jobs ORDER BY id DESC LIMIT 80)
                OR id IN (SELECT id FROM jobs WHERE status='failed' ORDER BY id DESC LIMIT 20)
                ORDER BY id DESC""",
            )
        else:
            jobs = db.rows(c, f"SELECT {fields} FROM jobs WHERE id=?", (job_id,))
        logs = db.rows(c, "SELECT * FROM audit_logs ORDER BY id DESC LIMIT 80")
        health = dict(
            c.exec_driver_sql("SELECT key,value FROM health_records").tuples().all()
        )
        queue = {
            row[0]: row[1]
            for row in c.exec_driver_sql(
                "SELECT status,count(*) FROM jobs GROUP BY status"
            )
        }
    from .metrics import snapshot as network_counts

    return {
        "jobs": jobs,
        "logs": logs,
        "health": health | space(),
        "network": network_counts(),
        "queue": queue,
        "backups": backups()[:40],
        "now": db.now(),
    }


@router.post("/ops/backup")
def backup_api():
    try:
        path = snapshot()
    except OSError:
        raise HTTPException(507, "无法写入完整快照，请检查目标卷可用空间与目录写权限")
    with db.write() as c:
        audit(c, "创建并校验一致性备份")
    return {"name": path.name, "bytes": path.stat().st_size}


@router.post("/ops/optimize")
def optimize():
    with db.write() as c:
        c.exec_driver_sql("PRAGMA optimize")
        audit(c, "已检查查询统计及索引优化")
    return {"ok": True}


@router.post("/ops/retry/{job_id}")
def retry(job_id: int):
    with db.write() as c:
        changed = c.exec_driver_sql(
            """UPDATE jobs SET status='pending',attempts=0,due_at=?,error='',finished_at=NULL
            WHERE id=? AND status='failed'""",
            (db.now(), job_id),
        ).rowcount
        if not changed:
            raise HTTPException(409, "仅可重新执行已失败的任务")
        audit(c, "重新排队失败任务")
    return {"ok": True}


# 保留最大事件和文章行号，兼容原有 SQLite INTEGER PRIMARY KEY 的分配规则。
RETENTION = """SELECT e.id FROM events e WHERE julianday(e.updated_at)<julianday('now',?)
    AND e.id<(SELECT max(id) FROM events) AND e.saved=0 AND e.read_at IS NULL
    AND coalesce(e.feedback,'')='' AND e.tags='[]'
    AND e.id!=coalesce((SELECT event_id FROM articles ORDER BY id DESC LIMIT 1),-1)
    AND NOT EXISTS(SELECT 1 FROM tracking_matches m WHERE m.event_id=e.id)
    AND NOT EXISTS(SELECT 1 FROM news_event_edits h WHERE h.target_id=e.id OR h.other_id=e.id)
    AND NOT EXISTS(SELECT 1 FROM ai_analyses x WHERE x.event_id=e.id)
    AND NOT EXISTS(SELECT 1 FROM api_usage u WHERE u.event_id=e.id)
    AND NOT EXISTS(SELECT 1 FROM digests d,json_each(d.items_json) j WHERE json_extract(j.value,'$.id')=e.id)
    AND NOT EXISTS(SELECT 1 FROM notifications n WHERE n.notification_key LIKE 'event:'||e.id||':%')
    AND NOT EXISTS(SELECT 1 FROM jobs j WHERE j.status IN ('pending','running','failed') AND
        ((j.kind IN ('event','analysis_only') AND json_extract(j.payload,'$[0]')=e.id) OR
        (j.kind='track_notice' AND json_extract(j.payload,'$[1]')=e.id)))"""


class Retention(BaseModel):
    days: int = Field(ge=30, le=3650)
    confirm: bool = False


@router.get("/ops/retention")
def preview_retention(days: int = Query(365, ge=30, le=3650)):
    with db.read() as c:
        count = c.exec_driver_sql(
            "SELECT count(*) FROM (" + RETENTION + ")", (f"-{days} days",)
        ).scalar()
    return {"days": days, "eligible": count}


@router.post("/ops/retention")
def clean_archives(body: Retention):
    if not body.confirm:
        raise HTTPException(409, "请先预览并明确确认清理")
    backup = snapshot()
    with db.write() as c:
        ids = [
            r[0]
            for r in c.exec_driver_sql(
                RETENTION + " LIMIT 1000", (f"-{body.days} days",)
            )
        ]
        if ids:
            c.exec_driver_sql(
                "DELETE FROM event_receipts WHERE event_id=?", [(i,) for i in ids]
            )
            c.exec_driver_sql("DELETE FROM events WHERE id=?", [(i,) for i in ids])
        audit(c, f"清理 {len(ids)} 个超过 {body.days} 日的归档事件")
    return {"removed": len(ids), "days": body.days, "backup": backup.name}
