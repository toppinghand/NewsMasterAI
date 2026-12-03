"""对已结算且未通过模型校验的专项成员，单独保存经原文核对的中文稿。"""

import hashlib
import json

from fastapi import HTTPException

from . import db
from .intelligence_notice_text import is_chinese

DDL = (
    """CREATE TABLE IF NOT EXISTS reviewed_translations(
        event_id INTEGER NOT NULL, revision INTEGER NOT NULL, batch_id INTEGER NOT NULL, usage_id INTEGER NOT NULL,
        article_id INTEGER NOT NULL, source_url TEXT NOT NULL, source_title TEXT NOT NULL, source_excerpt TEXT NOT NULL,
        source_fingerprint TEXT NOT NULL, title_zh TEXT NOT NULL, summary_zh TEXT NOT NULL, reviewed_at TEXT NOT NULL,
        PRIMARY KEY(event_id,revision))""",
    """CREATE VIEW IF NOT EXISTS current_reviewed_translations AS SELECT r.*
        FROM reviewed_translations r JOIN events e ON e.id=r.event_id AND e.revision=r.revision
        JOIN articles a ON a.id=r.article_id AND a.event_id=e.id AND a.url=r.source_url
            AND a.title=r.source_title AND a.summary=r.source_excerpt""",
)


def fingerprint(title, excerpt):
    encoded = json.dumps(
        [title, excerpt], ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _material(conn, batch_id, event_id, revision, article_id):
    row = db.one(
        conn,
        """SELECT a.id AS article_id,a.url,a.title,a.summary AS excerpt,u.id AS usage_id
        FROM analysis_batches b JOIN analysis_members m ON m.batch_id=b.id
        JOIN events e ON e.id=m.event_id AND e.revision=m.revision
        JOIN articles a ON a.event_id=e.id
        JOIN api_usage u ON u.batch_id=b.id AND u.event_id=e.id AND u.work_key='event:'||e.id||':'||e.revision
        WHERE b.id=? AND b.recovery_day IS NOT NULL AND m.event_id=? AND m.revision=? AND a.id=?
          AND u.job_kind='event' AND u.tier=1 AND u.status='invalid' AND u.actual_micros>=0 AND u.finished_at IS NOT NULL
          AND NOT EXISTS(SELECT 1 FROM ai_analyses ai WHERE ai.event_id=e.id AND ai.revision=e.revision)
          AND NOT EXISTS(SELECT 1 FROM api_usage other WHERE other.work_key=u.work_key
              AND other.status IN ('reserved','uncertain','reconciled','success'))
        ORDER BY u.id DESC LIMIT 1""",
        (batch_id, event_id, revision, article_id),
    )
    if not row:
        raise HTTPException(409, "当前版本、原文和已结算的一级补译失败记录不匹配")
    return {**row, "source_fingerprint": fingerprint(row["title"], row["excerpt"])}


def material(batch_id, event_id, revision, article_id):
    """读取审核者需要核对的原始标题、摘要、链接、指纹及对应的用量记录编号。"""
    with db.read() as c:
        return _material(c, batch_id, event_id, revision, article_id)


def save(
    *,
    batch_id,
    event_id,
    revision,
    article_id,
    source_fingerprint,
    title_zh,
    summary_zh,
):
    if not all(
        is_chinese(text) and 0 < len(text.strip()) <= limit
        for text, limit in ((title_zh, 220), (summary_zh, 2600))
    ):
        raise HTTPException(422, "需要完整、可读的中文标题和摘要")
    title_zh, summary_zh = title_zh.strip(), summary_zh.strip()
    with db.write() as c:
        original = _material(c, batch_id, event_id, revision, article_id)
        if source_fingerprint != original["source_fingerprint"]:
            raise HTTPException(409, "原文标题或摘要已经变化，请重新核对")
        args = (
            event_id,
            revision,
            batch_id,
            original["usage_id"],
            article_id,
            original["url"],
            original["title"],
            original["excerpt"],
            source_fingerprint,
            title_zh,
            summary_zh,
        )
        c.exec_driver_sql(
            """INSERT INTO reviewed_translations(event_id,revision,batch_id,usage_id,article_id,source_url,
               source_title,source_excerpt,source_fingerprint,title_zh,summary_zh,reviewed_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(event_id,revision) DO NOTHING""",
            (*args, db.now()),
        )
        saved = db.one(
            c,
            """SELECT batch_id,usage_id,article_id,source_url,source_fingerprint,title_zh,summary_zh,reviewed_at
                          FROM reviewed_translations WHERE event_id=? AND revision=?""",
            (event_id, revision),
        )
        expected = dict(
            batch_id=batch_id,
            usage_id=original["usage_id"],
            article_id=article_id,
            source_url=original["url"],
            source_fingerprint=source_fingerprint,
            title_zh=title_zh,
            summary_zh=summary_zh,
        )
        if any(saved[key] != value for key, value in expected.items()):
            raise HTTPException(409, "此事件版本已有内容不同的原文核译记录")
        return {"event_id": event_id, "revision": revision, **saved}


def add_to_page(conn, items, *, has_ai):
    if not items:
        return
    by_id = {item["id"]: item for item in items}
    placeholders = ",".join("?" for _ in by_id)
    exclude_ai = (
        """AND NOT EXISTS(SELECT 1 FROM ai_analyses z
        WHERE z.event_id=r.event_id AND z.revision=r.revision)"""
        if has_ai
        else ""
    )
    for review in db.rows(
        conn,
        f"""SELECT r.event_id,r.revision,r.title_zh,r.summary_zh,
        r.source_url AS translation_source_url,r.article_id AS translation_article_id
        FROM current_reviewed_translations r WHERE r.event_id IN ({placeholders}) {exclude_ai}""",
        tuple(by_id),
    ):
        item = by_id[review.pop("event_id")]
        if item["revision"] == review.pop("revision"):
            item.update(
                review,
                translation_source="reviewed_source",
                translation_label="原文核译",
            )
