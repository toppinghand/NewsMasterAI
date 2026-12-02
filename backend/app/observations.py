"""本机运行的五分钟观测及 24/72/168 小时滚动报告。"""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from time import monotonic
from uuid import uuid4

from fastapi import APIRouter, HTTPException
import psutil

from . import db, metrics

router = APIRouter()
WINDOWS = (24, 72, 168)
INTERVAL = 300


def init():
    with db.write() as c:
        c.exec_driver_sql(
            """CREATE TABLE IF NOT EXISTS observation_runs(
            id TEXT PRIMARY KEY,supervisor TEXT NOT NULL,started TEXT NOT NULL,stopped TEXT,restart INTEGER,recovery INTEGER)"""
        )
        c.exec_driver_sql(
            """CREATE TABLE IF NOT EXISTS observation_samples(
            id INTEGER PRIMARY KEY,at TEXT NOT NULL,run TEXT NOT NULL,rss REAL NOT NULL,cpu REAL,
            db_bytes INTEGER NOT NULL,queue_depth INTEGER NOT NULL,counts TEXT NOT NULL)"""
        )
        c.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS observation_at ON observation_samples(at)"
        )
        c.exec_driver_sql(
            """CREATE TABLE IF NOT EXISTS observation_reports(
            hours INTEGER NOT NULL,day TEXT NOT NULL,at TEXT NOT NULL,report TEXT NOT NULL,PRIMARY KEY(hours,day))"""
        )


def start():
    run = uuid4().hex
    parent = hashlib.sha256(os.getenv("NEWSMASTER_INSTANCE", run).encode()).hexdigest()
    with db.write() as c:
        old = db.one(
            c,
            "SELECT supervisor,stopped FROM observation_runs ORDER BY rowid DESC LIMIT 1",
        )
        c.exec_driver_sql(
            "INSERT INTO observation_runs VALUES(?,?,?,NULL,?,?)",
            (
                run,
                parent,
                db.now(),
                int(old is not None),
                int(bool(old and parent == old["supervisor"])),
            ),
        )
    return run


def stop(run):
    with db.write() as c:
        c.exec_driver_sql(
            "UPDATE observation_runs SET stopped=? WHERE id=?", (db.now(), run)
        )


class Sampler:
    def __init__(self):
        self.run = start()
        self.proc = psutil.Process()
        self.clock = monotonic()
        self.cpu = self.cpu_time()
        self.last_counts = {}
        self.report_hour = None

    def cpu_time(self):
        cpu = self.proc.cpu_times()
        return cpu.user + cpu.system

    def take(self):
        stamp = db.now()
        clock, cpu = monotonic(), self.cpu_time()
        cpu_pct = (
            round((cpu - self.cpu) * 100 / (clock - self.clock), 3)
            if clock - self.clock >= 1
            else None
        )
        totals = metrics.snapshot()
        counts = {
            k: max(0, totals.get(k, 0) - self.last_counts.get(k, 0))
            for k in ("duplicate_analysis", "duplicate_notifications", "budget_holds")
        }
        db_bytes = sum(
            p.stat().st_size for p in db.DATA_DIR.glob("news.db*") if p.is_file()
        )
        with db.write() as c:
            queue = c.exec_driver_sql(
                "SELECT count(*) FROM jobs WHERE status IN ('pending','running')"
            ).scalar()
            c.exec_driver_sql(
                "INSERT INTO observation_samples(at,run,rss,cpu,db_bytes,queue_depth,counts) VALUES(?,?,?,?,?,?,?)",
                (
                    stamp,
                    self.run,
                    round(self.proc.memory_info().rss / 1048576, 2),
                    cpu_pct,
                    db_bytes,
                    queue,
                    json.dumps(counts),
                ),
            )
        self.clock, self.cpu, self.last_counts = clock, cpu, totals
        # 小时更新、按北京时间归档，停机期间没有样本，不补造测量值。
        hour = stamp[:13]
        if self.report_hour != hour:
            day = (
                (datetime.fromisoformat(stamp) + timedelta(hours=8)).date().isoformat()
            )
            for period in WINDOWS:
                result = report(period)
                with db.write() as c:
                    c.exec_driver_sql(
                        "INSERT OR REPLACE INTO observation_reports VALUES(?,?,?,?)",
                        (period, day, stamp, json.dumps(result, ensure_ascii=False)),
                    )
            with db.write() as c:
                c.exec_driver_sql(
                    "DELETE FROM observation_samples WHERE at < strftime('%Y-%m-%dT%H:%M:%S+00:00','now','-35 days')"
                )
                c.exec_driver_sql(
                    "DELETE FROM observation_reports WHERE day<date('now','-365 days')"
                )
            self.report_hour = hour

    def close(self):
        stop(self.run)


