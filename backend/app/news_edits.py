"""Transactional editorial regrouping. Published digests, bills and sent messages remain immutable."""

import hashlib
import json

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import db
from .news_language import classify, feature, region, score_for

router = APIRouter()
DDL = [
    """CREATE TABLE IF NOT EXISTS news_event_edits(id INTEGER PRIMARY KEY,action TEXT NOT NULL,target_id INTEGER NOT NULL,
       other_id INTEGER NOT NULL,reason TEXT NOT NULL,created_at TEXT NOT NULL,before_json TEXT NOT NULL,
       after_sha256 TEXT NOT NULL,undone_at TEXT,undo_reason TEXT)""",
    """CREATE INDEX IF NOT EXISTS news_edit_target ON news_event_edits(target_id,other_id)""",
    """CREATE TABLE IF NOT EXISTS news_event_sequence(singleton INTEGER PRIMARY KEY CHECK(singleton=1),last_id INTEGER NOT NULL)""",
    """INSERT OR IGNORE INTO news_event_sequence SELECT 1,max(coalesce((SELECT max(id) FROM events),0),
       coalesce((SELECT max(old_id) FROM event_aliases),0))""",
]


def allocate(conn):
    return conn.exec_driver_sql("""UPDATE news_event_sequence SET last_id=max(last_id,
        coalesce((SELECT max(id) FROM events),0))+1 WHERE singleton=1 RETURNING last_id""").scalar_one()


class Reason(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=1, max_length=300)


class Merge(Reason):
    other_id: int = Field(gt=0)


class Split(Reason):
    article_ids: list[int] = Field(min_length=1, max_length=500)


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _hash(state):
    stable = {**state, "events": [{k: v for k, v in e.items() if k != "read_at"} for e in state["events"]]}
    return hashlib.sha256(_dump(stable).encode()).hexdigest()


def _rows(conn, table, column, ids, fields="*"):
    return db.rows(conn, f"SELECT {fields} FROM {table} WHERE {column} IN (?,?) ORDER BY rowid", ids)


def _snapshot(conn, ids):
    state = {
        t: _rows(conn, t, "id" if t == "events" else "event_id", ids)
        for t in ("events", "event_timeline", "event_keys", "tracking_matches", "event_receipts")
    }
    state["articles"] = _rows(
        conn, "articles", "event_id", ids, "id,event_id,title_fp,body_fp,updated_at,published_at"
    )
    state["event_aliases"] = db.rows(
        conn,
        "SELECT * FROM event_aliases WHERE old_id IN (?,?) OR target_id IN (?,?) ORDER BY old_id",
        (*ids, *ids),
    )
    if conn.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='analysis_decisions'"
    ).scalar():
        state["analysis_decisions"] = _rows(conn, "analysis_decisions", "event_id", ids)
    state["references"] = {
        "usage": _rows(conn, "api_usage", "event_id", ids, "id,status,work_key"),
        "analyses": _rows(conn, "ai_analyses", "event_id", ids, "id,work_key"),
        "digests": [
            r[0]
            for r in conn.exec_driver_sql(
                """SELECT id FROM digests WHERE EXISTS(SELECT 1 FROM json_each(items_json)
                  WHERE json_extract(value,'$.id') IN (?,?)) ORDER BY id""",
                ids,
            )
        ],
        "notices": db.rows(
            conn,
            """SELECT id,status FROM notifications WHERE notification_key LIKE 'event:'||?||':%'
                    OR notification_key LIKE 'event:'||?||':%' ORDER BY id""",
            ids,
        ),
    }
    members = _rows(conn, "analysis_members", "event_id", ids)
    if members:
        state["references"]["analysis_members"] = members
    return state


def _bulk(conn, table, rows):
    if not rows:
        return
    columns = list(rows[0])
    sql = f"INSERT INTO {table}({','.join(columns)}) VALUES({','.join('?' for _ in columns)})"
    conn.exec_driver_sql(sql, [tuple(r[k] for k in columns) for r in rows])


def _guard(conn, ids):
    busy = conn.exec_driver_sql(
        """SELECT 1 FROM jobs WHERE status IN ('pending','running','failed') AND
        ((kind IN ('event','analysis_only') AND json_extract(payload,'$[0]') IN (?,?)) OR
        (kind='track_notice' AND json_extract(payload,'$[1]') IN (?,?))) LIMIT 1""",
        (*ids, *ids),
    ).scalar()
    paid = conn.exec_driver_sql(
        "SELECT 1 FROM api_usage WHERE event_id IN (?,?) AND status='reserved' LIMIT 1", ids
    ).scalar()
    waiting = conn.exec_driver_sql(
        """SELECT 1 FROM analysis_members m JOIN analysis_batches b ON b.id=m.batch_id
        WHERE m.event_id IN (?,?) AND m.state='pending' AND b.state IN ('running','paused') LIMIT 1""",
        ids,
    ).scalar()
    if busy or paid or waiting:
        raise HTTPException(409, "该事件有待执行的通知或分析任务，请待本次任务结束后重试")


