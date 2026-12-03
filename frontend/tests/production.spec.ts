import { test, expect } from "@playwright/test";

test("长期观察区分未观测与零值，逐模型显示对应窗口的调用数量", async ({
  page,
}) => {
  await page.route("**/api/observations?*", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    const longer =
      new URL(route.request().url()).searchParams.get("hours") === "72";
    await route.fulfill({
      response,
      json: {
        ...data,
        summary: {
          ...data.summary,
          model_calls: longer
            ? { "fixture-model-A": 2, "fixture-model-B": 1 }
            : {},
          cost_usd: 0.0042,
          held_usd: 0,
          budget_holds: null,
          notification_device_confirmed: 0,
          notification_uncertain: 1,
        },
      },
    });
  });
  await page.goto("/#/ops");
  await page.getByText("查看观测指标", { exact: true }).click();
  const row = (name: string) =>
    page
      .locator("dl.kv > div")
      .filter({ has: page.getByText(name, { exact: true }) });
  await expect(row("本机已结算费用估算（美元）")).toContainText("0.0042");
  await expect(row("已预留、待核对费用（美元）").locator("dd")).toHaveText("0");
  await expect(row("预算暂停次数").locator("dd")).toHaveText("尚无观测");
  await expect(row("用户已确认手机收件").locator("dd")).toHaveText("0");
  await expect(row("送达状态不明").locator("dd")).toHaveText("1");
  await expect(page.getByText("本窗口暂无模型调用记录。")).toBeVisible();
  await page.getByLabel("观察窗口").selectOption("72");
  await expect(row("fixture-model-A")).toBeAttached();
  if (!(await row("fixture-model-A").isVisible()))
    await page.getByText("查看观测指标", { exact: true }).click();
  await expect(row("fixture-model-A").locator("dd")).toHaveText("2 次");
  await expect(row("fixture-model-B").locator("dd")).toHaveText("1 次");
});

test.beforeEach(async ({ request }) => {
  expect((await (await request.get("/api/health")).json()).instance).toBe(
    "playwright-isolated-fixture",
  );
});

test("第三方私有连接需确认，能更换和删除，重载不回显密钥", async ({
  page,
  request,
}) => {
  const synthetic = "ui-fixture-local-input-1";
  await page.goto("/#/settings");
  const password = page.getByLabel("API Key", { exact: true });
  await expect(password).toHaveAttribute("type", "password");
  await page.getByLabel("API 服务地址").fill("https://example.org/v1");
  await password.fill(synthetic);
  const approval = page.getByLabel(/我授权将本次输入的凭据/);
  await expect(approval).not.toBeChecked();
  await page.getByRole("button", { name: "保存密钥" }).click();
  await expect(approval).not.toBeChecked();
  expect(
    (await (await request.get("/api/connections")).json()).openai.configured,
  ).toBeFalsy();
  await approval.check();
  const save = page.waitForRequest(
    (r) => r.url().endsWith("/api/connections/openai") && r.method() === "PUT",
  );
  await page.getByRole("button", { name: "保存密钥" }).click();
  expect(Boolean((await save).headers()["x-newsmaster-token"])).toBeTruthy();
  await expect(page.getByText("凭据已配置", { exact: true })).toBeVisible();
  await page.reload();
  await expect(password).toHaveValue("");
  const cfg = (await (await request.get("/api/connections")).json()).openai;
  expect(cfg.masked).toBe("••••••••");
  expect(JSON.stringify(cfg)).not.toContain(synthetic);
  expect(
    await page.evaluate(() =>
      JSON.stringify([localStorage, sessionStorage, document.cookie]),
    ),
  ).not.toContain(synthetic);
  await password.fill("ui-fixture-local-input-2");
  await approval.check();
  await page.getByRole("button", { name: "更换密钥" }).click();
  await expect(password).toHaveValue("");
  await page.getByRole("button", { name: "删除密钥", exact: true }).click();
  await page.getByRole("button", { name: "确认删除密钥" }).click();
  await expect(page.getByText("尚未配置凭据", { exact: true })).toBeVisible();
  expect((await (await request.get("/api/models")).json()).enabled).toBe(false);
});

