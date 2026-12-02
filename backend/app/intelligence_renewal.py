"""按本地账期计算续期草稿。只有用户确认才会新建账期。"""

from calendar import monthrange
from datetime import date
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
import hashlib
import json

from fastapi import HTTPException

from . import intelligence_store as ledger


def _boundary(cycle_end, offset, anchor):
    year, month0 = divmod(cycle_end.year * 12 + cycle_end.month - 1 + offset, 12)
    if year > date.max.year:
        raise HTTPException(422, "账期已超过可续期的日期范围")
    return date(year, month0 + 1, min(anchor, monthrange(year, month0 + 1)[1]))


def allocation(grant, regular_weight, reserve_weight):
    regular, reserve = Decimal(str(regular_weight)), Decimal(str(reserve_weight))
    # 手动旧配置可能有不足一分的金额。草稿只分配整美分。
    pool = max(Decimal(0), Decimal(str(grant)) - 5).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    share = (pool * regular / (regular + reserve)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(share), float(pool - share)


def draft(conn, cfg, identity):
    previous_end = date.fromisoformat(cfg["cycle_end"])
    anchor = cfg["renewal_anchor_day"] or previous_end.day
    today = ledger.local_today()
    due = today >= previous_end
    skipped = 0
    if due:
        skipped = (today.year - previous_end.year) * 12 + today.month - previous_end.month
        if _boundary(previous_end, skipped, anchor) > today:
            skipped = max(0, skipped - 1)
    start = _boundary(previous_end, skipped, anchor) if skipped else previous_end
    end = _boundary(previous_end, skipped + 1, anchor)
    regular, reserve = cfg["renewal_weights"] or (cfg["regular_usd"], cfg["reserve_usd"])
    if regular == reserve == 0:
        regular, reserve = 65, 30
    regular_usd, reserve_usd = allocation(cfg["limit_usd"], regular, reserve)
    revision = conn.exec_driver_sql(
        "SELECT coalesce(max(id),0) FROM intelligence_audit WHERE section='budget'"
    ).scalar_one()
    content = json.dumps(
        [cfg, identity, revision, today.isoformat(), start.isoformat(), end.isoformat()], sort_keys=True
    )
    return {
        "due": due,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "anchor_day": anchor,
        "skipped_cycles": skipped,
        "previous_limit_usd": cfg["limit_usd"],
        "suggested_grant_usd": float(
            Decimal(str(cfg["limit_usd"])).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        ),
        "regular_usd": regular_usd,
        "reserve_usd": reserve_usd,
        "buffer_usd": 5,
        "regular_weight": regular,
        "reserve_weight": reserve,
        "token": hashlib.sha256(content.encode()).hexdigest(),
    }
