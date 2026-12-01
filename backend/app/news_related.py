"""Pluggable related-event lookup. The default index uses bilingual entity and product keys."""

from typing import Protocol

from sqlalchemy.engine import Connection

from . import db


class RelatedIndex(Protocol):
    def related(self, conn: Connection, event_id: int, limit: int) -> list[dict]: ...


class LocalEntityIndex:
    def related(self, conn, event_id, limit=5):
        return db.rows(
            conn,
            """WITH mine AS (
              SELECT token FROM event_keys WHERE event_id=? AND (token LIKE 'e:%' OR token LIKE 'p:%')
            ), candidates AS (
              SELECT k.event_id, sum(CASE WHEN k.token LIKE 'p:%' THEN 3 ELSE 1 END) AS relevance,
                 group_concat(substr(k.token,3),'、') AS shared
              FROM mine JOIN event_keys k ON k.token=mine.token
              WHERE k.event_id<>? GROUP BY k.event_id
            )
            SELECT e.id,e.title,e.channel,e.updated_at,c.shared FROM candidates c
            JOIN events e ON e.id=c.event_id ORDER BY c.relevance DESC,e.updated_at DESC LIMIT ?""",
            (event_id, event_id, limit),
        )


related_index: RelatedIndex = LocalEntityIndex()
