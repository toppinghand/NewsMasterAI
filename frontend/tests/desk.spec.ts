import { test, expect } from "@playwright/test";

test.beforeEach(async ({ request }) => {
  const health = await (await request.get("/api/health")).json();
  expect(health.instance).toBe("playwright-isolated-fixture");
});

test("搜索、收藏、标签、历史、原文和时间线", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("link", { name: "阅读事件" }).click();
  await expect(
    page.getByRole("heading", { name: "界面测试 · 模型发版记录" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "收藏", exact: true }).click();
  await expect(page.getByRole("button", { name: "已收藏" })).toBeVisible();
  await page.getByRole("button", { name: "编辑标签" }).click();
  await page.getByLabel("事件标签").fill("验收标签");
  await page.getByRole("button", { name: "保存标签" }).click();
  await expect(page.getByRole("link", { name: "验收标签" })).toBeVisible();
  await page.getByRole("button", { name: /来源对照/ }).click();
  await page.getByText("阅读采集正文").click();
  await expect(
    page.getByText("这段采集正文仅用于本地界面测试。"),
  ).toBeVisible();
  await page.getByRole("button", { name: "事件时间线" }).click();
  await expect(page.locator(".wire li")).toHaveCount(1);
  await page.getByRole("link", { name: "我的收藏" }).click();
  await expect(page.locator(".list-title")).toHaveText(
    "界面测试 · 模型发版记录",
  );
  await page.getByRole("button", { name: "阅读历史" }).click();
  await expect(page.locator(".list-title")).toHaveCount(1);
  await page.keyboard.press("/");
  await page.getByLabel("全站搜索关键词").fill("模型发版");
  await page.getByLabel("全站搜索关键词").press("Enter");
  await expect(page.locator(".list-title")).toHaveCount(1);
});

test("追踪规则创建、匹配、暂停、删除均持久化", async ({ page, request }) => {
  await page.goto("/#/tracking");
  await page.getByRole("button", { name: "新建规则" }).click();
  await page.getByLabel("名称", { exact: true }).fill("测试追踪");
  await page.getByLabel("关键词组合").fill("界面测试+模型");
  await page.getByRole("button", { name: "保存规则" }).click();
  await page.getByRole("button", { name: "查看进展" }).click();
  await expect(page.locator(".list-title")).toHaveCount(1);
  await page.getByRole("button", { name: "暂停", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "启用", exact: true }),
  ).toBeVisible();
  await page.reload();
  await expect(
    page.getByRole("button", { name: "启用", exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "删除规则 测试追踪" }).click();
  await page.getByRole("button", { name: "确认删除" }).click();
  await expect(page.getByText("尚未创建追踪规则")).toBeVisible();
  expect((await (await request.get("/api/tracking")).json()).items).toEqual([]);
});

test("预算校验、其他应用费用和余额回读", async ({ page, request }) => {
  await page.goto("/#/budget");
  await page.getByText("编辑订阅周期与预算").click();
  await page.getByLabel("周期额度", { exact: true }).fill("10");
  await page.getByRole("button", { name: "保存预算" }).click();
  await expect(page.getByRole("alert")).toContainText("预算");
  await page.getByLabel("周期额度", { exact: true }).fill("100");
  await page.getByLabel("手工核对余额", { exact: false }).fill("100");
  await page.getByLabel("其他应用已用").fill("3");
  await page.getByRole("button", { name: "保存预算" }).click();
  await expect(page.getByRole("status")).toContainText("已保存");
  expect((await (await request.get("/api/budget")).json()).available_usd).toBe(
    92,
  );
});

test("模型与通知缺少设备凭据时清楚反馈", async ({ page }) => {
  await page.goto("/#/settings");
  await expect(
    page.getByRole("button", { name: "核实可用模型" }),
  ).toBeDisabled();
  await page.getByLabel("授权在当前预算内自动发起付费分析").check();
  await page.getByRole("button", { name: "确认启用自动分析" }).click();
  await expect(page.getByRole("alert")).toContainText("密钥");
  await page.goto("/#/notifications");
  await expect(page.getByRole("button", { name: "测试推送" })).toBeDisabled();
  await page.getByText("推送规则与免打扰").click();
  await page.getByLabel("每日推送上限").fill("4");
  await page.getByRole("button", { name: "保存推送规则" }).click();
  await expect(page.getByRole("status")).toContainText("已保存");
});

