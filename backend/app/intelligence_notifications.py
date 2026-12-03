"""持久化 Bark 发件箱。在本机实施静默时段、每日上限、进展幂等与有限重试。"""

from datetime import datetime, time, timedelta, timezone
import json
import re
from typing import Protocol

import httpx

from . import db, credentials, metrics
from . import intelligence_store as ledger
from . import intelligence_notice_text as wording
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


def enqueue(
    key,
    title,
    body,
    priority,
    url=None,
    *,
    update_translation=False,
    copy_kind=None,
    wait=False,
):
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
        deadline = None
        if wait and priority == "A" and copy_kind == "fallback":
            deadline = (datetime.fromisoformat(now) + timedelta(minutes=10)).isoformat(timespec="seconds")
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
            created_at,next_at,dispatch_identity,copy_kind,chinese_deadline)
            VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(notification_key) DO NOTHING""",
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
                copy_kind,
                deadline,
            ),
        )
        if record.rowcount:
            return "queued"
        metrics.count("duplicate_notifications")
        if priority != "S" and not update_translation:
            return "duplicate"
        pending = db.one(
            conn,
            """SELECT id,title,priority,status,next_at,copy_kind,chinese_deadline,created_at FROM notifications
               WHERE notification_key=? AND status IN ('queued','retry','batch_wait')""",
            (key[:250],),
        )
        if not pending:
            return "duplicate"
        promote = priority == "S" and pending["priority"] != "S"
        if promote or update_translation:
            final_priority = "S" if promote else pending["priority"]
            if final_priority != priority and title.startswith(wording.level(priority)):
                title = wording.level(final_priority) + title.removeprefix(wording.level(priority))
            due = now if promote and pending["status"] in ("queued", "batch_wait") else pending["next_at"]
            state = "queued" if promote and pending["status"] == "batch_wait" else pending["status"]
            if final_priority == "S":
                deadline = None
            elif deadline:
                # 重试或重启不能延长最初那条通知的等待时间。
                deadline = (datetime.fromisoformat(pending["created_at"]) + timedelta(minutes=10)).isoformat(
                    timespec="seconds"
                )
            if pending["chinese_deadline"] and not deadline and state == "queued":
                due = min(now, due)
            rank = {None: 0, "fallback": 1, "source": 2, "analysis": 3}
            if rank.get(pending["copy_kind"], 0) > rank.get(copy_kind, 0):
                best_title = pending["title"]
                if promote and best_title.startswith(wording.level("A")):
                    best_title = wording.level("S") + best_title.removeprefix(wording.level("A"))
                conn.exec_driver_sql(
                    "UPDATE notifications SET priority=?,title=?,next_at=?,status=? WHERE id=?",
                    (final_priority, best_title, due, state, pending["id"]),
                )
                return "duplicate"
            conn.exec_driver_sql(
                """UPDATE notifications SET priority=?,title=?,body=?,url=?,next_at=?,status=?,
                   copy_kind=?,chinese_deadline=? WHERE id=?""",
                (
                    final_priority,
                    title[:220],
                    body[:1400],
                    url,
                    due,
                    state,
                    copy_kind,
                    deadline,
                    pending["id"],
                ),
            )
        return "duplicate"


def notify_system(key, message):
    return enqueue(
        f"system:{ledger.local_today()}:{key}",
        "NewsMasterAI · 系统提醒",
        str(message),
        "A",
    )


def notify_tracking(rule_id, event_id):
    from .intelligence_ai import event_material, recent_sources

    event, articles = event_material(event_id)
    if not event or not recent_sources(articles):
        return "stale"
    key = f"event:{event_id}:{event['revision']}"
    with db.read() as conn:
        saved, cited = wording.cached(conn, key)
        copy = wording.event_copy(
            event,
            cited or [a for a in articles if recent_sources([a])],
            "A",
            saved,
            True,
        )
        wait = copy.kind == "fallback" and can_wait(conn, event_id)
    return enqueue(
        key,
        copy.title,
        copy.body,
        "A",
        copy.url,
        copy_kind=copy.kind,
        wait=wait,
    )


def can_wait(conn, event_id):
    cfg = ledger.settings(conn, "models")
    fingerprint = credentials.identity("openai")
    return (
        cfg["enabled"]
        and bool(fingerprint)
        and cfg["verified_identity"] == fingerprint
        and ledger.arrived_after_enable(conn, cfg, event_id)
        and ledger.snapshot(conn)["available"] > 0
    )


def send_event(event, articles, result=None, immediate=False, *, wait=False):
    if not articles:
        return "no_sources"
    from .intelligence_ai import recent_sources

    key = f"event:{event['id']}:{event['revision']}"
    with db.read() as conn:
        cfg = ledger.settings(conn, "notifications")
        saved, cited = wording.cached(conn, key)
    fresh = [r for r in articles if recent_sources([r])]
    if not fresh:
        return "stale"
    official = [r for r in fresh if r["kind"] == "official"]
    if event["confidence"] == "未经证实" or all(r["kind"] in ("community", "aggregator") for r in fresh):
        return "rumor"
    # AI 仅微调等级。S 级实时公告可走本地快讯，无须等待云端。
    score = event["score"] if not saved else round(event["score"] * 0.8 + saved["importance"] * 0.2)
    priority = "S" if score >= cfg["s_score"] else "A" if score >= cfg["a_score"] else "B"
    if priority == "B" or (immediate and not (priority == "S" and official)):
        return "digest"
    if priority != "S":
        from .workspace import settings

        if settings().get("channel_weights", {}).get(event["channel"], 1) == 0:
            return "muted"
    copy = wording.event_copy(event, cited or fresh, priority, saved)
    return enqueue(
        key,
        copy.title,
        copy.body,
        priority,
        copy.url,
        copy_kind=copy.kind,
        update_translation=not immediate,
        wait=wait,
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
                    "UPDATE notifications SET requested_at=? WHERE id=?",
                    (db.now(), item["id"]),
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
        except (
            httpx.HTTPError,
            OSError,
            ValueError,
            KeyError,
            AttributeError,
            TypeError,
        ):
            return "uncertain", "Bark 送达状态待核对", 0


def analysis_pending(conn, key):
    state = conn.exec_driver_sql(
        "SELECT status FROM api_usage WHERE work_key=? ORDER BY id DESC LIMIT 1", (key,)
    ).scalar()
    return state in ("reserved", "retryable")


def prepare_news(conn, item, now, *, allow_wait=True):
    """重新检查指定版本；旧队列的原文只能在核对后进入 Bark。"""
    from .intelligence_ai import event_material, recent_sources

    key = item["notification_key"]
    prior = item.get("copy_kind")
    deadline = item.get("chinese_deadline")
    event_key = re.fullmatch(r"event:(\d+):(\d+)", key)
    digest_key = re.fullmatch(r"digest:(\d+)", key)
    batch_key = re.fullmatch(r"batch:(\d+)", key)
    if event_key:
        eid, rev = map(int, event_key.groups())
        saved, cited = wording.cached(conn, key)
        if not saved and prior in ("analysis", "source"):
            return True
        event, sources = event_material(eid, conn)
        sources = [source for source in sources if recent_sources([source])]
        if not event or event["revision"] != rev:
            has_timeline = conn.exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_timeline'"
            ).scalar()
            sources = (
                db.rows(
                    conn,
                    """SELECT t.title,t.summary,s.name,s.kind,a.url,a.id
                FROM event_timeline t JOIN articles a ON a.id=t.article_id JOIN sources s ON s.id=a.source_id
                WHERE t.event_id=? AND t.revision=?""",
                    (eid, rev),
                )
                if has_timeline
                else []
            )
            # 旧库没有快照时保留该通知自身的文字，避免借用更新版本的报道。
            title = re.sub(
                r"^(?:\[[AS]\]\s*|【(?:紧急|重要)】|追踪更新\s*·\s*)+",
                "",
                item["title"],
            )
            event = {
                "title": title if not prior else "",
                "summary": item["body"].rsplit("\n", 1)[-1] if not prior else "",
                "origin_url": item["url"],
                "source_name": "原通知记录",
            }
        copy = wording.event_copy(
            event,
            cited or sources,
            item["priority"],
            saved,
            tracking="追踪" in item["title"][:12],
        )
    elif digest_key:
        did = int(digest_key[1])
        row = db.one(conn, "SELECT * FROM digests WHERE id=?", (did,))
        if not row and prior in ("source", "analysis"):
            return True
        members = json.loads(row["items_json"]) if row else []
        copy = wording.digest_copy(conn, did, (row or {}).get("kind"), members)
    elif batch_key:
        members = db.rows(
            conn,
            "SELECT * FROM notifications WHERE grouped_into=? ORDER BY id",
            (item["id"],),
        )
        legacy = not members
        if legacy:
            members = db.rows(
                conn,
                "SELECT * FROM notifications WHERE id=? AND status='grouped' AND notification_key LIKE 'event:%'",
                (int(batch_key[1]),),
            )
        for member in members:
            prepare_news(conn, member, now, allow_wait=False)
        titles = [m["title"] for m in members]
        if legacy:
            titles += [t for t in item["body"].splitlines() if wording.is_chinese(t) and t not in titles]
        numbered = re.search(r"(\d+)\s*条", item["title"])
        count = int(numbered[1]) if legacy and numbered else len(members)
        if legacy and count > len(titles):
            titles.append("部分报道尚无可核验的中文标题。")
        copy = wording.NewsCopy(
            wording.level("A") + f"重要新闻汇总 · {count} 条",
            "\n".join(titles) or "暂未取得本次汇总的中文摘要。",
            item["url"],
            "source",
        )
    else:
        return True
    if item["priority"] == "S":
        deadline = None
    elif not prior and not deadline and copy.kind == "fallback" and analysis_pending(conn, key):
        deadline = (datetime.fromisoformat(item["created_at"]) + timedelta(minutes=10)).isoformat(
            timespec="seconds"
        )
    title, body, link = copy.title[:220], copy.body[:1400], copy.url or item["url"]
    if copy.kind != "fallback":
        deadline = None
    if (title, body, link, copy.kind, deadline) != (
        item["title"],
        item["body"],
        item["url"],
        prior,
        item.get("chinese_deadline"),
    ):
        conn.exec_driver_sql(
            "UPDATE notifications SET title=?,body=?,url=?,copy_kind=?,chinese_deadline=? WHERE id=?",
            (title, body, link, copy.kind, deadline, item["id"]),
        )
        item.update(
            title=title,
            body=body,
            url=link,
            copy_kind=copy.kind,
            chinese_deadline=deadline,
        )
    if allow_wait and deadline and now < datetime.fromisoformat(deadline):
        due = min(datetime.fromisoformat(deadline), now + timedelta(seconds=20))
        conn.exec_driver_sql(
            "UPDATE notifications SET next_at=? WHERE id=?",
            (due.isoformat(timespec="seconds"), item["id"]),
        )
        return False
    return True


def due_items(conn, extra, args):
    # Delayed/expired rows leave the due set in this same transaction. Check the next page
    # immediately so waiting for translation cannot hide a ready notification after row 50.
    while True:
        items = db.rows(
            conn,
            """SELECT * FROM notifications WHERE status IN ('queued','retry') AND next_at<=? AND dispatch_identity=?"""
            + extra
            + " ORDER BY CASE priority WHEN 'S' THEN 0 ELSE 1 END, id LIMIT 50",
            args,
        )
        if not items:
            return
        yield from items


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
            slots = [row for row in slots if prepare_news(conn, row, now)]
            if slots:
                titles = "\n".join(r["title"] for r in slots)
                grouped = conn.exec_driver_sql(
                    """INSERT INTO notifications(notification_key,priority,title,body,url,status,created_at,next_at,dispatch_identity)
                    VALUES(?,'A',?,?,?,'queued',?,?,?)""",
                    (
                        f"batch:{slots[0]['id']}",
                        wording.level("A") + f"重要新闻汇总 · {len(slots)} 条",
                        titles[:1400],
                        slots[0]["url"],
                        stamp,
                        stamp,
                        fingerprint,
                    ),
                ).lastrowid
                for member in slots:
                    conn.exec_driver_sql(
                        "UPDATE notifications SET status='grouped',grouped_into=? WHERE id=?",
                        (grouped, member["id"]),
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
        args = (stamp, fingerprint) if only_id is None else (stamp, fingerprint, only_id)
        today = now.astimezone(ledger.SHANGHAI).date()
        mid = ledger.utc_midnight(today)
        end = ledger.utc_midnight(today + timedelta(days=1))
        sent = conn.exec_driver_sql(
            """SELECT COUNT(*) FROM notifications WHERE notification_key NOT LIKE 'test:%' AND
            ((status='sent' AND sent_at>=?) OR (status IN ('sending','uncertain') AND claimed_at>=?))""",
            (mid, mid),
        ).scalar_one()
        for item in due_items(conn, extra, args):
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
            if not prepare_news(conn, item, now):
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
    return {
        "items": rows,
        "settings": cfg,
        "key_configured": bool(credentials.secret("bark")),
    }
