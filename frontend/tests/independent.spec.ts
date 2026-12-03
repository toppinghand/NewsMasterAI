import { expect, test } from "@playwright/test";

test.beforeEach(async ({ request }) => {
  expect((await (await request.get("/api/health")).json()).instance).toBe(
    "playwright-isolated-fixture",
  );
});

test("手机可见可信度，可从近月搜索直接准备追踪规则", async ({
  page,
  request,
}) => {
  await page.setViewportSize({ width: 390, height: 850 });
  await page.goto("/");
  await expect(page.getByText("北京时间今日 · 重要性最高")).toBeVisible();
  await page.locator(".mobile-sections summary").click();
  await page
    .locator(".mobile-sections")
    .getByRole("link", { name: "知识库" })
    .click();
  await page.getByLabel("搜索新闻").fill("界面测试");
  await page.getByRole("button", { name: "搜索", exact: true }).click();
  await page.getByLabel("更新时间范围").selectOption("30");
  await expect(page.locator(".story-confidence").first()).toBeVisible();
  expect(new URL(page.url()).hash).toContain("days=30");
  const rulesBefore = (await (await request.get("/api/tracking")).json()).items;
  await page.getByRole("link", { name: "追踪此关键词" }).click();
  await expect(page.getByLabel("关键词组合")).toHaveValue("界面测试");
  expect((await (await request.get("/api/tracking")).json()).items).toEqual(
    rulesBefore,
  );
  await page.getByRole("button", { name: "取消" }).click();
  await page.getByRole("button", { name: "新建规则" }).click();
  await expect(page.getByLabel("关键词组合")).toBeEmpty();
});

test("首页无当日候选时保留空焦点，旧报道只进入历史精选", async ({ page }) => {
  await page.route("**/api/home-news", async (route) => {
    const response = await route.fetch(),
      home = await response.json();
    const archive = {
      ...home.focus,
      id: 91,
      title: "测试档案中的旧报道",
      published_at: "2024-01-19T03:00:00Z",
    };
    await route.fulfill({
      response,
      json: {
        ...home,
        focus: null,
        highlights: [archive],
        highlights_period: "archive",
      },
    });
  });
  await page.goto("/");
  await expect(page.getByText("今日暂无焦点报道")).toBeVisible();
  await expect(page.getByRole("link", { name: "阅读事件" })).toHaveCount(0);
  await expect(
    page.getByText("近 24 小时暂无其他重点报道，以下为历史精选。"),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "测试档案中的旧报道" }),
  ).toBeVisible();
});

test("同额余额仅在主动重新核对后更新账本基数", async ({ page, request }) => {
  const route = "/api/budget";
  const origin = "http://127.0.0.1:18765";
  const session = await request.get("/api/connections/session", {
    headers: { Origin: origin },
  });
  expect(session.ok()).toBeTruthy();
  const headers = {
    Origin: origin,
    "X-NewsMaster-Token": (await session.json()).token,
  };
  expect(
    (
      await request.put(route, { headers, data: { manual_remaining_usd: 23 } })
    ).ok(),
  ).toBeTruthy();
  const writes: unknown[] = [];
  page.on("request", (r) => {
    if (r.method() === "PUT" && new URL(r.url()).pathname === route)
      writes.push(r.postDataJSON());
  });
  try {
    await page.goto("/#/budget");
    await page.getByText("编辑订阅周期与预算").click();
    await expect(page.getByLabel("手工核对余额", { exact: false })).toHaveValue(
      "23",
    );
    await page.getByRole("button", { name: "保存预算" }).click();
    await expect(page.getByRole("status")).toContainText("已保存");
    expect(writes).toEqual([]);
    await page.getByLabel("已重新核对账户余额", { exact: false }).check();
    const updated = page.waitForResponse(
      (r) =>
        r.request().method() === "PUT" && new URL(r.url()).pathname === route,
    );
    await page.getByRole("button", { name: "保存预算" }).click();
    expect((await updated).ok()).toBeTruthy();
    const current = (await (await request.get(route)).json()).settings;
    expect(writes).toEqual([
      {
        manual_remaining_usd: 23,
        expected_cycle: { start: current.cycle_start, end: current.cycle_end },
      },
    ]);
    await expect(
      page.getByLabel("已重新核对账户余额", { exact: false }),
    ).not.toBeChecked();
  } finally {
    await request.put(route, { headers, data: { manual_remaining_usd: null } });
  }
});

test("Bark 接收回执和等待重试在历史中使用不同文案", async ({ page }) => {
  await page.route("**/api/notifications", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    const at = "2026-12-01T12:00:00Z";
    const fields = {
      priority: "A",
      attempts: 1,
      created_at: at,
      body: "仅验证状态显示",
    };
    await route.fulfill({
      response,
      json: {
        ...data,
        items: [
          {
            ...fields,
            id: 1,
            title: "服务端回执",
            status: "sent",
            sent_at: at,
          },
          {
            ...fields,
            id: 2,
            title: "退避等待",
            status: "retry",
            next_at: at,
            error: "HTTP 429",
          },
        ],
      },
    });
  });
  await page.goto("/#/notifications");
  await expect(page.getByText(/手机是否收到通知需在设备上确认/)).toBeVisible();
  await expect(
    page.locator("article").filter({ hasText: "服务端回执" }),
  ).toContainText("Bark 已接收");
  await expect(
    page.locator("article").filter({ hasText: "退避等待" }),
  ).toContainText("下次重试");
});
