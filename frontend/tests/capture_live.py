"""Read-only screenshots of a running local deployment. Uses installed Edge."""
import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
BASE = "http://127.0.0.1:8765"
CASES = [
    ("home-mobile", 390, 844, "/"),
    ("home-wide", 1440, 900, "/"),
    ("sources-narrow", 800, 850, "/sources"),
    ("budget-dark", 1152, 800, "/budget"),
]


def capture(sweep=False):
    out = ROOT / "docs" / "screenshots" / "ui-review"
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        for name, width, height, path in CASES:
            page = browser.new_page(viewport={"width": width, "height": height},
                                    color_scheme="dark" if "dark" in name else "light",
                                    reduced_motion="reduce")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", lambda route: route.continue_() if (
                route.request.url.startswith(BASE + "/") and route.request.method == "GET"
            ) else route.abort())
            page.goto(BASE + "/#" + path)
            page.wait_for_load_state("networkidle")
            assert not errors, errors
            assert page.locator(".spin").count() == 0
            assert page.evaluate("document.documentElement.scrollWidth") == width
            page.screenshot(path=str(out / (name + ".png")))
            page.close()
        if sweep:
            page = browser.new_page()
            page.route("**/*", lambda route: route.continue_() if (
                route.request.url.startswith(BASE + "/") and route.request.method == "GET"
            ) else route.abort())
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            sample = page.request.get(BASE + "/api/events?limit=1").json()["items"]
            routes = {"全球要闻": "/", "AI 行业情报": "/ai", "新闻频道": "/channels",
                      "事件追踪": "/events", "每日简报": "/digests", "自定义追踪": "/tracking",
                      "新闻知识库": "/library", "新闻源管理": "/sources", "API 费用中心": "/budget",
                      "通知中心": "/notifications", "系统运维": "/ops", "系统设置": "/settings"}
            if sample:
                routes[sample[0].get("title_zh") or sample[0]["title"]] = "/event/" + str(sample[0]["id"])
            for width in (390, 800, 1440):
                page.set_viewport_size({"width": width, "height": 880})
                for title, route in routes.items():
                    page.goto(BASE + "/#" + route)
                    page.get_by_role("heading", level=1, name=title, exact=True).wait_for()
                    expect(page.locator(".spin")).to_have_count(0)
                    page.wait_for_load_state("networkidle")
                    assert not page.get_by_text("暂时无法读取", exact=True).count(), (width, route)
                    assert page.evaluate("document.documentElement.scrollWidth") == width, (width, route)
            assert not errors, errors
            print(f"{len(routes)*3} live views passed.")
            page.close()
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sweep", action="store_true", help="Check every live page at three widths.")
    capture(parser.parse_args().sweep)
