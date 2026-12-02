"""Windows 启停、故障恢复与独立进程资源采样，在独立数据目录执行。"""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import httpx
import psutil

ROOT = Path(__file__).resolve().parents[1]


def run(output):
    with TemporaryDirectory(prefix="newsmaster-lifecycle-") as temp:
        data = Path(temp) / "data"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        env = {
            **os.environ,
            "NEWSMASTER_DATA_DIR": str(data),
            "NEWSMASTER_PORT": str(port),
            "OPENAI_API_KEY": "",
            "BARK_DEVICE_KEY": "",
            "NEWSMASTER_HEARTBEAT_URL": "",
            "NEWSMASTER_ENV_FILE": str(data / "no-env"),
            "PYTHONUTF8": "1",
        }

        def cli(*args):
            return subprocess.check_output(
                [sys.executable, "-m", "backend.control", *args],
                cwd=ROOT,
                env=env,
                encoding="utf-8",
            )

        def ps(script, *args):
            return subprocess.run(
                ["powershell.exe", "-NoProfile", "-File", str(ROOT / script), *args],
                cwd=ROOT,
                env=env,
                capture_output=True,
                timeout=110,
                check=True,
            )

        cli("init")
        with closing(sqlite3.connect(data / "news.db")) as conn:
            conn.execute("UPDATE sources SET enabled=0")
            conn.commit()
        ps("start.ps1")
        try:
            with httpx.Client(
                trust_env=False, base_url=url + "/api/", timeout=25
            ) as api:
                info = json.loads(cli("status"))
                assert info["ready"] and info["running"]
                pid = info["pid"]
                ps("start.ps1")
                assert json.loads(cli("status"))["pid"] == pid

                def measure(mode, seconds):
                    root = psutil.Process(pid)
                    processes = [root, *root.children(recursive=True)]
                    start_mem = sum(p.memory_info().rss for p in processes)
                    threads0 = sum(p.num_threads() for p in processes)

                    def sample():
                        return sum(
                            p.cpu_times().user + p.cpu_times().system for p in processes
                        )

                    start_cpu = sample()
                    ops = api.get("ops").json()
                    count0 = api.get("dashboard").json()["counts"]
                    start = time.perf_counter()
                    if mode == "collect":
                        # 让调度器处理到期的四个真实源，复用日常 worker 路径。
                        with closing(
                            sqlite3.connect(data / "news.db", timeout=12)
                        ) as conn:
                            conn.execute(
                                "UPDATE sources SET enabled=1,next_fetch='' WHERE name IN ('中新网 · 国内','中新网 · 国际','BBC World','欧洲央行')"
                            )
                            conn.execute(
                                "DELETE FROM health_records WHERE key='last_tick'"
                            )
                            conn.commit()
                    time.sleep(seconds)
                    elapsed = time.perf_counter() - start
                    cpu = (sample() - start_cpu) * 100 / elapsed
                    after = api.get("ops").json()
                    count1 = api.get("dashboard").json()["counts"]
                    return {
                        "mode": mode,
                        "elapsed_seconds": round(elapsed, 2),
                        "cpu_one_core_pct": round(cpu, 2),
                        "cpu_host_pct": round(cpu / (psutil.cpu_count() or 1), 3),
                        "logical_cpus": psutil.cpu_count(),
                        "rss_start_mib": round(start_mem / 1048576, 1),
                        "rss_end_mib": round(
                            sum(p.memory_info().rss for p in processes) / 1048576, 1
                        ),
                        "threads_start": threads0,
                        "threads_end": sum(p.num_threads() for p in processes),
                        "db_change_bytes": after["health"]["db_bytes"]
                        - ops["health"]["db_bytes"],
                        "db_bytes_start": ops["health"]["db_bytes"],
                        "db_bytes_end": after["health"]["db_bytes"],
                        "log_bytes": sum(
                            p.stat().st_size
                            for p in (data.parent / "logs").glob("*.log")
                        ),
                        "news_requests": after["network"].get("news_requests", 0)
                        - ops["network"].get("news_requests", 0),
                        "article_delta": count1["articles"] - count0["articles"],
                        "queue_after": after["queue"],
                    }

                idle = measure("idle", 60)
                busy = measure("collect", 60)
                assert busy["article_delta"] > 0 and busy["news_requests"] > 0
                # 工作进程从本测试独占 supervisor PID 的子树取得，仅中断带本实例令牌的 worker。
                token = api.get("health").json()["instance"]
                descendants = psutil.Process(pid).children(recursive=True)
                candidates = [
                    p
                    for p in descendants
                    if "serve" in p.cmdline() and token in p.cmdline()
                ]
                assert candidates
                victim = next((p for p in candidates if not p.children()), None)
                assert victim is not None and victim.pid != pid
                before = json.loads(cli("status"))["child_pid"]
                victim.kill()
                for _ in range(90):
                    time.sleep(0.3)
                    current = json.loads(cli("status"))
                    if current.get("ready") and current.get("child_pid") != before:
                        break
                assert (
                    current["ready"]
                    and current["pid"] == pid
                    and current["child_pid"] != before
                )
                ps("backup.ps1")
                backup = next((data.parent / "backups").glob("newsmaster-*.sqlite3"))
                ps("restart.ps1")
                assert json.loads(cli("status"))["ready"]
                api.patch(
                    "settings", json={"blocked_topics": ["隔离测试"]}
                ).raise_for_status()
                # 调用受保护的恢复实现，实际验证被还原的用户配置。PowerShell 确认对话未自动操作。
                ps("stop.ps1")
                cli("restore", str(backup))
                ps("start.ps1")
                assert api.get("settings").json()["blocked_topics"] == []
                assert not api.get("models").json()["enabled"]
                result = {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "idle": idle,
                    "collect": busy,
                    "checks": [
                        "独立启动、重复启动同一实例",
                        "中断隔离工作进程后监督进程自动拉起",
                        "PowerShell 启停重启",
                        "在线快照完整性校验",
                        "停机恢复配置、重启及外发禁用",
                    ],
                }
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(
                    json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                print(json.dumps(result, ensure_ascii=False))
        finally:
            ps("stop.ps1")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output", type=Path, default=ROOT / "docs" / "performance.json"
    )
    run(parser.parse_args().output)
