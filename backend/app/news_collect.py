"""Per-source fetch leases, validators, bounded retries, and recoverable feed failures."""

import asyncio
from math import ceil
import uuid
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import httpx
from fastapi import HTTPException

from . import db, news_health
from .news_net import download
from .news_parse import parse, iso, plain
from .news_press import xinhua_meta
from .news_store import ingest
from .news_quality import observe

UTC = timezone.utc


def sources():
    with db.read() as conn:
        return db.rows(
            conn,
            """SELECT id,name,url,channel,kind,interval_minutes,fallback,enabled,last_success,
                   last_attempt,last_error,last_count,failures,next_fetch FROM sources ORDER BY id""",
        )


def due_sources():
    stamp = db.now()
    with db.read() as conn:
        return [
            r[0]
            for r in conn.exec_driver_sql(
                """SELECT id FROM sources WHERE enabled=1 AND max(next_fetch,coalesce(retry_after_until,''))<=?
             AND (lease_until IS NULL OR lease_until<=?) ORDER BY next_fetch,id""",
                (stamp, stamp),
            )
        ]


def _after(seconds):
    now = datetime.now(UTC)
    # Keep arbitrarily long upstream holds representable by SQLite and scheduler retry timestamps.
    limit = (datetime(9998, 1, 1, tzinfo=UTC) - now).days * 86400
    until = now + timedelta(seconds=min(seconds, limit))
    if until.microsecond:
        until = until.replace(microsecond=0) + timedelta(seconds=1)
    return until.isoformat(timespec="seconds")


def _retry_after(value):
    if not value:
        return 0
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, ceil((parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()))
        except (ValueError, TypeError, OverflowError):
            return 0


def next_poll(conn, source, count_changed):
    seconds = source["interval_minutes"] * 60
    last_pub = conn.exec_driver_sql(
        "SELECT max(published_at) FROM articles WHERE source_id=?", (source["id"],)
    ).scalar()
    if last_pub:
        age = (datetime.now(UTC) - datetime.fromisoformat(last_pub)).days
        if age >= 60:
            return _after(max(seconds, 21600))
    priority_feed = (
        source["kind"] == "official" and source["channel"] == "AI人工智能" and source["interval_minutes"] <= 5
    )
    return _after(seconds if count_changed or priority_feed else seconds * 2)


def _commit(source, records, reply, key, probe=False):
    stats = {"status": "ok", "items": len(records), "added": 0, "updated": 0, "event_ids": []}
    with db.write() as conn:
        current = db.one(
            conn, "SELECT lease_key,enabled,interval_minutes FROM sources WHERE id=?", (source["id"],)
        )
        if not current or current["lease_key"] != key or not current["enabled"]:
            return {"status": "paused", "items": 0, "added": 0, "updated": 0}
        touched = set()
        for article in sorted(records, key=lambda a: a["updated_at"] or a["published_at"] or ""):
            action, eid = ingest(conn, source, article)
            if action != "unchanged":
                stats[action] += 1
                touched.add(eid)
        stats["event_ids"] = sorted(touched)
        observe(conn, source["id"], True, items=len(records), added=stats["added"], updated=stats["updated"])
        source["interval_minutes"] = current["interval_minutes"]
        # Quiet feeds back off moderately while the user-configured interval remains visible.
        next_check = next_poll(conn, source, stats["added"] or stats["updated"])
        conn.exec_driver_sql(
            """UPDATE sources SET last_success=?,last_count=?,last_error='',failures=0,
          next_fetch=?,etag=?,modified=?,lease_until=NULL,lease_key=NULL,retry_after_until=NULL
          WHERE id=? AND lease_key=?""",
            (
                db.now(),
                len(records),
                next_check,
                reply.headers.get("etag", "")[:512],
                reply.headers.get("last-modified", "")[:150],
                source["id"],
                key,
            ),
        )
        news_health.record_result(conn, source["id"], probe=probe)
    return stats


async def _xinhua_metadata(records):
    # Fetch only missing, publicly linked articles. A broken response cannot
    # give an undated announcement the current publication date.
    for article in records:
        with db.read() as conn:
            prior = db.one(conn, "SELECT published_at,summary FROM articles WHERE url=?", (article["url"],))
        if prior and prior["published_at"]:
            article.update(prior, published_precision="day")
            continue
        response = await asyncio.wait_for(download(article["url"]), timeout=12)
        if response.status != 200:
            raise ValueError(f"新华网文章元数据 HTTP {response.status}")
        meta = xinhua_meta(response.body)
        date = meta.get("publishdate", "")
        stamp = iso(date + "T00:00:00+08:00")
        if not stamp:
            raise ValueError("新华网文章未标明可验证的出版日期")
        description = plain(meta.get("description", "")).strip(" -—")
        article.update(
            published_at=stamp,
            published_precision="day",
            summary=description if description != article["title"] else "",
        )


