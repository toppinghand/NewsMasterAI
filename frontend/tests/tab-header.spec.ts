import { expect, test } from "@playwright/test";
const channels = [
  ["/", "全球要闻", "全球要闻"],
  ["/ai", "AI 情报", "AI 行业情报"],
  ["/channels", "新闻频道", "新闻频道"],
  ["/events", "事件追踪", "事件追踪"],
  ["/digests", "每日简报", "每日简报"],
  ["/tracking", "自定义追踪", "自定义追踪"],
  ["/library", "知识库", "新闻知识库"],
];
test.beforeEach(async ({ request }) => {
  expect((await (await request.get("/api/health")).json()).instance).toBe(
    "playwright-isolated-fixture",
  );
});

test("桌面七个栏目由导航标识，保留单一可访问页名并收紧正文起始位置", async ({
  page,
}) => {
  for (const width of [1440, 711]) {
    await page.setViewportSize({ width, height: 920 });
    for (const [route, name, heading] of channels) {
      await page.goto("/#" + route);
      const nav = page.getByRole("navigation", { name: "新闻栏目" });
      const selected = nav.getByRole("link", { name, exact: true });
      await expect(selected).toHaveAttribute("aria-current", "page");
      await expect(selected).toBeInViewport({ ratio: 1 });
      const h1 = page
        .getByRole("main")
        .getByRole("heading", { level: 1, name: heading, exact: true });
      await expect(h1).toHaveCount(1);
      expect(
        await h1.evaluate((el) => el.getBoundingClientRect().height),
      ).toBeLessThanOrEqual(1);
      await expect(h1).toHaveCSS("clip-path", "inset(50%)");
      const header = page.locator("main .channel-head");
      expect(
        await header.evaluate((el) => el.getBoundingClientRect().height),
      ).toBeLessThan(75);
      await expect(page.locator("main .page-head")).toHaveCount(0);
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBe(width);
    }
  }
});

test("手机收起菜单仍显示当前栏目，切换栏目和跳至正文均可用键盘操作", async ({
  page,
}) => {
  for (const width of [320, 390]) {
    await page.setViewportSize({ width, height: 850 });
    for (const [route, name] of channels) {
      await page.goto("/#" + route);
      const nav = page.getByRole("navigation", { name: "新闻栏目" });
      const active =
        route === "/ai" || route === "/digests"
          ? nav.locator(":scope > a[aria-current=page]")
          : nav.locator("summary");
      await expect(active).toHaveText(name);
      await expect(active).toBeInViewport({ ratio: 1 });
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBe(width);
    }
  }
  const summary = page
    .getByRole("navigation", { name: "新闻栏目" })
    .locator("summary");
  await expect(summary).toHaveAccessibleName("切换新闻栏目，当前为知识库");
  await summary.focus();
  await page.keyboard.press("Enter");
  const home = page
    .locator(".mobile-sections")
    .getByRole("link", { name: "全球要闻" });
  await page.keyboard.press("Tab");
  await expect(home).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(summary).toHaveText("全球要闻");
  await expect(page.getByRole("link", { name: "阅读简报" })).toBeVisible();
  await page.getByRole("link", { name: "跳至正文" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();
});

test("管理、文章和具体简报保留内容标题，栏目操作仍可使用", async ({
  page,
  request,
}) => {
  for (const [path, name] of [
    ["sources", "新闻源管理"],
    ["budget", "API 费用中心"],
    ["notifications", "通知中心"],
    ["ops", "系统运维"],
    ["settings", "系统设置"],
    ["onboarding", "首次使用向导"],
  ]) {
    await page.goto("/#/" + path);
    const h1 = page
      .getByRole("main")
      .getByRole("heading", { level: 1, name, exact: true });
    await expect(h1).toBeVisible();
    expect(
      await h1.evaluate((el) => el.getBoundingClientRect().height),
    ).toBeGreaterThan(20);
  }
  await page.goto("/#/library?q=界面测试");
  await expect(
    page.getByRole("link", { name: "追踪此关键词" }),
  ).toHaveAttribute("href", /tracking\?keyword=/);
  await page.goto("/#/tracking");
  await expect(page.getByRole("button", { name: "新建规则" })).toBeVisible();
  const row = (await (await request.get("/api/events?limit=1")).json())
    .items[0];
  await page.goto("/#/event/" + row.id);
  const headline = page.getByRole("heading", {
    level: 1,
    name: row.title_zh || row.title,
    exact: true,
  });
  await expect(headline).toBeVisible();
  expect(
    await headline.evaluate((el) => el.getBoundingClientRect().height),
  ).toBeGreaterThan(20);
  await expect(
    page.getByRole("link", { name: "返回事件列表" }),
  ).toHaveAttribute("href", "#/events");
  await page.goto("/#/digests");
  await expect(page.getByText(/北京时间 08:00 早报/)).toBeVisible();
  await page.getByRole("button", { name: "生成简报", exact: true }).click();
  await expect(page.locator(".digest-title")).toBeVisible();
  expect(
    await page
      .locator(".digest-title")
      .evaluate((el) => el.getBoundingClientRect().height),
  ).toBeGreaterThan(20);
});
