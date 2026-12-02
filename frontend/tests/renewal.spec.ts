import {
  test,
  expect,
  type APIRequestContext,
  type Page,
} from "@playwright/test";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";

const base = "http://127.0.0.1:18765",
  confirmPath = "/api/budget/renewal/confirm";
const expired = {
  cycle_start: "2023-01-31",
  cycle_end: "2023-02-28",
  limit_usd: 76,
  regular_usd: 49,
  reserve_usd: 22,
  buffer_usd: 5,
  external_spent_usd: 0,
  manual_remaining_usd: null,
};
async function headers(request: APIRequestContext) {
  const health = await (await request.get("/api/health")).json();
  expect(health.instance).toBe("playwright-isolated-fixture");
  const response = await request.get("/api/connections/session", {
    headers: { Origin: base },
  });
  expect(response.ok()).toBe(true);
  return {
    Origin: base,
    "X-NewsMaster-Token": (await response.json()).token as string,
  };
}
async function seed(request: APIRequestContext, withKey = true) {
  const auth = await headers(request);
  const key = withKey
    ? await request.put("/api/connections/openai", {
        headers: auth,
        data: {
          base_url: "https://api.openai.com/v1",
          key: "fixture-renewal-local-only",
        },
      })
    : await request.delete("/api/connections/openai", { headers: auth });
  expect(key.ok()).toBe(true);
  expect(
    (await request.put("/api/budget", { headers: auth, data: expired })).ok(),
  ).toBe(true);
  return auth;
}
async function capture(page: Page, name: string) {
  const out = process.env.NEWSMASTER_RENEWAL_EVIDENCE;
  if (!out) return;
  await mkdir(out, { recursive: true });
  const panel = page.getByRole("region", { name: "预算续期" });
  for (const [width, height] of [
    [1440, 1000],
    [390, 850],
  ]) {
    await page.setViewportSize({ width, height });
    await expect(panel).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBe(width);
    await panel.screenshot({
      path: join(out, name + "-" + width + ".png"),
      animations: "disabled",
    });
  }
  await page.setViewportSize({ width: 1280, height: 850 });
}
test.afterEach(async ({ request }) => {
  const auth = await headers(request);
  expect(
    (await request.delete("/api/connections/openai", { headers: auth })).ok(),
  ).toBe(true);
});

test("按上期额度一键续期，已编辑的旧表单随新账期重置，重复点击只提交一次", async ({
  page,
  request,
}) => {
  await seed(request);
  const draft = await (await request.get("/api/budget/renewal")).json();
  expect(draft.due).toBe(true);
  await page.goto("/#/budget");
  const panel = page.getByRole("region", { name: "预算续期" });
  await expect(
    panel.getByRole("heading", { name: "本期到账待确认" }),
  ).toBeVisible();
  await expect(panel.getByLabel("本期实际到账（美元）")).toHaveValue("76");
  await expect(panel.getByText(/金额已按上期额度预填/)).toBeVisible();
  await expect(panel.getByText(/\$49\.00.*\$22\.00.*\$5\.00/)).toBeVisible();
  await capture(page, "due");
  await page.getByText("编辑订阅周期与预算", { exact: true }).click();
  await page.getByLabel("周期额度", { exact: true }).fill("999");
  let posts = 0;
  page.on("request", (r) => {
    if (new URL(r.url()).pathname === confirmPath) {
      posts++;
      expect(r.postDataJSON()).toEqual({ token: draft.token, grant_usd: 76 });
    }
  });
  const finish = page.waitForResponse((r) => r.url().endsWith(confirmPath));
  await panel
    .getByRole("button", { name: "确认到账并启用本期预算" })
    .evaluate((button: HTMLButtonElement) => {
      button.click();
      button.click();
    });
  expect((await finish).ok()).toBe(true);
  await expect(
    panel.getByRole("heading", { name: "下期预算预览" }),
  ).toBeVisible();
  await expect(
    panel.getByText(/按当前账期.*\$76\.00.*\$49\.00.*\$22\.00/),
  ).toBeVisible();
  await expect(
    panel.getByRole("button", { name: "确认到账并启用本期预算" }),
  ).toHaveCount(0);
  const manual = page
    .locator("details")
    .filter({ has: page.getByText("编辑订阅周期与预算", { exact: true }) });
  await expect(manual).not.toHaveAttribute("open", "");
  await manual.locator("summary").click();
  await expect(page.getByLabel("周期开始（含）")).toHaveValue(draft.start);
  await expect(page.getByLabel("周期额度", { exact: true })).toHaveValue("76");
  const ledger = await (await request.get("/api/budget")).json();
  expect(ledger.settings).toMatchObject({
    cycle_start: draft.start,
    cycle_end: draft.end,
    limit_usd: 76,
    manual_remaining_usd: 76,
    regular_usd: 49,
    reserve_usd: 22,
    buffer_usd: 5,
  });
  expect(ledger.usage).toHaveLength(0);
  expect(posts).toBe(1);
  expect((await (await request.get("/api/models")).json()).enabled).toBe(false);
  await page.reload();
  await expect(
    panel.getByRole("heading", { name: "下期预算预览" }),
  ).toBeVisible();
  await capture(page, "upcoming");
});

