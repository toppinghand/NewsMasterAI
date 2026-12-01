"""本机数据库入口。每次写事务先获取 SQLite 保留锁，阻止并发超订。"""

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import os

from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("NEWSMASTER_DATA_DIR", ROOT / "data")).resolve()
engine = None


def configure(path=None):
    global engine, DATA_DIR
    if engine is not None:
        engine.dispose()
    if path is not None:
        DATA_DIR = Path(path).resolve()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        URL.create("sqlite", database=str(DATA_DIR / "news.db")),
        connect_args={"timeout": 12},
        pool_size=5,
        max_overflow=3,
    )

    @event.listens_for(engine, "connect")
    def configure_connection(connection, _):
        connection.execute("PRAGMA busy_timeout=12000")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=NORMAL")

    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA journal_mode=WAL")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def read():
    if engine is None:
        configure()
    with engine.connect() as conn:
        yield conn


@contextmanager
def write():
    with read() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def rows(conn, sql, args=()):
    return [dict(row) for row in conn.exec_driver_sql(sql, args).mappings()]


def one(conn, sql, args=()):
    row = conn.exec_driver_sql(sql, args).mappings().first()
    return dict(row) if row is not None else None
