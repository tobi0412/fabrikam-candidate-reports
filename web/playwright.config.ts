import { defineConfig } from "@playwright/test";

const baseURL = "http://127.0.0.1:3107";

export default defineConfig({
  testDir: "./tests",
  use: { baseURL, channel: process.env.PLAYWRIGHT_CHANNEL },
  webServer:
    process.env.PLAYWRIGHT_EXTERNAL === "1"
      ? undefined
      : {
          command:
            "npm run build && npm run start -- --hostname 127.0.0.1 --port 3107",
          url: baseURL,
        },
});
