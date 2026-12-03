"""APScheduler 唤醒持久队列。事务保存任务与进度，工作协程只持有短租约。"""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import re
from time import monotonic
from uuid import uuid4

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from . import briefings, db, first_run, maintenance, news_health, observations, workspace as ws

log = logging.getLogger(__name__)
MAX_QUEUE = 450
TASK_LABELS = {
    "event": "新闻分析", "analysis_only": "历史新闻分析", "digest_analysis": "简报分析",
    "digest": "简报生成", "backup": "数据备份", "heartbeat": "外部心跳检查",
    "collect": "新闻采集", "track_notice": "追踪提醒",
}
FAILURE_LABELS = {
    "TimeoutError": "执行超时", "OSError": "文件或网络读写失败", "PermissionError": "缺少访问权限",
    "OperationalError": "数据库操作失败", "ValueError": "数据或配置无效",
}


class SourceRetry(Exception):
    def __init__(self, result):
        self.attempted = result["status"] in {"failed", "error"}
        reason = result.get("error") or ""
        if self.attempted:
            safe_reason = (
                reason if reason == "连接或读取超时" or re.fullmatch(r"HTTP [1-5]\d\d(?: 访客访问限流)?", reason)
                else "采集未成功，详见来源管理"
            )
        elif result["status"] == "busy":
            safe_reason = "等待上次采集释放占用"
        else:
            safe_reason = "等待来源退避期限"
        super().__init__(safe_reason)
        retry_at = result.get("retry_at")
        self.retry_after_seconds = (
            max(
                1,
                int((instant(retry_at) - datetime.now(timezone.utc)).total_seconds())
                + 1,
            )
            if retry_at
            else 60
        )


