"""统计项目历史、日志和生产构建的凭据特征，只输出计数。"""

import json
from pathlib import Path
import re
import subprocess


ROOT = Path(__file__).resolve().parents[2]
SIGNATURES = {
    "openai_token": re.compile(rb"sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{28,}"),
    "bark_key_url": re.compile(rb"""https://api\.day\.app/[A-Za-z0-9_-]{16,}(?:[/"'\s]|$)"""),
    "assigned_bark_key": re.compile(
        rb"""(?im)^[ \t]*(?:export[ \t]+)?BARK_DEVICE_KEY[ \t]*=[ \t]*["']?[A-Za-z0-9]{16,}["']?[ \t]*(?:\r?$|#)"""
    ),
}


def inspect(contents):
    matches = dict.fromkeys(SIGNATURES, 0)
    total = 0
    for data in contents:
        total += 1
        for name, pattern in SIGNATURES.items():
            matches[name] += bool(pattern.search(data))
    return {"objects_or_files": total, "matching_objects_or_files": matches}


def git(*args, stdin=None):
    return subprocess.check_output(["git", *args], cwd=ROOT, input=stdin)


if __name__ == "__main__":
    entries = [row.split(maxsplit=1) for row in git("rev-list", "--objects", "--all", "--reflog").splitlines()]
    named = [(row[0], row[1]) for row in entries if len(row) == 2]
    ids = b"\n".join(key for key, _ in named) + b"\n"
    types = git("cat-file", "--batch-check=%(objectname) %(objecttype)", stdin=ids)
    blobs = {line.split()[0] for line in types.splitlines() if line.endswith(b" blob")}
    dotenv_names = {b".env", b".env.local", b".env.production"}
    files = [p for folder in ("logs", "frontend/dist") for p in (ROOT / folder).rglob("*") if p.is_file()]
    print(json.dumps({
        "base": git("rev-parse", "HEAD").decode().strip(),
        "commits": int(git("rev-list", "--count", "--all", "--reflog")),
        "history": inspect(git("cat-file", "blob", key.decode()) for key in blobs),
        "tracked_dotenv_blobs": sum(key in blobs and path.split(b"/")[-1] in dotenv_names for key, path in named),
        "logs_and_frontend_build": inspect(p.read_bytes() for p in files),
    }, indent=2))
