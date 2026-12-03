import { expect, test } from "@playwright/test";

test.beforeEach(async ({ request }) => {
  expect((await (await request.get("/api/health")).json()).instance).toBe(
    "playwright-isolated-fixture",
  );
});

test("规则结果可直达、刷新与返回，错误规则链接可返回列表", async ({
  page,
  request,
}) => {
  const ids: number[] = [];
  try {
    for (const [name, keywords] of [
      ["空结果规则", ["杭州+房价"]],
      ["有结果规则", ["界面测试"]],
    ] as const) {
      const created = await request.post("/api/tracking", {
        data: { name, keywords },
      });
      expect(created.ok()).toBeTruthy();
      ids.push((await created.json()).id);
    }
    const [empty, found] = ids;
    const reads: string[] = [];
    page.on("request", (r) => {
      if (new URL(r.url()).pathname.startsWith("/api/tracking"))
        reads.push(r.method());
    });
    await page.goto("/#/tracking");
    const first = page.getByRole("link", { name: "空结果规则", exact: true });
    await expect(first).toHaveAttribute("href", "#/tracking?rule=" + empty);
    await first.click();
    await expect(page).toHaveURL(new RegExp("rule=" + empty + "$"));
    await expect(page.getByText("暂无匹配进展", { exact: true })).toBeVisible();
    await expect(page.getByText(/已检查的新闻标题和摘要中/)).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "有结果规则", exact: true }),
    ).toHaveCount(0);
    await page.reload();
    await expect(page.getByRole("heading", { name: "匹配事件" })).toBeVisible();
    await page.getByRole("button", { name: "返回全部规则" }).click();
    await expect(
      page.getByRole("link", { name: "有结果规则", exact: true }),
    ).toBeVisible();
    const other = page.locator(".rule-list > article").filter({
      has: page.getByRole("heading", { name: "有结果规则", exact: true }),
    });
    await other.getByRole("button", { name: "查看进展" }).click();
    await expect(page).toHaveURL(new RegExp("rule=" + found + "$"));
    await expect(
      page.getByRole("link", { name: "界面测试 · 模型发版记录" }),
    ).toBeVisible();
    await page.goBack();
    await expect(
      page.getByRole("link", { name: "空结果规则", exact: true }),
    ).toBeVisible();
    await page.goto("/#/tracking?rule=bogus");
    await expect(page.getByText("未找到这条追踪规则")).toBeVisible();
    await page.getByRole("link", { name: "查看全部追踪规则" }).click();
    await expect(
      page.getByRole("link", { name: "空结果规则", exact: true }),
    ).toBeVisible();
    expect(new Set(reads)).toEqual(new Set(["GET"]));
  } finally {
    for (const id of ids) await request.delete("/api/tracking/" + id);
  }
});

test("检查时间区分首次、到期等待及暂停，后台更新后自动读取新进展", async ({
  page,
}) => {
  await page.clock.install({ time: new Date("2026-12-03T03:50:00Z") });
  await page.setViewportSize({ width: 390, height: 844 });
  const rule = {
    id: 27,
    name: "检查状态示例",
    interval_minutes: 15,
    min_score: 0,
    enabled: true,
    notify: false,
    keywords: ["示例"],
    sources: [],
    last_checked: null as string | null,
  };
  let matched = false;
  await page.route("**/api/tracking", (route) =>
    route.fulfill({ json: { items: [rule] } }),
  );
  await page.route("**/api/tracking/27/events", (route) =>
    route.fulfill({
      json: {
        items: matched
          ? [
              {
                id: 13,
                title: "新的匹配进展",
                summary: "",
                source_name: "示例来源",
                matched_at: rule.last_checked,
                matched_revision: 1,
              },
            ]
          : [],
      },
    }),
  );
  await page.goto("/#/tracking?rule=27");
  await expect(
    page.getByText("尚未完成首次检查", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText("等待首次检查", { exact: true })).toBeVisible();
  rule.last_checked = "2026-12-03T03:40:00Z";
  await page.clock.fastForward(61_000);
  await expect(page.getByText("暂无匹配进展", { exact: true })).toBeVisible();
  const schedule = page.locator("dl.inline-kv");
  await expect(schedule).toContainText("2026/12/03 11:40");
  await expect(schedule).toContainText("2026/12/03 11:55");
  await expect(schedule).not.toContainText("等待调度");
  await page.clock.fastForward(5 * 60_000);
  await expect(schedule).toContainText("2026/12/03 11:55 · 等待调度");
  rule.last_checked = "2026-12-03T03:56:09Z";
  matched = true;
  await page.clock.fastForward(61_000);
  await expect(page.getByRole("link", { name: "新的匹配进展" })).toBeVisible();
  rule.enabled = false;
  await page.clock.fastForward(61_000);
  await expect(schedule.getByText("已暂停", { exact: true })).toBeVisible();
  await expect(schedule).not.toContainText("12:11");
  await expect(page.getByRole("link", { name: "新的匹配进展" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    390,
  );
});