test("折算到账和已用余额可核对，零到账等待、低于安全缓冲的到账全部保留", async ({
  page,
  request,
}) => {
  await seed(request);
  await page.goto("/#/budget");
  const panel = page.getByRole("region", { name: "预算续期" }),
    grant = panel.getByLabel("本期实际到账（美元）"),
    confirm = panel.getByRole("button", { name: "确认到账并启用本期预算" });
  await grant.fill("0");
  await expect(confirm).toBeDisabled();
  await expect(panel.getByText(/尚未到账可保留草稿/)).toBeVisible();
  await grant.fill("3.495");
  await expect(confirm).toBeDisabled();
  await grant.fill("1000000.01");
  await expect(confirm).toBeDisabled();
  await grant.fill("22.15");
  await panel.getByRole("checkbox").check();
  const remaining = panel.getByLabel("实际剩余余额（美元）", { exact: true });
  await remaining.fill("23");
  await expect(confirm).toBeDisabled();
  await remaining.fill("12.01");
  await expect(confirm).toBeEnabled();
  await capture(page, "partial-remaining");
  await grant.fill("3.49");
  await remaining.fill("0");
  await expect(panel.getByText(/本期到账不足.*将全部保留/)).toBeVisible();
  const finish = page.waitForResponse((r) => r.url().endsWith(confirmPath));
  await confirm.click();
  const response = await finish;
  expect(response.ok()).toBe(true);
  expect(response.request().postDataJSON()).toMatchObject({
    grant_usd: 3.49,
    remaining_usd: 0,
  });
  const data = await response.json();
  expect(data.settings).toMatchObject({
    limit_usd: 3.49,
    regular_usd: 0,
    reserve_usd: 0,
    buffer_usd: 5,
    manual_remaining_usd: 0,
  });
  expect(data.available_usd).toBe(0);
  expect(data.daily_usd).toBe(0);
});

test("凭据缺失与旧草稿冲突显示可恢复错误，重新核对后才会提交", async ({
  page,
  request,
}) => {
  const auth = await seed(request, false);
  await page.goto("/#/budget");
  const panel = page.getByRole("region", { name: "预算续期" }),
    confirm = panel.getByRole("button", { name: "确认到账并启用本期预算" });
  const noKey = page.waitForResponse((r) => r.url().endsWith(confirmPath));
  const refreshed = page.waitForResponse((r) =>
    r.url().endsWith("/api/budget/renewal"),
  );
  await confirm.click();
  expect((await noKey).status()).toBe(409);
  await refreshed;
  await expect(panel.getByRole("alert")).toContainText("配置");
  await expect(panel.getByRole("link", { name: "前往系统设置" })).toBeVisible();
  expect(
    (
      await request.put("/api/connections/openai", {
        headers: auth,
        data: {
          base_url: "https://api.openai.com/v1",
          key: "fixture-renewal-retry-only",
        },
      })
    ).ok(),
  ).toBe(true);
  await panel.getByLabel("本期实际到账（美元）").fill("81");
  const stale = page.waitForResponse((r) => r.url().endsWith(confirmPath));
  await confirm.click();
  expect((await stale).status()).toBe(409);
  await expect(panel.getByRole("alert")).toContainText("草稿已变更");
  expect(
    (await (await request.get("/api/budget")).json()).settings.cycle_start,
  ).toBe(expired.cycle_start);
  await expect(panel.getByLabel("本期实际到账（美元）")).toHaveValue("76");
  await panel.getByLabel("本期实际到账（美元）").fill("81");
  await panel.getByRole("checkbox").check();
  await panel.getByLabel("实际剩余余额（美元）", { exact: true }).fill("70");
  await confirm.click();
  await expect(
    panel.getByRole("heading", { name: "下期预算预览" }),
  ).toBeVisible();
  expect(
    (await (await request.get("/api/budget")).json()).settings,
  ).toMatchObject({ limit_usd: 81, manual_remaining_usd: 70 });
});

