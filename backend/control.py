"""Windows 进程控制。身份与停止标志绑定到本次实例，避免按进程名终止无关应用。"""

import argparse
import asyncio
from contextlib import contextmanager
import json
import logging
from logging.handlers import RotatingFileHandler
import msvcrt
import os
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import build_opener, ProxyHandler
import uuid

from .app import db

PORT = int(os.environ.get("NEWSMASTER_PORT", "8765"))
ADDRESS = f"http://127.0.0.1:{PORT}"
LOGDIR = db.DATA_DIR.parent / "logs"
INSTANCE_FILE = db.DATA_DIR / "instance.json"


def configure_logs(action):
    LOGDIR.mkdir(exist_ok=True, parents=True)
    name = {"supervise": "supervisor", "serve": "service"}.get(action, "control")
    handler = RotatingFileHandler(
        LOGDIR / (name + ".log"),
        maxBytes=2_000_000,
        backupCount=4,
        encoding="utf-8",
        delay=True,
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    for name in (
        "httpx",
        "httpcore",
        "apscheduler",
        "uvicorn.access",
        "sqlalchemy.engine",
    ):
        logging.getLogger(name).setLevel(logging.WARNING)


@contextmanager
def exclusive(name):
    db.DATA_DIR.mkdir(exist_ok=True, parents=True)
    with open(db.DATA_DIR / name, "a+b") as file:
        if file.tell() == 0:
            file.write(b"0")
            file.flush()
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as err:
            raise RuntimeError("已存在运行实例或正在维护") from err
        try:
            yield
        finally:
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)


def active():
    try:
        with exclusive("supervisor.lock"):
            return False
    except RuntimeError:
        return True


def read_instance():
    try:
        return json.loads(INSTANCE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def report():
    state = read_instance()
    result = {
        "app": "NewsMasterAI",
        "running": active(),
        "ready": False,
        "address": ADDRESS,
    }
    if result["running"] and state:
        result.update(pid=state.get("pid"), child_pid=state.get("child_pid"))
        try:
            opener = build_opener(ProxyHandler({}))
            with opener.open(ADDRESS + "/api/health", timeout=1.5) as response:
                health = json.load(response)
            result["ready"] = health.get("app") == "NewsMasterAI" and health.get(
                "instance"
            ) == state.get("token")
        except (URLError, OSError, ValueError):
            pass
    return result


def publish(state):
    tmp = INSTANCE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    tmp.replace(INSTANCE_FILE)


def stop_file(token):
    if not token or not token.isalnum():
        raise ValueError("运行实例标识无效")
    return db.DATA_DIR / ("stop-" + token)


def supervise():
    with exclusive("supervisor.lock"):
        state = {"pid": os.getpid(), "token": uuid.uuid4().hex, "child_pid": None}
        token = state["token"]
        stop = stop_file(token)
        publish(state)
        delay = 1
        try:
            while not stop.exists():
                started = time.monotonic()
                child = subprocess.Popen(
                    [sys.executable, "-m", "backend.control", "serve", token],
                    cwd=db.ROOT,
                    env={**os.environ, "NEWSMASTER_INSTANCE": token},
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                state["child_pid"] = child.pid
                publish(state)
                child.wait()
                if stop.exists():
                    break
                if time.monotonic() - started > 180:
                    delay = 1
                logging.warning("工作进程退出，%d 秒后重新启动", delay)
                for _ in range(delay * 4):
                    if stop.exists():
                        break
                    time.sleep(0.25)
                delay = min(60, delay * 2)
        finally:
            INSTANCE_FILE.unlink(missing_ok=True)
            stop.unlink(missing_ok=True)


async def serve(token):
    import uvicorn

    signal = stop_file(token)
    with exclusive("worker.lock"):
        server = uvicorn.Server(
            uvicorn.Config(
                "backend.app.main:app",
                host="127.0.0.1",
                port=PORT,
                proxy_headers=False,
                access_log=False,
                log_config=None,
                timeout_graceful_shutdown=12,
            )
        )

        async def watch():
            while not server.should_exit:
                await asyncio.sleep(1)
                if (
                    signal.exists()
                    or not active()
                    or read_instance().get("token") != token
                ):
                    server.should_exit = True

        monitor = asyncio.create_task(watch())
        try:
            await server.serve()
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)


def stop_service():
    if not active():
        return
    state = read_instance()
    if not state:
        raise RuntimeError("服务正在启动，请稍后重试")
    stop_file(state["token"]).touch()
    for _ in range(200):
        if not active():
            return
        time.sleep(0.2)
    raise RuntimeError("安全停止尚未完成，请检查 logs/service.log")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=[
            "init",
            "supervise",
            "serve",
            "status",
            "stop",
            "backup",
            "restore",
            "validate-backup",
            "ready",
        ],
    )
    parser.add_argument("value", nargs="?")
    args = parser.parse_args()
    configure_logs(args.action)
    if args.action == "init":
        from .app.main import initialize

        initialize()
    elif args.action == "supervise":
        supervise()
    elif args.action == "serve":
        asyncio.run(serve(args.value))
    elif args.action == "status":
        print(json.dumps(report(), ensure_ascii=False, indent=2))
    elif args.action == "ready":
        return 0 if report()["ready"] else 1
    elif args.action == "stop":
        stop_service()
    elif args.action == "backup":
        from .app.maintenance import snapshot

        print(snapshot())
    elif args.action == "restore":
        from .app.maintenance import restore

        with exclusive("supervisor.lock"), exclusive("worker.lock"):
            print("恢复前的保护性快照", restore(args.value))
    elif args.action == "validate-backup":
        from .app.maintenance import validate_file

        validate_file(args.value)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, ValueError) as exc:
        logging.error("控制操作失败：%s", type(exc).__name__)
        print(str(exc), file=sys.stderr)
        sys.exit(1)
