"""服务地址和凭据共同绑定。公开状态不包含密钥原文或其片段。"""

from functools import lru_cache
import hashlib
import json
import asyncio
import os
from pathlib import Path
import re
import secrets
from threading import RLock
from typing import Literal
from urllib.parse import urlsplit, urlunsplit
import winreg

from dotenv import dotenv_values
from fastapi import APIRouter, HTTPException, Request

from . import db, windows_vault
from .news_net import public_target, valid_url

router = APIRouter()
Service = Literal["openai", "bark"]
DEFAULT = {"openai": "https://api.openai.com/v1", "bark": "https://api.day.app"}
VARIABLE = {"openai": "OPENAI_API_KEY", "bark": "BARK_DEVICE_KEY"}
_lock = RLock()


@lru_cache(maxsize=4)
def _file_values(filename, modified_ns):
    return dotenv_values(filename, interpolate=False)


def private_config():
    filename = os.getenv("NEWSMASTER_ENV_FILE")
    if not filename and db.DATA_DIR != (db.ROOT / "data").resolve():
        return {}
    path = Path(filename or db.ROOT / ".env")
    try:
        return _file_values(str(path), path.stat().st_mtime_ns)
    except FileNotFoundError:
        return {}


def load_runtime_options():
    # 密钥由绑定读取，保留来源信息，也避免写入进程环境后无法撤销。
    for name, val in private_config().items():
        if (
            val
            and name not in VARIABLE.values()
            and name not in ("OPENAI_BASE_URL", "BARK_BASE_URL")
        ):
            os.environ.setdefault(name, val)


def _environment(name):
    if name in os.environ:
        return os.environ[name]
    # 隔离副本只使用显式传入的进程环境和它自己的配置文件。
    if db.DATA_DIR != (db.ROOT / "data").resolve():
        return ""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as reg:
            value, kind = winreg.QueryValueEx(reg, name)
            return value if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) else ""
    except FileNotFoundError:
        return ""


def _choices(service):
    legacy = _environment(VARIABLE[service])
    private = private_config().get(VARIABLE[service]) or ""
    vault = windows_vault.read(service)
    return vault, legacy, private


def _resolve(service):
    try:
        vault, env, private = _choices(service)
    except (OSError, ValueError):
        return DEFAULT[service], "", "", "凭据存储不可用", []
    sources = []
    if vault and vault.get("key"):
        sources.append("Windows 凭据管理器")
    if env:
        sources.append("Windows 环境变量")
    if private:
        sources.append("本机私有配置")
    if vault is not None:
        base, key, version = vault["base"], vault.get("key", ""), vault["version"]
        source = "Windows 凭据管理器" if key else "已在本机停用"
    else:
        base = DEFAULT[service]
        if service == "bark":
            # 原有私有 Bark 自建端点须已经过设备允许列表授权。
            requested = _environment("BARK_BASE_URL") or private_config().get(
                "BARK_BASE_URL"
            )
            if requested:
                if requested.rstrip("/") != DEFAULT[service]:
                    host = urlsplit(requested).hostname or ""
                    permitted = (
                        os.getenv("NEWSMASTER_BARK_HOSTS", "").lower().split(",")
                    )
                    if host.lower() not in [n.strip() for n in permitted]:
                        return (
                            DEFAULT[service],
                            "",
                            "",
                            "自建 Bark 地址尚未授权",
                            sources,
                        )
                    try:
                        base = _canonical(requested)
                    except ValueError:
                        return DEFAULT[service], "", "", "自建 Bark 地址无效", sources
        key = env or private
        source = sources[0] if sources else "未配置"
        version = "external"
    ident = (
        hashlib.sha256((base + "\0" + version + "\0" + key).encode()).hexdigest()
        if key
        else ""
    )
    return base, key, ident, source, sources


def binding(service):
    # CredWriteW 替换整条绑定；此处可能已处在预算写事务中，不等待配置写锁。
    return _resolve(service)[:3]


