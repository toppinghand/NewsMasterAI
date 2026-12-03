import { expect, test } from "@playwright/test";

test.beforeEach(async ({ request }) => {
  expect((await (await request.get("/api/health")).json()).instance).toBe(
    "playwright-isolated-fixture",
  );
});
test("费用中心只提交分配模式和原始账期，保存后余额核对记录保持一致", async ({
  page,
  request,
}) => {
  const initial = await (await request.get("/api/budget")).json();
  expect(initial.settings.daily_pacing).toBe("even");
  const payloads: unknown[] = [];
  page.on("request", (r) => {
    if (new URL(r.url()).pathname === "/api/budget" && r.method() === "PUT")
      payloads.push(r.postDataJSON());
  });
  await page.goto("/#/budget");
  await page.getByText("编辑订阅周期与预算", { exact: true }).click();
  const mode = page.getByRole("combobox", { name: "常规日预算分配模式" });
  const info = page.getByRole("group", { name: "常规日预算分配" });
  const save = page.getByRole("button", { name: "保存预算" });
  await expect(mode).toHaveValue("even");
  try {
    await mode.selectOption("news_volume");
    await expect(info).toHaveText("常规日预算 · 按剩余天数均分");
    await save.click();
    await expect(info).toContainText("常规日预算 · 按新闻量分配");
    expect(payloads).toEqual([
      {
        daily_pacing: "news_volume",
        expected_cycle: {
          start: initial.settings.cycle_start,
          end: initial.settings.cycle_end,
        },
      },
    ]);
    const current = await (await request.get("/api/budget")).json();
    expect(current.settings).toEqual({
      ...initial.settings,
      daily_pacing: "news_volume",
    });
    expect(current.last_reconciled_at).toEqual(initial.last_reconciled_at);
    expect(current.account_confirmed).toEqual(initial.account_confirmed);
    await page.reload();
    await page.getByText("编辑订阅周期与预算", { exact: true }).click();
    await expect(mode).toHaveValue("news_volume");
  } finally {
    if (
      (await (await request.get("/api/budget")).json()).settings
        .daily_pacing === "news_volume"
    ) {
      await mode.selectOption("even");
      await save.click();
      await expect(info).toHaveText("常规日预算 · 按剩余天数均分");
    }
  }
});

test("显示按同时段收录量得出的份额系数，缺样本回退，整点可自动刷新", async ({
  page,
  request,
}) => {
  const cfg = await (await request.get("/api/budget")).json();
  await page.clock.install({ time: new Date("2026-12-03T03:59:50Z") });
  let pacing:
    | {
        mode: string;
        applied: boolean;
        baseline_days: number;
        today_events: number | null;
        typical_events: number | null;
        multiplier: number;
      }
    | undefined = {
    mode: "news_volume",
    applied: true,
    baseline_days: 2,
    today_events: 14,
    typical_events: 10.5,
    multiplier: 1.222,
  };
  const writes: string[] = [];
  page.on("request", (r) => {
    if (r.method() !== "GET") writes.push(r.url());
  });
  await page.route("**/api/budget", (r) =>
    r.fulfill({
      json: {
        ...cfg,
        settings: {
          ...cfg.settings,
          limit_usd: 76,
          regular_usd: 66,
          reserve_usd: 5,
          buffer_usd: 5,
          daily_pacing: "news_volume",
        },
        daily_usd: 1.73,
        pacing,
      },
    }),
  );
  await page.goto("/#/budget");
  const info = page.getByRole("group", { name: "常规日预算分配" });
  await expect(info).toContainText("已按新闻量调整");
  const row = (name: string) =>
    info
      .locator("dl > div")
      .filter({ has: page.getByText(name, { exact: true }) })
      .locator("dd");
  await expect(row("今日同时段收录事件")).toHaveText("14 个");
  await expect(row("历史同时段中位数")).toHaveText("10.5 个");
  await expect(row("历史样本日")).toHaveText("2 天");
  await expect(row("今日分配系数")).toHaveText("1.222 倍");
  await expect(info).toContainText("系数向 1 收敛");
  await expect(page.getByText(/常规分析 \$66.00/)).toContainText(
    "突发储备 $5.00 · 安全缓冲 $5.00",
  );
  await expect(
    page.locator(".stats div").filter({ hasText: "今日剩余常规预算" }),
  ).toContainText("$1.73");
  pacing = {
    mode: "news_volume",
    applied: false,
    baseline_days: 0,
    today_events: 0,
    typical_events: null,
    multiplier: 1,
  };
  await page.clock.fastForward(11000);
  await expect(info).toContainText("历史样本不足，今天按剩余天数均分");
  await expect(row("今日同时段收录事件")).toHaveText("0 个");
  await expect(row("历史同时段中位数")).toHaveText("尚无样本");
  pacing = { ...pacing, baseline_days: 2, today_events: 6, typical_events: 3 };
  await page.getByRole("button", { name: "刷新", exact: true }).click();
  await expect(info).toContainText("历史同时段收录量不足");
  pacing = {
    ...pacing,
    baseline_days: 0,
    today_events: null,
    typical_events: null,
  };
  await page.getByRole("button", { name: "刷新", exact: true }).click();
  await expect(row("今日同时段收录事件")).toHaveText("尚未测算");
  pacing = undefined;
  await page.getByRole("button", { name: "刷新", exact: true }).click();
  await expect(info).toContainText("本次测算数据尚未读取");
  await expect(info.locator("dl")).toHaveCount(0);
  expect(writes).toEqual([]);
});
