import { defineConfig } from "@playwright/test";
import { resolve } from "node:path";

export default defineConfig({
  testDir: "./tests",
  outputDir: "../tmp/ui-test-results",
  timeout: 30000,
  workers: 1,
  use: {
    baseURL: "http://127.0.0.1:18765",
    channel: process.env.NEWSMASTER_TEST_BROWSER || "msedge",
    headless: true,
    viewport: { width: 1280, height: 850 },
    trace: "retain-on-failure",
  },
  webServer: {
    command:
      '"' + resolve("../.venv/Scripts/python.exe") + '" tests/serve_fixture.py',
    url: "http://127.0.0.1:18765/api/health",
    timeout: 45000,
    reuseExistingServer: false,
  },
});
