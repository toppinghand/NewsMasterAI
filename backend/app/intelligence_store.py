"""费用账本以百万分之一美元保存，检查、预留、每日计数共享一个写事务。"""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
import json
from zoneinfo import ZoneInfo

from . import db, credentials, intelligence_catalog as catalog, metrics
from .intelligence_pacing import volume_weight

SHANGHAI = ZoneInfo("Asia/Shanghai")
OPENAI_BASE = "https://api.openai.com/v1"
SCALE = 1_000_000


def local_today():
    return datetime.now(SHANGHAI).date()


def utc_midnight(day):
    return datetime.combine(day, time(), SHANGHAI).astimezone(timezone.utc).isoformat(timespec="seconds")


def micros(dollars):
    return int((Decimal(str(dollars)) * SCALE).to_integral_value(rounding=ROUND_CEILING))


def price(tokens_in, cached, tokens_out, tier, written=0):
    # $/百万 tokens 恰好等于每 token 的百万分之一美元。
    parts = (
        (tokens_in - cached - written, "input_price"),
        (cached, "cached_price"),
        (tokens_out, "output_price"),
    )
    amount = sum(Decimal(n) * Decimal(str(tier[field])) for n, field in parts)
    amount += Decimal(written) * Decimal(str(tier.get("cache_write_price") or tier["input_price"]))
    return int(amount.to_integral_value(rounding=ROUND_CEILING))


