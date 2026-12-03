import { expect, test } from "@playwright/test";

test("用推送中的编号查找旧任务，复制地址也能直接查看", async ({ page }) => {
  await page.route(/\/api\/ops(?:\?.*)?$/, async (route) => {
    const id = new URL(route.request().url()).searchParams.get("job_id");
    await route.fulfill({
      json: {
        jobs:
          id === "7596"
            ? [{ id: 7596, status: "failed", error: "等待模型空位" }]
            : [],
        logs: [],
        backups: [],
        health: {},
        queue: {},
      },
    });
  });
  await page.goto("/#/ops");
  await page.getByLabel("任务编号").fill("7596");
  await page.getByRole("button", { name: "查找任务" }).click();
  await expect(page).toHaveURL(/#\/ops\?job=7596$/);
  await expect(page.getByText("等待模型空位", { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByText("等待模型空位", { exact: true })).toBeVisible();
  await page.getByLabel("任务编号").fill("999");
  await page.getByRole("button", { name: "查找任务" }).click();
  await expect(page.getByText("未找到任务 999")).toBeVisible();
  await page.getByRole("link", { name: "返回全部任务" }).click();
  await expect(page.getByLabel("任务编号")).toHaveValue("");
});
