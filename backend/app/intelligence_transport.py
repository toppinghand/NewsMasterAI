"""只向设备所有者认可的 HTTPS 端点发送凭据。远端原文、请求体和凭据不进日志。"""

import asyncio
import os
import re
import ssl
from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass

import httpx

from .news_net import proxy_tls, public_target, valid_url
from .metrics import outbound

_TLS = ssl.create_default_context()


def verified_base(base, service):
    parts = urlsplit(base)
    host = (parts.hostname or "").lower()
    official = "api.openai.com" if service == "openai" else "api.day.app"
    private_allowlist = os.getenv(f"NEWSMASTER_{service.upper()}_HOSTS", "").lower().split(",")
    hosts = {official, *(h.strip() for h in private_allowlist if h.strip())}
    if (
        not valid_url(base)
        or parts.scheme != "https"
        or host not in hosts
        or parts.query
        or parts.fragment
        or not re.fullmatch(r"(?:/[A-Za-z0-9._~-]+)*/?", parts.path)
        or any(s in (".", "..") for s in parts.path.split("/"))
    ):
        raise ValueError("地址须为获准的公开 HTTPS 服务端点")
    return base.rstrip("/")


async def send_http(method, url, headers=None, payload=None):
    # 在连接前验证所有 DNS 结果。保留设备原有代理策略。
    try:
        host, ip, _ = await public_target(url)
    except OSError as exc:
        # 还在本机进行域名校验，尚未把请求或凭据交给服务。
        raise httpx.ConnectError("暂时无法解析服务地址") from exc
    remote = httpx.URL(url)
    proxies = getproxies()
    proxy = None if proxy_bypass(host) else proxies.get("https") or proxies.get("all")
    destination = remote.copy_with(host=ip)
    options = {"sni_hostname": host}
    service = "openai" if "Authorization" in (headers or {}) else "bark"
    async with (
        outbound(service),
        asyncio.timeout(60),
        httpx.AsyncClient(
            proxy=proxy,
            trust_env=False,
            verify=proxy_tls(host) if proxy else _TLS,
            timeout=httpx.Timeout(45.0, connect=8),
            follow_redirects=False,
        ) as client,
    ):
        async with client.stream(
            method, destination, headers={**(headers or {}), "Host": host}, extensions=options, json=payload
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
            )