def instant(value):
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def plan(now=None):
    from . import news

    now = now or datetime.now(timezone.utc)
    stamp = now.isoformat(timespec="seconds")
    with db.read() as c:
        health = dict(
            c.exec_driver_sql("SELECT key,value FROM health_records").tuples().all()
        )
    last = instant(health["last_tick"]) if health.get("last_tick") else None
    if last and 0 <= (now - last).total_seconds() < 40:
        return
    # 单次重启最多补齐最近一周。保留停机过久的可见记录。
    cursor = (
        instant(health["digest_cursor"])
        if health.get("digest_cursor")
        else now - timedelta(hours=24)
    )
    since = max(cursor, now - timedelta(days=7))
    space = maintenance.space()
    storage_ok = (
        space["free_bytes"] > 256 * 1024 * 1024
        and space["db_bytes"] < space["disk_budget_gb"] * 1024**3
    )
    sources = news.due_sources() if storage_ok else []
    with db.write() as c:
        ws.mark(c, "last_tick", stamp)
        if last and ((now - last).total_seconds() > 180 or now < last):
            ws.mark(c, "last_wake", stamp)
            ws.audit(c, "检测到运行间隔或时钟变化，恢复到期任务", "warning")
        if since > cursor:
            ws.audit(c, "停机超过七天，仅自动补最近七天简报", "warning")
        ws.mark(
            c, "storage_state", "正常" if storage_ok else "采集已暂停：存储空间达到阈值"
        )
        queued = c.exec_driver_sql(
            "SELECT count(*) FROM jobs WHERE status IN ('running','pending')"
        ).scalar()
        news_health.sweep(c, now)
        has_articles = (
            c.exec_driver_sql("SELECT 1 FROM articles LIMIT 1").scalar() is not None
        )
        if not storage_ok:
            ws.enqueue(
                c,
                "disk:" + now.date().isoformat(),
                "alarm",
                ["disk", "新闻数据库达到容量阈值，已暂停采集"],
            )
        if queued >= MAX_QUEUE:
            ws.mark(c, "queue_state", "积压")
            return
        ws.mark(c, "queue_state", "正常")
        if storage_ok:
            queued += news_health.arrange(c, now, MAX_QUEUE - queued)
        for source_id in sources[:min(30, MAX_QUEUE - queued)]:
            data = json.dumps([source_id])
            if not c.exec_driver_sql(
                "SELECT 1 FROM jobs WHERE kind IN ('collect','source_probe') AND status IN ('pending','running') AND payload=? LIMIT 1",
                (data,),
            ).first():
                ws.enqueue(
                    c,
                    f"source:{source_id}:{int(now.timestamp()) // 60}",
                    "collect",
                    [source_id],
                )
        if has_articles:
            # 休眠或首次启动时，先让同批到期源有一次补采机会，再冻结错过的简报。
            catchup_batch = None
            if not health.get("digest_cursor") or (
                last and now - last > timedelta(minutes=3)
            ):
                catchup_batch = c.exec_driver_sql(
                    "SELECT max(id) FROM jobs WHERE kind='collect' AND status IN ('pending','running')"
                ).scalar()
            for kind, slot in briefings.scheduled_slots(since, now):
                payload = [kind, slot.isoformat()]
                if catchup_batch:
                    payload.append(catchup_batch)
                ws.enqueue(
                    c,
                    f"digest:{kind}:{slot.date()}",
                    "digest",
                    payload,
                )
            ws.mark(c, "digest_cursor", stamp)
        candidates = db.rows(
            c,
            """SELECT e.id,e.revision FROM events e LEFT JOIN event_receipts r ON r.event_id=e.id
           WHERE r.event_id IS NULL OR r.revision < e.revision ORDER BY e.updated_at DESC LIMIT ?""",
            (min(80, max(0, MAX_QUEUE - queued - 50)),),
        )
        for event in candidates:
            eid, rev = event["id"], event["revision"]
            ws.enqueue(c, f"event:{eid}:{rev}", "event", [eid, rev])
            c.exec_driver_sql(
                "INSERT INTO event_receipts VALUES(?,?) ON CONFLICT(event_id) DO UPDATE SET revision=excluded.revision",
                (eid, rev),
            )
        for rule in db.rows(
            c,
            "SELECT * FROM tracking_rules WHERE enabled=1 AND (last_checked IS NULL OR julianday(last_checked)+interval_minutes/1440.<=julianday(?))",
            (stamp,),
        ):
            ws.match_rule(c, ws.parse_rule(rule))
        capacity = max(
            0,
            MAX_QUEUE
            - c.exec_driver_sql(
                "SELECT count(*) FROM jobs WHERE status IN ('pending','running')"
            ).scalar()
            - 8,
        )
        for match in c.exec_driver_sql(
            """SELECT m.rule_id,m.event_id,m.revision FROM tracking_matches m
             JOIN tracking_rules r ON r.id=m.rule_id WHERE m.notice_state='pending' AND r.enabled=1 AND r.notify=1
             ORDER BY m.at DESC LIMIT ?""",
            (min(50, capacity),),
        ).all():
            ws.enqueue(c, "track:%s:%s:%s" % tuple(match), "track_notice", list(match))
            c.exec_driver_sql(
                "UPDATE tracking_matches SET notice_state='queued' WHERE rule_id=? AND event_id=? AND revision=?",
                tuple(match),
            )
        local = now.astimezone(ws.SHANGHAI)
        if has_articles and local.hour >= 3:
            ws.enqueue(c, f"backup:{local.date()}", "backup", [])
        for row in db.rows(
            c,
            """SELECT id,name FROM sources WHERE enabled=1 AND coalesce(last_error,'')!=''
            AND (last_success IS NULL OR julianday(last_success)<julianday(?,'-1 day'))
            AND id IN (SELECT cast(json_extract(payload,'$[0]') AS INTEGER) FROM jobs WHERE kind='collect'
            GROUP BY payload HAVING min(julianday(created_at))<julianday(?,'-1 day'))""",
            (stamp, stamp),
        ):
            ws.enqueue(
                c,
                f"source-alarm:{row['id']}:{local.date()}",
                "alarm",
                [
                    f"source-{row['id']}",
                    f"新闻源 {row['name']} 已持续不可用，请检查来源管理。",
                ],
            )
        if os.getenv("NEWSMASTER_HEARTBEAT_URL"):
            ws.enqueue(c, f"heartbeat:{int(now.timestamp()) // 900}", "heartbeat", [])


def claim():
    stamp = db.now()
    # 只等待恢复时已排队的首轮采集；上游退避或超时不会永久阻塞简报。
    eligible = """((status='pending' AND due_at<=?) OR (status='running' AND lease_until<=?))
        AND (kind!='digest' OR json_extract(payload,'$[2]') IS NULL
             OR julianday(created_at)<=julianday('now','-4 minutes')
             OR NOT EXISTS (SELECT 1 FROM jobs batch WHERE batch.kind='collect'
                 AND batch.id<=json_extract(jobs.payload,'$[2]')
                 AND ((batch.status='pending' AND batch.attempts=0 AND batch.due_at<=?)
                      OR batch.status='running')))"""
    args = (stamp, stamp, stamp)
    with db.read() as c:
        if not c.exec_driver_sql(
            f"SELECT 1 FROM jobs WHERE {eligible} LIMIT 1", args
        ).first():
            return None
    with db.write() as c:
        item = db.one(
            c,
            f"""SELECT * FROM jobs WHERE {eligible}
          ORDER BY CASE kind WHEN 'alarm' THEN 0 WHEN 'track_notice' THEN 1 WHEN 'digest' THEN 2
             WHEN 'collect' THEN 3 WHEN 'source_probe' THEN 3 WHEN 'backup' THEN 4 ELSE 5 END,due_at,id LIMIT 1""",
            args,
        )
        if not item:
            return None
        item["claim_token"] = uuid4().hex
        c.exec_driver_sql(
            "UPDATE jobs SET status='running',attempts=attempts+1,lease_until=?,claim_token=? WHERE id=?",
            (ws.later(600), item["claim_token"], item["id"]),
        )
        item["attempts"] += 1
        return item


