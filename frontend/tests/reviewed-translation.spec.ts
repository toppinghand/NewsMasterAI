import { expect, test } from "@playwright/test";

test("原文核译进入列表与详情，同时保留原标题、核译来源以及模型失败记录", async ({
  page,
  request,
}) => {
  expect((await (await request.get("/api/health")).json()).instance).toBe(
    "playwright-isolated-fixture",
  );
  const base = await (await request.get("/api/events/1")).json();
  const original = "Original report about a local event";
  const originalSummary = "Original summary from the publisher.";
  const title = "原文核译示例标题";
  const summary = "已依照原始报道核对的中文摘要。";
  const link = "https://example.org/reviewed-article";
  let reviewed = false;
  const data = () => ({
    ...base,
    title: original,
    summary: originalSummary,
    ...(reviewed
      ? {
          title_zh: title,
          summary_zh: summary,
          translation_source: "reviewed_source",
          translation_label: "原文核译",
          translation_article_id: 17,
          translation_source_url: link,
        }
      : { title_zh: "", summary_zh: "" }),
  });
  const expenses: string[] = [];
  page.on("request", (r) => {
    if (
      r.method() !== "GET" &&
      /^\/api\/(analysis\/|models\/|notifications)/.test(
        new URL(r.url()).pathname,
      )
    )
      expenses.push(r.url());
  });
  await page.clock.install();
  await page.route("**/api/events/1", (r) => r.fulfill({ json: data() }));
  await page.route("**/api/events/1/analysis", (r) =>
    r.fulfill({ json: { items: [] } }),
  );
  await page.route("**/api/analysis-status/1", (r) =>
    r.fulfill({
      json: {
        state: "failed",
        label: "AI 分析失败",
        detail: "模型返回的引用无效。",
        revision: base.revision,
        analysis_id: null,
      },
    }),
  );
  await page.route(
    (url) => url.pathname === "/api/events",
    (r) => r.fulfill({ json: { items: [data()], total: 1 } }),
  );
  await page.goto("/#/event/1");
  await expect(
    page.getByRole("heading", { name: original, exact: true }),
  ).toBeVisible();
  await expect(page.getByText("AI 分析失败", { exact: true })).toBeVisible();
  await expect(page.getByText("原文核译", { exact: true })).toHaveCount(0);
  reviewed = true;
  await page.clock.fastForward(61000);
  await expect(
    page.getByRole("heading", { name: title, exact: true }),
  ).toBeVisible();
  await expect(page.locator(".original")).toHaveText(original);
  const badge = page.getByRole("link", { name: "原文核译", exact: true });
  await expect(badge).toHaveAttribute("href", link);
  await expect(page.getByText(summary, { exact: true })).toBeVisible();
  await expect(page.getByText("AI 分析失败", { exact: true })).toBeVisible();
  await expect(
    page.getByText("模型返回的引用无效。", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText("AI 分析完成", { exact: true })).toHaveCount(0);
  await expect(
    page.getByRole("link", { name: "查看模型请求记录" }),
  ).toHaveAttribute("href", "#/budget");
  await page.goto("/#/events");
  await expect(
    page.getByRole("link", { name: title, exact: true }),
  ).toBeVisible();
  await expect(page.getByText(summary, { exact: true })).toBeVisible();
  await page.getByRole("link", { name: title, exact: true }).click();
  await expect(badge).toBeVisible();
  expect(expenses).toEqual([]);
});
