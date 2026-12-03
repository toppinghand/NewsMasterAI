"""显式预览并授权补齐北京时间当天因模型日限缺少的一级中文稿。"""

import argparse
from datetime import date, timedelta
import hashlib
import json
import time

from fastapi import HTTPException

from . import credentials, db, intelligence_ai as ai, intelligence_store as ledger
from .intelligence_notice_text import is_chinese


def needs_translation(event, articles):
    if event["title"] and not is_chinese(event["title"]):
        return True
    summary = (event["summary"] or "").strip()
    if summary:
        return not is_chinese(summary)
    return any(
        (a["summary"] or "").strip() and not is_chinese(a["summary"]) for a in articles
    )


def eligible_material(conn, row, cfg, day, batch_id=None):
    eid, revision = row["event_id"], row["revision"]
    if not conn.exec_driver_sql(
        """SELECT 1 FROM analysis_decisions d JOIN events e ON e.id=d.event_id AND e.revision=d.revision
        WHERE e.id=? AND e.revision=? AND d.state='daily_limit' AND d.at>=? AND d.at<?
        AND NOT EXISTS(SELECT 1 FROM ai_analyses a WHERE a.event_id=e.id AND a.revision=e.revision)
        AND NOT EXISTS(SELECT 1 FROM api_usage u WHERE u.work_key='event:'||e.id||':'||e.revision
            AND NOT (u.status IN ('incompatible','retryable') AND coalesce(u.actual_micros,-1)=0))
        AND NOT EXISTS(SELECT 1 FROM analysis_members m JOIN analysis_batches b ON b.id=m.batch_id
            WHERE m.event_id=e.id AND m.revision=e.revision AND (m.state='pending' OR m.state LIKE 'waiting_%')
              AND b.state IN ('running','paused') AND b.id!=?)""",
        (
            eid,
            revision,
            ledger.utc_midnight(day),
            ledger.utc_midnight(day + timedelta(days=1)),
            batch_id or 0,
        ),
    ).first():
        return None, [], "no_longer_eligible"
    if not ledger.arrived_after_enable(conn, cfg, eid):
        return None, [], "before_activation"
    event, records = ai.event_material(eid, conn)
    if not records or not ai.recent_sources(records):
        return None, [], "stale"
    if not needs_translation(event, records):
        return None, [], "chinese_available"
    # 旧版 daily_limit 没有记录等级。只接受正常预算下也首选一级的事件。
    preferred = ai.route(
        event["score"],
        event.get("independent_count", 1),
        ai.disagreement(records),
        1,
        100,
        {},
        mode=cfg["mode"],
    )
    if preferred[:1] != [1]:
        return None, [], "other_tier"
    return event, records, None


def inspect(conn, stamp):
    day = ledger.local_today()
    cfg = ledger.settings(conn, "models")
    tier = next(t for t in cfg["tiers"] if t["tier"] == 1)
    bound = credentials.identity("openai")
    if (
        not bound
        or bound != cfg["verified_identity"]
        or tier["model"] not in cfg["verified_models"]
        or not ai.catalog.fresh(tier["price_checked_at"], day)
        or not ledger.compatible(conn, cfg, tier)
        or not all(
            tier.get(key, 0) > 0
            for key in (
                "input_price",
                "cached_price",
                "output_price",
                "cache_write_price",
            )
        )
    ):
        raise HTTPException(409, "当前一级模型的连接、费率或兼容性尚未核验")
    decisions = db.rows(
        conn,
        """SELECT event_id,revision FROM analysis_decisions WHERE state='daily_limit'
        AND at>=? AND at<? ORDER BY event_id,revision""",
        (ledger.utc_midnight(day), ledger.utc_midnight(day + timedelta(days=1))),
    )
    members, excluded = [], {}
    for row in decisions:
        event, records, reason = eligible_material(conn, row, cfg, day)
        if not reason:
            try:
                _, _, estimate = ai.make_request(
                    tier, records, ai.EVENT_MODES[1], tier["max_output_tokens"]
                )
            except ValueError:
                reason = "input_limit"
        if reason:
            excluded[reason] = excluded.get(reason, 0) + 1
        else:
            members.append(dict(row, max_micros=estimate))
    cap = sum(m["max_micros"] for m in members)
    profile = ai.catalog.signature(cfg)
    mode_enabled = bool(cfg["enabled"] and cfg.get("tier1_budget_only"))
    signature = json.dumps(
        [str(day), stamp, bound, profile, mode_enabled, members], sort_keys=True
    ).encode()
    token = f"translations.{stamp}.{hashlib.sha256(signature).hexdigest()}"
    result = {
        "day": day.isoformat(),
        "tier": 1,
        "model": tier["model"],
        "enabled": mode_enabled,
        "decisions": len(decisions),
        "count": len(members),
        "excluded": excluded,
        "members": members,
        "max_usd": cap / ledger.SCALE,
        "preview_token": token,
    }
    return result, bound, profile, cap