async def run_job(item):
    from . import intelligence, news

    kind = item["kind"]
    args = json.loads(item["payload"])
    model_result = None
    if kind == "source_probe":
        await news.collect(args[0], probe=True)
    elif kind == "collect":
        result = await news.collect(args[0])
        if result["status"] in {"error", "failed", "busy"} or (
            result["status"] == "backoff" and result.get("error")
        ):
            raise SourceRetry(result)
    elif kind == "event":
        model_result = await intelligence.process_event(args[0])
        await asyncio.to_thread(first_run.note, args[0], args[1], model_result)
    elif kind == "analysis_only":
        model_result = await intelligence.process_analysis_only(*args)
        if len(args) == 3:
            await asyncio.to_thread(first_run.note, args[0], args[2], model_result)
    elif kind == "digest":
        await asyncio.to_thread(briefings.generate, args[0], instant(args[1]))
    elif kind == "digest_analysis":
        digest = await asyncio.to_thread(briefings.detail, args[0])
        model_result = await intelligence.process_digest(digest["id"], digest["kind"], digest["body"])
    elif kind == "track_notice":
        with db.read() as c:
            active = c.exec_driver_sql(
                """SELECT 1 FROM tracking_rules r JOIN tracking_matches m ON m.rule_id=r.id
                JOIN events e ON e.id=m.event_id AND e.revision=m.revision
                WHERE r.id=? AND m.event_id=? AND m.revision=? AND r.enabled=1 AND r.notify=1""",
                tuple(args),
            ).scalar()
        if active:
            intelligence.notify_tracking(args[0], args[1])
    elif kind == "alarm":
        intelligence.notify_system(*args)
    elif kind == "backup":
        await asyncio.to_thread(maintenance.snapshot)
        await asyncio.to_thread(maintenance.prune)
    elif kind == "heartbeat":
        from .news_net import download

        address = os.getenv("NEWSMASTER_HEARTBEAT_URL", "")
        if address:
            if not address.startswith("https://"):
                raise ValueError("心跳服务必须使用 HTTPS")
            result = await asyncio.wait_for(download(address), 20)
            if not 200 <= result.status < 300:
                raise RuntimeError("外部心跳未获确认")
    else:
        raise ValueError("未知队列任务类型")
    if model_result and model_result["status"] == "retries_exhausted":
        raise intelligence.RetryLater(model_result)


