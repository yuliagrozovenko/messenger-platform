import { defineConfig } from '@playwright/test';
export default defineConfig({
  testDir:'./real-tests',workers:1,timeout:60000,
  outputDir:'../../work/playwright-e2e',reporter:'list',
  use:{baseURL:'http://127.0.0.1:5173',browserName:'chromium',channel:'msedge',headless:true,
       viewport:{width:1440,height:1000},trace:'off',screenshot:'off'},
});
