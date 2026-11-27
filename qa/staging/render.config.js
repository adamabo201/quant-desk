import {defineConfig} from '@playwright/test';
// Render smoke: the real service (DESK_ENV=dev: no login, no scheduler, no orders) on empty temp state, every page.
export const ORIGIN = 'http://127.0.0.1:8766';
const tmp = process.env.RUNNER_TEMP || process.env.TMPDIR || '/tmp';
export default defineConfig({
  testDir: '.', testMatch: /render(-[a-z]+)?\.spec\.js$/,
  timeout: 60_000, globalTimeout: 420_000, expect: {timeout: 30_000},
  workers: 1, fullyParallel: false, retries: 0, forbidOnly: true,
  reporter: [['list']], outputDir: 'render-results',
  webServer: {
    command: `${process.env.DESK_PYTHON || 'python3'} ../../terminal/service.py`, url: `${ORIGIN}/healthz`, timeout: 60_000, reuseExistingServer: false,
    env: {DESK_ENV: 'dev', PORT: '8766', DESK_DATA_DIR: `${tmp}/render-smoke/data`, LAB_LIVE_DIR: `${tmp}/render-smoke/live`,
      PATH: process.env.PATH, HOME: process.env.HOME || tmp},
  },
  use: {baseURL: ORIGIN, browserName: 'chromium', headless: true, actionTimeout: 10_000, navigationTimeout: 30_000,
    serviceWorkers: 'block', screenshot: 'off', trace: 'off'},
  projects: [375, 1024, 1440, 1920].map(width => ({name: `${width}px`, use: {viewport: {width, height: 900}}})),
});
