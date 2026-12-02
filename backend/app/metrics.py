"""进程内网络计数，不记录目标网址、请求体或凭证。"""

import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from threading import Lock
from weakref import WeakKeyDictionary

_counts = Counter()
_guard = Lock()
_limits = WeakKeyDictionary()


def snapshot():
    with _guard:
        return dict(_counts)


def count(name):
    with _guard:
        _counts[name] += 1


@asynccontextmanager
async def outbound(service):
    loop = asyncio.get_running_loop()
    with _guard:
        limiter = _limits.setdefault(loop, asyncio.Semaphore(4))
    async with limiter:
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