def secret(service):
    return binding(service)[1]


def identity(service):
    return binding(service)[2]


def service_base(service):
    return binding(service)[0]


def init():
    with db.write() as conn:
        conn.exec_driver_sql(
            """CREATE TABLE IF NOT EXISTS connection_checks(
            service TEXT PRIMARY KEY, identity TEXT NOT NULL, checked_at TEXT NOT NULL,
            status TEXT NOT NULL, message TEXT NOT NULL)"""
        )


def status(service):
    with _lock:
        base, key, ident, source, sources = _resolve(service)
        with db.read() as c:
            check = db.one(
                c,
                "SELECT checked_at,status,message FROM connection_checks WHERE service=? AND identity=?",
                (service, ident),
            )
    unavailable = source in {
        "凭据存储不可用",
        "自建 Bark 地址无效",
        "自建 Bark 地址尚未授权",
    }
    return {
        "base_url": base,
        "configured": bool(key),
        "source": source,
        "sources": sources,
        "masked": "••••••••" if key else "",
        "last_test_at": check["checked_at"] if check else None,
        "status": (
            "error"
            if unavailable
            else check["status"] if check else "unverified" if key else "unconfigured"
        ),
        "message": (
            "请用运行服务的 Windows 用户检查凭据管理器及服务地址。"
            if unavailable
            else (
                check["message"]
                if check
                else (
                    "已保存，可单独测试连接。"
                    if key
                    else "可在本页输入凭据，基础新闻阅读可继续使用。"
                )
            )
        ),
    }


@router.get("/connections")
def list_connections():
    return {s: status(s) for s in DEFAULT}


def _canonical(base):
    if not isinstance(base, str) or not valid_url(base) or len(base) > 300:
        raise ValueError
    p = urlsplit(base)
    if (
        p.scheme != "https"
        or p.query
        or p.fragment
        or not re.fullmatch(r"(?:/[A-Za-z0-9._~-]+)*/?", p.path)
        or any(x in (".", "..") for x in p.path.split("/"))
    ):
        raise ValueError
    host = p.hostname.lower().rstrip(".")
    if ":" in host:
        host = "[" + host + "]"
    return urlunsplit(("https", host, p.path.rstrip("/"), "", ""))


def _parse(service, data):
    if not isinstance(data, dict) or set(data) - {
        "base_url",
        "key",
        "confirm_third_party",
    }:
        raise ValueError
    key = data.get("key")
    if not isinstance(key, str):
        raise ValueError
    key = key.strip()
    base = _canonical(data.get("base_url") or DEFAULT[service])
    if service == "bark" and key.startswith("https://"):
        url = urlsplit(key)
        if url.username or url.password or url.query or url.fragment:
            raise ValueError
        path, sep, token = url.path.rstrip("/").rpartition("/")
        if not sep:
            raise ValueError
        embedded = _canonical(urlunsplit((url.scheme, url.netloc, path, "", "")))
        if base not in (DEFAULT[service], embedded):
            raise ValueError
        base, key = embedded, token
    if (
        not 5 <= len(key) <= 1600
        or not re.fullmatch(r"[!-~]+", key)
        or any(x in key for x in ("/", "?", "#", "\\"))
    ):
        raise ValueError
    if key in base or (
        urlsplit(base).hostname == urlsplit(DEFAULT[service]).hostname
        and base != DEFAULT[service]
    ):
        raise ValueError
    if base != DEFAULT[service] and data.get("confirm_third_party") is not True:
        raise HTTPException(409, "请确认向此第三方服务提供单独的凭据")
    return base, key


