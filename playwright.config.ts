import {defineConfig} from "@playwright/test";

const baseURL = "http://127.0.0.1:8896";
const executablePath = process.env.MUSICBUDDY_TEST_CHROME;

export default defineConfig({
  testDir: "./frontend/tests",
  workers: 1,
  reporter: "list",
  use: {baseURL, browserName: "chromium", launchOptions: {executablePath}},
  webServer: {
    command: "uv run --locked python -m tests.preview",
    url: baseURL,
    reuseExistingServer: false,
    timeout: 30_000,
  },
});