test("Bark 自动关闭时可独立测试，确认发送与手机回执分别操作", async ({
  page,
}) => {
  const synthetic = "fixture-device-unique";
  const sentAt = new Date().toISOString();
  let sent = 0,
    confirmed = 0;
  await page.route("**/api/notifications", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    await route.fulfill({
      response,
      json: {
        ...data,
        items: sent
          ? [
              {
                id: 61,
                title: "模拟单条投递",
                body: "界面回归",
                status: "sent",
                priority: "A",
                attempts: 1,
                created_at: sentAt,
                sent_at: sentAt,
                device_confirmed_at: confirmed ? sentAt : null,
              },
            ]
          : [],
      },
    });
  });
  await page.route("**/api/notifications/test", (route) => {
    sent++;
    return route.fulfill({ json: { status: "sent" } });
  });
  await page.route("**/api/notifications/61/confirm-receipt", (route) => {
    confirmed++;
    return route.fulfill({ json: { id: 61, device_confirmed_at: sentAt } });
  });
  await page.goto("/#/notifications");
  await expect(page.getByRole("button", { name: "测试推送" })).toBeDisabled();
  await page
    .getByLabel("设备 Key 或完整推送地址")
    .fill("https://api.day.app/" + synthetic);
  await page.getByRole("button", { name: "保存密钥" }).click();
  await expect(page.getByText("自动推送已关闭", { exact: true })).toBeVisible();
  const button = page.getByRole("button", { name: "测试推送" });
  await expect(button).toBeEnabled();
  await button.click();
  expect(sent).toBe(0);
  await page.getByRole("button", { name: "取消", exact: true }).click();
  expect(sent).toBe(0);
  await button.click();
  await page.getByRole("button", { name: "发送测试", exact: true }).click();
  await expect(
    page.locator("article").filter({ hasText: "模拟单条投递" }),
  ).toContainText("Bark 已接收");
  expect(sent).toBe(1);
  expect(confirmed).toBe(0);
  await page.getByRole("button", { name: "我已在 iPhone 收到" }).click();
  await expect(page.getByText(/用户已在手机确认/)).toBeVisible();
  expect(confirmed).toBe(1);
  await page.getByRole("button", { name: "删除密钥", exact: true }).click();
  await page.getByRole("button", { name: "确认删除密钥" }).click();
  await expect(button).toBeDisabled();
});

test("向导步骤与暂停跨刷新持久保留，完成向导不会打开自动分析", async ({
  page,
  request,
}) => {
  let outbound = 0;
  page.on("request", (r) => {
    if (
      r.method() === "POST" &&
      /\/(models|notifications)\/test$/.test(r.url())
    )
      outbound++;
  });
  await page.goto("/#/onboarding");
  await page.locator(".setup-index button").nth(3).click();
  await expect(page.locator(".setup-progress small")).toHaveText(
    "第 4 步 / 10",
  );
  await page.getByRole("button", { name: "保存并稍后继续" }).click();
  await expect(page).not.toHaveURL(/onboarding/);
  expect((await (await request.get("/api/onboarding")).json()).dismissed).toBe(
    true,
  );
  await page.goto("/#/onboarding");
  await page.reload();
  await expect(page.locator(".setup-progress small")).toHaveText(
    "第 4 步 / 10",
  );
  await page.setViewportSize({ width: 390, height: 850 });
  await page.getByLabel("前往步骤").selectOption("8");
  await expect(page.getByText(/每个预算周期的真实验收累计上限/)).toBeVisible();
  await page.getByRole("button", { name: "下一步" }).click();
  await expect(page.getByText("近期账本尚无单次付费验收记录。")).toBeVisible();
  await page.getByRole("button", { name: "下一步" }).click();
  await expect(
    page.getByRole("button", { name: "确认启用自动分析" }),
  ).toBeDisabled();
  await page.getByRole("button", { name: "完成向导" }).click();
  await expect(page).not.toHaveURL(/onboarding/);
  expect((await (await request.get("/api/onboarding")).json()).completed).toBe(
    true,
  );
  expect((await (await request.get("/api/models")).json()).enabled).toBe(false);
  expect(outbound).toBe(0);
});