test("简报生成、简要与完整导出", async ({ page, request }) => {
  await page.goto("/#/digests");
  await page.getByRole("button", { name: "生成简报" }).click();
  await expect(page.locator(".digest-title")).toBeVisible();
  await page.getByRole("button", { name: "完整版" }).click();
  const url = await page
    .getByRole("link", { name: "导出 MD" })
    .getAttribute("href");
  expect(url).toContain("edition=full");
  const download = await request.get(url!);
  expect(download.ok()).toBeTruthy();
  expect(download.headers()["content-disposition"]).toContain("attachment");
  expect(await download.text()).toContain("北京时间");
});

test("数据备份、日志、索引优化与保留预览", async ({ page }) => {
  await page.goto("/#/ops");
  await page.getByRole("button", { name: "立即备份" }).click();
  await expect(page.getByRole("status")).toContainText("备份");
  await page.getByRole("button", { name: "数据备份" }).click();
  await expect(page.locator(".records")).toContainText(".sqlite3");
  await page.getByRole("button", { name: "优化索引" }).click();
  await expect(page.getByRole("status")).toContainText("已优化");
  await page.getByText("清理历史归档").click();
  await page.getByRole("button", { name: "预览可清理数量" }).click();
  await expect(page.getByText("0 个事件符合清理条件")).toBeVisible();
  await expect(page.getByRole("button", { name: "确认永久清理" })).toHaveCount(
    0,
  );
});

test("网络异常、重试、空结果和主题持久化", async ({ page }) => {
  let failed = true;
  await page.route("**/api/events?**", (route) =>
    failed
      ? route.fulfill({
          status: 503,
          json: { detail: "前端测试：采集服务暂不可用" },
        })
      : route.continue(),
  );
  await page.goto("/#/library");
  await expect(page.getByText("前端测试：采集服务暂不可用")).toBeVisible();
  failed = false;
  await page.getByRole("button", { name: "重试" }).click();
  await expect(page.locator(".list-title")).toHaveCount(1);
  await page.getByLabel("搜索新闻").fill("无匹配记录-94751");
  await page.getByRole("button", { name: "搜索", exact: true }).click();
  await expect(page.getByText("未找到匹配的事件")).toBeVisible();
  await page.getByRole("button", { name: "切换深色模式" }).click();
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
});

test("当前新闻栏目的下划线不会撑出纵向滚动条", async ({ page }) => {
  await page.goto("/");
  const navigation = page.getByRole("navigation", { name: "新闻栏目" });
  for (const width of [1440, 800, 711]) {
    await page.setViewportSize({ width, height: 850 });
    await expect(navigation.locator("a[aria-current='page']")).toBeVisible();
    expect(
      await navigation.evaluate(
        (node) => node.scrollHeight - node.clientHeight,
      ),
    ).toBe(0);
  }
});

test("移动端管理菜单、主题与键盘返回焦点", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await page.goto("/");
  const menu = page.getByRole("button", { name: "管理", exact: true });
  await menu.click();
  await expect(page.getByRole("link", { name: "系统设置" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await menu.click();
  await page.getByRole("link", { name: "新闻源管理" }).click();
  await expect(page.getByRole("heading", { name: "新闻源管理" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    360,
  );
  const row = page.locator("tbody tr").first();
  await row.getByRole("button", { name: "暂停", exact: true }).click();
  await expect(
    row.getByRole("button", { name: "启用", exact: true }),
  ).toBeVisible();
  await row.getByRole("button", { name: "启用", exact: true }).click();
  await expect(
    row.getByRole("button", { name: "暂停", exact: true }),
  ).toBeVisible();
});
