import { test, expect } from "@playwright/test";

test("同一事件两个追踪版本保留各自标题、时间、来源及时间线链接", async ({
  page,
  request,
}) => {
  const health = await (await request.get("/api/health")).json();
  expect(health.instance).toBe("playwright-isolated-fixture");
  const rule = await (
    await request.post("/api/tracking", {
      data: { name: "版本视图测试", keywords: ["界面测试"] },
    })
  ).json();
  const path = "/api/tracking/" + rule.id + "/events";
  // Read the actual server contract, then supply two revision snapshots to exercise the browser's reconciliation.
  const snapshot = (await (await request.get(path)).json()).items[0];
  expect(snapshot.source_name).toBeTruthy();
  const rows = [
    {
      ...snapshot,
      matched_revision: 2,
      matched_at: "2026-12-01T05:30:00Z",
      title: "修订标题",
      summary: "版本 2 摘要",
      source_name: "后续报道",
    },
    {
      ...snapshot,
      matched_revision: 1,
      matched_at: "2026-12-01T03:20:00Z",
      title: "初版标题",
      summary: "版本 1 摘要",
      source_name: "首发来源",
    },
  ];
  const errors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") errors.push(msg.text());
  });
  try {
    await page.route("**" + path, (route) =>
      route.fulfill({ json: { items: rows } }),
    );
    await page.goto("/#/tracking");
    await page.getByRole("button", { name: "查看进展" }).click();
    const versions = page.locator(".event-list article");
    await expect(versions).toHaveCount(2);
    await expect(versions.nth(0)).toContainText("进展版本 2");
    await expect(versions.nth(0)).toContainText("修订标题");
    await expect(versions.nth(0)).toContainText("13:30");
    await expect(versions.nth(0)).toContainText("后续报道");
    await expect(versions.nth(1)).toContainText("进展版本 1");
    await expect(versions.nth(1)).toContainText("初版标题");
    await expect(versions.nth(1)).toContainText("11:20");
    await expect(versions.nth(1)).toContainText("首发来源");
    await expect(
      versions.nth(1).getByRole("link", { name: "初版标题" }),
    ).toHaveAttribute("href", "#/event/" + snapshot.id + "?tab=timeline");
    expect(errors).toEqual([]);
  } finally {
    await request.delete("/api/tracking/" + rule.id);
  }
});
