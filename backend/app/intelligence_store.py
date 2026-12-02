"""费用账本以百万分之一美元保存，检查、预留、每日计数共享一个写事务。"""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
import json
from zoneinfo import ZoneInfo

from . import db

SHANGHAI = ZoneInfo("Asia/Shanghai")
OPENAI_BASE = "https://api.openai.com/v1"
SCALE = 1_000_000


def local_today():
    return datetime.now(SHANGHAI).date()


def utc_midnight(day):
    return datetime.combine(day, time(), SHANGHAI).astimezone(timezone.utc).isoformat(timespec="seconds")


def micros(dollars):
    return int((Decimal(str(dollars)) * SCALE).to_integral_value(rounding=ROUND_CEILING))


def price(tokens_in, cached, tokens_out, tier):
    # $/百万 tokens 恰好等于每 token 的百万分之一美元。
    parts = ((tokens_in - cached, "input_price"), (cached, "cached_price"), (tokens_out, "output_price"))
    amount = sum(Decimal(n) * Decimal(str(tier[field])) for n, field in parts)
    return int(amount.to_integral_value(rounding=ROUND_CEILING))


def defaults():
    first = local_today().replace(day=1)
    next_month = (first + timedelta(days=32)).replace(day=1)
    return {
        "budget": {
            "cycle_start": first.isoformat(),
            "cycle_end": next_month.isoformat(),
            "limit_usd": 100,
            "regular_usd": 65,
            "reserve_usd": 25,
            "buffer_usd": 5,
            "external_spent_usd": 0,
            "manual_remaining_usd": None,
            "manual_spent_baseline": 0,
            "manual_external_baseline": 0,
        },
        "models": {
            "enabled": False,
            "base_url": OPENAI_BASE,
            "verified_models": [],
            "verified_at": None,
            "tiers": [
                {
                    "tier": i,
                    "model": "",
                    "input_price": 0,
                    "cached_price": 0,
                    "output_price": 0,
                    "max_output_tokens": output,
                    "daily_limit": limit,
                    "reasoning": "",
                }
                for i, output, limit in ((1, 600, 1000), (2, 1000, 50), (3, 1800, 5))
            ],
        },
        "notifications": {
            "enabled": False,
            "quiet_start": "22:00",
            "quiet_end": "07:00",
            "break_quiet": True,
            "daily_limit": 8,
            "s_score": 85,
            "a_score": 72,
        },
    }


