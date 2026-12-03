"""Exercise normal feed downloads without a network connection or a local service."""

import asyncio
import ssl
from urllib.parse import urlsplit

import httpx
import pytest

from backend.app import news_net


@pytest.fixture
def transport(monkeypatch):
    requests, options, checked = [], [], []
    client = httpx.AsyncClient
    redirects = {}

    def receive(request):
        requests.append(request)
        target = redirects.get(request.url.path)
        if target:
            return httpx.Response(302, headers={"location": target})
        return httpx.Response(200, stream=httpx.ByteStream(b"news"))

    def open_client(**kwargs):
        options.append(kwargs)
        return client(transport=httpx.MockTransport(receive), trust_env=False)

    async def lookup(url):
        checked.append(url)
        return urlsplit(url).hostname, "93.184.216.34", urlsplit(url).port or 443

    monkeypatch.setattr(news_net, "public_target", lookup)
    monkeypatch.setattr(news_net.httpx, "AsyncClient", open_client)
    return requests, options, checked, redirects


@pytest.mark.parametrize(
    ("url", "proxy", "bypass", "domain_tunnel"),
    [
        ("https://mainichi.jp/feed", "http://127.0.0.1:8080", False, True),
        ("https://mainichi.jp/feed", "http://localhost:8080", False, True),
        ("https://mainichi.jp/feed", "http://[::1]:8080", False, True),
        ("https://mainichi.jp/feed", "https://proxy.example.org", False, False),
        ("https://mainichi.jp/feed", "http://192.168.1.10:8080", False, False),
        ("https://mainichi.jp/feed", "http://127.0.0.1:8080", True, False),
        ("https://mainichi.jp/feed", None, False, False),
        ("https://local-paper.example.org/feed", "http://127.0.0.1:8080", False, False),
        ("http://mainichi.jp/feed", "http://127.0.0.1:8080", False, False),
    ],
)
def test_feed_routes_preserve_origin_and_certificate_checks(
    monkeypatch, transport, url, proxy, bypass, domain_tunnel
):
    requests, options, checked, _ = transport
    monkeypatch.setattr(news_net, "proxy_bypass", lambda host: bypass)
    monkeypatch.setattr(news_net, "getproxies", lambda: {"https": proxy, "http": proxy})
    result = asyncio.run(news_net.download(url))
    host = urlsplit(url).hostname
    connection = options[0]
    assert checked == [url] and result.body == b"news" and result.final_url == url
    assert requests[0].url.host == (host if domain_tunnel else "93.184.216.34")
    assert requests[0].headers["host"] == requests[0].extensions["sni_hostname"] == host
    assert connection["proxy"] == (None if bypass else proxy)
    assert not connection["trust_env"] and not connection["follow_redirects"]
    tls = connection["verify"]
    assert tls is (news_net.proxy_tls(host) if connection["proxy"] and not domain_tunnel else news_net._tls)
    assert tls.check_hostname and tls.verify_mode == ssl.CERT_REQUIRED


def test_redirect_revalidates_new_origin_before_routing(monkeypatch, transport):
    requests, _, checked, redirects = transport
    origin, target = "https://mainichi.jp/moved", "https://cdn.example.org/current"
    redirects["/moved"] = target
    monkeypatch.setattr(news_net, "proxy_bypass", lambda host: False)
    monkeypatch.setattr(news_net, "getproxies", lambda: {"https": "http://127.0.0.1:8080"})
    result = asyncio.run(news_net.download(origin, {"If-None-Match": '"previous"'}))
    assert checked == [origin, target] and result.final_url == target
    assert [r.url.host for r in requests] == ["mainichi.jp", "93.184.216.34"]
    assert requests[0].headers["If-None-Match"] == '"previous"'
    assert "If-None-Match" not in requests[1].headers
    assert requests[1].extensions["sni_hostname"] == "cdn.example.org"
