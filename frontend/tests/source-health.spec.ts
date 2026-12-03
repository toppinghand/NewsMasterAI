import { expect, test } from "@playwright/test";

test.beforeEach(async ({ request }) => {
  expect((await (await request.get("/api/health")).json()).instance).toBe(
    "playwright-isolated-fixture",
  );
});

test("隔离服务首检前的状态和实际来源开关一致", async ({ page, request }) => {
  const response = await request.get("/api/sources/health");
  expect(response.ok()).toBeTruthy();
  const report = await response.json();
  expect(report.interval_minutes).toBe(360);
  expect(report.last_checked_at).toBeNull();
  expect(report.next_check_at).toBeNull();
  const source = report.items.find(
    (item: { enabled: boolean }) => item.enabled,
  );
  expect(source).toBeTruthy();
  await page.goto("/#/sources");
  await expect(page.getByText("每 6 小时", { exact: true })).toBeVisible();
  await expect(page.getByText("尚未执行", { exact: true })).toBeVisible();
  await expect(page.getByText("等待首次调度", { exact: true })).toBeVisible();
  const table = page.getByRole("table", { name: "来源状态与采集设置" });
  const row = table
    .getByRole("row")
    .filter({ has: page.getByText(source.name, { exact: true }) });
  await expect(row.getByText("待验证", { exact: true })).toBeVisible();
  await expect(row).toContainText(source.reason);
  const scope = page
    .locator("dl.health div")
    .filter({ has: page.getByText("检查范围", { exact: true }) });
  await expect(scope.locator("dd")).toHaveText(
    `启用 ${report.counts.enabled} 个来源 · 已暂停 ${report.counts.disabled} 个`,
  );
  try {
    await row.getByRole("button", { name: "暂停", exact: true }).click();
    await expect(row.getByText("已暂停自检", { exact: true })).toBeVisible();
    await expect(scope.locator("dd")).toHaveText(
      `启用 ${report.counts.enabled - 1} 个来源 · 已暂停 ${report.counts.disabled + 1} 个`,
    );
    await expect(
      row.getByRole("button", { name: "采集", exact: true }),
    ).toBeDisabled();
  } finally {
    if (await row.getByRole("button", { name: "启用", exact: true }).count()) {
      await row.getByRole("button", { name: "启用", exact: true }).click();
      await expect(row.getByText("待验证", { exact: true })).toBeVisible();
    }
  }
});

test("分辨失败、逾期、排队、等待及恢复，自动和手动刷新均只读", async ({
  page,
}) => {
  await page.clock.install({ time: new Date("2026-01-10T04:30:00Z") });
  const checkedAt = "2026-01-10T00:00:00Z";
  const next = "2026-01-10T06:00:00Z";
  let recovered = false,
    unreadable = false;
  const sourceNames = ["暂时限流测试源", "采集逾期测试源", "历史正常测试源"];
  const sources = sourceNames.map((name, i) => ({
    id: i + 1,
    name,
    enabled: 1,
    channel: "全球要闻",
    kind: "media",
    url: "https://example.org/" + i,
    interval_minutes: 15,
  }));
  const methods: string[] = [];
  page.on("request", (r) => {
    if (new URL(r.url()).pathname.startsWith("/api/sources"))
      methods.push(r.method());
  });
  await page.route("**/api/sources", (r) =>
    r.fulfill({ json: { items: sources } }),
  );
  await page.route("**/api/sources/health", (r) => {
    if (unreadable)
      return r.fulfill({ status: 503, json: { detail: "自检记录暂不可读" } });
    const items = sources.map(({ id, name, enabled }) => ({
      id,
      name,
      enabled,
      checked_at: checkedAt,
      last_verified_at: null,
      issue_since: null,
      recovered_at: null,
      reason: "",
      next_probe_at: null,
      probe_state: "none",
      state: "healthy",
    }));
    Object.assign(
      items[0],
      recovered
        ? { recovered_at: "2026-01-10T04:31:00Z" }
        : {
            state: "failed",
            reason: "订阅返回 HTTP 429",
            issue_since: checkedAt,
            next_probe_at: "2026-01-10T05:00:00Z",
            probe_state: "waiting",
          },
    );
    Object.assign(items[1], {
      state: "stale",
      reason: "超过预期采集时间",
      issue_since: checkedAt,
      probe_state: "queued",
    });
    return r.fulfill({
      json: {
        interval_minutes: 360,
        last_checked_at: checkedAt,
        next_check_at: next,
        counts: {
          enabled: 3,
          disabled: 0,
          healthy: recovered ? 2 : 1,
          failed: recovered ? 0 : 1,
          stale: 1,
          pending: 0,
          recovered: recovered ? 1 : 0,
        },
        items,
      },
    });
  });
  await page.goto("/#/sources");
  const missing = page.getByRole("row").filter({ hasText: sourceNames[0] });
  const late = page.getByRole("row").filter({ hasText: sourceNames[1] });
  await expect(page.locator("dl.health")).toContainText("2026/01/10 08:00");
  await expect(page.locator("dl.health")).toContainText("2026/01/10 14:00");
  await expect(missing).toContainText("检查失败");
  await expect(missing).toContainText("来源限流，请等待自动复查（HTTP 429）");
  await expect(missing).toContainText("等待复查 · 2026/01/10 13:00");
  await expect(late).toContainText("验证逾期");
  await expect(late).toContainText("复查已排队");
  recovered = true;
  await page.clock.fastForward(61_000);
  await expect(missing).toContainText("已恢复");
  await expect(missing).toContainText("恢复于 2026/01/10 12:31");
  await expect(
    page.getByText("正常 2（含已恢复 1）", { exact: true }),
  ).toBeVisible();
  unreadable = true;
  await page.getByRole("button", { name: "刷新状态" }).click();
  await expect(
    page.getByRole("status").filter({ hasText: "自检状态读取失败" }),
  ).toContainText("上次读取的结果");
  await expect(missing).toContainText("已恢复");
  unreadable = false;
  await page.getByRole("button", { name: "刷新状态" }).click();
  await expect(page.getByText(/自检状态读取失败/)).toHaveCount(0);
  await expect(missing).toContainText("已恢复");
  expect(new Set(methods)).toEqual(new Set(["GET"]));
});