test("手动付费重试展示原失败原因和两笔费用，每次预览都要单独确认", async ({
  page,
}) => {
  let retryId = 883;
  let submitted = 0;
  await page.route("**/api/analysis/backfills/preview", (r) =>
    r.fulfill({
      json: {
        count: 1,
        model: "fixture",
        estimated_input_tokens: 120,
        estimated_output_tokens: 1000,
        min_usd: 0.002,
        max_estimated_usd: 0.022,
        max_usd: 0.25,
        preview_token: "preview-" + retryId,
        paid_retry: {
          event_id: 98,
          revision: 3,
          reason: "未知或无效来源",
          usage_id: retryId,
          charged_usd: 0.009432,
        },
      },
    }),
  );
  await page.route("**/api/analysis/backfills", (r) => {
    if (r.request().method() === "POST") {
      expect(r.request().postDataJSON()).toMatchObject({
        confirmed_retry_usage_id: retryId,
        preview_token: "preview-" + retryId,
        notify: false,
      });
      submitted++;
    }
    return r.fulfill({ json: { items: [] } });
  });
  await page.goto("/#/settings");
  await page.getByText("历史新闻补分析", { exact: true }).click();
  await page.getByLabel("历史范围").selectOption("manual");
  await page.getByLabel("事件编号").fill("98");
  const preview = page.getByRole("button", { name: "预览数量与费用" });
  const confirm = page.getByLabel(/我已核对上次费用/);
  const submit = page.getByRole("button", { name: "确认付费并重试一次" });
  await preview.click();
  await expect(page.getByText(/未知或无效来源.*0\.009432/)).toBeVisible();
  await expect(submit).toBeDisabled();
  await confirm.check();
  ++retryId;
  await preview.click();
  await expect(page.getByText(/请求 884/)).toBeVisible();
  await expect(confirm).not.toBeChecked();
  expect(submitted).toBe(0);
  await confirm.check();
  await submit.click();
  await expect(submit).toHaveCount(0);
  expect(submitted).toBe(1);
});

test("历史任务先预览，变更上限撤销预览，获授权后可暂停恢复取消", async ({
  page,
}) => {
  let created = 0,
    status = "running",
    previews = 0;
  await page.route("**/api/analysis/backfills/preview", async (route) => {
    previews++;
    const body = route.request().postDataJSON();
    expect(body.notify).toBe(false);
    await route.fulfill({
      json: {
        count: 2,
        model: "fixture-model",
        estimated_input_tokens: 33,
        estimated_output_tokens: 11,
        min_usd: 0.001,
        max_estimated_usd: 0.005,
        max_usd: body.max_usd,
        preview_token: "fixture-preview-" + previews,
      },
    });
  });
  await page.route("**/api/analysis/backfills", async (route) => {
    if (route.request().method() === "POST") {
      created++;
      expect(route.request().postDataJSON().preview_token).toBe(
        "fixture-preview-2",
      );
    }
    await route.fulfill({
      json: {
        items: created
          ? [
              {
                id: 43,
                status,
                total: 2,
                done: 0,
                failed: 0,
                spent_usd: 0,
                max_usd: 0.12,
                notify: false,
              },
            ]
          : [],
      },
    });
  });
  await page.route("**/api/analysis/backfills/43/*", (route) => {
    const action = route.request().url().split("/").pop();
    status =
      action === "resume"
        ? "running"
        : action === "cancel"
          ? "cancelled"
          : "paused";
    return route.fulfill({ json: { ok: true } });
  });
  await page.goto("/#/settings");
  await page.getByText("历史新闻补分析", { exact: true }).click();
  const preview = page.getByRole("button", { name: "预览数量与费用" });
  const approve = page.getByRole("button", { name: "授权此批次付费分析" });
  await preview.click();
  await expect(approve).toBeVisible();
  expect(created).toBe(0);
  await page.getByLabel("任务预算上限（美元）").fill(".12");
  await expect(approve).toHaveCount(0);
  await preview.click();
  await approve.click();
  await expect(page.getByText("任务 43 · 处理中")).toBeVisible();
  await page.getByRole("button", { name: "暂停", exact: true }).click();
  await expect(page.getByText("任务 43 · 已暂停")).toBeVisible();
  await page.getByRole("button", { name: "恢复已授权任务" }).click();
  await expect(page.getByText("任务 43 · 处理中")).toBeVisible();
  await page.getByRole("button", { name: "取消任务" }).click();
  await expect(page.getByText("任务 43 · 已取消")).toBeVisible();
  expect(created).toBe(1);
});

