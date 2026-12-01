"""采样当前项目服务的进程树与运行队列，便于长时复验。"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time

import httpx
import psutil

ROOT = Path(__file__).resolve().parents[1]


def state():
    return json.loads(
        subprocess.check_output(
            [sys.executable, "-m", "backend.control", "status"],
            cwd=ROOT,
            encoding="utf-8",
        )
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--minutes", type=int, default=5)
    p.add_argument("--output", type=Path, default=ROOT / "logs" / "sampling.json")
    args = p.parse_args()
    if not 1 <= args.minutes <= 10080:
        p.error("分钟数应为 1～10080")
    initial = state()
    if not initial["ready"]:
        raise RuntimeError("服务尚未就绪")
    samples = []
    start = time.monotonic()
    with httpx.Client(
        trust_env=False, base_url=initial["address"] + "/api/", timeout=12
    ) as api:
        for i in range(2 * args.minutes + 1):
            delay = start + 30 * i - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            row = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "elapsed": round(time.monotonic() - start, 2),
            }
            try:
                current = state()
                supervisor = psutil.Process(current["pid"])
                tree = [supervisor, *supervisor.children(recursive=True)]
                ops = api.get("ops").json()
                row.update(
                    supervisor_pid=supervisor.pid,
                    worker_pid=current["child_pid"],
                    cpu_seconds=round(
                        sum(p.cpu_times().user + p.cpu_times().system for p in tree), 3
                    ),
                    rss_mib=round(sum(p.memory_info().rss for p in tree) / 1048576, 1),
                    threads=sum(p.num_threads() for p in tree),
                    handles=sum(p.num_handles() for p in tree),
                    db_bytes=ops["health"]["db_bytes"],
                    network=ops.get("network", {}),
                    queue=ops["queue"],
                )
            except (
                OSError,
                KeyError,
                ValueError,
                httpx.HTTPError,
                psutil.Error,
            ) as exc:
                row["error"] = type(exc).__name__
            samples.append(row)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(samples, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    print(f"{len(samples)} samples -> {args.output}")


if __name__ == "__main__":
    main()