def _clear_derived(conn, ids):
    for table in ("event_keys", "event_timeline", "tracking_matches", "event_receipts"):
        conn.exec_driver_sql(f"DELETE FROM {table} WHERE event_id IN (?,?)", ids)
    conn.exec_driver_sql(
        "DELETE FROM event_aliases WHERE old_id IN (?,?) OR target_id IN (?,?)", (*ids, *ids)
    )


def _rebuild(conn, ids, before, groups, action):
    from .news_store import confidence, keys

    old = {e["id"]: e for e in before["events"]}
    prior = max(e["revision"] for e in old.values())
    remap = {}
    timeline = before["event_timeline"]
    next_timeline = (
        max(
            (
                int(conn.exec_driver_sql("SELECT coalesce(max(id),0) FROM event_timeline").scalar()),
                *(r["id"] for r in timeline),
            )
        )
        + 1
    )
    _clear_derived(conn, ids)
    for eid in groups:
        articles = db.rows(
            conn,
            """SELECT a.*,s.name,s.kind,s.channel FROM articles a JOIN sources s ON s.id=a.source_id
                                WHERE a.event_id=? ORDER BY coalesce(a.updated_at,a.published_at,a.collected_at),a.id""",
            (eid,),
        )
        articles_by_id = {a["id"]: a for a in articles}
        seed = old.get(eid, old[ids[0]])
        primary = next((a for a in articles if a["url"] == seed["origin_url"]), articles[-1])
        entries = [dict(t) for t in timeline if t["article_id"] in articles_by_id]
        # A previously syndicated article may not have warranted a revision until separated.
        if not entries:
            entries.append(
                dict(
                    id=next_timeline,
                    event_id=eid,
                    revision=None,
                    article_id=primary["id"],
                    at=primary["updated_at"] or primary["published_at"] or primary["collected_at"],
                    title=primary["title"],
                    summary=primary["summary"],
                )
            )
            next_timeline += 1
        entries.sort(key=lambda r: (r["at"], r["id"]))
        for rev, entry in enumerate(entries, prior + 1):
            if entry["revision"] is not None:
                remap[(entry["event_id"], entry["revision"])] = (eid, rev)
            entry.update(event_id=eid, revision=rev)
        _bulk(conn, "event_timeline", entries)
        feats = feature(primary["title"], primary["summary"])
        channel, topic = classify(primary["title"], primary["summary"], primary["channel"])
        kinds = {a["kind"] for a in articles}
        highest = next(
            k for k in ("official", "wire", "media", "research", "community", "aggregator") if k in kinds
        )
        origins = {a["agency"] for a in articles if a["kind"] in ("official", "wire", "media")}
        newest = entries[-1]["at"]
        score, reasons = score_for(
            feats,
            channel,
            highest,
            newest if any(a["published_at"] or a["updated_at"] for a in articles) else None,
            len(origins),
            len(entries),
            primary["title"],
        )
        all_features = [feature(a["title"], a["summary"]) for a in articles]
        values = dict(
            title=primary["title"],
            summary=primary["summary"],
            source_name=primary["name"],
            origin_url=primary["url"],
            features=_dump(feats),
            entities=_dump(sorted({v for f in all_features for v in f["entities"]})),
            region=region(feats),
            channel=channel,
            topic=topic,
            revision=entries[-1]["revision"],
            updated_at=newest,
            published_at=primary["published_at"],
            published_precision=primary["published_precision"],
            occurred_at=primary.get("occurred_at"),
            source_count=len({a["source_id"] for a in articles}),
            independent_count=len(origins),
            confidence=confidence(highest, len(origins), primary["title"]),
            score=score,
            score_reasons=_dump(reasons),
        )
        if action == "merge":
            values.update(
                saved=int(any(e["saved"] for e in old.values())),
                read_at=max((e["read_at"] for e in old.values() if e["read_at"]), default=None),
                feedback=seed["feedback"] or old[ids[1]]["feedback"],
                tags=_dump(sorted({t for e in old.values() for t in json.loads(e["tags"])})),
            )
        conn.exec_driver_sql(
            "UPDATE events SET " + ",".join(f"{k}=?" for k in values) + " WHERE id=?", (*values.values(), eid)
        )
        terms = sorted({key for f in all_features for key in keys(f)})
        if terms:
            conn.exec_driver_sql("INSERT INTO event_keys VALUES(?,?)", [(eid, t) for t in terms])
        conn.exec_driver_sql("INSERT INTO event_receipts VALUES(?,?)", (eid, values["revision"]))
    for row in before["tracking_matches"]:
        new = remap.get((row["event_id"], row["revision"]))
        if new is None:
            raise HTTPException(409, "现有追踪记录无法与报道修订对应，已保留原分组")
        _bulk(conn, "tracking_matches", [{**row, "event_id": new[0], "revision": new[1]}])
    aliases = before["event_aliases"]
    if action == "merge":
        aliases = [
            {**r, "target_id": ids[0] if r["target_id"] == ids[1] else r["target_id"]} for r in aliases
        ]
        aliases.append({"old_id": ids[1], "target_id": ids[0]})
        conn.exec_driver_sql("DELETE FROM events WHERE id=?", (ids[1],))
    _bulk(conn, "event_aliases", aliases)


