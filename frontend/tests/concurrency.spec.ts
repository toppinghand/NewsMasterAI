import { expect, test } from "@playwright/test";

test("三级模型各可保存 16 并发，后台可保存 48，超限时不会提交", async ({
  page,
  request,
}) => {
  const origin = "http://127.0.0.1:18765";
  expect((await (await request.get("/api/health")).json()).instance).toBe(
    "playwright-isolated-fixture",
  );
  const original = await (await request.get("/api/models")).json();
  const prefs = await (await request.get("/api/settings")).json();
  const session = await request.get("/api/connections/session", {
    headers: { Origin: origin },
  });
  const headers = {
    Origin: origin,
    "X-NewsMaster-Token": (await session.json()).token,
  };
  let modelWrites = 0,
    preferenceWrites = 0;
  await page.route("**/api/models", (route) => {
    if (route.request().method() === "PUT") modelWrites++;
    else if (!modelWrites)
      return route.fulfill({ json: { ...original, enabled: true } });
    return route.continue();
  });
  page.on("request", (r) => {
    if (r.method() === "PATCH" && new URL(r.url()).pathname === "/api/settings")
      preferenceWrites++;
  });
  try {
    await page.goto("/#/settings");
    await page.getByText("手动配置与价格核对", { exact: true }).click();
    const tiers = page.getByRole("spinbutton", {
      name: "并发上限（1～16）",
      exact: true,
    });
    await expect(tiers).toHaveCount(3);
    for (const tier of await tiers.all()) await tier.fill("17");
    const save = page.getByRole("button", {
      name: "保存模型配置并暂停自动分析",
      exact: true,
    });
    await save.click();
    await expect(tiers.first()).toBeFocused();
    await expect(
      page.getByRole("button", { name: "暂停自动付费分析", exact: true }),
    ).toBeVisible();
    expect(modelWrites).toBe(0);
    for (const tier of await tiers.all()) {
      expect(
        await tier.evaluate(
          (input: HTMLInputElement) => input.validity.rangeOverflow,
        ),
      ).toBe(true);
      await tier.fill("16");
    }
    await save.click();
    await expect(
      page.getByRole("checkbox", {
        name: "授权在当前预算内自动发起付费分析",
        exact: true,
      }),
    ).toBeVisible();
    const saved = await (await request.get("/api/models")).json();
    expect(
      saved.tiers.map((t: { concurrency: number }) => t.concurrency),
    ).toEqual([16, 16, 16]);
    expect(saved.enabled).toBe(false);
    const workers = page.getByRole("spinbutton", {
      name: "后台并发数（1～48）",
      exact: true,
    });
    const savePrefs = page.getByRole("button", {
      name: "保存偏好",
      exact: true,
    });
    await workers.fill("49");
    await savePrefs.click();
    await expect(workers).toBeFocused();
    expect(preferenceWrites).toBe(0);
    await workers.fill("48");
    const changed = page.waitForResponse(
      (r) =>
        r.request().method() === "PATCH" &&
        new URL(r.url()).pathname === "/api/settings",
    );
    await savePrefs.click();
    expect((await changed).ok()).toBe(true);
    await page.reload();
    await expect(workers).toHaveValue("48");
  } finally {
    expect(
      (
        await request.put("/api/models", {
          headers,
          data: { tiers: original.tiers },
        })
      ).ok(),
    ).toBe(true);
    expect(
      (await request.patch("/api/settings", { headers, data: prefs })).ok(),
    ).toBe(true);
  }
});
