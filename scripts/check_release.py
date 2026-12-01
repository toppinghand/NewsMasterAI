"""检查本地交付完整性和敏感值排除，报告仅包含计数及命中的文件名。"""
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from contextlib import closing

ROOT=Path(__file__).resolve().parents[1]
NAMES=["OPENAI_API_KEY","BARK_DEVICE_KEY"]
KEY_PATTERNS=(re.compile(rb"sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{28,}"),
              re.compile(rb"https://api\.day\.app/[A-Za-z0-9]{16,}/"))


def main():
    tracked=subprocess.check_output(["git","ls-files","-z"],cwd=ROOT).decode().split("\0")
    files={ROOT/name for name in tracked if name}
    for folder in ("frontend/dist","logs"):
        files.update(p for p in (ROOT/folder).rglob("*") if p.is_file())
    leaks=[]
    keys=[os.environ[name].encode() for name in NAMES if len(os.environ.get(name,""))>=8]
    for path in files:
        if not path.is_file():
            continue
        data=path.read_bytes()
        if any(token in data for token in keys) or any(pattern.search(data) for pattern in KEY_PATTERNS):
            leaks.append(str(path.relative_to(ROOT)))
    indexed_sensitive=[p for p in tracked if p==".env" or p.startswith(("data/","logs/","backups/",".venv/","frontend/node_modules/"))]
    assert not leaks and not indexed_sensitive,{"files":leaks,"tracked_sensitive":indexed_sensitive}
    with closing(sqlite3.connect((ROOT/"data"/"news.db").as_uri()+"?mode=ro",uri=True)) as conn:
        assert conn.execute("pragma quick_check").fetchone()[0]=="ok"
        assert not conn.execute("pragma foreign_key_check").fetchall()
        assert conn.execute("pragma journal_mode").fetchone()[0].lower()=="wal"
        result={t:conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("sources","articles","events","digests","notifications","api_usage")}
    print(json.dumps({"scanned_files":len(files),"sensitive_matches":0,"db":result},ensure_ascii=False))


if __name__=="__main__":
    main()

