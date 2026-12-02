"""敏感写操作使用当前 Windows 用户的回环连接、同源会话和 CSRF 令牌。"""

import hashlib
import hmac
from ipaddress import ip_address
import re
import secrets
import time

from fastapi import APIRouter, HTTPException, Request, Response
import psutil

router = APIRouter()
_signing_key = secrets.token_bytes(32)
_COOKIE = "newsmaster_operator"
_LIFETIME = 3600


def belongs_to_operator(peer, server):
    if not peer or not server:
        return False
    try:
        if not ip_address(peer.host).is_loopback:
            return False
        for conn in psutil.net_connections(kind="tcp4"):
            if (
                conn.status == psutil.CONN_ESTABLISHED
                and conn.laddr == (peer.host, peer.port)
                and conn.raddr == tuple(server)
                and conn.pid
            ):
                return (
                    psutil.Process(conn.pid).username().casefold()
                    == psutil.Process().username().casefold()
                )
    except (psutil.Error, OSError, ValueError):
        pass
    return False


def same_site(request):
    host = request.headers.get("host", "")
    site = request.headers.get("sec-fetch-site", "")
    origin = request.headers.get("origin")
    return site not in ("cross-site", "same-site") and (
        origin == "http://" + host if origin is not None else site == "same-origin"
    )


def _sig(value):
    return hmac.new(_signing_key, value.encode(), hashlib.sha256).hexdigest()


def _cookie(request):
    cookie = request.cookies.get(_COOKIE, "")
    try:
        exp, nonce, signature = cookie.split(".")
        stamp = int(exp)
    except (ValueError, TypeError):
        return None
    if not time.time() <= stamp <= time.time() + _LIFETIME + 1:
        return None
    expected = _sig(f"{exp}.{nonce}.{request.headers.get('host','')}")
    return (
        (cookie, stamp)
        if hmac.compare_digest(signature.encode(), expected.encode())
        else None
    )


def valid(request):
    if (
        not same_site(request)
        or not request.client
        or request.client.host not in ("127.0.0.1", "::1")
    ):
        return False
    session = _cookie(request)
    supplied = request.headers.get("x-newsmaster-token", "")
    return bool(
        session
        and hmac.compare_digest(supplied.encode(), _sig("csrf." + session[0]).encode())
    )


@router.get("/connections/session")
def open_session(request: Request, response: Response):
    if not same_site(request) or not belongs_to_operator(
        request.client, request.scope.get("server")
    ):
        raise HTTPException(403, "请在运行工作台的同一 Windows 用户中直接打开本机页面")
    session = _cookie(request)
    if session:
        cookie, exp = session
    else:
        exp = int(time.time()) + _LIFETIME
        nonce = secrets.token_urlsafe(24)
        cookie = f"{exp}.{nonce}." + _sig(
            f"{exp}.{nonce}.{request.headers.get('host','')}"
        )
        response.set_cookie(
            _COOKIE,
            cookie,
            httponly=True,
            samesite="strict",
            path="/api",
            max_age=_LIFETIME,
        )
    return {
        "token": _sig("csrf." + cookie),
        "expires_in": max(0, exp - int(time.time())),
    }


def protected(path):
    return bool(re.fullmatch(r"/api/events/[0-9]+/(merge|split)", path)) or any(
        path == root or path.startswith(root + "/")
        for root in (
            "/api/connections",
            "/api/models",
            "/api/budget",
            "/api/notifications",
            "/api/analysis",
            "/api/onboarding",
            "/api/event-edits",
        )
    )