def _rotate(service, base, key):
    from . import intelligence_store as ledger

    with _lock:
        old_base, old_key, _ = binding(service)
        if key:
            _, legacy, private = _choices(service)
            if any(value and value in base for value in (old_key, legacy, private)):
                raise ValueError
            if (old_base != base and key == old_key) or (
                base != DEFAULT[service] and key in {legacy, private}
            ):
                raise HTTPException(409, "修改服务地址需要提供该端点专用的新凭据")
        # 先提交关闭外发的保护栏。即使操作系统存储失败，也不应在未知授权下运行。
        section = "models" if service == "openai" else "notifications"
        with db.write() as c:
            cfg = ledger.settings(c, section)
            cfg["enabled"] = False
            if service == "openai":
                c.exec_driver_sql(
                    "UPDATE analysis_batches SET state='paused' WHERE state='running'"
                )
                cfg.update(
                    base_url=base,
                    verified_models=[],
                    verified_at=None,
                    verified_identity=None,
                )
            else:
                c.exec_driver_sql(
                    "UPDATE notifications SET status='cancelled',error='凭据已更换或删除' WHERE status IN ('queued','retry','batch_wait')"
                )
            ledger.save(c, section, cfg, ["connection_changed"])
            c.exec_driver_sql(
                "DELETE FROM connection_checks WHERE service=?", (service,)
            )
        windows_vault.write(
            service, {"base": base, "key": key, "version": secrets.token_hex(16)}
        )


@router.put("/connections/{service}")
async def save_connection(service: Service, request: Request):
    try:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 8192:
                raise ValueError
            body.extend(chunk)
        data = json.loads(body)
        base, key = _parse(service, data)
        if base != DEFAULT[service]:
            await public_target(base)
        await asyncio.to_thread(_rotate, service, base, key)
    except (ValueError, TypeError, OSError, TimeoutError, UnicodeError):
        raise HTTPException(
            422, "请检查公开 HTTPS 地址、凭据格式及 Windows 凭据存储可用性"
        ) from None
    return status(service)


@router.delete("/connections/{service}")
def delete_connection(service: Service):
    # 写入无密钥的停用标记；仍存在的环境变量不会在删除后自动接管。
    try:
        _rotate(service, DEFAULT[service], "")
    except (ValueError, OSError):
        raise HTTPException(
            503, "凭据管理器未确认删除，请检查当前用户登录状态后重试"
        ) from None
    return status(service)


@router.post("/connections/{service}/test")
async def test_connection(service: Service):
    ident = identity(service)
    if not ident:
        raise HTTPException(409, "请先在此工作台保存凭据")
    try:
        if service == "openai":
            from . import intelligence

            await intelligence.verify_models()
            state, msg = "verified", "模型目录已返回；文本生成和账单仍待另行验收。"
        else:
            await public_target(service_base(service))
            state, msg = (
                "local_checked",
                "地址与凭据已在本机检查。点击测试推送后可核对服务回执与手机收件。",
            )
    except HTTPException as exc:
        state = "error"
        match = re.search(r"HTTP (401|403|404|429)\b", str(exc.detail))
        msg = {
            "401": "服务拒绝密钥（401）。请核查是否已撤销，必要时更换。",
            "403": "账户无权读取目录（403）。请检查密钥项目及模型读取权限。",
            "404": "找不到模型目录（404）。请核对 API 基础地址及兼容服务版本。",
            "429": "目录请求受限（429）。请稍后重试并核对账户限制。",
        }.get(match[1] if match else "", "未取得可用的模型目录。请核对服务地址、网络和账户权限。")
    except (ValueError, OSError, TimeoutError):
        state, msg = (
            "error",
            "地址检查未通过。请核对 HTTPS 服务地址、公网解析及当前网络。",
        )
    with _lock, db.write() as c:
        if identity(service) != ident:
            raise HTTPException(409, "检测期间凭据已变更，请重新测试")
        c.exec_driver_sql(
            "INSERT OR REPLACE INTO connection_checks VALUES(?,?,?,?,?)",
            (service, ident, db.now(), state, msg),
        )
    if state == "error":
        raise HTTPException(422, msg)
    return status(service)
