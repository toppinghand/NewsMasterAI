"""在隔离的真实新闻库副本上走查设置、向导和阅读。全程不发起外部生成或消息。"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.browser_qa import isolated_service  # noqa: E402


def capture(url, out):
    checks, errors, external, paid, notifications = [], [], [], [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        version = browser.version
        for width, height, scheme in ((1440, 1000, "light"), (390, 850, "dark")):
            page = browser.new_page(
                viewport={"width": width, "height": height},
                color_scheme=scheme,
                timezone_id="Asia/Shanghai",
                reduced_motion="reduce",
            )
            page.on("pageerror", lambda error: errors.append(str(error)))

            def route_local(route):
                request = route.request
                if not request.url.startswith(url + "/"):
                    external.append(request.resource_type)
                    return route.abort()
                if request.method == "POST":
                    if request.url.endswith("/models/test"):
                        paid.append("test")
                    if request.url.endswith("/notifications/test"):
                        notifications.append("test")
                return route.continue_()

            page.route("**/*", route_local)

            def shot(name):
                page.wait_for_load_state("networkidle")
                expect(page.locator("main .spin")).to_have_count(0)
                expect(page.get_by_text("暂时无法读取", exact=True)).to_have_count(0)
                expect(page.locator("html")).to_have_attribute("data-theme", scheme)
                assert page.evaluate("document.documentElement.scrollWidth") == width, (
                    name,
                    width,
                )
                page.screenshot(path=out / f"{name}-{width}.png", animations="disabled")
                checks.append(f"{name}-{width}-{scheme}")

            page.goto(url + "/#/onboarding")
            expect(page.get_by_role("heading", name="首次使用向导")).to_be_visible()
            for step in range(1, 11):
                if width < 710:
                    page.get_by_label("前往步骤").select_option(str(step))
                else:
                    page.locator(".setup-index button").nth(step - 1).click()
                expect(page.locator(".setup-progress small")).to_have_text(
                    f"第 {step} 步 / 10"
                )
                shot("onboarding-" + str(step).zfill(2))
            for route, name in (
                ("/settings", "connections"),
                ("/notifications", "bark"),
                ("/budget", "budget"),
                ("/ai", "ai"),
                ("/sources", "source-quality"),
                ("/ops", "observations"),
            ):
                page.goto(url + "/#" + route)
                if route == "/sources":
                    page.locator("summary").filter(has_text="近 30 天来源质量").click()
                if route == "/ops":
                    page.get_by_text("查看观测指标", exact=True).click()
                    page.get_by_role("heading", name="长期运行观察").evaluate(
                        "el=>el.scrollIntoView({block:'start'})"
                    )
                shot(name)
            event = page.request.get(url + "/api/events?limit=1").json()["items"][0]
            page.goto(url + f"/#/event/{event['id']}")
            expect(page.locator(".analysis-status")).to_be_visible()
            shot("reading-status")
            page.close()
        browser.close()
    report = {
        "browser": "Edge " + version,
        "checks": checks,
        "page_errors": errors,
        "utc": datetime.now(timezone.utc).isoformat(),
        "browser_external_requests_blocked": len(external),
        "model_test_requests": len(paid),
        "notification_test_requests": len(notifications),
        "scope": "真实新闻库临时副本，关闭调度和付费/推送，向导导航在副本持久化。",
    }
    (out / "views.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    assert not errors and not paid and not notifications, (errors, paid, notifications)
    print(len(checks), "views passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=ROOT)
    parser.add_argument("--snapshot", type=Path, default=ROOT / "data" / "news.db")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with isolated_service(args.project.resolve(), args.snapshot.resolve()) as (url, _):
        capture(url, args.out)
