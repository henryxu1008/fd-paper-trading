import { defineConfig, devices } from "@playwright/test";
import { randomBytes } from "node:crypto";

const database = process.env.FD_EXCHANGE_TEST_URL;
if (!database) throw new Error("Use an isolated FD_EXCHANGE_TEST_URL for paper exchange tests.");
const baseURL = "http://127.0.0.1:39091";
const python = process.platform === "win32" ? ".venv\\Scripts\\python.exe" : ".venv/bin/python";

const flows = ["exchange.flow.ts", "management.flow.ts", "review.flow.ts", "authenticator.flow.ts",
  "strategies.flow.ts", "community.flow.ts", "support.flow.ts",
  "charts.flow.ts", "risk.flow.ts", "desk.flow.ts", "stress.flow.ts", "bots.flow.ts", "workshop.flow.ts",
  "markets.flow.ts", "data-center.flow.ts", "research.flow.ts", "advanced.flow.ts", "accounting.flow.ts",
  "social.flow.ts", "runtime.flow.ts", "assistant.flow.ts", "governance.flow.ts",
  "mobile.flow.ts", "developer.flow.ts"];

export default defineConfig({
  testDir: "./e2e",
  testMatch: [...flows, "install.flow.ts"],
  outputDir: "test-results/exchange-flows",
  workers: 1,
  forbidOnly: !!process.env.CI,
  timeout: 60_000,
  reporter: "list",
  use: { baseURL, actionTimeout: 10_000, screenshot: "only-on-failure" },
  webServer: {
    command: python + " -m fd_paper_trading.local_paper --port 39091 --exchange",
    cwd: "..",
    env: { PAPER_DATABASE_URL: database, PAPER_TOTP_KEY: randomBytes(32).toString("base64").replaceAll("+", "-").replaceAll("/", "_") },
    url: baseURL + "/health",
    reuseExistingServer: false,
    timeout: 60_000,
  },
  projects: [
    { name: "desktop", use: { viewport: { width: 1440, height: 980 } } },
    { name: "mobile", use: { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true } },
    ...(process.env.FD_EXCHANGE_WEBKIT === "1" ? [{
      name: "webkit", use: { ...devices["iPhone 13"], browserName: "webkit" as const },
      // The installability protocol checks use Chromium DevTools.
      testMatch: flows,
    }] : []),
  ],
});
