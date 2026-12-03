"""每六小时盘点启用的来源，有问题的订阅在已有采集退避结束后复核。"""

from datetime import datetime, timedelta

from . import db, workspace

INTERVAL_MINUTES = 360
DDL = (
    """CREATE TABLE IF NOT EXISTS source_health_schedule(
       id INTEGER PRIMARY KEY CHECK(id=1),last_checked_at TEXT NOT NULL,next_check_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS source_checks(
       source_id INTEGER PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
       state TEXT NOT NULL,checked_at TEXT NOT NULL,last_verified_at TEXT,
       issue_since TEXT,recovered_at TEXT,reason TEXT NOT NULL,probe_state TEXT NOT NULL,next_probe_at TEXT)""",
)


def classify(source, now):
    if source["last_error"]:
        return "failed", "最近一次采集失败：" + source["last_error"][:120]
    if not source["last_success"]:
        return "pending", "尚无成功采集记录，等待首次核验"
    # 安静的订阅可能主动延后数小时，按已安排的下次采集时间判断，并保留调度宽限。
    last = datetime.fromisoformat(source["last_success"])
    expected = (
        datetime.fromisoformat(source["next_fetch"])
        if source["next_fetch"]
        else last + timedelta(minutes=source["interval_minutes"])
    )
    if now > max(expected, last) + timedelta(minutes=max(30, source["interval_minutes"])):
        return "stale", "已超过预定采集时间和宽限期，等待核验订阅"
    return "healthy", "已有有效采集或未变更回执"


def sweep(conn, now):
    prior = conn.exec_driver_sql("SELECT last_checked_at,next_check_at FROM source_health_schedule").first()
    stamp = now.isoformat(timespec="seconds")
    if prior and prior[0] <= stamp < prior[1]:
        return
    for row in db.rows(conn, "SELECT * FROM sources WHERE enabled=1"):
        state, reason = classify(row, now)
        issue = state in ("failed", "stale")
        due = (
            max(
                stamp,
                row["next_fetch"] or stamp,
                row["retry_after_until"] or stamp,
                row["lease_until"] or stamp,
            )
            if state != "healthy"
            else None
        )
        conn.exec_driver_sql(
            """INSERT INTO source_checks VALUES(?,?,?,?,?,NULL,?,?,?)
            ON CONFLICT(source_id) DO UPDATE SET state=excluded.state,checked_at=excluded.checked_at,
            last_verified_at=excluded.last_verified_at,reason=excluded.reason,
            recovered_at=CASE WHEN source_checks.issue_since IS NOT NULL AND excluded.state='healthy'
                THEN excluded.last_verified_at ELSE source_checks.recovered_at END,
            issue_since=CASE WHEN excluded.issue_since IS NOT NULL THEN
                coalesce(source_checks.issue_since,excluded.issue_since) END,
            probe_state=excluded.probe_state,next_probe_at=excluded.next_probe_at""",
            (
                row["id"],
                state,
                stamp,
                row["last_success"],
                stamp if issue else None,
                reason,
                "waiting" if due else "none",
                due,
            ),
        )
    conn.exec_driver_sql(
        "INSERT OR REPLACE INTO source_health_schedule VALUES(1,?,?)",
        (stamp, (now + timedelta(minutes=INTERVAL_MINUTES)).isoformat(timespec="seconds")),
    )


def record_result(conn, source_id, *, error="", retry_at=None, probe=False):
    stamp = db.now()
    if error:
        conn.exec_driver_sql(
            """UPDATE source_checks SET state='failed',issue_since=coalesce(issue_since,?),
            reason=?,probe_state='waiting',next_probe_at=? WHERE source_id=?""",
            (stamp, ("订阅复核失败：" if probe else "最近一次采集失败：") + error[:120], retry_at, source_id),
        )
    else:
        conn.exec_driver_sql(
            """UPDATE source_checks SET state='healthy',last_verified_at=?,
            recovered_at=CASE WHEN issue_since IS NOT NULL THEN ? ELSE recovered_at END,issue_since=NULL,
            reason=?,probe_state='none',next_probe_at=NULL WHERE source_id=? AND state!='healthy'""",
            (stamp, stamp, "订阅复核通过" if probe else "采集或未变更回执核验通过", source_id),
        )


def arrange(conn, now, room):
    """复用已排队的采集；每轮最多补两项，订阅复核和新稿归档共享同一次读取。"""
    stamp = now.isoformat(timespec="seconds")
    created = 0
    active = dict(
        conn.exec_driver_sql(
            """SELECT json_extract(payload,'$[0]'),min(due_at) FROM jobs WHERE kind IN ('collect','source_probe')
           AND status IN ('pending','running') GROUP BY 1"""
        )
        .tuples()
        .all()
    )
    rows = db.rows(
        conn,
        """SELECT h.source_id,h.state,h.probe_state,h.next_probe_at,s.next_fetch,s.retry_after_until,s.lease_until
           FROM source_checks h JOIN sources s ON s.id=h.source_id WHERE s.enabled=1 AND h.state!='healthy'
           ORDER BY h.next_probe_at,h.source_id""",
    )
    for row in rows:
        sid = row["source_id"]
        work = active.get(sid)
        due = max(
            row["next_fetch"] or stamp,
            row["retry_after_until"] or stamp,
            row["lease_until"] or stamp,
            work or stamp,
        )
        if work or (row["lease_until"] or "") > stamp:
            stage = "queued"
        elif created < min(2, room) and due <= stamp and row["state"] in ("failed", "stale"):
            key = f"source-probe:{sid}:{int(now.timestamp()) // 60}"
            if workspace.enqueue(conn, key, "source_probe", [sid], stamp):
                created += 1
                stage = "queued"
            else:
                stage = "waiting"
        else:
            stage = "waiting"
        # A pending first collection has no remote deadline yet. Keep its first timestamp stable.
        if not work and due == stamp and row["next_probe_at"] and row["next_probe_at"] <= stamp:
            due = row["next_probe_at"]
        if stage != row["probe_state"] or due != row["next_probe_at"]:
            conn.exec_driver_sql(
                "UPDATE source_checks SET probe_state=?,next_probe_at=? WHERE source_id=?", (stage, due, sid)
            )
    return created


def report():
    with db.read() as conn:
        run = db.one(conn, "SELECT last_checked_at,next_check_at FROM source_health_schedule")
        items = db.rows(
            conn,
            """SELECT s.id,s.name,s.enabled,h.state,h.checked_at,
               h.last_verified_at,s.last_success AS last_success_at,h.issue_since,h.recovered_at,
               h.reason,h.next_probe_at,h.probe_state
               FROM sources s LEFT JOIN source_checks h ON h.source_id=s.id ORDER BY s.id""",
        )
    counts = dict.fromkeys(("enabled", "disabled", "healthy", "failed", "stale", "pending", "recovered"), 0)
    for item in items:
        item["enabled"] = bool(item["enabled"])
        if not item["enabled"]:
            item.update(state="disabled", reason="来源已停用", probe_state="none", next_probe_at=None)
        else:
            counts["enabled"] += 1
            if item["state"] is None:
                item.update(state="pending", reason="等待下一次定时自检", probe_state="none")
            if item["state"] == "healthy" and item["recovered_at"]:
                counts["recovered"] += 1
        counts[item["state"]] += 1
    return {
        "interval_minutes": INTERVAL_MINUTES,
        **(run or {"last_checked_at": None, "next_check_at": None}),
        "counts": counts,
        "items": items,
    }
