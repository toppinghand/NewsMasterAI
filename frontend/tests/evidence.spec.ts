import { expect, test } from "@playwright/test";

test.beforeEach(async ({ request }) => {
  expect((await (await request.get("/api/health")).json()).instance).toBe(
    "playwright-isolated-fixture",
  );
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