test("零账本保留空态，有账本时按北京时间补齐日期并显示模型费用占比", async ({
  page,
}) => {
  await page.goto("/#/budget");
  await expect(page.locator(".empty-chart")).toBeVisible();
  await expect(page.locator(".cost-bars")).toHaveCount(0);
  await page.route("**/api/budget", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    await route.fulfill({
      response,
      json: {
        ...data,
        settings: {
          ...data.settings,
          cycle_start: "2025-06-01",
          cycle_end: "2025-06-05",
        },
        spent_usd: 0.4,
        by_model: [{ model: "fixture-x", calls: 2, cost_usd: 0.4 }],
        daily_series: [
          { day: "2025-06-01", cost_usd: 0.1, calls: 1 },
          { day: "2025-06-04", cost_usd: 0.3, calls: 1 },
        ],
        cycles: [
          {
            cycle_start: "2025-06-01",
            cycle_end: "2025-06-05",
            limit_usd: 10,
            calls: 2,
            cost_usd: 0.4,
          },
        ],
      },
    });
  });
  await page.reload();
  await expect(page.locator(".cost-bars > div")).toHaveCount(4);
  await expect(page.locator(".cost-bars > div").nth(1)).toHaveAttribute(
    "title",
    /2025-06-02.*0 次/,
  );
  await expect(
    page.getByRole("progressbar", { name: "fixture-x费用占比" }),
  ).toHaveAttribute("value", "0.4");
  await page.getByText("历史账期与预算预警", { exact: true }).click();
  await expect(page.getByText(/2 次请求 · 入账/)).toBeVisible();
});

test("推荐模式由用户切换并单独应用，保存参数和自动分析授权各自独立", async ({
  page,
}) => {
  let applied = "",
    enabled = false;
  await page.route("**/api/models/recommendations?*", (route) => {
    const mode = new URL(route.request().url()).searchParams.get("mode");
    return route.fulfill({
      json: {
        mode,
        tiers: [],
        notes: ["界面回归方案 " + mode],
        catalog_version: "2026-12-02",
        price_url: "https://example.org/rates",
        available: true,
        capabilities: {},
      },
    });
  });
  await page.route("**/api/models/recommendations/apply", (route) => {
    applied = route.request().postDataJSON().mode;
    return route.fulfill({ json: {} });
  });
  await page.route("**/api/models", async (route) => {
    if (route.request().method() === "PUT") {
      enabled = route.request().postDataJSON().enabled;
      await route.fulfill({ json: {} });
    } else await route.continue();
  });
  await page.goto("/#/settings");
  await page.getByRole("button", { name: "节省模式" }).click();
  await expect(page.getByText("界面回归方案 economy")).toBeVisible();
  await page.getByRole("button", { name: "一键应用推荐配置" }).click();
  await expect(page.getByText(/推荐参数已应用/)).toBeVisible();
  expect(applied).toBe("economy");
  expect(enabled).toBe(false);
  await page.getByText("手动配置与价格核对", { exact: true }).click();
  await expect(page.locator("input[name=input_price1]")).toHaveValue("");
  await page.getByRole("button", { name: "保存模型配置", exact: true }).click();
  await expect(page.getByText(/模型配置已保存/)).toBeVisible();
  expect(enabled).toBe(false);
  await expect(
    page.getByRole("button", { name: "确认启用自动分析" }),
  ).toBeDisabled();
});
