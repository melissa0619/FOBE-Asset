const { defineConfig } = require('@playwright/test');
module.exports = defineConfig({
  testDir: './frontend/browser-test',
  workers: 1,
  use: { headless: true, launchOptions: { executablePath: process.env.FOBE_TEST_CHROMIUM || 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe' } },
  reporter: 'line',
});
