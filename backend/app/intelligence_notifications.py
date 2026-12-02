"""持久化 Bark 发件箱。在本机实施静默时段、每日上限、进展幂等与有限重试。"""

from datetime import datetime, time, timedelta, timezone
from typing import Protocol

import httpx

from . import db, credentials, metrics
from . import intelligence_store as ledger
from . import intelligence_transport as transport
from .news_net import public_target, valid_url


def quiet_until(cfg, priority, moment):
    now = moment.astimezone(ledger.SHANGHAI)
    start = time.fromisoformat(cfg["quiet_start"])
    end = time.fromisoformat(cfg["quiet_end"])
    clock = now.time().replace(tzinfo=None)
    if start == end or (priority == "S" and cfg["break_quiet"]):
        return None
    asleep = start <= clock < end if start < end else clock >= start or clock < end
    if not asleep:
        return None
    day = now.date() + timedelta(days=int(start > end and clock >= start))
    return datetime.combine(day, end, ledger.SHANGHAI).astimezone(timezone.utc).isoformat(timespec="seconds")


def enqueue(key, title, body, priority, url=None, *, update_translation=False):
    if url and not valid_url(url):
        return "invalid_url"
    with db.write() as conn:
        cfg = ledger.settings(conn, "notifications")
        fingerprint = credentials.identity("bark")
        testing = key.startswith("test:")
        if not fingerprint or (
            not testing and (not cfg["enabled"] or cfg["enabled_identity"] != fingerprint)
        ):
            return "disabled"
        now = db.now()
        batch = cfg["a_mode"] == "digest" and priority == "A" and key.startswith("event:")
        if batch:
            current = datetime.fromisoformat(now).astimezone(ledger.SHANGHAI)
            slots = [
                datetime.combine(current.date() + timedelta(days=d), at, ledger.SHANGHAI)
                for d in (0, 1)
                for at in (time(8, 0), time(19, 30))
            ]
            due = (
                next(slot for slot in slots if slot > current)
                .astimezone(timezone.utc)
                .isoformat(timespec="seconds")
            )
        else:
            due = now
        record = conn.exec_driver_sql(
            """INSERT INTO notifications(notification_key,title,body,priority,url,status,
            created_at,next_at,dispatch_identity) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(notification_key) DO NOTHING""",
            (
                key[:250],
                title[:220],
                body[:1400],
                priority,
                url,
                "batch_wait" if batch else "queued",
                now,
                due,
                fingerprint,
            ),
        )
        if record.rowcount:
            return "queued"
        metrics.count("duplicate_notifications")
        if priority != "S" and not update_translation:
            return "duplicate"
        pending = db.one(
            conn,
            """SELECT id,priority,status,next_at FROM notifications
               WHERE notification_key=? AND status IN ('queued','retry','batch_wait')""",
            (key[:250],),
        )
        if not pending:
            return "duplicate"
        promote = priority == "S" and pending["priority"] != "S"
        if promote or update_translation:
            final_priority = "S" if promote else pending["priority"]
            if final_priority != priority and title.startswith(f"[{priority}] "):
                title = f"[{final_priority}] " + title.removeprefix(f"[{priority}] ")
            due = now if promote and pending["status"] in ("queued", "batch_wait") else pending["next_at"]
            state = "queued" if promote and pending["status"] == "batch_wait" else pending["status"]
            conn.exec_driver_sql(
                """UPDATE notifications SET priority=?,title=?,body=?,url=?,next_at=?,status=? WHERE id=?""",
                (final_priority, title[:220], body[:1400], url, due, state, pending["id"]),
            )
        return "duplicate"


def notify_system(key, message):
    return enqueue(f"system:{ledger.local_today()}:{key}", "NewsMasterAI · 系统提醒", str(message), "A")


def notify_tracking(rule_id, event_id):
    from .intelligence_ai import event_material, recent_sources

    event, articles = event_material(event_id)
    if not event or not recent_sources(articles):
        return "stale"
    recent = articles[0]
    return enqueue(
        f"event:{event_id}:{event['revision']}",
        "追踪更新 · " + event["title"],
        f"{event['confidence']}｜{recent['name']}｜{recent['published_at']}\n{event['summary']}",
        "A",
        recent["url"],
    )