test("旧标签中的手工预算修改不能覆盖另一标签确认的新账期", async ({
  page,
  request,
}) => {
  const auth = await seed(request);
  await page.goto("/#/budget");
  await page.getByText("编辑订阅周期与预算", { exact: true }).click();
  await page.getByLabel("其他应用已用").fill("4");
  const draft = await (await request.get("/api/budget/renewal")).json();
  expect(
    (
      await request.post(confirmPath, {
        headers: auth,
        data: { token: draft.token, grant_usd: 76 },
      })
    ).ok(),
  ).toBe(true);
  const result = page.waitForResponse(
    (r) => r.url().endsWith("/api/budget") && r.request().method() === "PUT",
  );
  await page.getByRole("button", { name: "保存预算" }).click();
  const conflict = await result;
  expect(conflict.status()).toBe(409);
  expect(conflict.request().postDataJSON().expected_cycle).toEqual({
    start: expired.cycle_start,
    end: expired.cycle_end,
  });
  await expect(page.getByRole("alert")).toContainText("当前账期已变更");
  await page.getByRole("button", { name: "刷新", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "下期预算预览" }),
  ).toBeVisible();
  const final = await (await request.get("/api/budget")).json();
  expect(final.settings.external_spent_usd).toBe(0);
});

test("已提交但浏览器未收到确认回执时，重新读取账期并阻止重复确认", async ({
  page,
  request,
}) => {
  await seed(request);
  await page.goto("/#/budget");
  const panel = page.getByRole("region", { name: "预算续期" });
  let forwarded = 0;
  await page.route("**/api/budget/renewal/confirm", async (route) => {
    const accepted = await route.fetch();
    expect(accepted.ok()).toBe(true);
    forwarded++;
    await route.abort("failed");
  });
  await panel.getByRole("button", { name: "确认到账并启用本期预算" }).click();
  await expect(panel.getByRole("alert")).toContainText("请先核对当前账期");
  await expect(
    panel.getByRole("heading", { name: "下期预算预览" }),
  ).toBeVisible();
  await expect(
    panel.getByRole("button", { name: "确认到账并启用本期预算" }),
  ).toHaveCount(0);
  expect(forwarded).toBe(1);
  expect(
    (await (await request.get("/api/budget")).json()).settings
      .manual_remaining_usd,
  ).toBe(76);
});

test("北京时间跨午夜和后台返回会刷新草稿，不发起续期确认", async ({ page }) => {
  let due = false,
    reads = 0,
    writes = 0;
  page.on("request", (r) => {
    if (r.url().endsWith(confirmPath)) writes++;
  });
  await page.clock.install({ time: new Date("2026-06-01T15:00:00Z") });
  await page.clock.pauseAt(new Date("2026-06-01T15:59:59Z"));
  await page.route("**/api/budget/renewal", (r) => {
    reads++;
    return r.fulfill({
      json: {
        due,
        start: "2026-06-02",
        end: "2026-07-02",
        previous_limit_usd: 76,
        regular_usd: 49,
        reserve_usd: 22,
        buffer_usd: 5,
        anchor_day: 2,
        skipped_cycles: 0,
        token: "clock-" + String(due),
      },
    });
  });
  await page.goto("/#/budget");
  const panel = page.getByRole("region", { name: "预算续期" });
  await expect(
    panel.getByRole("heading", { name: "下期预算预览" }),
  ).toBeVisible();
  due = true;
  await page.clock.fastForward(1500);
  await expect(
    panel.getByRole("heading", { name: "本期到账待确认" }),
  ).toBeVisible();
  due = false;
  await page.evaluate(() =>
    document.dispatchEvent(new Event("visibilitychange")),
  );
  await expect(
    panel.getByRole("heading", { name: "下期预算预览" }),
  ).toBeVisible();
  expect(reads).toBeGreaterThanOrEqual(3);
  expect(writes).toBe(0);
});