def defaults():
    first = local_today()
    next_month = first + timedelta(days=30)
    return {
        "budget": {
            "cycle_start": first.isoformat(),
            "cycle_end": next_month.isoformat(),
            "renewal_anchor_day": None,
            "renewal_weights": None,
            "limit_usd": 100,
            "regular_usd": 65,
            "daily_pacing": "even",
            "reserve_usd": 30,
            "buffer_usd": 5,
            "external_spent_usd": 0,
            "manual_remaining_usd": None,
            "manual_spent_baseline": 0,
            "manual_external_baseline": 0,
            "manual_account_identity": "",
            "last_reconciled_at": None,
            "platform_spent_usd": None,
            "platform_local_baseline": 0,
            "platform_external_baseline": 0,
            "platform_checked_at": None,
            "first_enabled_day": None,
            "provider_blocked_at": None,
            "test_carry_micros": 0,
        },
        "models": {
            "enabled": False,
            "tier1_budget_only": False,
            "base_url": OPENAI_BASE,
            "verified_models": [],
            "verified_at": None,
            "verified_identity": "",
            "mode": "balanced",
            "article_watermark": None,
            "digest_watermark": None,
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
                    "max_input_tokens": 12000,
                    "timeout_seconds": 60,
                    "retries": 2,
                    "concurrency": 4,
                    "allow_fallback": True,
                    "cache_write_price": None,
                    "price_checked_at": None,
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
            "a_mode": "immediate",
            "enabled_identity": "",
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
        """CREATE TABLE IF NOT EXISTS billing_cycles(cycle_start TEXT,cycle_end TEXT,limit_usd REAL,
            PRIMARY KEY(cycle_start,cycle_end))""",
        "CREATE TABLE IF NOT EXISTS activation_versions(event_id INTEGER PRIMARY KEY,revision INTEGER NOT NULL)",
        """CREATE TABLE IF NOT EXISTS analysis_batches(id INTEGER PRIMARY KEY,token TEXT NOT NULL UNIQUE,
            state TEXT NOT NULL,max_micros INTEGER NOT NULL,notify INTEGER NOT NULL,created_at TEXT NOT NULL,
            credential_id TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS analysis_members(batch_id INTEGER,event_id INTEGER,revision INTEGER,
            state TEXT NOT NULL DEFAULT 'pending', PRIMARY KEY(batch_id,event_id))""",
        """CREATE TABLE IF NOT EXISTS budget_alerts(id INTEGER PRIMARY KEY,day TEXT NOT NULL,
            reason TEXT NOT NULL,created_at TEXT NOT NULL,body TEXT NOT NULL,UNIQUE(day,reason))""",
        """CREATE TABLE IF NOT EXISTS model_trials(credential_id TEXT,model TEXT,reasoning TEXT,
            verified_at TEXT,provenance TEXT NOT NULL, PRIMARY KEY(credential_id,model,reasoning))""",
    ]
    with db.write() as conn:
        for sql in tables:
            conn.exec_driver_sql(sql)
        columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(api_usage)")}
        batch_columns = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(analysis_batches)")}
        if "profile" not in batch_columns:
            conn.exec_driver_sql("ALTER TABLE analysis_batches ADD COLUMN profile TEXT NOT NULL DEFAULT ''")
        if "recovery_day" not in batch_columns:
            conn.exec_driver_sql("ALTER TABLE analysis_batches ADD COLUMN recovery_day TEXT")
        if "retry_usage_id" not in batch_columns:
            conn.exec_driver_sql("ALTER TABLE analysis_batches ADD COLUMN retry_usage_id INTEGER")
        if "budget_only" not in columns:
            conn.exec_driver_sql("ALTER TABLE api_usage ADD COLUMN budget_only INTEGER NOT NULL DEFAULT 0")
        if "validation_json" not in columns:
            conn.exec_driver_sql("ALTER TABLE api_usage ADD COLUMN validation_json TEXT")
        if "retry_at" not in columns:
            conn.exec_driver_sql("ALTER TABLE api_usage ADD COLUMN retry_at TEXT")
        for field in ("batch_id", "cache_write_tokens", "elapsed_ms"):
            if field not in columns:
                conn.exec_driver_sql(f"ALTER TABLE api_usage ADD COLUMN {field} INTEGER")
        if "provenance" not in columns:
            conn.exec_driver_sql("ALTER TABLE api_usage ADD COLUMN provenance TEXT NOT NULL DEFAULT 'legacy'")
        notice_columns = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(notifications)")}
        if "device_confirmed_at" not in notice_columns:
            conn.exec_driver_sql("ALTER TABLE notifications ADD COLUMN device_confirmed_at TEXT")
        for field in ("dispatch_identity", "requested_at", "copy_kind", "chinese_deadline"):
            if field not in notice_columns:
                conn.exec_driver_sql(f"ALTER TABLE notifications ADD COLUMN {field} TEXT")
        if "grouped_into" not in notice_columns:
            conn.exec_driver_sql("ALTER TABLE notifications ADD COLUMN grouped_into INTEGER")
        if "provenance" not in {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(ai_analyses)")}:
            conn.exec_driver_sql(
                "ALTER TABLE ai_analyses ADD COLUMN provenance TEXT NOT NULL DEFAULT 'legacy'"
            )
        for name, obj in defaults().items():
            conn.exec_driver_sql(
                "INSERT OR IGNORE INTO intelligence_settings VALUES (?,?)", (name, json.dumps(obj))
            )
        # Older installations lack credential-bound authorization. Keep settings, revoke old grants.
        for section, field in (("models", "verified_identity"), ("notifications", "enabled_identity")):
            old = json.loads(
                conn.exec_driver_sql(
                    "SELECT value FROM intelligence_settings WHERE name=?", (section,)
                ).scalar_one()
            )
            if field not in old:
                old.update(enabled=False)
                if section == "models":
                    old.update(verified_models=[], verified_at=None)
                else:
                    conn.exec_driver_sql(
                        "UPDATE notifications SET status='cancelled' WHERE status IN ('queued','retry')"
                    )
                old[field] = ""
                save(conn, section, old, ["migrated_authorization"])
        cfg = settings(conn, "budget")
        unedited = not conn.exec_driver_sql(
            "SELECT 1 FROM intelligence_audit WHERE section='budget' LIMIT 1"
        ).first()
        if unedited and cfg["reserve_usd"] == 25 and cfg["regular_usd"] == 65 and cfg["limit_usd"] == 100:
            cfg["reserve_usd"] = 30
            save(conn, "budget", cfg, ["reserve_usd"])
        record_cycle(conn, cfg)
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
    stored = json.loads(
        conn.exec_driver_sql("SELECT value FROM intelligence_settings WHERE name=?", (name,)).scalar_one()
    )
    default = defaults()[name]
    if name == "models":
        templates = {t["tier"]: t for t in default["tiers"]}
        stored["tiers"] = [templates[t["tier"]] | t for t in stored["tiers"]]
    return default | stored


def record_cycle(conn, cfg):
    conn.exec_driver_sql(
        "INSERT OR REPLACE INTO billing_cycles VALUES(?,?,?)",
        (cfg["cycle_start"], cfg["cycle_end"], cfg["limit_usd"]),
    )


def save(conn, name, obj, fields):
    conn.exec_driver_sql("UPDATE intelligence_settings SET value=? WHERE name=?", (json.dumps(obj), name))
    conn.exec_driver_sql(
        "INSERT INTO intelligence_audit(section,created_at,fields) VALUES(?,?,?)",
        (name, db.now(), ",".join(sorted(fields))),
    )


def test_usage(conn) -> int:
    """历次模型验收已结算或仍待核对的总额，含从备份外结转的微美元。"""
    local = conn.exec_driver_sql(
        """SELECT COALESCE(SUM(COALESCE(actual_micros,estimated_micros)),0)
           FROM api_usage WHERE job_kind='test'"""
    ).scalar_one()
    return settings(conn, "budget")["test_carry_micros"] + local


def snapshot(conn, cfg=None, *, today=None, exclude_hold=None):
    cfg = cfg or settings(conn, "budget")
    start, end = date.fromisoformat(cfg["cycle_start"]), date.fromisoformat(cfg["cycle_end"])
    today = today or local_today()
    today_utc = utc_midnight(today)
    bounds = (utc_midnight(start), utc_midnight(end))
    params = (today_utc, *bounds)
    omit_hold = ""
    if exclude_hold is not None:
        omit_hold = " AND id<>?"
        params += (exclude_hold,)
    totals = db.one(
        conn,
        """
      SELECT COALESCE(SUM(COALESCE(actual_micros,0)),0) spent,
        COALESCE(SUM(CASE WHEN status IN ('reserved','uncertain') THEN estimated_micros ELSE 0 END),0) held,
        COALESCE(SUM(CASE WHEN tier<3 AND job_kind IN ('event','history') THEN
          COALESCE(actual_micros,CASE WHEN status IN ('reserved','uncertain') THEN estimated_micros ELSE 0 END) ELSE 0 END),0) normal_spend,
        COALESCE(SUM(CASE WHEN created_at>=? AND tier<3 AND job_kind IN ('event','history') THEN
          COALESCE(actual_micros,CASE WHEN status IN ('reserved','uncertain') THEN estimated_micros ELSE 0 END) ELSE 0 END),0) today_normal
      FROM api_usage WHERE created_at>=? AND created_at<?""" + omit_hold,
        params,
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
    reconciled = cfg.get("last_reconciled_at")
    confirmed = bool(
        reconciled
        and cfg["manual_remaining_usd"] is not None
        and not cfg.get("provider_blocked_at")
        and cfg.get("manual_account_identity", "") == credentials.identity("openai")
    )
    stale = confirmed and datetime.now(timezone.utc) - datetime.fromisoformat(reconciled) > timedelta(days=7)
    if not confirmed:
        available = 0
    elif stale:
        available = max(0, available - micros(cfg["manual_remaining_usd"]) // 4)
    if cfg.get("platform_spent_usd") is not None:
        later_local = max(0, totals["spent"] - cfg["platform_local_baseline"])
        later_shared = max(0, external - cfg["platform_external_baseline"])
        available = max(
            0,
            min(
                available,
                limit
                - buffer
                - micros(cfg["platform_spent_usd"])
                - later_local
                - later_shared
                - totals["held"],
            ),
        )
    days = max(0, (end - max(today, start)).days)
    regular = max(
        0,
        min(
            micros(cfg["regular_usd"]) - totals["normal_spend"],
            limit - buffer - external - micros(cfg["reserve_usd"]) - totals["normal_spend"],
            available,
        ),
    )
    # 先将今日已花金额加回预算池，按权重分配后再扣回，避免重复扣减。
    pacing = volume_weight(conn, cfg.get("daily_pacing", "even"), today, datetime.now(SHANGHAI).hour, SHANGHAI)
    weight = round(pacing["multiplier"] * 1000)
    pool = regular + totals["today_normal"]
    today_share = pool * weight // (weight + max(days - 1, 0) * 1000)
    daily = max(0, min(regular, today_share - totals["today_normal"]))
    first_day = cfg.get("first_enabled_day") in (None, today.isoformat())
    first_left = max(0, micros(2) - totals["today_normal"]) if first_day else None
    if first_left is not None:
        daily = min(daily, first_left)
    elapsed = max(1, min((today - start).days + 1, (end - start).days))
    return {
        **totals,
        "available": available if active else 0,
        "daily": daily if active else 0,
        "pacing": pacing,
        "days": days,
        "active": active,
        "projection": external + round(used / elapsed * (end - start).days),
        "bounds": bounds,
        "account_confirmed": confirmed,
        "account_status": "stale" if stale else "confirmed" if confirmed else "unconfirmed",
        "first_left": first_left,
    }


def budget_view():
    with db.read() as conn:
        cfg = settings(conn, "budget")
        snap = snapshot(conn, cfg)
        usage = db.rows(
            conn,
            """SELECT id,model,tier,status,created_at,finished_at,retry_at,request_id,
            event_id,digest_id,job_kind,batch_id,input_tokens,cached_tokens,cache_write_tokens,output_tokens,reasoning_tokens,elapsed_ms,provenance,error,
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
        scope = "u.created_at>=? AND u.created_at<?"
        totals = db.one(
            conn,
            f"""SELECT coalesce(sum(input_tokens),0) input_tokens,
            coalesce(sum(cached_tokens),0) cached_tokens,coalesce(sum(output_tokens),0) output_tokens,
            coalesce(sum(reasoning_tokens),0) reasoning_tokens FROM api_usage u WHERE {scope}""",
            snap["bounds"],
        )

        def group_by(field, source="api_usage u", condition=""):
            return db.rows(
                conn,
                f"""SELECT {field},count(*) calls,coalesce(sum(actual_micros),0)/1000000.0 cost_usd
            FROM {source} WHERE {scope} {condition} GROUP BY 1 ORDER BY 1""",
                snap["bounds"],
            )

        daily_series = group_by("date(u.created_at,'+8 hours') day")
        by_task = group_by("u.job_kind")
        has_events = conn.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE name='events'").first()
        by_channel = (
            group_by(
                "coalesce(e.channel,'简报及其他') channel",
                "api_usage u LEFT JOIN events e ON e.id=u.event_id",
                "AND u.job_kind IN ('event','history')",
            )
            if has_events
            else []
        )
        average = conn.exec_driver_sql(
            f"""SELECT sum(actual_micros)/1000000.0 /
            nullif(count(distinct work_key),0) FROM api_usage u WHERE {scope} AND job_kind IN ('event','history') AND event_id IS NOT NULL
            AND actual_micros IS NOT NULL""",
            snap["bounds"],
        ).scalar()
        alerts = db.rows(
            conn,
            "SELECT created_at,body FROM budget_alerts WHERE created_at>=? AND created_at<? ORDER BY id DESC LIMIT 50",
            snap["bounds"],
        )
        cycles = db.rows(conn, "SELECT * FROM billing_cycles ORDER BY cycle_start DESC LIMIT 24")
        for cycle in cycles:
            cycle.update(
                db.one(
                    conn,
                    """SELECT count(*) calls,coalesce(sum(actual_micros),0)/1000000.0 cost_usd
                FROM api_usage WHERE created_at>=? AND created_at<?""",
                    tuple(utc_midnight(date.fromisoformat(cycle[k])) for k in ("cycle_start", "cycle_end")),
                )
            )
    cfg.pop("manual_spent_baseline", None)
    cfg.pop("manual_external_baseline", None)
    cfg.pop("manual_account_identity", None)
    cfg.pop("test_carry_micros", None)
    cfg.pop("renewal_anchor_day", None)
    cfg.pop("renewal_weights", None)
    platform_baseline = (cfg["platform_local_baseline"] + cfg["platform_external_baseline"]) / SCALE
    cfg.pop("platform_local_baseline", None)
    cfg.pop("platform_external_baseline", None)
    elapsed = max(1, (local_today() - date.fromisoformat(cfg["cycle_start"])).days + 1)
    spend_rate = snap["spent"] / elapsed
    until_empty = (
        (local_today() + timedelta(days=min(36500, int(snap["available"] / spend_rate)))).isoformat()
        if spend_rate
        else None
    )
    platform = cfg["platform_spent_usd"]
    return {
        "settings": cfg,
        "spent_usd": snap["spent"] / SCALE,
        "held_usd": snap["held"] / SCALE,
        "available_usd": snap["available"] / SCALE,
        "daily_usd": snap["daily"] / SCALE,
        "pacing": snap["pacing"],
        "projected_usd": snap["projection"] / SCALE,
        "days_remaining": snap["days"],
        "active": snap["active"],
        "usage": usage,
        "by_model": groups,
        "daily_series": daily_series,
        "by_task": by_task,
        "by_channel": by_channel,
        "totals": totals,
        "average_event_usd": average,
        "alerts": alerts,
        "cycles": cycles,
        "estimated_exhaustion_date": until_empty,
        "degradation_level": "paused"
        if not snap["available"]
        else "economy"
        if snap["daily"] == 0 or snap["available"] < micros(0.10)
        else "normal",
        "account_confirmed": snap["account_confirmed"],
        "first_day_remaining_usd": snap["first_left"] / SCALE if snap["first_left"] is not None else None,
        "account_status": snap["account_status"],
        "last_reconciled_at": cfg["last_reconciled_at"],
        "platform_spent_usd": platform,
        "platform_difference_usd": None
        if platform is None or not cfg["platform_checked_at"]
        else round(platform - platform_baseline, 6),
        "platform_checked_at": cfg["platform_checked_at"],
    }


class Gate(Exception):
    """预算/幂等状态的正常分支。"""

    def __init__(self, reason, retry_after_seconds=0, *, previous_error=""):
        super().__init__(reason)
        self.retry_after_seconds = retry_after_seconds
        self.previous_error = previous_error


def work_attempts(conn, key):
    return db.rows(conn, """SELECT id,status,model,error,actual_micros,finished_at,tier,budget_only
        FROM api_usage WHERE work_key=? ORDER BY id""", (key,))


def charged_failure(attempts):
    """仅放行已明确结算的校验失败；任何未决或其他终态都优先阻止重发。"""
    last = None
    for row in attempts:
        if row["status"] == "invalid" and row["finished_at"] and (row["actual_micros"] or 0) > 0:
            last = row
        elif row["status"] not in ("retryable", "incompatible") or row["actual_micros"] != 0:
            return None
    return last


def authorized_batch(conn, batch_id, cfg, key, event_id, *, recovery):
    batch = db.one(conn, "SELECT * FROM analysis_batches WHERE id=?", (batch_id,))
    if (
        not batch or batch["state"] != "running" or batch["credential_id"] != cfg["verified_identity"]
        or batch["profile"] != catalog.signature(cfg) or bool(batch["recovery_day"]) != recovery
    ):
        raise Gate("batch_paused")
    if not conn.exec_driver_sql(
        """SELECT 1 FROM analysis_members WHERE batch_id=? AND event_id=? AND state='pending'
           AND 'event:'||event_id||':'||revision=?""",
        (batch_id, event_id, key),
    ).first():
        raise Gate("batch_paused")
    if batch["retry_usage_id"] and not conn.exec_driver_sql(
        """SELECT 1 FROM events e WHERE e.id=? AND 'event:'||e.id||':'||e.revision=?
           AND NOT EXISTS (SELECT 1 FROM ai_analyses a WHERE a.event_id=e.id AND a.revision=e.revision)""",
        (event_id, key),
    ).first():
        raise Gate("changed")
    if recovery:
        if not cfg["enabled"] or not cfg["tier1_budget_only"]:
            raise Gate("tier1_budget_only_disabled")
        if not conn.exec_driver_sql(
            """SELECT 1 FROM events e JOIN analysis_decisions d ON e.id=d.event_id AND e.revision=d.revision
               WHERE e.id=? AND 'event:'||e.id||':'||e.revision=? AND d.state='daily_limit'
               AND date(d.at,'+8 hours')=?
               AND NOT EXISTS(SELECT 1 FROM ai_analyses a WHERE a.event_id=e.id AND a.revision=e.revision)
               AND EXISTS(SELECT 1 FROM articles a WHERE a.event_id=e.id
                   AND julianday(coalesce(a.updated_at,a.published_at)) BETWEEN julianday('now','-36 hours')
                   AND julianday('now','+10 minutes'))""",
            (event_id, key, batch["recovery_day"]),
        ).first():
            raise Gate("stale")
        if not arrived_after_enable(conn, cfg, event_id):
            raise Gate("before_activation")
    return batch


def batch_cost(conn, batch_id):
    return conn.exec_driver_sql(
        "SELECT coalesce(sum(coalesce(actual_micros,estimated_micros)),0) FROM api_usage WHERE batch_id=?",
        (batch_id,),
    ).scalar_one()


def check_dispatch(ident, expected_identity, tier):
    """传输等待结束后核对原预留及其授权，尚未发出请求。"""
    with db.read() as conn:
        work = db.one(
            conn,
            """SELECT work_key,job_kind,event_id,batch_id,budget_only,created_at,estimated_micros
            FROM api_usage WHERE id=? AND status='reserved'""",
            (ident,),
        )
        cfg = settings(conn, "models")
        if not work or tier not in cfg["tiers"] or cfg["verified_identity"] != expected_identity:
            raise Gate("disabled")
        today = local_today()
        recheck_budget = bool(work["budget_only"])
        if work["budget_only"]:
            if not cfg["enabled"] or not cfg["tier1_budget_only"]:
                raise Gate("tier1_budget_only_disabled")
            if not arrived_after_enable(conn, cfg, work["event_id"]):
                raise Gate("before_activation")
        if work["batch_id"] is not None:
            batch = authorized_batch(
                conn, work["batch_id"], cfg, work["work_key"], work["event_id"],
                recovery=work["job_kind"] == "event",
            )
            recheck_budget = recheck_budget or bool(batch["retry_usage_id"])
            if batch_cost(conn, work["batch_id"]) > batch["max_micros"]:
                raise Gate("batch_budget")
        if recheck_budget:
            reserved_day = datetime.fromisoformat(work["created_at"]).astimezone(SHANGHAI).date()
            # 把本请求的预留加回一次后复核，其他请求的全部预留仍然占用预算。
            snap = snapshot(conn, today=today, exclude_hold=ident)
            if reserved_day != today or work["estimated_micros"] > snap["available"]:
                raise Gate("budget")
            if tier["tier"] < 3 and work["estimated_micros"] > snap["daily"]:
                raise Gate("daily_budget")


def reserve(
    conn,
    work_key,
    model,
    job_kind,
    event_id,
    digest_id,
    estimated,
    tier_settings,
    batch_id=None,
    expected_identity=None,
    *,
    tier1_only=False,
):
    current = settings(conn, "models")
    stamp = db.now()
    today = datetime.fromisoformat(stamp).astimezone(SHANGHAI).date()
    tier = tier_settings["tier"]
    if tier1_only and (not batch_id or job_kind != "event" or tier != 1 or not current["tier1_budget_only"]):
        raise Gate("tier1_budget_only_disabled")
    if (job_kind == "event" and batch_id and not tier1_only) or (job_kind == "history" and not batch_id):
        raise Gate("batch_paused")
    if (
        (not current["enabled"] and job_kind != "test" and not (job_kind == "history" and batch_id))
        or model not in current["verified_models"]
        or tier_settings not in current["tiers"]
        or not credentials.identity("openai")
        or current["verified_identity"] != credentials.identity("openai")
        or (expected_identity is not None and expected_identity != current["verified_identity"])
        or current["base_url"] != credentials.service_base("openai")
    ):
        raise Gate("disabled")
    if not catalog.fresh(tier_settings.get("price_checked_at"), today) or any(
        not tier_settings.get(k) or tier_settings[k] <= 0
        for k in ("input_price", "cached_price", "output_price", "cache_write_price")
    ):
        raise Gate("price_unverified")
    if job_kind != "test" and not compatible(conn, current, tier_settings):
        raise Gate("unverified_model")
    if expected_identity is not None and job_kind == "event":
        if not arrived_after_enable(conn, current, event_id):
            raise Gate("before_activation")
    if (
        expected_identity is not None
        and job_kind == "digest"
        and digest_id <= (current["digest_watermark"] or 0)
    ):
        raise Gate("before_activation")
    retry_id = conn.exec_driver_sql(
        "SELECT retry_usage_id FROM analysis_batches WHERE id=?", (batch_id,)
    ).scalar() if job_kind == "history" else None
    attempts = work_attempts(conn, work_key)
    retry_by_budget = False
    if retry_id:
        prior = charged_failure(attempts)
        if not prior or prior["id"] != retry_id:
            raise Gate("already_processed")
        retry_by_budget = prior["tier"] == 1 and bool(prior["budget_only"]) and current["enabled"]
        # 新授权仅跨过明确确认的那次结算，之后的尝试继续遵守原有防重与重试规则。
        attempts = [row for row in attempts if row["id"] > prior["id"]]
    if any(a["status"] not in ("retryable", "incompatible") for a in attempts):
        metrics.count("duplicate_analysis")
        raise Gate("already_processed")
    retry_errors = [a for a in attempts if a["status"] == "retryable"]
    if len(attempts) >= 3 or sum(a["model"] == model for a in retry_errors) > tier_settings["retries"]:
        if retry_errors and job_kind != "test":
            raise Gate("retries_exhausted", previous_error=retry_errors[-1]["error"])
        metrics.count("duplicate_analysis")
        raise Gate("already_processed")
    if any(a["status"] == "incompatible" and a["model"] == model for a in attempts):
        raise Gate("incompatible")
    snap = snapshot(conn, today=today)
    if not snap["active"] or estimated <= 0 or estimated > snap["available"]:
        raise Gate("budget")
    if job_kind == "test" and test_usage(conn) + estimated > SCALE:
        raise Gate("test_budget")
    if job_kind in ("event", "history") and tier < 3 and estimated > snap["daily"]:
        raise Gate("daily_budget")
    live_count = conn.exec_driver_sql(
        "SELECT count(*) FROM api_usage WHERE tier=? AND status='reserved' AND created_at>=?",
        (tier, (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat(timespec="seconds")),
    ).scalar_one()
    if live_count >= tier_settings["concurrency"]:
        raise Gate("concurrency", 30)
    if batch_id is not None:
        batch = authorized_batch(conn, batch_id, current, work_key, event_id, recovery=tier1_only)
        if batch_cost(conn, batch_id) + estimated > batch["max_micros"]:
            raise Gate("batch_budget")
    budget_only = current["tier1_budget_only"] and tier == 1 and (job_kind == "event" or retry_by_budget)
    if not budget_only:
        limit = tier_settings["daily_limit"]
        if job_kind == "digest" and tier == 3:
            limit = min(2, limit)
        count = conn.exec_driver_sql(
            """SELECT COUNT(*) FROM api_usage WHERE tier=?
            AND CASE WHEN tier=3 THEN (job_kind='digest')=? ELSE 1 END AND created_at>=?""",
            (tier, job_kind == "digest", utc_midnight(today)),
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
        created_at,status,estimated_micros,batch_id,budget_only) VALUES (?,?,?,?,?,?,?,'reserved',?,?,?)""",
        (work_key, model, tier, job_kind, event_id, digest_id, stamp, estimated, batch_id, int(budget_only)),
    )
    return res.lastrowid


def compatible(conn, cfg, tier):
    if cfg["base_url"] == OPENAI_BASE and tier["model"] in catalog.RATES:
        return True
    return bool(
        conn.exec_driver_sql(
            """SELECT 1 FROM model_trials WHERE credential_id=? AND model=? AND reasoning=?
        AND provenance IN ('openai','compatible')""",
            (cfg["verified_identity"], tier["model"], tier["reasoning"]),
        ).first()
    )


def arrived_after_enable(conn, cfg, event_id):
    return bool(
        conn.exec_driver_sql(
            """SELECT 1 FROM events e WHERE e.id=? AND (
        EXISTS(SELECT 1 FROM articles a WHERE a.event_id=e.id AND a.id>?) OR
        EXISTS(SELECT 1 FROM activation_versions v WHERE v.event_id=e.id AND v.revision<e.revision))""",
            (event_id, cfg["article_watermark"] or 0),
        ).first()
    )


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