test("解释订阅的 HTTP 错误，普通拒绝访问和文章元数据错误保留原意", async ({
  page,
}) => {
  const results = [
    [
      "HTTP 403 访客访问限流",
      "来源限制访客访问频率，请等待自动复查（HTTP 403 访客访问限流）",
    ],
    ["HTTP 404", "未找到订阅地址（HTTP 404）"],
    ["HTTP 410", "订阅地址已下线（HTTP 410）"],
    ["HTTP 403", "最近一次采集失败：HTTP 403"],
    [
      "新华网文章元数据 HTTP 404",
      "最近一次采集失败：新华网文章元数据 HTTP 404",
    ],
  ];
  const items = results.map(([error], i) => ({
    id: i + 1,
    name: "状态示例" + i,
    enabled: true,
    channel: "全球要闻",
    kind: "media",
    url: "https://example.org/" + i,
    interval_minutes: 15,
    last_error: error,
  }));
  await page.route("**/api/sources", (route) =>
    route.fulfill({ json: { items } }),
  );
  await page.route("**/api/sources/health", (route) =>
    route.fulfill({
      json: {
        interval_minutes: 360,
        last_checked_at: "2026-12-01T00:00:00Z",
        next_check_at: "2026-12-01T06:00:00Z",
        counts: {
          enabled: 5,
          failed: 5,
          healthy: 0,
          stale: 0,
          pending: 0,
          disabled: 0,
          recovered: 0,
        },
        items: items.map(({ id, last_error }) => ({
          id,
          state: "failed",
          issue_since: null,
          recovered_at: null,
          reason: "最近一次采集失败：" + last_error,
          probe_state: "waiting",
          next_probe_at: "2026-12-01T03:00:00Z",
        })),
      },
    }),
  );
  await page.goto("/#/sources");
  for (const [i, [raw, explanation]] of results.entries()) {
    const row = page.getByRole("row").filter({ hasText: items[i].name });
    await expect(row.getByRole("cell").nth(1)).toContainText(explanation);
    await expect(row.getByRole("cell").nth(1)).toContainText(
      "等待复查 · 2026/12/01 11:00",
    );
    await expect(
      row.getByRole("cell").nth(2).getByText(raw, { exact: true }),
    ).toBeVisible();
  }
});

test("手机首屏自检服务异常时仍可读来源并刷新，过期计划标识等待调度", async ({
  page,
  request,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const actual = await (await request.get("/api/sources/health")).json();
  let failed = true;
  await page.route("**/api/sources/health", (r) =>
    failed
      ? r.fulfill({ status: 503, json: { detail: "暂时无法连接数据库" } })
      : r.fulfill({
          json: {
            ...actual,
            last_checked_at: "2020-05-15T17:00:00Z",
            next_check_at: "2020-05-15T23:00:00Z",
          },
        }),
  );
  await page.goto("/#/sources");
  await expect(
    page.getByRole("status").filter({ hasText: "自检状态读取失败" }),
  ).toBeVisible();
  await expect(
    page.getByRole("table", { name: "来源状态与采集设置" }),
  ).toBeVisible();
  await expect(
    page.getByText("自检状态未读取", { exact: true }).first(),
  ).toBeVisible();
  failed = false;
  await page.getByRole("button", { name: "刷新状态" }).click();
  await expect(page.locator("dl.health")).toContainText(
    "2020/05/16 07:00 · 等待调度",
  );
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    390,
  );
});
