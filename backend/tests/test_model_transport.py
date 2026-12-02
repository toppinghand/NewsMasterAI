import asyncio
import ssl
from urllib.parse import urlsplit

import httpx
import pytest

from backend.app import credentials, intelligence_transport as transport


@pytest.mark.parametrize(
    "base,path,service,bypass,domain_tunnel",
    [
        (credentials.DEFAULT["openai"], "/models", "openai", False, True),
        (credentials.DEFAULT["openai"], "/responses", "openai", False, True),
        (credentials.DEFAULT["openai"], "/responses", "openai", True, False),
        ("https://models.example.org/v1", "/responses", "openai", False, False),
        (credentials.DEFAULT["bark"], "/push", "bark", False, False),
    ],
)
def test_bound_endpoint_proxy_destination(monkeypatch, base, path, service, bypass, domain_tunnel):
    url = base + path
    host = urlsplit(base).hostname
    ip = "93.184.216.34"
    proxy = "http://localhost:8080"
    options = {}
    requests = []
    client = httpx.AsyncClient

    async def lookup(target):
        assert target == url
        return host, ip, 443

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={})

    def capture_client(**kwargs):
        options.update(kwargs)
        return client(transport=httpx.MockTransport(respond), trust_env=False)

    def binding(name):
        assert name == service
        return base, "fixture-key", "fixture-id"

    monkeypatch.setattr(transport, "public_target", lookup)
    monkeypatch.setattr(transport, "getproxies", lambda: {"https": proxy})
    monkeypatch.setattr(transport, "proxy_bypass", lambda name: bypass)
    monkeypatch.setattr(credentials, "binding", binding)
    monkeypatch.setattr(httpx, "AsyncClient", capture_client)
    headers = {"Authorization": "Bearer fixture-key"} if service == "openai" else {}
    payload = {"device_key": "fixture-key"} if service == "bark" else None
    response = asyncio.run(transport.send_http("GET" if path == "/models" else "POST", url, headers, payload))

    assert response.status_code == 200 and len(requests) == 1
    assert requests[0].url.host == (host if domain_tunnel else ip)
    assert requests[0].headers["host"] == requests[0].extensions["sni_hostname"] == host
    assert options["proxy"] == (None if bypass else proxy)
    assert options["follow_redirects"] is False
    tls = options["verify"]
    assert tls.check_hostname and tls.verify_mode == ssl.CERT_REQUIRED
    assert tls is (transport._TLS if domain_tunnel or bypass else transport.proxy_tls(host))