def send_event(event, articles, result=None, immediate=False):
    if not articles:
        return "no_sources"
    from .intelligence_ai import recent_sources

    with db.read() as conn:
        cfg = ledger.settings(conn, "notifications")
    fresh = [r for r in articles if recent_sources([r])]
    if not fresh:
        return "stale"
    official = [r for r in fresh if r["kind"] == "official"]
    if event["confidence"] == "未经证实" or all(r["kind"] in ("community", "aggregator") for r in fresh):
        return "rumor"
    # AI 仅微调等级。S 级实时公告可走本地快讯，无须等待云端。
    score = event["score"] if result is None else round(event["score"] * 0.8 + result["importance"] * 0.2)
    priority = "S" if score >= cfg["s_score"] else "A" if score >= cfg["a_score"] else "B"
    if priority == "B" or (immediate and not (priority == "S" and official)):
        return "digest"
    if priority != "S":
        from .workspace import settings

        if settings().get("channel_weights", {}).get(event["channel"], 1) == 0:
            return "muted"
    src = (official or fresh)[0]
    title = result["title_zh"] if result else event["title"]
    summary = result["summary_zh"] if result else event["summary"]
    stamp = f"发布 {src['published_at']}" if src["published_at"] else ""
    if src.get("updated_at") and src["updated_at"] != src["published_at"]:
        stamp = (stamp + " · " if stamp else "") + f"更新 {src['updated_at']}"
    body = f"{event['confidence']} · {src['name']} · {stamp}\n{summary}"
    return enqueue(
        f"event:{event['id']}:{event['revision']}",
        f"[{priority}] {title}",
        body,
        priority,
        src["url"],
        update_translation=result is not None,
    )


class NotificationProvider(Protocol):
    async def send(self, item: dict) -> tuple[str, str, int]: ...


class BarkProvider:
    async def send(self, item):
        if item.get("url"):
            try:
                await public_target(item["url"])
            except ValueError:
                return "failed", "原文链接未通过公开网络地址校验", 0
            except OSError:
                return "retry", "暂时无法解析原文地址，尚未发送", 0
        try:
            base, key, fingerprint = credentials.binding("bark")
            if not key or item.get("dispatch_identity") != fingerprint:
                return "cancelled", "设备连接已更换", 0
            url = transport.verified_base(base, "bark") + "/push"
            payload = {
                "device_key": key,
                "title": item["title"],
                "body": item["body"],
                "group": "NewsMasterAI",
                "level": "timeSensitive" if item["priority"] == "S" else "active",
            }
            if item.get("url"):
                payload["url"] = item["url"]
            with db.write() as conn:
                conn.exec_driver_sql(
                    "UPDATE notifications SET requested_at=? WHERE id=?", (db.now(), item["id"])
                )
            res = await transport.send_http("POST", url, payload=payload)
            if res.status_code in (502, 504):
                return "uncertain", f"Bark 网关未确认投递 HTTP {res.status_code}", 0
            if res.status_code in (429, 503):
                seconds = res.headers.get("retry-after", "")
                return (
                    "retry",
                    f"Bark HTTP {res.status_code}",
                    min(86400, int(seconds[:9])) if seconds.isdigit() else 0,
                )
            if res.status_code // 100 != 2:
                return "failed", f"Bark HTTP {res.status_code}", 0
            if res.json().get("code") != 200:
                return "failed", "Bark 未接受推送", 0
            return "sent", "", 0
        except transport.Unsent:
            return "cancelled", "设备连接在排队时已变更", 0
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return "retry", "无法连接 Bark 服务", 0
        except (httpx.HTTPError, OSError, ValueError, KeyError, AttributeError, TypeError):
            return "uncertain", "Bark 送达状态待核对", 0


