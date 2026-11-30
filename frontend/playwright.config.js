import { defineConfig } from "@playwright/test";
import os from "node:os";
import path from "node:path";
import process from "node:process";

const port = Number(process.env.PLAYWRIGHT_PORT || 5174);
const baseURL = `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  workers: 1,
  reporter: "list",
  outputDir: path.join(os.tmpdir(), "trustshare-playwright-results"),
  globalSetup: "./e2e/vite-global-setup.js",

  use: {
    baseURL,
    browserName: "chromium",
    headless: true,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },

});
