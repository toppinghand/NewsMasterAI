"""阅读工作台的配置、持久队列、运行记录及版本迁移。"""

import json
from datetime import datetime, timedelta, timezone
from threading import Lock
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import db, metrics

router = APIRouter()
SHANGHAI = ZoneInfo("Asia/Shanghai")
_network_settings_lock = Lock()
DEFAULTS = {
    "channel_weights": {"AI人工智能": 1.5, "全球科技": 1.25, "国际政治": 1.25, "全球财经": 1.25},
    "blocked_topics": [],
    "disk_budget_gb": 10,
    "network_workers": 3,
    "backup_keep_days": 14,
}
DDL = [
    "CREATE TABLE IF NOT EXISTS app_settings(key TEXT PRIMARY KEY,value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, job_key TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL,payload TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,due_at TEXT NOT NULL,lease_until TEXT,
    error TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL,finished_at TEXT)""",
    "CREATE INDEX IF NOT EXISTS jobs_dispatch ON jobs(status,due_at)",
    """CREATE TABLE IF NOT EXISTS audit_logs(id INTEGER PRIMARY KEY,at TEXT NOT NULL,
    level TEXT NOT NULL,message TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS health_records(key TEXT PRIMARY KEY,value TEXT)""",
    """CREATE TABLE IF NOT EXISTS event_receipts(event_id INTEGER PRIMARY KEY,revision INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS tracking_rules(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,
    keywords TEXT NOT NULL,sources TEXT NOT NULL,interval_minutes INTEGER NOT NULL,min_score REAL NOT NULL,
    notify INTEGER NOT NULL,enabled INTEGER NOT NULL,last_checked TEXT)""",
    """CREATE TABLE IF NOT EXISTS tracking_matches(rule_id INTEGER NOT NULL REFERENCES tracking_rules(id)
    ON DELETE CASCADE,event_id INTEGER NOT NULL,revision INTEGER NOT NULL,at TEXT NOT NULL,
    notice_state TEXT NOT NULL DEFAULT 'none',PRIMARY KEY(rule_id,event_id,revision))""",
    """CREATE TABLE IF NOT EXISTS digests(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,slot TEXT NOT NULL,
    title TEXT NOT NULL,brief TEXT NOT NULL,body TEXT NOT NULL,items_json TEXT NOT NULL,created_at TEXT NOT NULL,
    UNIQUE(kind,slot))""",
]


def init():
    with db.write() as conn:
        version = conn.exec_driver_sql("PRAGMA user_version").scalar()
        if version > 1:
            raise RuntimeError("数据库版本较新，请使用与其兼容的程序")
        for statement in DDL:
            conn.exec_driver_sql(statement)
        if "claim_token" not in {
            r[1] for r in conn.exec_driver_sql("PRAGMA table_info(jobs)")
        }:
            conn.exec_driver_sql("ALTER TABLE jobs ADD COLUMN claim_token TEXT")
        if "notice_state" not in {
            r[1] for r in conn.exec_driver_sql("PRAGMA table_info(tracking_matches)")
        }:
            conn.exec_driver_sql(
                "ALTER TABLE tracking_matches ADD COLUMN notice_state TEXT NOT NULL DEFAULT 'none'"
            )
        conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS tracking_outbox ON tracking_matches(notice_state,rule_id)"
        )
        conn.exec_driver_sql("PRAGMA user_version=1")
    _sync_network_limit()


def _sync_network_limit():
    # 并行保存后按数据库中的最新提交应用设置。未配置的旧工作台沿用 4 路出站。
    with _network_settings_lock, db.read() as conn:
        value = conn.exec_driver_sql("SELECT value FROM app_settings WHERE key='network_workers'").scalar()
        metrics.set_outbound_limit(json.loads(value) if value is not None else metrics.DEFAULT_OUTBOUND_LIMIT)


def audit(conn, message, level="info"):
    conn.exec_driver_sql(
        "INSERT INTO audit_logs(at,level,message) VALUES(?,?,?)",
        (db.now(), level, message[:500]),
    )


def record(message, level="info"):
    with db.write() as conn:
        audit(conn, message, level)


def mark(conn, key, value):
    conn.exec_driver_sql(
        "INSERT INTO health_records(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def later(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(
        timespec="seconds"
    )


def enqueue(conn, key, kind, payload, due=None):
    stamp = db.now()
    return (
        conn.exec_driver_sql(
            "INSERT OR IGNORE INTO jobs(job_key,kind,payload,due_at,created_at) VALUES(?,?,?,?,?)",
            (key, kind, json.dumps(payload, ensure_ascii=False), due or stamp, stamp),
        ).rowcount
        == 1
    )


def settings():
    with db.read() as conn:
        return DEFAULTS | {
            r["key"]: json.loads(r["value"])
            for r in db.rows(conn, "SELECT * FROM app_settings")
            if r["key"] in DEFAULTS
        }


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Settings(StrictModel):
    channel_weights: dict[str, float] = Field(default_factory=dict, max_length=40)
    blocked_topics: list[str] = Field(default_factory=list, max_length=50)
    disk_budget_gb: float = Field(default=10, ge=0.05, le=500)
    network_workers: int = Field(default=3, ge=1, le=metrics.MAX_NETWORK_CONCURRENCY)
    backup_keep_days: int = Field(default=14, ge=2, le=180)

    @field_validator("channel_weights")
    @classmethod
    def valid_weights(cls, values):
        if any(
            not (0 <= val <= 2) or not (0 < len(key) <= 40)
            for key, val in values.items()
        ):
            raise ValueError("频道权重范围为 0～2")
        return values

    @field_validator("blocked_topics")
    @classmethod
    def valid_topics(cls, values):
        if any(not value.strip() or len(value) > 80 for value in values):
            raise ValueError("屏蔽词需要包含 1～80 个字符")
        return list(dict.fromkeys(value.strip() for value in values))


@router.get("/settings")
def get_settings():
    return settings()


@router.patch("/settings")
def patch_settings(body: Settings):
    fields = body.model_dump(exclude_unset=True)
    with db.write() as conn:
        for key, value in fields.items():
            conn.exec_driver_sql(
                "INSERT OR REPLACE INTO app_settings(key,value) VALUES(?,?)",
                (key, json.dumps(value, ensure_ascii=False)),
            )
        audit(conn, "更新运行与阅读偏好")
    if "network_workers" in fields:
        _sync_network_limit()
    return settings()


@router.get("/dashboard")
def dashboard():
    with db.read() as conn:
        counts = {
            table: conn.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar()
            for table in ("events", "articles", "sources")
        }
        counts["healthy_sources"] = conn.exec_driver_sql(
            "SELECT count(*) FROM sources WHERE enabled=1 AND last_success IS NOT NULL AND coalesce(last_error,'')=''"
        ).scalar()
        return {
            "counts": counts,
            "last_collect": conn.exec_driver_sql(
                "SELECT max(last_success) FROM sources"
            ).scalar(),
            "now": db.now(),
        }


class Rule(StrictModel):
    name: str = Field(min_length=1, max_length=80)
    keywords: list[str] = Field(min_length=1, max_length=30)
    sources: list[int] = Field(default_factory=list, max_length=100)
    interval_minutes: int = Field(default=15, ge=1, le=10080)
    min_score: float = Field(default=0, ge=0, le=100)
    notify: bool = False
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        if not value.strip():
            raise ValueError("请填写追踪名称")
        return value.strip()

    @field_validator("keywords")
    @classmethod
    def valid_keywords(cls, values):
        if any(
            len(x) > 120 or any(not part.strip() for part in x.split("+"))
            for x in values
        ):
            raise ValueError("请填写关键词，组合中每个加号两侧均需有词")
        return list(dict.fromkeys(x.strip() for x in values))


def parse_rule(row):
    if row is None:
        raise HTTPException(404, "追踪规则不存在")
    return row | {
        "keywords": json.loads(row["keywords"]),
        "sources": json.loads(row["sources"]),
        "notify": bool(row["notify"]),
        "enabled": bool(row["enabled"]),
    }


def match_rule(conn, rule, initial=False):
    if not rule["enabled"]:
        return
    since = rule["last_checked"] or later(-30 * 86400)
    # 首次建立最近一个月的历史，之后只检查发生变化的事件和新采集的旧稿。
    args = [since, since, rule["min_score"]]
    source_clause = ""
    if rule["sources"]:
        source_clause = (
            " AND EXISTS (SELECT 1 FROM article_feeds f WHERE f.article_id=a.id AND f.source_id IN ("
            + ",".join("?" for _ in rule["sources"])
            + "))"
        )
        args.extend(rule["sources"])
    query = (
        """SELECT e.id,e.revision,e.title,e.summary,group_concat(a.title || ' ' || coalesce(a.summary,''),' ') AS corpus
               FROM events e JOIN articles a ON a.event_id=e.id
               WHERE (e.updated_at>=? OR a.collected_at>=?) AND e.score>=?"""
        + source_clause
        + " GROUP BY e.id"
    )
    groups = [
        [part.strip().casefold() for part in term.split("+")]
        for term in rule["keywords"]
    ]
    stamp = db.now()
    for row in conn.exec_driver_sql(query, tuple(args)).mappings():
        fields = ("corpus",) if rule["sources"] else ("title", "summary", "corpus")
        corpus = " ".join(str(row[k] or "") for k in fields).casefold()
        if any(all(part in corpus for part in group) for group in groups):
            key = (rule["id"], row["id"], row["revision"])
            state = "pending" if rule["notify"] and not initial else "none"
            conn.exec_driver_sql(
                """INSERT OR IGNORE INTO tracking_matches(rule_id,event_id,revision,at,notice_state)
                                 VALUES(?,?,?,?,?)""",
                (*key, stamp, state),
            )
    conn.exec_driver_sql(
        "UPDATE tracking_rules SET last_checked=? WHERE id=?", (stamp, rule["id"])
    )


@router.get("/tracking")
def rules():
    with db.read() as conn:
        return {
            "items": [
                parse_rule(r)
                for r in db.rows(conn, "SELECT * FROM tracking_rules ORDER BY id DESC")
            ]
        }


def validate_sources(conn, sources):
    if sources and not set(sources).issubset(
        {r[0] for r in conn.exec_driver_sql("SELECT id FROM sources")}
    ):
        raise HTTPException(422, "新闻源不存在")


@router.post("/tracking", status_code=201)
def create_rule(rule: Rule):
    with db.write() as conn:
        validate_sources(conn, rule.sources)
        result = conn.exec_driver_sql(
            """INSERT INTO tracking_rules(name,keywords,sources,interval_minutes,min_score,notify,enabled)
            VALUES(?,?,?,?,?,?,?)""",
            (
                rule.name,
                json.dumps(rule.keywords),
                json.dumps(rule.sources),
                rule.interval_minutes,
                rule.min_score,
                rule.notify,
                rule.enabled,
            ),
        )
        row = parse_rule(
            db.one(conn, "SELECT * FROM tracking_rules WHERE id=?", (result.lastrowid,))
        )
        match_rule(conn, row, initial=True)
        audit(conn, "创建追踪规则")
        return row


@router.patch("/tracking/{rule_id}")
def edit_rule(rule_id: int, changes: dict):
    from pydantic import ValidationError

    with db.write() as conn:
        current = parse_rule(
            db.one(conn, "SELECT * FROM tracking_rules WHERE id=?", (rule_id,))
        )
        try:
            rule = Rule.model_validate(
                {k: current[k] for k in Rule.model_fields} | changes
            )
        except ValidationError:
            raise HTTPException(422, "规则参数无效，请检查关键词、间隔和分数")
        validate_sources(conn, rule.sources)
        conn.exec_driver_sql(
            """UPDATE tracking_rules SET name=?,keywords=?,sources=?,interval_minutes=?,min_score=?,
            notify=?,enabled=? WHERE id=?""",
            (
                rule.name,
                json.dumps(rule.keywords),
                json.dumps(rule.sources),
                rule.interval_minutes,
                rule.min_score,
                rule.notify,
                rule.enabled,
                rule_id,
            ),
        )
        filter_changed = (
            set(current["keywords"]) != set(rule.keywords)
            or set(current["sources"]) != set(rule.sources)
            or current["min_score"] != rule.min_score
        )
        if filter_changed:
            conn.exec_driver_sql(
                "DELETE FROM tracking_matches WHERE rule_id=?", (rule_id,)
            )
            conn.exec_driver_sql(
                "UPDATE tracking_rules SET last_checked=NULL WHERE id=?", (rule_id,)
            )
            match_rule(
                conn,
                parse_rule(
                    db.one(conn, "SELECT * FROM tracking_rules WHERE id=?", (rule_id,))
                ),
                initial=True,
            )
        audit(conn, "更新追踪规则")
        return parse_rule(
            db.one(conn, "SELECT * FROM tracking_rules WHERE id=?", (rule_id,))
        )


@router.delete("/tracking/{rule_id}")
def delete_rule(rule_id: int):
    with db.write() as conn:
        if not conn.exec_driver_sql(
            "DELETE FROM tracking_rules WHERE id=?", (rule_id,)
        ).rowcount:
            raise HTTPException(404, "追踪规则不存在")
        audit(conn, "删除追踪规则")
    return {"ok": True}


@router.get("/tracking/{rule_id}/events")
def matched_events(rule_id: int):
    with db.read() as conn:
        parse_rule(db.one(conn, "SELECT * FROM tracking_rules WHERE id=?", (rule_id,)))
        return {
            "items": db.rows(
                conn,
                """SELECT e.id,t.title,t.summary,e.channel,e.score,
            CASE s.kind WHEN 'official' THEN '官方发布' WHEN 'community' THEN '未经证实'
              WHEN 'research' THEN '研究预印本' WHEN 'aggregator' THEN '聚合线索' ELSE '媒体报道' END AS confidence,
            t.at AS updated_at,a.published_at,a.published_precision,s.name AS source_name,a.url AS origin_url,
            1 AS source_count,m.at AS matched_at,m.revision AS matched_revision
            FROM tracking_matches m JOIN events e ON e.id=m.event_id
            JOIN event_timeline t ON t.event_id=m.event_id AND t.revision=m.revision
            JOIN articles a ON a.id=t.article_id JOIN sources s ON s.id=a.source_id
            WHERE m.rule_id=? ORDER BY m.at DESC,t.at DESC,e.score DESC LIMIT 500""",
                (rule_id,),
            )
        }
