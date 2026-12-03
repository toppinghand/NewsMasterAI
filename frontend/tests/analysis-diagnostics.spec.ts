import { expect, test } from "@playwright/test";

test("事件详情标出具体引文，成功后仍能查看旧失败", async ({ page }) => {
  const failure = {
    usage_id: 31,
    reason: "引文无法在来源中定位",
    issue: {
      path: "claims[1].evidence[0]",
      reason: "找不到这段连续原文。",
      source_id: 2859,
      quote: "Different quote",
      source_title: "Source title",
      source_excerpt: "Original excerpt",
    },
  };
  let complete = false;
  await page.route("**/api/analysis-status/1", (route) =>
    route.fulfill({
      json: {
        state: complete ? "complete" : "failed",
        label: complete ? "AI 分析完成" : "AI 分析失败",
        detail: complete
          ? "已生成中文分析"
          : "请求 31 · 引文无法在来源中定位。",
        analysis_id: complete ? 44 : null,
        revision: 1,
        failed_usage_id: complete ? undefined : 31,
        validation_failure: complete ? { ...failure, issue: null } : failure,
      },
    }),
  );
  await page.goto("/#/event/1");
  await expect(page.getByText(/第 2 条说法 · 第 1 条引用/)).toBeVisible();
  for (const value of [
    "claims[1].evidence[0]",
    "Different quote",
    "Original excerpt",
    "Source title",
    "引用的来源编号 2859",
  ])
    await expect(page.getByText(value, { exact: true })).toBeVisible();
  complete = true;
  await expect(page.getByText("AI 分析完成", { exact: true })).toBeVisible({
    timeout: 12000,
  });
  const legacy = page.getByText("旧记录仅保留失败类别，未记录具体字段或引文。");
  await expect(legacy).toBeHidden();
  await page.getByText("上次校验失败 · 请求 31 · 引文无法在来源中定位").click();
  await expect(legacy).toBeVisible();
});
