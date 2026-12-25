const { defineConfig } = require('@playwright/test');

module.exports = defineConfig({
  workers: 1,
  timeout: 45000,
  expect: { timeout: 10000 },
  use: {
    baseURL: process.env.WALLET_URL,
    screenshot: 'only-on-failure',
  },
});