async def execute(item):
    from .intelligence import RetryLater

    try:
        await asyncio.wait_for(run_job(item), timeout=300)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # 已分类异常仅含本地安全原因，其他异常文本可能含 URL 凭据。
        classified = isinstance(exc, (SourceRetry, RetryLater))
        cause = str(exc) if classified else type(exc).__name__
        reason = f"{item['kind']} · {cause}"
        no_attempt = classified and not exc.attempted
        exhausted = isinstance(exc, RetryLater) and exc.exhausted
        waiting = no_attempt and not exhausted
        failure = exhausted or (not waiting and item["attempts"] >= 4)
        retry_due = None if failure else ws.later(max(
            1 if waiting else 60 * 2 ** min(5, item["attempts"]),
            getattr(exc, "retry_after_seconds", 0),
        ))
        with db.write() as c:
            changed = c.exec_driver_sql(
                """UPDATE jobs SET status=?,due_at=coalesce(?,due_at),finished_at=?,error=?,
                   attempts=attempts-?,lease_until=NULL,claim_token=NULL
                   WHERE id=? AND status='running' AND claim_token=?""",
                (
                    "failed" if failure else "pending",
                    retry_due,
                    db.now() if failure else None,
                    reason,
                    int(no_attempt),
                    item["id"],
                    item["claim_token"],
                ),
            ).rowcount
            if not changed or waiting:
                return
            ws.audit(c, reason, "error" if failure else "warning")
            if failure and item["kind"] == "analysis_only" and c.exec_driver_sql(
                """SELECT 1 FROM analysis_batches WHERE recovery_day IS NOT NULL AND id=json_extract(?,'$[1]')""",
                (item["payload"],),
            ).first():
                paused = c.exec_driver_sql(
                    """UPDATE analysis_batches SET state='paused' WHERE state='running' AND recovery_day IS NOT NULL
                    AND id=json_extract(?,'$[1]') AND EXISTS(SELECT 1 FROM analysis_members
                    WHERE batch_id=analysis_batches.id AND event_id=json_extract(?,'$[0]') AND state='pending')""",
                    (item["payload"], item["payload"]),
                ).rowcount
                if paused:
                    ws.audit(c, f"一级补译因任务 {item['id']} 失败已暂停，可在补分析任务中恢复", "warning")
                return  # 显式静默补译：保留任务和运维故障记录，不触发外发系统提醒。
            # 逐条故障留在任务与运维日志。同类故障每天提醒一次；例行采集使用持续不可用提醒。
            if failure and item["kind"] not in ("alarm", "source_probe") and not isinstance(exc, SourceRetry):
                date = datetime.now(ws.SHANGHAI).date().isoformat()
                key = f"job-failure:{item['kind']}:{cause}:{date}"
                label = TASK_LABELS.get(item["kind"], "后台任务")
                detail = cause if classified else FAILURE_LABELS.get(cause, "运行异常")
                ws.enqueue(
                    c,
                    key,
                    "alarm",
                    [
                        key,
                        f"{label}重试后失败（{detail}）。请在系统运维查询任务 {item['id']}。同类故障当日仅提醒一次。",
                    ],
                )
    else:
        with db.write() as c:
            c.exec_driver_sql(
                """UPDATE jobs SET status='done',finished_at=?,lease_until=NULL,claim_token=NULL,error=''
                   WHERE id=? AND status='running' AND claim_token=?""",
                (db.now(), item["id"], item["claim_token"]),
            )


class Runner:
    def __init__(self):
        self.scheduler = AsyncIOScheduler(timezone="Asia/Shanghai")
        self.active = {}
        self.worker_count = 0
        self.closed = False
        self.plan_task = None
        self.flush_task = None
        self.sampler = None
        self.sample_task = None
        self.sample_due = 0

    def sample(self):
        if self.sampler is None:
            self.sampler = observations.Sampler()
        self.sampler.take()

    def start(self):
        self.scheduler.add_job(
            self.tick,
            "interval",
            seconds=8,
            coalesce=True,
            max_instances=1,
            next_run_time=datetime.now(timezone.utc),
            misfire_grace_time=300,
        )
        self.scheduler.start()

    async def background(self, work, label):
        try:
            await work
        except Exception as exc:
            log.error("%s failed (%s)", label, type(exc).__name__)
            try:
                await asyncio.to_thread(
                    ws.record, label + " · " + type(exc).__name__, "error"
                )
            except Exception:
                log.error("Database unavailable during health recording")

    async def drain(self, slot):
        for _ in range(30):
            if self.closed or slot >= self.worker_count:
                return
            item = await asyncio.to_thread(claim)
            if not item:
                return
            await execute(item)

    async def tick(self):
        from . import intelligence

        if self.closed:
            return
        if monotonic() >= self.sample_due and (self.sample_task is None or self.sample_task.done()):
            self.sample_due = monotonic() + observations.INTERVAL
            self.sample_task = asyncio.create_task(
                self.background(asyncio.to_thread(self.sample), "运行观测")
            )
        if self.plan_task is None or self.plan_task.done():
            self.plan_task = asyncio.create_task(
                self.background(asyncio.to_thread(plan), "任务规划")
            )
        if self.flush_task is None or self.flush_task.done():
            self.flush_task = asyncio.create_task(
                self.background(intelligence.flush_notifications(), "通知投递")
            )
        self.worker_count = (await asyncio.to_thread(ws.settings))["network_workers"]
        self.active = {slot: task for slot, task in self.active.items() if not task.done()}
        for slot in range(self.worker_count):
            if slot not in self.active:
                self.active[slot] = asyncio.create_task(self.background(self.drain(slot), "任务执行"))

    async def close(self):
        self.closed = True
        self.scheduler.shutdown(wait=False)
        tasks = list(self.active.values()) + [t for t in (self.plan_task, self.flush_task) if t]
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=6)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if self.sample_task:
            await self.sample_task
        if self.sampler:
            await asyncio.to_thread(self.sampler.close)
