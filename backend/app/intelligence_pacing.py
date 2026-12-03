"""用北京时间同一时段的收录事件数，为剩余账期分配常规分析预算。"""

from datetime import datetime, time, timedelta, timezone
from statistics import median


def volume_weight(conn, mode, today, hour, zone):
    info = {
        "mode": mode,
        "applied": False,
        "baseline_days": 0,
        "today_events": None,
        "typical_events": None,
        "multiplier": 1.0,
    }
    if mode != "news_volume" or hour == 0:
        return info
    first = conn.exec_driver_sql("SELECT min(collected_at) FROM articles").scalar()
    if not first:
        return info
    first_day = datetime.fromisoformat(first).astimezone(zone).date()

    def count_until_hour(day):
        start = datetime.combine(day, time(), zone)
        end = start + timedelta(hours=hour)
        bounds = tuple(t.astimezone(timezone.utc).isoformat(timespec="seconds") for t in (start, end))
        return conn.exec_driver_sql(
            "SELECT count(DISTINCT event_id) FROM articles WHERE collected_at>=? AND collected_at<?", bounds
        ).scalar_one()

    info["today_events"] = count_until_hour(today)
    samples = []
    for offset in range(1, 8):
        day = today - timedelta(days=offset)
        if day <= first_day:
            break  # 首个收录日可能包含集中导入，也可能只开机了几分钟。
        count = count_until_hour(day)
        if count:
            samples.append(count)
    if samples:
        typical = median(samples)
        info.update(baseline_days=len(samples), typical_events=typical)
        if typical >= 5:
            # 一两天的记录仅作为部分依据，避免少量收录左右整天预算。
            ratio = info["today_events"] / typical
            confidence = min(1, len(samples) / 3)
            weight = max(0.5, min(2.0, 1 + (ratio - 1) * confidence))
            info.update(applied=True, multiplier=round(weight, 3))
    return info