def init():
    tables = [
        "CREATE TABLE IF NOT EXISTS intelligence_settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)",
        """CREATE TABLE IF NOT EXISTS api_usage (
            id INTEGER PRIMARY KEY, work_key TEXT NOT NULL, model TEXT NOT NULL, tier INTEGER NOT NULL,
            job_kind TEXT NOT NULL, event_id INTEGER, digest_id INTEGER, created_at TEXT NOT NULL,
            finished_at TEXT, status TEXT NOT NULL, request_id TEXT, input_tokens INTEGER,
            cached_tokens INTEGER, output_tokens INTEGER, reasoning_tokens INTEGER,
            tool_cost_micros INTEGER NOT NULL DEFAULT 0, estimated_micros INTEGER NOT NULL,
            actual_micros INTEGER, error TEXT NOT NULL DEFAULT '')""",
        "CREATE INDEX IF NOT EXISTS api_usage_date ON api_usage(created_at,tier)",
        "CREATE INDEX IF NOT EXISTS api_usage_work ON api_usage(work_key,status)",
        """CREATE TABLE IF NOT EXISTS ai_analyses (
            id INTEGER PRIMARY KEY, work_key TEXT NOT NULL UNIQUE, event_id INTEGER, digest_id INTEGER,
            revision INTEGER NOT NULL, tier INTEGER NOT NULL, model TEXT NOT NULL,
            result_json TEXT NOT NULL, sources_json TEXT NOT NULL, created_at TEXT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS ai_event ON ai_analyses(event_id,revision DESC)",
        """CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY, notification_key TEXT UNIQUE NOT NULL, priority TEXT NOT NULL,
            title TEXT NOT NULL, body TEXT NOT NULL, url TEXT, status TEXT NOT NULL,
            created_at TEXT NOT NULL, next_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
            sent_at TEXT, error TEXT NOT NULL DEFAULT '', claimed_at TEXT)""",
        "CREATE INDEX IF NOT EXISTS notifications_due ON notifications(status,next_at)",
        "CREATE TABLE IF NOT EXISTS intelligence_audit(id INTEGER PRIMARY KEY, section TEXT, created_at TEXT, fields TEXT)",
    ]
    with db.write() as conn:
        for sql in tables:
            conn.exec_driver_sql(sql)
        columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(api_usage)")}
        if "retry_at" not in columns:
            conn.exec_driver_sql("ALTER TABLE api_usage ADD COLUMN retry_at TEXT")
        for name, obj in defaults().items():
            conn.exec_driver_sql(
                "INSERT OR IGNORE INTO intelligence_settings VALUES (?,?)", (name, json.dumps(obj))
            )
        # 进程在请求发送后中止时无法确定计费/送达，保留估算，避免重复。
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat(timespec="seconds")
        conn.exec_driver_sql(
            "UPDATE api_usage SET status='uncertain',error='中断后计费待核对' WHERE status='reserved' AND created_at<?",
            (cutoff,),
        )
        conn.exec_driver_sql(
            "UPDATE notifications SET status='uncertain',error='中断后送达待核对' WHERE status='sending' AND claimed_at<?",
            (cutoff,),
        )


def settings(conn, name):
    return json.loads(
        conn.exec_driver_sql("SELECT value FROM intelligence_settings WHERE name=?", (name,)).scalar_one()
    )


def save(conn, name, obj, fields):
    conn.exec_driver_sql("UPDATE intelligence_settings SET value=? WHERE name=?", (json.dumps(obj), name))
    conn.exec_driver_sql(
        "INSERT INTO intelligence_audit(section,created_at,fields) VALUES(?,?,?)",
        (name, db.now(), ",".join(sorted(fields))),
    )


def snapshot(conn, cfg=None):
    cfg = cfg or settings(conn, "budget")
    start, end = date.fromisoformat(cfg["cycle_start"]), date.fromisoformat(cfg["cycle_end"])
    today = local_today()
    today_utc = utc_midnight(today)
    bounds = (utc_midnight(start), utc_midnight(end))
    totals = db.one(
        conn,
        """
      SELECT COALESCE(SUM(COALESCE(actual_micros,0)),0) spent,
        COALESCE(SUM(CASE WHEN status IN ('reserved','uncertain') THEN estimated_micros ELSE 0 END),0) held,
        COALESCE(SUM(CASE WHEN tier<3 AND job_kind='event' THEN
          COALESCE(actual_micros,CASE WHEN status IN ('reserved','uncertain') THEN estimated_micros ELSE 0 END) ELSE 0 END),0) normal_spend,
        COALESCE(SUM(CASE WHEN created_at>=? AND tier<3 AND job_kind='event' THEN
          COALESCE(actual_micros,CASE WHEN status IN ('reserved','uncertain') THEN estimated_micros ELSE 0 END) ELSE 0 END),0) today_normal
      FROM api_usage WHERE created_at>=? AND created_at<?""",
        (today_utc, *bounds),
    )
    used = totals["spent"] + totals["held"]
    limit = micros(cfg["limit_usd"])
    buffer = micros(cfg["buffer_usd"])
    external = micros(cfg["external_spent_usd"])
    available = max(0, limit - buffer - external - used)
    if cfg["manual_remaining_usd"] is not None:
        # 旧版快照没有外部支出基数。保守计入已有外部支出，直到账户余额重新核对。
        after_snapshot = (
            max(0, totals["spent"] - cfg["manual_spent_baseline"])
            + max(0, external - cfg.get("manual_external_baseline", 0))
            + totals["held"]
        )
        available = max(0, min(available, micros(cfg["manual_remaining_usd"]) - buffer - after_snapshot))
    active = start <= today < end
    days = max(0, (end - max(today, start)).days)
    regular = max(
        0,
        min(
            micros(cfg["regular_usd"]) - totals["normal_spend"],
            limit - buffer - external - micros(cfg["reserve_usd"]) - totals["normal_spend"],
            available,
        ),
    )
    # 将今日已花金额加回剩余池后均摊，再扣本日消耗，重启不会重置配额。
    daily = max(
        0, min(regular, (regular + totals["today_normal"]) // max(1, days) - totals["today_normal"])
    )
    elapsed = max(1, min((today - start).days + 1, (end - start).days))
    return {
        **totals,
        "available": available if active else 0,
        "daily": daily if active else 0,
        "days": days,
        "active": active,
        "projection": external + round(used / elapsed * (end - start).days),
        "bounds": bounds,
    }


def budget_view():
    with db.read() as conn:
        cfg = settings(conn, "budget")
        snap = snapshot(conn, cfg)
        usage = db.rows(
            conn,
            """SELECT id,model,tier,status,created_at,finished_at,retry_at,request_id,
            event_id,digest_id,input_tokens,cached_tokens,output_tokens,reasoning_tokens,error,
            estimated_micros/1000000.0 estimated_usd,actual_micros/1000000.0 actual_usd,
            tool_cost_micros/1000000.0 tool_cost_usd FROM api_usage WHERE created_at>=? AND created_at<?
            ORDER BY id DESC LIMIT 100""",
            snap["bounds"],
        )
        groups = db.rows(
            conn,
            """SELECT model,COUNT(*) calls,COALESCE(SUM(actual_micros),0)/1000000.0 cost_usd
            FROM api_usage WHERE created_at>=? AND created_at<? GROUP BY model ORDER BY cost_usd DESC""",
            snap["bounds"],
        )
    cfg.pop("manual_spent_baseline", None)
    cfg.pop("manual_external_baseline", None)
    return {
        "settings": cfg,
        "spent_usd": snap["spent"] / SCALE,
        "held_usd": snap["held"] / SCALE,
        "available_usd": snap["available"] / SCALE,
        "daily_usd": snap["daily"] / SCALE,
        "projected_usd": snap["projection"] / SCALE,
        "days_remaining": snap["days"],
        "active": snap["active"],
        "usage": usage,
        "by_model": groups,
    }


class Gate(Exception):
    """预算/幂等状态的正常分支。"""

    def __init__(self, reason, retry_after_seconds=0):
        super().__init__(reason)
        self.retry_after_seconds = retry_after_seconds


def reserve(conn, work_key, model, job_kind, event_id, digest_id, estimated, tier_settings):
    current = settings(conn, "models")
    if (
        (not current["enabled"] and job_kind != "test")
        or model not in current["verified_models"]
        or tier_settings not in current["tiers"]
    ):
        raise Gate("disabled")
    attempts = db.rows(conn, "SELECT status,model FROM api_usage WHERE work_key=?", (work_key,))
    if any(a["status"] not in ("retryable", "incompatible") for a in attempts) or len(attempts) >= 3:
        raise Gate("already_processed")
    if any(a["status"] == "incompatible" and a["model"] == model for a in attempts):
        raise Gate("incompatible")
    snap = snapshot(conn)
    tier = tier_settings["tier"]
    if not snap["active"] or estimated <= 0 or estimated > snap["available"]:
        raise Gate("budget")
    if job_kind == "test":
        test_usage = conn.exec_driver_sql(
            """SELECT COALESCE(SUM(COALESCE(actual_micros,estimated_micros)),0) FROM api_usage
               WHERE job_kind='test' AND created_at>=? AND created_at<?""",
            snap["bounds"],
        ).scalar_one()
        if test_usage + estimated > SCALE:
            raise Gate("test_budget")
    if job_kind == "event" and tier < 3 and estimated > snap["daily"]:
        raise Gate("daily_budget")
    limit = 2 if job_kind == "digest" and tier == 3 else tier_settings["daily_limit"]
    count = conn.exec_driver_sql(
        """SELECT COUNT(*) FROM api_usage WHERE tier=?
      AND CASE WHEN tier=3 THEN job_kind=? ELSE 1 END AND created_at>=?""",
        (tier, job_kind, utc_midnight(local_today())),
    ).scalar_one()
    if count >= limit:
        raise Gate("daily_limit")
    previous = conn.exec_driver_sql(
        """SELECT retry_at FROM api_usage WHERE work_key=? AND status='retryable' AND
        retry_at>? ORDER BY retry_at DESC LIMIT 1""",
        (work_key, db.now()),
    ).scalar()
    if previous:
        remaining = datetime.fromisoformat(previous) - datetime.now(timezone.utc)
        raise Gate("cooldown", max(1, int(remaining.total_seconds()) + 1))
    res = conn.exec_driver_sql(
        """INSERT INTO api_usage(work_key,model,tier,job_kind,event_id,digest_id,
        created_at,status,estimated_micros) VALUES (?,?,?,?,?,?,?,'reserved',?)""",
        (work_key, model, tier, job_kind, event_id, digest_id, db.now(), estimated),
    )
    return res.lastrowid


def finish(conn, ident, status, request_id=None, usage=None, actual=None, error="", retry_after_seconds=0):
    values = usage or (None, None, None, None)
    retry_at = (
        (datetime.now(timezone.utc) + timedelta(seconds=retry_after_seconds)).isoformat(timespec="seconds")
        if retry_after_seconds
        else None
    )
    conn.exec_driver_sql(
        """UPDATE api_usage SET status=?,request_id=?,input_tokens=?,cached_tokens=?,
        output_tokens=?,reasoning_tokens=?,actual_micros=?,error=?,finished_at=?,retry_at=? WHERE id=? AND status='reserved'""",
        (status, request_id, *values, actual, error, db.now(), retry_at, ident),
    )
