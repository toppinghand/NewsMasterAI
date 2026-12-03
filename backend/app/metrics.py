"""进程内网络计数，不记录目标网址、请求体或凭证。"""

import asyncio
from collections import Counter, deque
from concurrent.futures import Future
from contextlib import asynccontextmanager
from threading import Lock

MAX_MODEL_CONCURRENCY = 16
MAX_NETWORK_CONCURRENCY = 3 * MAX_MODEL_CONCURRENCY
DEFAULT_OUTBOUND_LIMIT = 4

_counts = Counter()
_guard = Lock()
_capacity = DEFAULT_OUTBOUND_LIMIT
_occupied = 0
_waiting = deque()


def snapshot():
    with _guard:
        return dict(_counts)


def count(name):
    with _guard:
        _counts[name] += 1


def _admit_waiters():
    """调用方持锁。所有服务和事件循环共用同一队列。"""
    global _occupied
    while _waiting and _occupied < _capacity:
        _occupied += 1
        _waiting.popleft().set_result(None)


def set_outbound_limit(limit):
    global _capacity
    if type(limit) is not int or not 1 <= limit <= MAX_NETWORK_CONCURRENCY:
        raise ValueError("出站并发超出支持范围")
    with _guard:
        _capacity = limit
        _admit_waiters()


@asynccontextmanager
async def outbound(service):
    global _occupied
    permit = Future()
    with _guard:
        _waiting.append(permit)
        _admit_waiters()
    try:
        if not permit.done():
            # 取消和发放可能同时发生。由 finally 统一撤销排队或归还已发放的名额。
            await asyncio.shield(asyncio.wrap_future(permit))
        with _guard:
            _counts[service + "_requests"] += 1
            _counts["in_flight"] += 1
            _counts["peak_in_flight"] = max(
                _counts["peak_in_flight"], _counts["in_flight"]
            )
        try:
            yield
        finally:
            with _guard:
                _counts["in_flight"] -= 1
    finally:
        with _guard:
            if permit.done():
                _occupied -= 1
            else:
                _waiting.remove(permit)
                permit.cancel()
            _admit_waiters()