def claim(only_id=None):
    with db.write() as conn:
        cfg = ledger.settings(conn, "notifications")
        fingerprint = credentials.identity("bark")
        enabled = cfg["enabled"] and cfg["enabled_identity"] == fingerprint
        if not fingerprint or (not enabled and not only_id):
            return None
        now = datetime.now(timezone.utc)
        stamp = now.isoformat(timespec="seconds")
        if enabled:
            conn.exec_driver_sql(
                "UPDATE notifications SET status='expired' WHERE status='batch_wait' AND created_at<?",
                ((now - timedelta(hours=24)).isoformat(timespec="seconds"),),
            )
            slots = db.rows(
                conn,
                """SELECT * FROM notifications WHERE status='batch_wait' AND next_at<=?
                AND dispatch_identity=? ORDER BY id LIMIT 100""",
                (stamp, fingerprint),
            )
            if slots:
                titles = "\n".join(r["title"] for r in slots)
                conn.exec_driver_sql(
                    """INSERT INTO notifications(notification_key,priority,title,body,url,status,created_at,next_at,dispatch_identity)
                    VALUES(?,'A',?,?,?,'queued',?,?,?)""",
                    (
                        f"batch:{slots[0]['id']}",
                        f"重要新闻汇总 · {len(slots)} 条",
                        titles[:1400],
                        slots[0]["url"],
                        stamp,
                        stamp,
                        fingerprint,
                    ),
                )
                for member in slots:
                    conn.exec_driver_sql(
                        "UPDATE notifications SET status='grouped' WHERE id=?", (member["id"],)
                    )
        stale_claim = (now - timedelta(minutes=3)).isoformat(timespec="seconds")
        conn.exec_driver_sql(
            """UPDATE notifications SET status='uncertain',error='进程中断或送达待核对'
                    WHERE status='sending' AND claimed_at<?""",
            (stale_claim,),
        )
        extra = "" if only_id is None else " AND id=?"
        if not enabled:
            extra += " AND notification_key LIKE 'test:%'"
        items = db.rows(
            conn,
            """SELECT * FROM notifications WHERE status IN ('queued','retry') AND next_at<=? AND dispatch_identity=?"""
            + extra
            + " ORDER BY CASE priority WHEN 'S' THEN 0 ELSE 1 END, id LIMIT 50",
            (stamp, fingerprint) if only_id is None else (stamp, fingerprint, only_id),
        )
        if not items:
            return None
        today = now.astimezone(ledger.SHANGHAI).date()
        mid = ledger.utc_midnight(today)
        end = ledger.utc_midnight(today + timedelta(days=1))
        sent = conn.exec_driver_sql(
            """SELECT COUNT(*) FROM notifications WHERE notification_key NOT LIKE 'test:%' AND
            ((status='sent' AND sent_at>=?) OR (status IN ('sending','uncertain') AND claimed_at>=?))""",
            (mid, mid),
        ).scalar_one()
        for item in items:
            is_test = item["notification_key"].startswith("test:")
            if (now - datetime.fromisoformat(item["created_at"])) > timedelta(hours=24):
                conn.exec_driver_sql(
                    "UPDATE notifications SET status='expired',error='已超过推送有效期' WHERE id=?",
                    (item["id"],),
                )
                continue
            delay = None if is_test else quiet_until(cfg, item["priority"], now)
            if not is_test and sent >= cfg["daily_limit"]:
                delay = end
            if delay:
                conn.exec_driver_sql("UPDATE notifications SET next_at=? WHERE id=?", (delay, item["id"]))
                continue
            conn.exec_driver_sql(
                """UPDATE notifications SET status='sending',attempts=attempts+1,claimed_at=?
                WHERE id=?""",
                (stamp, item["id"]),
            )
            item["attempts"] += 1
            return item
    return None


async def deliver(item, provider):
    status, error, delay = await provider.send(item)
    if status == "retry" and item["attempts"] >= 5:
        status = "failed"
    next_at = datetime.now(timezone.utc) + timedelta(
        seconds=max(delay, min(3600, 30 * 2 ** (item["attempts"] - 1)))
    )
    with db.write() as conn:
        conn.exec_driver_sql(
            """UPDATE notifications SET status=?,error=?,sent_at=?,next_at=?
            WHERE id=? AND status='sending'""",
            (
                status,
                error,
                db.now() if status == "sent" else None,
                next_at.isoformat(timespec="seconds"),
                item["id"],
            ),
        )
    return status


async def flush_notifications(provider=None, limit=6):
    provider = provider or BarkProvider()
    results = []
    for _ in range(limit):
        item = claim()
        if item is None:
            break
        results.append(await deliver(item, provider))
    return results


def notifications_view():
    with db.read() as conn:
        rows = db.rows(
            conn,
            """SELECT id,title,body,priority,status,attempts,error,url,created_at,claimed_at,requested_at,sent_at,next_at,device_confirmed_at
                    FROM notifications ORDER BY id DESC LIMIT 100""",
        )
        cfg = ledger.settings(conn, "notifications")
    cfg["enabled"] = cfg["enabled"] and cfg["enabled_identity"] == credentials.identity("bark")
    cfg.pop("enabled_identity", None)
    return {"items": rows, "settings": cfg, "key_configured": bool(credentials.secret("bark"))}
