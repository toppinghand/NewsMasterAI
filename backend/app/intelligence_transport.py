"""只向设备所有者认可的 HTTPS 端点发送凭据。远端原文、请求体和凭据不进日志。"""

import asyncio
from contextvars import ContextVar
import os
import re
import ssl
from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass

import httpx

from .news_net import proxy_tls, public_target, valid_url
from .metrics import outbound

_TLS = ssl.create_default_context()
dispatch_check = ContextVar("newsmaster_dispatch_check", default=None)


class Unsent(ValueError):
    """授权在排队期间改变，未提交 HTTP 数据。"""


def secrets_in(value, keys):
    return isinstance(value, str) and (
        any(k and k in value for k in keys) or bool(re.search(r"sk-[A-Za-z0-9_-]{16,}", value))
    )


def public_id(value, keys):
    return (
        value
        if isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9._:/-]{1,180}", value)
        and not secrets_in(value, keys)
        else None
    )


def verified_base(base, service):
    from . import credentials

    parts = urlsplit(base)
    host = (parts.hostname or "").lower()
    official = "api.openai.com" if service == "openai" else "api.day.app"
    private_allowlist = os.getenv(f"NEWSMASTER_{service.upper()}_HOSTS", "").lower().split(",")
    hosts = {official, *(h.strip() for h in private_allowlist if h.strip())}
    if (
        not valid_url(base)
        or parts.scheme != "https"
        or (host not in hosts and base.rstrip("/") != credentials.service_base(service).rstrip("/"))
        or parts.query
        or parts.fragment
        or not re.fullmatch(r"(?:/[A-Za-z0-9._~-]+)*/?", parts.path)
        or any(s in (".", "..") for s in parts.path.split("/"))
    ):
        raise ValueError("地址须为获准的公开 HTTPS 服务端点")
    return base.rstrip("/")


async def send_http(method, url, headers=None, payload=None):
    from . import credentials

    # 在连接前验证所有 DNS 结果。保留设备原有代理策略。
    try:
        host, ip, _ = await public_target(url)
    except OSError as exc:
        # 还在本机进行域名校验，尚未把请求或凭据交给服务。
        raise httpx.ConnectError("暂时无法解析服务地址") from exc
    remote = httpx.URL(url)
    proxies = getproxies()
    proxy = None if proxy_bypass(host) else proxies.get("https") or proxies.get("all")
    service = "openai" if "Authorization" in (headers or {}) else "bark"
    # 官方固定端点允许代理按域名建立 CONNECT 隧道，保留代理的域名分流和标准证书验证。
    official_proxy = bool(proxy) and service == "openai" and url in (
        credentials.DEFAULT["openai"] + "/models",
        credentials.DEFAULT["openai"] + "/responses",
    )
    destination = remote if official_proxy else remote.copy_with(host=ip)
    tls = proxy_tls(host) if proxy and not official_proxy else _TLS
    async with (
        outbound(service),
        asyncio.timeout(120),
        httpx.AsyncClient(
            proxy=proxy,
            trust_env=False,
            verify=tls,
            timeout=httpx.Timeout(120.0, connect=8),
            follow_redirects=False,
        ) as client,
    ):
        base, key, _ = credentials.binding(service)
        if service == "openai":
            allowed = (
                key
                and url in (base + "/models", base + "/responses")
                and headers["Authorization"] == "Bearer " + key
            )
        else:
            allowed = key and url == base + "/push" and (payload or {}).get("device_key") == key
        if not allowed:
            raise Unsent("服务绑定已变化")
        check = dispatch_check.get()
        if check is not None:
            check()
        async with client.stream(
            method,
            destination,
            headers={**(headers or {}), "Host": host},
            extensions={"sni_hostname": host},
            json=payload,
        ) as response:
            buf = bytearray()
            async for chunk in response.aiter_bytes(32768):
                if len(buf) + len(chunk) > 2_000_000:
                    raise ValueError("服务端响应超过安全上限")
                buf.extend(chunk)
            return httpx.Response(
                response.status_code,
                headers={
                    "x-request-id": response.headers.get("x-request-id", ""),
                    "retry-after": response.headers.get("retry-after", ""),
                },
                content=bytes(buf),
                extensions={"newsmaster_public_https": True},
            )