def _apply(target, payload, action):
    with db.write() as conn:
        base = db.one(conn, "SELECT * FROM events WHERE id=?", (target,))
        if not base:
            raise HTTPException(404, "待整理的事件已变化，请刷新")
        other = payload.other_id if action == "merge" else allocate(conn)
        ids = (target, other)
        if target == other:
            raise HTTPException(422, "请选择两个不同事件")
        _guard(conn, ids)
        before = _snapshot(conn, ids)
        if action == "merge":
            if len(before["events"]) != 2:
                raise HTTPException(404, "待合入事件不存在")
            conn.exec_driver_sql("UPDATE articles SET event_id=? WHERE event_id=?", ids)
            groups = [target]
        else:
            selected = set(payload.article_ids)
            existing = {a["id"] for a in before["articles"]}
            if not selected < existing:
                raise HTTPException(422, "请选择原事件的一部分报道，原事件至少保留一条")
            _bulk(conn, "events", [{**base, "id": other, "created_at": db.now()}])
            conn.exec_driver_sql("UPDATE articles SET event_id=? WHERE id=?", [(other, i) for i in selected])
            groups = ids
        _rebuild(conn, ids, before, groups, action)
        edit = conn.exec_driver_sql(
            """INSERT INTO news_event_edits(action,target_id,other_id,reason,created_at,before_json,after_sha256)
            VALUES(?,?,?,?,?,?,?)""",
            (action, *ids, payload.reason, db.now(), _dump(before), _hash(_snapshot(conn, ids))),
        ).lastrowid
        return {"event_id": target, "other_id": other, "edit_id": edit}


@router.post("/events/{event_id}/merge")
def merge(event_id: int, payload: Merge):
    return _apply(event_id, payload, "merge")


@router.post("/events/{event_id}/split")
def split(event_id: int, payload: Split):
    return _apply(event_id, payload, "split")


@router.post("/event-edits/{edit_id}/undo")
def undo(edit_id: int, payload: Reason):
    with db.write() as conn:
        edit = db.one(conn, "SELECT * FROM news_event_edits WHERE id=?", (edit_id,))
        if not edit:
            raise HTTPException(404, "整理记录不存在")
        ids = (edit["target_id"], edit["other_id"])
        result = {"event_id": ids[0], "other_id": ids[1], "edit_id": edit_id}
        if edit["undone_at"]:
            return result
        _guard(conn, ids)
        current = _snapshot(conn, ids)
        if _hash(current) != edit["after_sha256"]:
            raise HTTPException(409, "整理后文章、追踪或阅读状态已变化，无法安全恢复原快照")
        before = json.loads(edit["before_json"])
        _clear_derived(conn, ids)
        for row in before["events"]:
            # Reading the edited story is reversible without discarding the reader's later visit.
            later_reads = [
                e["read_at"]
                for e in current["events"]
                if e["read_at"]
                and e["read_at"] >= edit["created_at"]
                and (e["id"] == row["id"] or edit["action"] == "split")
            ]
            if later_reads:
                row["read_at"] = max([row["read_at"] or "", *later_reads])
            if any(e["id"] == row["id"] for e in current["events"]):
                fields = {k: v for k, v in row.items() if k != "id"}
                conn.exec_driver_sql(
                    "UPDATE events SET " + ",".join(f"{k}=?" for k in fields) + " WHERE id=?",
                    (*fields.values(), row["id"]),
                )
            else:
                _bulk(conn, "events", [row])
        conn.exec_driver_sql(
            "UPDATE articles SET event_id=? WHERE id=?",
            [(r["event_id"], r["id"]) for r in before["articles"]],
        )
        if edit["action"] == "split":
            conn.exec_driver_sql("DELETE FROM events WHERE id=?", (ids[1],))
        for table in ("event_keys", "event_timeline", "tracking_matches", "event_receipts", "event_aliases"):
            _bulk(conn, table, before[table])
        if "analysis_decisions" in before:
            conn.exec_driver_sql("DELETE FROM analysis_decisions WHERE event_id IN (?,?)", ids)
            _bulk(conn, "analysis_decisions", before["analysis_decisions"])
        conn.exec_driver_sql(
            "UPDATE news_event_edits SET undone_at=?,undo_reason=? WHERE id=?",
            (db.now(), payload.reason, edit_id),
        )
        return result


@router.get("/articles/{article_id}/event")
def article_event(article_id: int):
    with db.read() as conn:
        eid = conn.exec_driver_sql("SELECT event_id FROM articles WHERE id=?", (article_id,)).scalar()
        if not eid:
            raise HTTPException(404, "报道不存在")
        return {"event_id": eid}