async def collect(source_id: int, force=False, *, probe=False):
    stamp = db.now()
    key = uuid.uuid4().hex
    stats = {"items": 0, "added": 0, "updated": 0}
    with db.write() as conn:
        source = db.one(conn, "SELECT * FROM sources WHERE id=?", (source_id,))
        if not source:
            raise HTTPException(404, "新闻源不存在")
        if not source["enabled"]:
            return {**stats, "status": "paused"}
        if probe and not conn.exec_driver_sql(
            "SELECT 1 FROM source_checks WHERE source_id=? AND state IN ('failed','stale') AND probe_state='queued'",
            (source_id,),
        ).first():
            return {**stats, "status": "superseded"}
        if source["lease_until"] and source["lease_until"] > stamp:
            return {**stats, "status": "busy", "retry_at": source["lease_until"]}
        deadline = max(source["next_fetch"], source["retry_after_until"] or "")
        if deadline > stamp and (
            not force or (source["retry_after_until"] or "") > stamp
            or "HTTP 429" in source["last_error"] or "限流" in source["last_error"]
            or source["last_error"] == "HTTP 503"
        ):
            return {
                **stats,
                "status": "backoff",
                "retry_at": deadline,
                "error": source["last_error"],
            }
        conn.exec_driver_sql(
            "UPDATE sources SET lease_until=?,lease_key=?,last_attempt=? WHERE id=?",
            (_after(100), key, stamp, source_id),
        )
    headers = {}
    if source["etag"]:
        headers["If-None-Match"] = source["etag"]
    if source["modified"]:
        headers["If-Modified-Since"] = source["modified"]
    retry = 0
    try:
        reply = await asyncio.wait_for(download(source["url"], headers), timeout=40)
        if reply.status == 304 and not source["last_success"]:
            raise ValueError("首次请求返回 304，未取得可验证的新闻内容")
        if reply.status == 304:
            with db.write() as conn:
                changed = conn.exec_driver_sql(
                    """UPDATE sources SET last_success=?,last_error='',failures=0,next_fetch=?,
                    lease_until=NULL,lease_key=NULL,retry_after_until=NULL WHERE id=? AND lease_key=? AND enabled=1""",
                    (db.now(), next_poll(conn, source, False), source_id, key),
                ).rowcount
                if changed:
                    news_health.record_result(conn, source_id, probe=probe)
                    observe(conn, source_id, True, True)
            return {**stats, "status": "unchanged" if changed else "paused"}
        if reply.status != 200:
            retry = _retry_after(reply.headers.get("retry-after"))
            if reply.status == 403 and reply.headers.get("x-ratelimit-remaining") == "0":
                reset = reply.headers.get("x-ratelimit-reset", "")
                if reset.isdigit():
                    retry = max(retry, int(reset) - int(datetime.now(UTC).timestamp()))
                raise ValueError("HTTP 403 访客访问限流")
            raise ValueError(f"HTTP {reply.status}")
        records = await asyncio.to_thread(
            parse, reply.body, source["adapter"], reply.final_url, source["name"]
        )
        if source["adapter"] == "xinhua":
            await _xinhua_metadata(records)
        # Verification replaces a due collection, so retain new reports from the same response.
        return await asyncio.to_thread(_commit, source, records, reply, key, probe)
    except (httpx.HTTPError, OSError, ValueError, TimeoutError) as exc:
        # Never echo untrusted body text, request credentials or proxy configuration.
        if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
            reason = "连接或读取超时"
        elif isinstance(exc, ValueError):
            reason = str(exc)[:120]
        else:
            reason = type(exc).__name__ + "：连接、代理或 TLS 验证失败"
        failures = min(20, source["failures"] + 1)
        delay = max(
            min(21600, max(60, source["interval_minutes"] * 30) * 2 ** min(failures, 8)), retry
        )
        if reason in ("HTTP 404", "HTTP 410") and failures >= 2:
            delay = max(delay, 86400)
        hold = _after(retry) if retry else None
        retry_at = max(_after(delay), hold or "")
        with db.write() as conn:
            changed = conn.exec_driver_sql(
                """UPDATE sources SET failures=?,last_error=?,next_fetch=?,retry_after_until=?,
                   lease_until=NULL,lease_key=NULL WHERE id=? AND lease_key=? AND enabled=1""",
                (failures, reason, retry_at, hold, source_id, key),
            ).rowcount
            if not changed:
                # A paused/re-enabled source may receive the reply to its old request. Discard its
                # content, but still honour any explicit hold for the same subscription endpoint.
                if hold or reason == "HTTP 429" or "限流" in reason:
                    conn.exec_driver_sql(
                        """UPDATE sources SET retry_after_until=max(coalesce(retry_after_until,''),?),
                           next_fetch=max(next_fetch,?) WHERE id=? AND url=?""",
                        (hold or retry_at, retry_at, source_id, source["url"]),
                    )
                return {**stats, "status": "paused"}
            news_health.record_result(conn, source_id, error=reason, retry_at=retry_at, probe=probe)
            observe(conn, source_id)
            if not probe:
                conn.exec_driver_sql(
                    """UPDATE sources SET next_fetch=min(next_fetch,?) WHERE name=? AND enabled=1
                  AND failures=0 AND coalesce(retry_after_until,'')<=?
                  AND (last_success IS NULL OR julianday(last_success)<julianday('now')-interval_minutes/1440.0)""",
                    (db.now(), source["fallback"], db.now()),
                )
        return {**stats, "status": "failed", "error": reason, "retry_at": retry_at}
