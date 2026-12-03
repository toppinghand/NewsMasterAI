import { expect, test } from "@playwright/test";

test.beforeEach(async ({ request }) => {
  expect((await (await request.get("/api/health")).json()).instance).toBe(
    "playwright-isolated-fixture",
  );
});

test("打开的详情在分析完成后自动显示中文并保留表单，只列最近三项任务", async ({
  page,
}) => {
  let finished = false,
    interrupted = false,
    analysisPosts = 0,
    navigations = 0;
  page.on("request", (request) => {
    if (request.isNavigationRequest()) navigations++;
    if (request.method() === "POST" && request.url().includes("/api/analysis/"))
      analysisPosts++;
  });
  await page.route("**/api/events/1", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: {
        ...(await response.json()),
        revision: 1,
        title: "Original headline",
        summary: "Original summary",
        title_zh: "",
        summary_zh: "",
      },
    });
  });
  await page.route("**/api/analysis-status/1", (route) =>
    route.fulfill({
      json: {
        state: finished ? "complete" : "waiting",
        label: finished ? "AI 分析完成" : "等待 AI 分析",
        detail: "",
        revision: 1,
        analysis_id: finished ? 8 : null,
      },
    }),
  );
  await page.route("**/api/events/1/analysis", (route) => {
    if (finished && !interrupted) {
      interrupted = true;
      return route.fulfill({ status: 503, json: { detail: "暂时不可读" } });
    }
    return route.fulfill({
      json: {
        items: finished
          ? [
              {
                revision: 1,
                tier: 1,
                model: "fixture",
                created_at: "2026-12-02T05:55:46Z",
                provenance: "adapter",
                result: {
                  title_zh: "自动显示的中文标题",
                  summary_zh: "自动显示的中文摘要",
                },
                sources: [],
              },
            ]
          : [],
      },
    });
  });
  await page.route(
    (url) => url.pathname === "/api/analysis/backfills",
    (route) => {
      expect(new URL(route.request().url()).searchParams.get("limit")).toBe(
        "3",
      );
      return route.fulfill({
        json: {
          items: [5, 4, 3].map((id) => ({
            id,
            status: !finished && id === 5 ? "running" : "done",
            total: 1,
            done: finished || id < 5 ? 1 : 0,
            failed: 0,
            spent_usd: 0,
            max_usd: 0.25,
          })),
        },
      });
    },
  );
  await page.goto("/#/event/1");
  await expect(
    page.getByRole("heading", { name: "Original headline" }),
  ).toBeVisible();
  await expect(page.getByText("等待 AI 分析", { exact: true })).toBeVisible();
  await page.getByText("按需分析此事件", { exact: true }).click();
  await expect(page.locator(".batch-row")).toHaveCount(3);
  await expect(page.locator(".batch-row").first()).toContainText(
    "任务 5 · 处理中",
  );
  const limit = page.getByLabel("任务预算上限（美元）");
  await limit.fill("0.17");
  finished = true;
  await expect(
    page.getByRole("heading", { name: "自动显示的中文标题" }),
  ).toBeVisible({ timeout: 15_000 });
  await expect(
    page.getByText("自动显示的中文摘要", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "中文摘要", exact: true }),
  ).toBeVisible();
  await expect(page.locator(".batch-row").first()).toContainText(
    "任务 5 · 已完成",
  );
  await expect(limit).toHaveValue("0.17");
  expect(interrupted).toBe(true);
  expect(analysisPosts).toBe(0);
  expect(navigations).toBe(1);
});

test("最新分析与旧版观点分开展示，日期级证据不补造分钟", async ({ page }) => {
  const evidence = "https://example.org/news/ui-fixture";
  await page.route("**/api/events/1", async (route) => {
    const response = await route.fetch(),
      event = await response.json();
    event.published_at = "2026-11-30T00:00:00+00:00";
    event.published_precision = "day";
    await route.fulfill({ response, json: event });
  });
  await page.route("**/api/events/1/analysis", (route) =>
    route.fulfill({
      json: {
        items: [1, 0].map((revision) => ({
          revision,
          tier: 2,
          model: "isolated-fixture",
          created_at: "2026-12-01T00:00:00Z",
          result: {
            title_zh: revision ? "当前版本测试标题" : "旧版标题",
            summary_zh: "隔离测试摘要",
            claims: [
              {
                kind: "inference",
                text: revision ? "当前推断" : "旧版推断",
                source_ids: [10],
              },
            ],
          },
          sources: [
            { id: 10, url: evidence, name: "测试来源", title: "引用原文" },
          ],
        })),
      },
    }),
  );
  await page.goto("/#/event/1");
  await expect(
    page.getByRole("heading", { name: "当前版本测试标题" }),
  ).toBeVisible();
  await expect(page.getByText("2026-11-30（日期）")).toBeVisible();
  await expect(page.getByText("原文核译", { exact: true })).toHaveCount(0);
  await expect(page.getByText("旧版推断")).toBeHidden();
  await page.getByText("历史版本分析 · 1 份").click();
  await expect(page.getByText("旧版推断")).toBeVisible();
  expect(
    await page
      .getByRole("link", { name: "测试来源" })
      .first()
      .getAttribute("href"),
  ).toBe(evidence);
});

test("真实模型测试必须经单次确认，取消不会请求模型", async ({ page }) => {
  let calls = 0;
  await page.route("**/api/models", async (route) => {
    const res = await route.fetch(),
      cfg = await res.json();
    cfg.key_configured = true;
    cfg.verified_models = ["fixture-only"];
    Object.assign(cfg.tiers[0], {
      model: "fixture-only",
      input_price: 1,
      output_price: 1,
    });
    await route.fulfill({ response: res, json: cfg });
  });
  await page.route("**/api/models/test", (route) => {
    calls++;
    expect(route.request().postDataJSON()).toEqual({ tier: 1 });
    return route.fulfill({
      json: {
        status: "success",
        model: "fixture-only",
        event_id: 1,
        result: { title_zh: "适配器测试", summary_zh: "仅用于浏览器测试" },
      },
    });
  });
  await page.goto("/#/settings");
  await page.getByText("真实模型验收", { exact: true }).click();
  await page.getByRole("button", { name: "准备真实测试" }).click();
  await expect(
    page.getByRole("button", { name: "授权本次付费测试" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "取消", exact: true }).click();
  expect(calls).toBe(0);
  await page.getByRole("button", { name: "准备真实测试" }).click();
  await page.getByRole("button", { name: "授权本次付费测试" }).click();
  await expect(page.getByRole("heading", { name: "适配器测试" })).toBeVisible();
  expect(calls).toBe(1);
});
