import { expect, test } from "@playwright/test";

test.beforeEach(async ({ request }) => {
  expect((await (await request.get("/api/health")).json()).instance).toBe(
    "playwright-isolated-fixture",
  );
});

test("设置页仅写一级预算模式，开关经真实隔离 API 保存并可恢复", async ({
  page,
  request,
}) => {
  const initial = await (await request.get("/api/models")).json();
  expect(initial.tier1_budget_only).toBe(false);
  const writes: Array<{ path: string; data: unknown }> = [];
  page.on("request", (r) => {
    if (r.method() !== "GET" && new URL(r.url()).pathname.startsWith("/api/")) {
      writes.push({ path: new URL(r.url()).pathname, data: r.postDataJSON() });
    }
  });
  await page.goto("/#/settings");
  const policy = page.getByRole("switch", {
    name: "一级新闻翻译按剩余常规预算",
  });
  await expect(policy).not.toBeChecked();
  try {
    await policy.click();
    await expect(policy).toBeChecked();
    const after = await (await request.get("/api/models")).json();
    expect(after.tier1_budget_only).toBe(true);
    expect(after.enabled).toBe(initial.enabled);
    expect(after.tiers).toEqual(initial.tiers);
    expect(after.daily_usage).toEqual(initial.daily_usage);
    await page.reload();
    await expect(policy).toBeChecked();
    await policy.click();
    await expect(policy).not.toBeChecked();
    expect(writes).toEqual([
      { path: "/api/models", data: { tier1_budget_only: true } },
      { path: "/api/models", data: { tier1_budget_only: false } },
    ]);
  } finally {
    if ((await (await request.get("/api/models")).json()).tier1_budget_only) {
      await policy.click();
      await expect(policy).not.toBeChecked();
    }
  }
});

test("超过次数上限的普通翻译按剩余常规预算，按次任务及二三级分别显示", async ({
  page,
  request,
}) => {
  const cfg = await (await request.get("/api/models")).json();
  let current = true,
    failWrite = false,
    remaining: number | null = 0.231467;
  const writes: unknown[] = [];
  await page.clock.install({
    time: new Date(cfg.daily_usage.date + "T12:00:00+08:00"),
  });
  await page.route("**/api/models", async (r) => {
    if (r.request().method() === "PUT") {
      const data = r.request().postDataJSON();
      writes.push(data);
      if (failWrite)
        return r.fulfill({ status: 409, json: { detail: "设置暂不可保存" } });
      current = data.tier1_budget_only;
    }
    return r.fulfill({
      json: {
        ...cfg,
        enabled: true,
        tier1_budget_only: current,
        tiers: cfg.tiers.map((t: { tier: number }) => ({
          ...t,
          daily_limit: [450, 35, 3][t.tier - 1],
        })),
        daily_usage: {
          date: cfg.daily_usage.date,
          tiers: [
            { tier: 1, used: 455, limit: 450 },
            { tier: 2, used: 35, limit: 35 },
            { tier: 3, used: 0, limit: 3, digest: { used: 1, limit: 2 } },
          ],
        },
      },
    });
  });
  await page.route("**/api/budget", (r) =>
    r.fulfill({ json: { daily_usd: remaining } }),
  );
  await page.goto("/#/settings");
  const policy = page.getByRole("switch", {
    name: "一级新闻翻译按剩余常规预算",
  });
  await expect(policy).toBeChecked();
  await expect(
    page.getByRole("button", { name: "暂停自动付费分析" }),
  ).toBeVisible();
  await expect(page.getByText(/本机今日剩余常规预算/)).toContainText(
    "$0.231467",
  );
  await page.getByText("手动配置与价格核对", { exact: true }).click();
  await expect(
    page.getByRole("button", {
      name: "保存模型配置并暂停自动分析",
      exact: true,
    }),
  ).toBeVisible();
  const limit = page.getByRole("spinbutton", {
    name: "按次任务每日调用上限",
    exact: true,
  });
  await expect(limit).toHaveAccessibleDescription(
    /今日一级共登记 455 次，普通新闻按预算执行。.*按次任务上限 450 次（已达上限）/,
  );
  await expect(page.locator("#daily-usage-1")).not.toContainText("455 / 450");
  await expect(page.locator("#daily-usage-2")).toHaveText(
    "今日已登记 35 / 35 次（已达上限）",
  );
  await expect(page.locator("#daily-usage-3")).toContainText(
    "简报单独计数 1 / 2 次",
  );
  await limit.fill("500");
  remaining = null;
  await page.clock.fastForward(31_000);
  await expect(page.getByText(/本机今日剩余常规预算/)).toContainText(
    "暂未读取",
  );
  remaining = 0;
  await page.clock.fastForward(31_000);
  await expect(page.getByText(/本机今日剩余常规预算/)).toContainText("$0.00");
  failWrite = true;
  await policy.click();
  await expect(
    page.getByRole("alert").filter({ hasText: "设置暂不可保存" }),
  ).toBeVisible();
  await expect(policy).toBeChecked();
  failWrite = false;
  await policy.click();
  await expect(policy).not.toBeChecked();
  await expect(page.locator("#daily-usage-1")).toHaveText(
    "今日已登记 455 / 450 次（已达上限）",
  );
  await expect(page.locator("input[name=daily_limit1]")).toHaveValue("500");
  await expect(
    page.getByRole("button", { name: "暂停自动付费分析" }),
  ).toBeVisible();
  expect(writes).toEqual([
    { tier1_budget_only: false },
    { tier1_budget_only: false },
  ]);
});
