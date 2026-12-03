"""Bounded public-feed transport with public DNS and per-hop routing checks."""

import asyncio
import ipaddress
import re
import socket
import ssl
import zlib
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import getproxies, proxy_bypass

import httpx
from .metrics import outbound
from .news_catalog import CATALOG

MAX_BYTES = 4 * 1024 * 1024
REDIRECTS = {301, 302, 303, 307, 308}
TRACKING = {"fbclid", "gclid", "mc_cid", "mc_eid", "igshid", "utm"}
_PUBLISHER_HOSTS = frozenset(urlsplit(url).hostname for _, url, *_ in CATALOG if url.startswith("https://"))
_tls = ssl.create_default_context()


class _PinnedTLS(ssl.SSLContext):
    # httpcore uses the CONNECT target as SNI inside a proxy tunnel. Keep CONNECT
    # bound to the validated IP and verify the certificate against the real hostname.
    def wrap_bio(self, incoming, outgoing, server_side=False, server_hostname=None, session=None, **kwargs):
        return super().wrap_bio(
            incoming,
            outgoing,
            server_side=server_side,
            server_hostname=self.origin_hostname,
            session=session,
            **kwargs,
        )


@lru_cache(maxsize=32)
def proxy_tls(host):
    context = _PinnedTLS(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    context.origin_hostname = host
    return context


def _loopback_proxy(proxy):
    if not proxy:
        return False
    try:
        p = urlsplit(proxy)
        if p.scheme not in {"http", "https"} or not p.hostname:
            return False
        return p.hostname == "localhost" or ipaddress.ip_address(p.hostname).is_loopback
    except ValueError:
        return False


def _global(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_unspecified


def valid_url(url: str) -> bool:
    try:
        if not isinstance(url, str) or len(url) > 4096 or re.search(r"[\x00-\x20\\\x7f]", url):
            return False
        p = urlsplit(url)
        host = (p.hostname or "").lower().rstrip(".")
        if p.scheme not in {"http", "https"} or not host or p.username is not None or p.password is not None:
            return False
        if "%" in host or p.port not in (None, 443 if p.scheme == "https" else 80):
            return False
        try:
            return _global(host)
        except ValueError:
            # Legacy numeric IP notations and single-label/search-domain names are excluded.
            return bool(
                "." in host
                and not re.fullmatch(r"(?:0x[0-9a-f]+|[0-9.]+)", host)
                and not host.endswith(
                    (".local", ".localhost", ".internal", ".lan", ".home", ".test", ".invalid")
                )
                and all(
                    re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x)
                    for x in host.encode("idna").decode().split(".")
                )
            )
    except (ValueError, UnicodeError):
        return False


async def public_target(url: str) -> tuple[str, str, int]:
    if not valid_url(url):
        raise ValueError("仅支持公开 HTTP(S) 地址及标准端口")
    p = urlsplit(url)
    host = p.hostname.rstrip(".").encode("idna").decode("ascii")
    port = p.port or (443 if p.scheme == "https" else 80)
    try:
        ip = ipaddress.ip_address(host)
        return host, str(ip), port
    except ValueError:
        pass
    results = await asyncio.wait_for(
        asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM), timeout=7
    )
    addresses = list(dict.fromkeys(r[4][0] for r in results))
    if not addresses or not all(_global(a) for a in addresses):
        raise ValueError("域名解析包含非公网地址")
    return host, next((a for a in addresses if ":" not in a), addresses[0]), port


def canonical_url(url: str) -> str:
    if not valid_url(url):
        return ""
    p = urlsplit(url)
    host = p.hostname.rstrip(".").lower()
    if ":" in host:
        host = f"[{host}]"
    query = [
        (k, v)
        for k, v in parse_qsl(p.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING
    ]
    return urlunsplit((p.scheme, host, p.path or "/", urlencode(query), ""))


@dataclass
class Download:
    status: int
    headers: dict
    body: bytes
    final_url: str


async def download(url: str, headers: dict | None = None) -> Download:
    current = url
    for _ in range(5):
        host, ip, _port = await public_target(current)
        remote = httpx.URL(current)
        proxy = None if proxy_bypass(host) else getproxies().get(remote.scheme)
        # A device-configured loopback proxy can route a built-in publisher by
        # its HTTPS CONNECT name. Custom domains and other proxies stay IP-pinned.
        domain_tunnel = remote.scheme == "https" and host in _PUBLISHER_HOSTS and _loopback_proxy(proxy)
        destination = remote.copy_with(host=host if domain_tunnel else ip)
        req_headers = {
            "User-Agent": "NewsMasterAI/1.0 (personal RSS reader)",
            "Accept-Encoding": "gzip, identity",
            "Accept": "application/atom+xml,application/rss+xml,application/json,application/xml,text/xml,*/*;q=0.5",
            "Host": host if ":" not in host else f"[{host}]",
        }
        if headers and urlsplit(current).hostname == urlsplit(url).hostname:
            req_headers.update(headers)
        async with (
            outbound("news"),
            httpx.AsyncClient(
                verify=proxy_tls(host) if proxy and not domain_tunnel else _tls,
                proxy=proxy,
                trust_env=False,
                timeout=httpx.Timeout(14, connect=8),
                follow_redirects=False,
            ) as client,
        ):
            async with client.stream(
                "GET", destination, headers=req_headers, extensions={"sni_hostname": host}
            ) as r:
                if r.status_code in REDIRECTS:
                    location = r.headers.get("location")
                    if not location:
                        raise ValueError("重定向缺少目标")
                    current = urljoin(current, location)
                    continue
                content = bytearray()
                if r.status_code == 200:
                    encoding = r.headers.get("content-encoding", "identity").lower().strip()
                    if encoding not in ("gzip", "identity", ""):
                        raise ValueError("不支持此源的内容编码")
                    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None
                    received = 0
                    try:
                        async for raw in r.aiter_raw(32768):
                            received += len(raw)
                            if received > MAX_BYTES:
                                raise ValueError("数据源响应超过 4 MiB")
                            chunk = decoder.decompress(raw, MAX_BYTES - len(content) + 1) if decoder else raw
                            if len(content) + len(chunk) > MAX_BYTES or (decoder and decoder.unconsumed_tail):
                                raise ValueError("数据源解压后超过 4 MiB")
                            content.extend(chunk)
                        if decoder and (not decoder.eof or decoder.unused_data):
                            raise ValueError("压缩数据不完整或包含多个成员")
                    except zlib.error as exc:
                        raise ValueError("压缩数据损坏") from exc
                return Download(r.status_code, dict(r.headers), bytes(content), current)
    raise ValueError("重定向次数过多")
