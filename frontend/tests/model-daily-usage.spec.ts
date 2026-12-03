import { expect, test } from "@playwright/test";

test("当天实际调用次数按级显示，三级简报独立计数，刷新失败与跨日不把未知当零", async ({
  page,
  request,
}) => {
  expect((await (await request.get("/api/health")).json()).instance).toBe(
    "playwright-isolated-fixture",
  );
  const cfg = await (await request.get("/api/models")).json();
  expect(cfg.daily_usage.tiers.map((t: { used: number }) => t.used)).toEqual([
    0, 0, 0,
  ]);
  await page.clock.install({ time: new Date("2026-12-03T15:59:40Z") });
  let mode: "old-api" | "ok" | "failed" = "old-api";
  let day = "2026-12-03";
  const writes: string[] = [];
  page.on("request", (r) => {
    if (new URL(r.url()).pathname.startsWith("/api/") && r.method() !== "GET")
      writes.push(r.method());
  });
  await page.route("**/api/models", (r) => {
    if (mode === "failed")
      return r.fulfill({ status: 503, json: { detail: "模型账本暂不可读" } });
    const limits = [450, 50, 8];
    return r.fulfill({
      json: {
        ...cfg,
        tiers: cfg.tiers.map((t: { tier: number }) => ({
          ...t,
          daily_limit: limits[t.tier - 1],
        })),
        daily_usage:
          mode === "old-api"
            ? undefined
            : {
                date: day,
                tiers: [
                  { tier: 1, used: day === "2026-12-03" ? 450 : 0, limit: 450 },
                  { tier: 2, used: 0, limit: 50 },
                  { tier: 3, used: 5, limit: 8, digest: { used: 2, limit: 2 } },
                ],
              },
      },
    });
  });
  await page.goto("/#/settings");
  await page.getByText("手动配置与价格核对", { exact: true }).click();
  const limit = page
    .getByRole("spinbutton", { name: "每日调用上限", exact: true })
    .first();
  await expect(limit).toHaveAccessibleDescription("今日调用次数尚未读取");
  mode = "ok";
  await page.evaluate(() =>
    document.dispatchEvent(new Event("visibilitychange")),
  );
  await expect(limit).toHaveAccessibleDescription(
    "今日已登记 450 / 450 次（已达上限）",
  );
  await expect(page.locator("#daily-usage-2")).toHaveText(
    "今日已登记 0 / 50 次",
  );
  await expect(page.locator("#daily-usage-3")).toContainText(
    "今日非简报 5 / 8 次",
  );
  await expect(page.locator("#daily-usage-3")).toContainText(
    "简报单独计数 2 / 2 次（已达上限）",
  );
  await limit.fill("500");
  await expect(limit).toHaveAccessibleDescription(
    "今日已登记 450 / 450 次（已达上限）",
  );
  mode = "failed";
  await page.clock.fastForward(21000);
  await expect(limit).toHaveAccessibleDescription("今日调用次数尚未读取");
  await expect(page.getByText(/模型状态刷新失败/)).toBeVisible();
  mode = "ok";
  day = "2026-12-04";
  await page.clock.fastForward(31000);
  await expect(limit).toHaveAccessibleDescription("今日已登记 0 / 450 次");
  await expect(limit).toHaveValue("500");
  expect(writes).toEqual([]);
});
