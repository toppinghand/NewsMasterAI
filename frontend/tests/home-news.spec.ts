import { expect, test } from "@playwright/test";
import type { EventRow } from "../src/shared";

const day = "2026-12-03";
const story = (id: number, title: string, at?: string): EventRow => ({
  id,
  title,
  summary: "",
  channel: "全球要闻",
  source_name: "浏览器验收来源",
  confidence: "公开报道",
  score: 80,
  updated_at: "2026-12-02T17:00:00Z",
  published_at: at,
  revision: 1,
  source_count: 1,
  saved: false,
});

test.use({ timezoneId: "America/Los_Angeles" });
test.beforeEach(async ({ request }) => {
  expect((await (await request.get("/api/health")).json()).instance).toBe(
    "playwright-isolated-fixture",
  );
});

test("今日只有一篇焦点，重点与查看全部按展示的报道时间阅读", async ({
  page,
}) => {
  await page.clock.install({ time: new Date("2026-12-02T19:00:00Z") });
  const oldest = story(3, "昨日晚间报道", "2026-12-02T15:59:00Z");
  const dayOnly = {
    ...story(2, "来源仅列出版日期", "2026-12-02T16:00:00Z"),
    published_precision: "day",
  };
  const fallback = story(4, "缺少发布时间的报道");
  const focus = story(7, "今日最重要事项", "2026-12-02T18:05:00Z");
  await page.route("**/api/home-news", (r) =>
    r.fulfill({
      json: {
        date: day,
        focus,
        highlights: [fallback, dayOnly, oldest],
        highlights_period: "24h",
      },
    }),
  );
  await page.goto("/");
  await expect(page.locator(".lead-story h2 a")).toHaveText("今日最重要事项");
  await expect(page.locator(".lead-story h2 a")).toHaveCount(1);
  const section = page.locator("section.section").filter({
    has: page.getByRole("heading", { name: "重点新闻", exact: true }),
  });
  await expect(section.locator(".list-title")).toHaveText([
    fallback.title,
    dayOnly.title,
    oldest.title,
  ]);
  await expect(section.locator("time").nth(0)).toContainText("01:00 收录");
  await expect(section.locator("time").nth(1)).toHaveText("2026-12-03（日期）");
  await expect(section.locator("time").nth(2)).toContainText("23:59");
  const feed = page.waitForRequest(
    (r) =>
      new URL(r.url()).pathname === "/api/events" &&
      new URL(r.url()).searchParams.get("sort") === "published",
  );
  await section.getByRole("link", { name: "查看全部" }).click();
  expect(new URL((await feed).url()).searchParams.get("page")).toBe("1");
  await expect(page).toHaveURL(/#\/channels\?sort=published$/);
  await expect(page.getByLabel("排序")).toHaveValue("published");
  await expect(page.locator(".list-title")).toHaveCount(1);
  await page.goto("/#/library?tab=history&sort=published");
  await expect(page.getByLabel("排序")).toHaveValue("read_at");
  await expect(page.getByLabel("排序")).toBeDisabled();
});

test("北京时间跨午夜时先撤下昨日焦点，等待当天接口后展示空态", async ({
  page,
}) => {
  await page.clock.install({ time: new Date("2026-12-02T15:00:00Z") });
  await page.clock.pauseAt(new Date("2026-12-02T15:59:59Z"));
  const previous = story(12, "昨日唯一焦点", "2026-12-02T09:00:00Z");
  let calls = 0,
    release = () => {};
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/api/home-news", async (r) => {
    if (++calls === 1) {
      await r.fulfill({
        json: {
          date: "2026-12-02",
          focus: previous,
          highlights: [],
          highlights_period: "24h",
        },
      });
      return;
    }
    await pending;
    await r.fulfill({
      json: {
        date: day,
        focus: null,
        highlights: [previous],
        highlights_period: "24h",
      },
    });
  });
  await page.goto("/");
  await expect(page.locator(".lead-story h2 a")).toHaveText(previous.title);
  await page.clock.fastForward(1200);
  await expect.poll(() => calls).toBe(2);
  await expect(page.locator(".lead-story")).toHaveCount(0);
  await expect(page.locator(".front-main .spin").first()).toBeVisible();
  await expect(page.getByText("今日暂无焦点报道")).toHaveCount(0);
  release();
  await expect(page.getByText("今日暂无焦点报道")).toBeVisible();
  await expect(page.locator(".front-main .list-title")).toHaveText(
    previous.title,
  );
  await expect(page.getByRole("link", { name: "阅读事件" })).toHaveCount(0);
});

test("聚合读取出错可独立重试，成功后的空精选和最新动态分别显示", async ({
  page,
}) => {
  await page.clock.install({ time: new Date("2026-12-02T19:00:00Z") });
  let first = true;
  await page.route("**/api/home-news", (r) => {
    if (first) {
      first = false;
      return r.fulfill({ status: 503, json: { detail: "验收模拟暂时不可读" } });
    }
    return r.fulfill({
      json: {
        date: day,
        focus: null,
        highlights: [],
        highlights_period: "archive",
      },
    });
  });
  await page.goto("/");
  await expect(page.getByText("验收模拟暂时不可读")).toBeVisible();
  await expect(page.getByText("今日暂无焦点报道")).toHaveCount(0);
  await expect(page.locator(".wire li")).toHaveCount(1);
  await page.getByRole("button", { name: "重试", exact: true }).click();
  await expect(page.getByText("今日暂无焦点报道")).toBeVisible();
  await expect(page.getByText("暂无更多重点新闻")).toBeVisible();
  await expect(page.getByText(/以下为历史精选/)).toHaveCount(0);
});
