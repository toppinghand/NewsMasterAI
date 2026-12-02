"""在真实新闻库的隔离快照上运行交互与截图；不发送消息或消费额度。"""

import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.request import build_opener, ProxyHandler

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
PAGES = {
    "home": "/",
    "ai": "/ai",
    "channels": "/channels",
    "events": "/events",
    "digests": "/digests",
    "tracking": "/tracking",
    "library": "/library",
    "sources": "/sources",
    "budget": "/budget",
    "notifications": "/notifications",
    "ops": "/ops",
    "settings": "/settings",
}


def run(url, out):
    failures = []
    issues = []
    checks = []
    with sync_playwright() as play:
        browser = play.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(
            viewport={"width": 1440, "height": 1000},
            device_scale_factor=1,
            timezone_id="Asia/Shanghai",
        )
        page.on("pageerror", lambda exc: failures.append(str(exc)))
        visits = 0

        def visit(path):
            nonlocal visits
            visits += 1
            page.goto(url + f"/?qa={visits}#" + path)
            page.wait_for_load_state("networkidle")
            expect(page.locator("main")).to_be_visible()
            assert "页面数据格式异常" not in page.locator("main").inner_text()

        def geometry(label):
            data = page.evaluate(
                "() => ({view:innerWidth, doc:document.documentElement.scrollWidth})"
            )
            if data["doc"] > data["view"] + 1:
                issues.append([label, data])

        response = page.request.get(url + "/api/events?limit=1").json()
        assert response["items"], "需要先采集至少一篇真实报道"
        eid = response["items"][0]["id"]
        paths = PAGES | {"detail": f"/event/{eid}"}
        for name, path in paths.items():
            visit(path)
            geometry(name)
            assert page.locator("main h1").count() > 0
            page.screenshot(path=out / (name + ".png"), animations="disabled")
            checks.append("desktop-" + name)
        visit("/")
        page.get_by_role("button", name="切换深色模式").click()
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")
        page.evaluate("() => Promise.all(document.getAnimations().map(a => a.finished.catch(() => {})))")
        page.screenshot(path=out / "home-dark.png", animations="disabled")
        page.get_by_role("button", name="切换浅色模式").click()
        page.keyboard.press("/")
        page.get_by_role("textbox", name="全站搜索关键词").fill("OpenAI")
        page.get_by_role("textbox", name="全站搜索关键词").press("Enter")
        expect(page.get_by_role("heading", name="新闻知识库")).to_be_visible()
        expect(page.get_by_role("textbox", name="搜索新闻")).to_have_value("OpenAI")
        checks.extend(["theme-roundtrip", "global-keyboard-search"])
        visit(f"/event/{eid}")
        save = page.get_by_role("button", name="收藏", exact=True)
        expect(
            save.or_(page.get_by_role("button", name="已收藏", exact=True))
        ).to_be_visible()
        if not save.count():
            page.get_by_role("button", name="已收藏", exact=True).click()
        save.click()
        expect(page.get_by_role("button", name="已收藏", exact=True)).to_be_visible()
        page.get_by_role("button", name="编辑标签").click()
        page.get_by_role("textbox", name="事件标签").fill("验收标记")
        page.get_by_role("button", name="保存标签").click()
        expect(page.get_by_role("link", name="验收标记")).to_be_visible()
        visit("/library?tab=saved")
        assert page.locator(f'main a[href="#/event/{eid}"]').count() > 0
        visit(f"/event/{eid}?tab=sources")
        assert page.locator('main a[target="_blank"]').count() > 0
        visit(f"/event/{eid}?tab=timeline")
        expect(page.get_by_role("heading", name="进展时间线")).to_be_visible()
        checks.extend(
            [
                "bookmark-persistence",
                "tag-persistence",
                "article-source-link",
                "event-timeline",
            ]
        )
        visit("/tracking")
        page.get_by_role("button", name="新建规则").click()
        page.get_by_label("名称", exact=True).fill("验收追踪")
        page.get_by_label("关键词组合").fill("AI，科技")
        page.get_by_role("button", name="保存规则").click()
        expect(page.get_by_role("heading", name="验收追踪")).to_be_visible()
        row = page.locator("article").filter(
            has=page.get_by_role("heading", name="验收追踪")
        )
        row.get_by_role("button", name="暂停").click()
        expect(row.get_by_role("button", name="启用")).to_be_visible()
        row.get_by_role("button", name="查看进展").click()
        expect(row.get_by_role("heading", name="匹配事件")).to_be_visible()
        row.get_by_role("button", name="删除规则 验收追踪").click()
        row.get_by_role("button", name="确认删除").click()
        expect(page.get_by_role("heading", name="验收追踪")).to_have_count(0)
        checks.extend(
            ["tracking-create", "tracking-pause", "tracking-history", "tracking-delete"]
        )
        visit("/digests")
        page.get_by_role("button", name="生成简报", exact=True).click()
        with page.expect_download() as result:
            page.get_by_role("link", name="导出 MD").click()
        assert result.value.suggested_filename.endswith(".md")
        checks.append("digest-generate-export")
        # 单独模拟前端请求失败，随后撤销拦截验证恢复。
        page.route(
            "**/api/events?**",
            lambda route: route.fulfill(status=503, json={"detail": "验收模拟错误"}),
        )
        visit("/library?q=errortest")
        assert (
            "验收模拟错误" in page.locator("main").inner_text()
            or "读取失败" in page.locator("main").inner_text()
        )
        page.unroute("**/api/events?**")
        page.get_by_role("button", name="重试", exact=False).first.click()
        expect(page.get_by_text("未找到匹配的事件", exact=True)).to_be_visible()
        checks.append("transport-error-retry-empty")
        for width, label in [(880, "narrow"), (390, "mobile")]:
            page.set_viewport_size({"width": width, "height": 850})
            for name, path in paths.items():
                visit(path)
                geometry(label + "-" + name)
                if name in ("home", "detail", "budget", "sources"):
                    page.screenshot(path=out / (label + "-" + name + ".png"))
                checks.append(label + "-" + name)
        browser.close()
    report = {
        "checks": checks,
        "overflow": issues,
        "js_errors": failures,
        "source": "本次运行使用真实采集库的隔离副本",
    }
    (out / "browser-results.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    assert not issues and not failures, report
    print(f"{len(checks)} browser checks passed")


@contextmanager
def isolated_service(root, snapshot):
    with TemporaryDirectory(prefix="newsmaster-browser-") as temp:
        directory = Path(temp) / "data"
        directory.mkdir()
        with closing(
            sqlite3.connect(snapshot.resolve().as_uri() + "?mode=ro", uri=True)
        ) as prod:
            with closing(sqlite3.connect(directory / "news.db")) as clone:
                prod.backup(clone)
                for key in ("models", "notifications"):
                    clone.execute(
                        "UPDATE intelligence_settings SET value=json_set(value,'$.enabled',json('false')) WHERE name=?",
                        (key,),
                    )
                clone.commit()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = {
            **os.environ,
            "NEWSMASTER_DATA_DIR": str(directory),
            "NEWSMASTER_NO_SCHEDULER": "1",
            "NEWSMASTER_ENV_FILE": str(directory / "empty.env"),
            "OPENAI_API_KEY": "",
            "BARK_DEVICE_KEY": "",
            "NEWSMASTER_PORT": str(port),
        }
        url = f"http://127.0.0.1:{port}"
        proc = subprocess.Popen(
            [sys.executable, "-m", "backend.control", "supervise"],
            cwd=root,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            client = build_opener(ProxyHandler({}))
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError("验收服务启动失败")
                try:
                    with client.open(url + "/api/health", timeout=1) as health:
                        state = json.loads((directory / "instance.json").read_text(encoding="utf-8"))
                        if json.load(health).get("instance") == state["token"]:
                            break
                except OSError:
                    time.sleep(0.2)
            else:
                raise RuntimeError("未能确认隔离服务的进程标识")
            yield url, directory / "news.db"
        finally:
            subprocess.run(
                [sys.executable, "-m", "backend.control", "stop"],
                cwd=root,
                env=env,
                check=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            proc.wait(timeout=15)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "screenshots")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with isolated_service(ROOT, ROOT / "data" / "news.db") as (url, _):
        run(url, args.out)


if __name__ == "__main__":
    main()
