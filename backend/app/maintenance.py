"""一致性快照、容量、任务和运行记录。"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import shutil
import sqlite3
import uuid

from fastapi import APIRouter, HTTPException

from . import db
from .workspace import audit, settings

router = APIRouter()
PREFIX = "newsmaster-"
BACKUP_RE = re.compile(r"newsmaster-\d{8}-\d{6}-[0-9a-f]{8}\.sqlite3$")


def backup_dir():
    dest = db.DATA_DIR.parent / "backups"
    dest.mkdir(parents=True,exist_ok=True)
    return dest


def inspect_snapshot(conn):
    if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("数据库完整性校验失败")
    if conn.execute("PRAGMA user_version").fetchone()[0] != 1:
        raise ValueError("备份版本与当前程序不兼容")
    names={row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"jobs","digests","app_settings","events","articles","sources"}.issubset(names):
        raise ValueError("缺少 NewsMasterAI 数据表")


def snapshot():
    target=backup_dir()/(PREFIX+datetime.now().strftime("%Y%m%d-%H%M%S-")+uuid.uuid4().hex[:8]+".sqlite3")
    temp=target.with_suffix(".partial")
    try:
        with closing(sqlite3.connect((db.DATA_DIR/"news.db").as_uri()+"?mode=ro",uri=True,timeout=12)) as source:
            with closing(sqlite3.connect(temp)) as copy:
                source.backup(copy,pages=256,sleep=.04)
                inspect_snapshot(copy)
                copy.execute("PRAGMA journal_mode=DELETE")
        os.replace(temp,target)
    finally:
        temp.unlink(missing_ok=True)
    return target


def restore(path):
    """调用者须占有单实例锁。本地旧库在还原前保留单独快照。"""
    path=Path(path).resolve(strict=True)
    target=db.DATA_DIR/"news.db"
    if path==target.resolve() or not path.is_file():
        raise ValueError("应选择独立的数据库快照文件")
    safety=None
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as source:
        inspect_snapshot(source)
        if target.exists():
            safety=snapshot()
        db.DATA_DIR.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(target,timeout=12)) as dest:
            source.backup(dest)
            inspect_snapshot(dest)
    # 还原点之后的费用和已送达消息可能缺失，锁住外部副作用，等待人工核对。
    with db.write() as c:
        from . import intelligence
        intelligence.fence_after_restore(c)
        audit(c,"已恢复快照；重新启用外部调用前请核对账户余额与推送历史")
    return safety


def space():
    db_bytes=sum(p.stat().st_size for p in db.DATA_DIR.glob("news.db*") if p.is_file())
    disk=shutil.disk_usage(db.DATA_DIR)
    return {"db_bytes":db_bytes,"free_bytes":disk.free,"disk_budget_gb":settings()["disk_budget_gb"]}


def backups():
    files=sorted((p for p in backup_dir().glob("newsmaster-*.sqlite3") if BACKUP_RE.fullmatch(p.name)),reverse=True)
    return [{"name":p.name,"bytes":p.stat().st_size,"created_at":datetime.fromtimestamp(p.stat().st_mtime,timezone.utc).isoformat()}
            for p in files]


def prune():
    config=settings()
    removed=0
    threshold=datetime.now(timezone.utc)-timedelta(days=config["backup_keep_days"])
    for entry in backups()[2:]:
        if datetime.fromisoformat(entry["created_at"])<threshold:
            (backup_dir()/entry["name"]).unlink(missing_ok=True)
            removed+=1
    with db.write() as c:
        # 只清理运行记录，阅读归档、额度账本和用户配置长期保留。
        c.exec_driver_sql("DELETE FROM jobs WHERE status='done' AND julianday(finished_at)<julianday('now','-14 day')")
        c.exec_driver_sql("DELETE FROM audit_logs WHERE julianday(at)<julianday('now','-60 day')")
        c.exec_driver_sql("PRAGMA optimize")
    return removed


@router.get("/ops")
def operations():
    with db.read() as c:
        jobs=db.rows(c,"SELECT id,kind,status,attempts,due_at,error,created_at,finished_at FROM jobs ORDER BY id DESC LIMIT 80")
        logs=db.rows(c,"SELECT * FROM audit_logs ORDER BY id DESC LIMIT 80")
        health=dict(c.exec_driver_sql("SELECT key,value FROM health_records").tuples().all())
        queue={row[0]:row[1] for row in c.exec_driver_sql("SELECT status,count(*) FROM jobs GROUP BY status")}
    return {"jobs":jobs,"logs":logs,"health":health|space(),"queue":queue,"backups":backups()[:40],"now":db.now()}


@router.post("/ops/backup")
def backup_api():
    path=snapshot()
    with db.write() as c:
        audit(c,"创建并校验一致性备份")
    return {"name":path.name,"bytes":path.stat().st_size}


@router.post("/ops/optimize")
def optimize():
    with db.write() as c:
        c.exec_driver_sql("PRAGMA optimize")
        audit(c,"已检查查询统计及索引优化")
    return {"ok":True}


@router.post("/ops/retry/{job_id}")
def retry(job_id:int):
    with db.write() as c:
        changed=c.exec_driver_sql("UPDATE jobs SET status='pending',attempts=0,due_at=?,error='' WHERE id=? AND status='failed'",(db.now(),job_id)).rowcount
        if not changed:
            raise HTTPException(409,"仅可重新执行已失败的任务")
        audit(c,"重新排队失败任务")
    return {"ok":True}

