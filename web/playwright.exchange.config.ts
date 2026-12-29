import { defineConfig, devices } from "@playwright/test";
import { randomBytes } from "node:crypto";

const database = process.env.FD_EXCHANGE_TEST_URL;
if (!database) throw new Error("Use an isolated FD_EXCHANGE_TEST_URL for paper exchange tests.");
const baseURL = "http://127.0.0.1:39091";
const python = process.platform === "win32" ? ".venv\\Scripts\\python.exe" : ".venv/bin/python";

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.flow.ts",
  outputDir: "test-results/exchange-flows",
  workers: 1,
  forbidOnly: !!process.env.CI,
  timeout: 60_000,
  reporter: "list",
  use: { baseURL, actionTimeout: 10_000, screenshot: "only-on-failure" },
  webServer: {
    command: python + " -m fd_paper_trading.local_paper --port 39091 --exchange",
    cwd: "..",
    env: {
      FD_TRIAL_ENABLED: "0",
      PAPER_DATABASE_URL: database, PAPER_TOTP_KEY: randomBytes(32).toString("base64").replaceAll("+", "-").replaceAll("/", "_"),
      FD_EXCHANGE_PEAK_SECONDS: "", FD_EXCHANGE_TARGET: "", FD_EXCHANGE_RELEASE: "",
      FD_EXCHANGE_WORKSPACE_ID: "", FD_EXCHANGE_VAULT: "", FD_VENUE_ACCOUNTS_FILE: "", FD_VENUE_EXECUTION: "0", FD_VENUE_EVIDENCE_FILE: "",
      ...Object.fromEntries(["BINANCE", "OKX"].flatMap((market) =>
        Object.entries({
          OWNER: "", KEY: "", SECRET: "", PASSPHRASE: "", ENABLED: "0", STREAM: "0",
          SYMBOLS: "BTCUSDT,ETHUSDT", SITE: "global",
        }).map(([field, value]) => [`FD_SANDBOX_${market}_${field}`, value]),
      )),
    },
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
      testIgnore: "**/install.flow.ts",
    }] : []),
  ],
});
