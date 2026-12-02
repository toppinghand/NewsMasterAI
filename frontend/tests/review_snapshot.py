"""在真实新闻库的独立副本上重放页面检查，输出前后可对照的 Edge 截图。"""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import sys

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.browser_qa import isolated_service, PAGES  # noqa: E402

VIEWS = [
    (1440, 1000, "light", ""),
    (390, 850, "light", "mobile-"),
    (880, 850, "dark", "dark-"),
]
EXTRA_CAPTURES = {"home", "ai", "compare", "timeline", "digests", "sources", "budget"}


def sample(snapshot):
    with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)) as conn:
        counts = {
            table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("events", "articles", "sources")
        }
        row = conn.execute("""SELECT e.id FROM events e WHERE
            (SELECT count(*) FROM articles a WHERE a.event_id=e.id)>1 AND
            (SELECT count(*) FROM event_timeline t WHERE t.event_id=e.id)>1
            ORDER BY e.score DESC, e.id LIMIT 1""").fetchone()
    if row is None:
        raise ValueError("请提供含多篇报道、多条进展记录的真实新闻快照")
    return counts, row[0]


def candidate_flows(page, url):
    page.goto(url + "/#/library?q=OpenAI")
    page.get_by_label("更新时间范围").select_option("30")
    expect(page).to_have_url(re.compile(r"days=30"))
    data = page.request.get(url + "/api/events?q=OpenAI&days=30").json()
    expect(page.locator(".result-count")).to_have_text(f"{data['total']} 条事件")
    page.get_by_role("link", name="追踪此关键词").click()
    expect(page.get_by_label("关键词组合")).to_have_value("OpenAI")
    rule = "隔离验收 " + datetime.now(timezone.utc).isoformat(timespec="seconds")
    page.get_by_label("名称", exact=True).fill(rule)
    page.get_by_role("button", name="保存规则").click()
    expect(page.get_by_role("heading", name=rule, exact=True)).to_be_visible()
    assert any(
        item["name"] == rule
        for item in page.request.get(url + "/api/tracking").json()["items"]
    )
    page.goto(url + "/#/digests")
    page.locator('.digest-short a[href^="#/event/"]').first.click(timeout=8000)
    expect(page.get_by_role("button", name="事件时间线")).to_be_visible()
    return ["30-day-result-count", "search-to-persisted-tracking", "brief-to-event"]


def capture(url, out, event_id, candidate):
    base = f"/event/{event_id}"
    paths = PAGES | {
        "detail": base,
        "compare": base + "?tab=sources",
        "timeline": base + "?tab=timeline",
        "saved": "/library?tab=saved",
        "search": "/library?q=OpenAI",
    }
    checks, errors = [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        for width, height, theme, prefix in VIEWS:
            page = browser.new_page(
                viewport={"width": width, "height": height},
                reduced_motion="reduce",
                color_scheme=theme,
                timezone_id="Asia/Shanghai",
            )
            page.route(
                "**/*",
                lambda route: route.continue_()
                if route.request.url.startswith(url + "/")
                else route.abort(),
            )
            page.on("pageerror", lambda error: errors.append(str(error)))
            for name, path in paths.items():
                page.goto(url + "/#" + path)
                expect(page.locator("main h1")).to_be_visible()
                page.wait_for_load_state("networkidle")
                expect(page.locator("main .spin")).to_have_count(0)
                expect(page.get_by_text("暂时无法读取", exact=True)).to_have_count(0)
                assert page.evaluate("document.documentElement.scrollWidth") == width, (
                    width,
                    name,
                )
                expect(page.locator("html")).to_have_attribute("data-theme", theme)
                if not prefix or name in EXTRA_CAPTURES:
                    page.screenshot(
                        path=out / (prefix + name + ".png"), animations="disabled"
                    )
                checks.append(f"{width}-{theme}-{name}")
            page.close()
        if candidate:
            page = browser.new_page(timezone_id="Asia/Shanghai")
            page.on("pageerror", lambda error: errors.append(str(error)))
            checks.extend(candidate_flows(page, url))
            page.close()
        version = browser.version
        browser.close()
    return {"browser": "Edge " + version, "checks": checks, "uncaught_errors": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--project", type=Path, default=ROOT, help="含生产构建的项目工作树"
    )
    parser.add_argument(
        "--snapshot",
        type=Path,
        default=ROOT / "data" / "news.db",
        help="只读的真实新闻 SQLite 数据库",
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="截图和 JSON 的输出目录"
    )
    parser.add_argument(
        "--candidate",
        action="store_true",
        help="验证新版搜索追踪与简报跳转，需有可阅读的简报",
    )
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    snapshot = args.snapshot.resolve()
    with isolated_service(args.project.resolve(), snapshot) as (url, clone):
        counts, event_id = sample(clone)
        report = capture(url, args.out, event_id, args.candidate)
    report.update(
        real_snapshot=counts,
        sample_event_id=event_id,
        time_utc=datetime.now(timezone.utc).isoformat(),
    )
    (args.out / "independent-views.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    assert not report["uncaught_errors"], report["uncaught_errors"]
    print(f"{len(report['checks'])} checks passed")


if __name__ == "__main__":
    main()
