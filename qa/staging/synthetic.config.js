import {defineConfig} from '@playwright/test';
export const ORIGIN = 'http://127.0.0.1:4173';
export default defineConfig({
  testDir: '.', testMatch: 'synthetic.spec.js', globalSetup: './synthetic-setup.js',
  timeout: 35_000, globalTimeout: 300_000, expect: {timeout: 8_000},
  workers: 1, fullyParallel: false, retries: 0, forbidOnly: true,
  reporter: [['list']], outputDir: 'synthetic-results',
  webServer: {command: 'node synthetic-server.js', url: ORIGIN, timeout: 15_000, reuseExistingServer: false},
  use: {baseURL: ORIGIN, browserName: 'chromium', headless: true, actionTimeout: 8_000,
    navigationTimeout: 15_000, serviceWorkers: 'block', trace: 'retain-on-failure', screenshot: 'only-on-failure'},
  projects: [375, 1024, 1440].map(width => ({name: `${width}px`, use: {viewport: {width, height: 900}}})),
});