def preview():
    with db.read() as c:
        return inspect(c, int(time.time()))[0]


def start(token):
    from . import intelligence_batches as batches

    with db.write() as c:
        prior = c.exec_driver_sql(
            "SELECT id FROM analysis_batches WHERE token=? AND recovery_day IS NOT NULL",
            (token,),
        ).scalar()
        if prior:
            return batches.batch_view(c, prior)
        try:
            prefix, raw, _ = token.split(".")
            stamp = int(raw)
        except (ValueError, TypeError):
            raise HTTPException(409, "请先预览今日一级补译") from None
        if prefix != "translations" or not 0 <= time.time() - stamp <= 900:
            raise HTTPException(409, "补译预览已失效，请重新预览")
        view, bound, profile, cap = inspect(c, stamp)
        if token != view["preview_token"] or not view["count"]:
            raise HTTPException(409, "待补译版本或模型配置已变化，或已无待补译内容")
        if not view["enabled"]:
            raise HTTPException(409, "请先启用模型和一级按预算运行")
        budget = ledger.snapshot(c)
        if not budget["active"] or min(budget["available"], budget["daily"]) <= 0:
            raise HTTPException(409, "当前没有可用于一级补译的常规预算")
        ident = c.exec_driver_sql(
            """INSERT INTO analysis_batches(token,state,max_micros,notify,created_at,credential_id,profile,recovery_day)
            VALUES(?,'running',?,0,?,?,?,?)""",
            (token, cap, db.now(), bound, profile, view["day"]),
        ).lastrowid
        for m in view["members"]:
            c.exec_driver_sql(
                "INSERT INTO analysis_members(batch_id,event_id,revision) VALUES(?,?,?)",
                (ident, m["event_id"], m["revision"]),
            )
        batches.queue_members(c, ident)
        return batches.batch_view(c, ident)


async def analyze_member(event_id, revision, batch_id, day):
    with db.read() as c:
        cfg = ledger.settings(c, "models")
        event, records, skipped = eligible_material(
            c,
            {"event_id": event_id, "revision": revision},
            cfg,
            date.fromisoformat(day),
            batch_id,
        )
    if skipped:
        return {"status": skipped}
    return await ai.analyze(
        f"event:{event_id}:{revision}",
        revision,
        event_id,
        None,
        records,
        event["score"],
        independent=event.get("independent_count", 1),
        batch_id=batch_id,
        tier1_only=True,
    )


def status(ident):
    from . import intelligence_batches as batches

    with db.read() as c:
        view = batches.batch_view(c, ident)
        if not view.get("recovery_day"):
            raise HTTPException(404, "找不到一级补译任务")
        view["members"] = db.rows(
            c,
            """SELECT m.event_id,m.revision,m.state,j.id AS job_id,j.status AS job_status,j.error,
            (SELECT u.status FROM api_usage u WHERE u.batch_id=m.batch_id AND u.event_id=m.event_id
             ORDER BY u.id DESC LIMIT 1) AS request_status
            FROM analysis_members m LEFT JOIN jobs j ON j.job_key='history:'||m.batch_id||':'||m.event_id||':'||m.revision
            WHERE m.batch_id=? ORDER BY m.event_id""",
            (ident,),
        )
        return view


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    action = cli.add_mutually_exclusive_group()
    action.add_argument("--start", metavar="PREVIEW_TOKEN")
    action.add_argument("--status", type=int, metavar="BATCH_ID")
    args = cli.parse_args()
    try:
        response = (
            start(args.start)
            if args.start
            else status(args.status)
            if args.status
            else preview()
        )
    except HTTPException as exc:
        cli.exit(1, f"{exc.detail}\n")
    print(json.dumps(response, ensure_ascii=False, indent=2))
