// Website smoke test, run with the Playwright that frontend/ pins and installs
// (`npm run test:smoke`). website/ deliberately has no @playwright/test of its
// own: the Pages deploy only runs `npm ci && npm run build`, and one pinned
// Playwright (with its browsers) is enough for the repo. So this config imports
// only a type, which is erased at load time, instead of `defineConfig` /
// `devices` at runtime, which website/ could not resolve.
import type { PlaywrightTestConfig } from "@playwright/test";

const config: PlaywrightTestConfig = {
  testDir: "../tests/e2e",
  testMatch: "website-smoke.spec.ts",
  fullyParallel: false,
  reporter: [["list"]],
  use: {
    // What devices["Desktop Chrome"] set; the spec sets its own viewports.
    browserName: "chromium",
    viewport: { width: 1280, height: 720 },
    deviceScaleFactor: 1,
    isMobile: false,
    hasTouch: false,
    baseURL: "http://127.0.0.1:4321",
    trace: "retain-on-failure",
  },
  webServer: {
    command: "npm run dev -- --host 127.0.0.1 --port 4321",
    cwd: "../website",
    url: "http://127.0.0.1:4321/",
    reuseExistingServer: false,
    timeout: 60_000,
  },
};

export default config;