def report(hours, now=None):
    if hours not in WINDOWS:
        raise HTTPException(422, "观测窗口支持 24、72 或 168 小时")
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(hours=hours)
    start_stamp = since.isoformat(timespec="seconds")
    end_stamp = now.isoformat(timespec="seconds")
    bounds = (start_stamp, end_stamp)
    with db.read() as c:
        samples = db.rows(
            c,
            "SELECT * FROM observation_samples WHERE at BETWEEN ? AND ? ORDER BY at,id",
            bounds,
        )
        prior = db.one(
            c,
            "SELECT * FROM observation_samples WHERE at<? ORDER BY at DESC,id DESC LIMIT 1",
            (start_stamp,),
        )
        first = c.exec_driver_sql("SELECT min(at) FROM observation_samples").scalar()
        runs = db.one(
            c,
            "SELECT coalesce(sum(restart),0) AS restarts,coalesce(sum(recovery),0) AS recoveries FROM observation_runs WHERE started BETWEEN ? AND ?",
            bounds,
        )
        articles = db.rows(
            c,
            """SELECT date(collected_at,'+8 hours') AS day,count(*) AS articles,
            avg(CASE WHEN published_precision='instant' AND julianday(collected_at)>=julianday(published_at)
            THEN (julianday(collected_at)-julianday(published_at))*86400 END) AS delay
            FROM articles WHERE collected_at BETWEEN ? AND ? GROUP BY day""",
            bounds,
        )
        events = db.rows(
            c,
            "SELECT date(created_at,'+8 hours') AS day,count(*) AS events FROM events WHERE created_at BETWEEN ? AND ? GROUP BY day",
            bounds,
        )
        costs = db.rows(
            c,
            """SELECT date(created_at,'+8 hours') AS day,model,count(*) calls,
              sum(status='success') AS successful,sum(coalesce(actual_micros,0))/1000000.0 AS cost_usd,
              sum(CASE WHEN status IN ('reserved','uncertain') THEN estimated_micros ELSE 0 END)/1000000.0 AS held_usd
              FROM api_usage WHERE created_at BETWEEN ? AND ? AND provenance!='adapter' GROUP BY day,model""",
            bounds,
        )
        sent = c.exec_driver_sql(
            "SELECT count(*) FROM notifications WHERE sent_at BETWEEN ? AND ? AND status='sent'",
            bounds,
        ).scalar()
        device_confirmed = c.exec_driver_sql(
            "SELECT count(*) FROM notifications WHERE device_confirmed_at BETWEEN ? AND ?",
            bounds,
        ).scalar()
        adapter_calls = c.exec_driver_sql(
            "SELECT count(*) FROM api_usage WHERE created_at BETWEEN ? AND ? AND provenance='adapter'",
            bounds,
        ).scalar()
        failed = c.exec_driver_sql(
            "SELECT count(*) FROM notifications WHERE created_at BETWEEN ? AND ? AND status='failed'",
            bounds,
        ).scalar()
        uncertain = c.exec_driver_sql(
            "SELECT count(*) FROM notifications WHERE created_at BETWEEN ? AND ? AND status='uncertain'",
            bounds,
        ).scalar()
        lag = c.exec_driver_sql(
            """SELECT avg(max(0,julianday(finished_at)-julianday(created_at)))*86400
             FROM jobs WHERE kind='event' AND status='done' AND finished_at BETWEEN ? AND ?""",
            bounds,
        ).scalar()
        source_stats = []
        if c.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_fetch_days'"
        ).scalar():
            source_stats = db.rows(
                c,
                """SELECT day,sum(attempts) AS attempts,sum(successes) AS successes
                FROM source_fetch_days WHERE day BETWEEN date(?,'+8 hours') AND date(?,'+8 hours') GROUP BY day""",
                bounds,
            )
    prev = prior
    observed = 0
    gap = False
    for sample in samples:
        if prev:
            when = datetime.fromisoformat(sample["at"])
            old = datetime.fromisoformat(prev["at"])
            if sample["run"] == prev["run"] and when - old <= timedelta(
                seconds=INTERVAL + 65
            ):
                observed += max(0, (when - max(old, since)).total_seconds())
            elif when > since:
                gap = True
        prev = sample
    cutoff = first is not None and datetime.fromisoformat(first) <= since
    fresh = bool(
        samples
        and (now - datetime.fromisoformat(samples[-1]["at"])).total_seconds()
        <= INTERVAL + 65
    )
    pct = round(100 * observed / (hours * 3600), 2)
    state = (
        "collecting"
        if not cutoff
        else "complete" if fresh and not gap and pct >= 99 else "gaps"
    )
    dates = {}
    for series in (articles, events, source_stats):
        for row in series:
            dates.setdefault(
                row["day"],
                {"day": row["day"], "articles": 0, "events": 0, "cost_usd": 0},
            ).update(row)
    models = {}
    for row in costs:
        d = dates.setdefault(
            row["day"], {"day": row["day"], "articles": 0, "events": 0, "cost_usd": 0}
        )
        d["cost_usd"] += row["cost_usd"]
        models[row["model"]] = models.get(row["model"], 0) + row["calls"]
    n = sum(models.values())
    attempts = sum(x["attempts"] for x in source_stats)
    latest = samples[-1] if samples else {}
    counters = [json.loads(x["counts"]) for x in samples]
    with db.read() as c:
        collect_lag = c.exec_driver_sql(
            """SELECT avg((julianday(collected_at)-julianday(published_at))*86400)
            FROM articles WHERE collected_at BETWEEN ? AND ? AND published_precision='instant'
            AND julianday(collected_at)>=julianday(published_at)""",
            bounds,
        ).scalar()
    summary = {
        **runs,
        "articles": sum(x["articles"] for x in articles),
        "events": sum(x["events"] for x in events),
        "source_success_pct": (
            round(100 * sum(x["successes"] for x in source_stats) / attempts, 1)
            if attempts
            else None
        ),
        "collection_delay_seconds": (
            round(collect_lag, 1) if collect_lag is not None else None
        ),
        "processing_delay_seconds": round(lag, 1) if lag is not None else None,
        "ai_success_pct": (
            round(100 * sum(x["successful"] for x in costs) / n, 1) if n else None
        ),
        "model_calls": models,
        "separate_adapter_calls": adapter_calls,
        "cost_usd": sum(x["cost_usd"] for x in costs),
        "held_usd": sum(x["held_usd"] for x in costs),
        "notification_accepted": sent,
        "notification_device_confirmed": device_confirmed,
        "notification_failed": failed,
        "notification_uncertain": uncertain,
        "queue_pending": latest.get("queue_depth"),
        "cpu_pct": latest.get("cpu"),
        "rss_mib": latest.get("rss"),
        "db_bytes": latest.get("db_bytes"),
        **{
            k: sum(v.get(k, 0) for v in counters) if samples else None
            for k in ("duplicate_analysis", "duplicate_notifications", "budget_holds")
        },
    }
    return {
        "hours": hours,
        "status": state,
        "coverage_pct": pct,
        "observed_hours": round(observed / 3600, 3),
        "start": start_stamp,
        "end": end_stamp,
        "sample_count": len(samples),
        "summary": summary,
        "daily": [dates[d] for d in sorted(dates)],
        "source_window": "源可用率按覆盖的北京时间自然日聚合",
        "resource_scope": "当前服务工作进程；CPU 为单核折算的采样区间均值",
    }


@router.get("/observations")
def current(hours: int = 24):
    return report(hours)


@router.get("/observations/history")
def history(hours: int = 24):
    if hours not in WINDOWS:
        raise HTTPException(422, "不支持的观测窗口")
    with db.read() as c:
        rows = db.rows(
            c,
            "SELECT report FROM observation_reports WHERE hours=? ORDER BY day DESC LIMIT 31",
            (hours,),
        )
    return {"items": [json.loads(row["report"]) for row in rows]}
