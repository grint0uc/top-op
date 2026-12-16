import { existsSync, mkdtempSync, readdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { chromium, defineConfig, devices } from '@playwright/test';

// Sandbox fallback: when the Chromium revision this Playwright wants is not installed (and
// `playwright install` is unavailable), use whatever chromium-* exists under
// PLAYWRIGHT_BROWSERS_PATH. PW_CHROMIUM_PATH overrides explicitly. Normal installs are untouched.
function chromiumPath(): string | undefined {
  if (process.env.PW_CHROMIUM_PATH) return process.env.PW_CHROMIUM_PATH;
  if (existsSync(chromium.executablePath())) return undefined;
  const root = process.env.PLAYWRIGHT_BROWSERS_PATH;
  if (!root || !existsSync(root)) return undefined;
  const dir = readdirSync(root)
    .filter((d) => /^chromium-\d+$/.test(d))
    .sort()
    .pop();
  if (!dir) return undefined;
  // the archive layout changed from chrome-linux/ to chrome-linux64/ between Chromium revisions
  return ['chrome-linux', 'chrome-linux64'].map((d) => join(root, dir, d, 'chrome')).find((exe) => existsSync(exe));
}

// One project against the real server: `uv run topop serve` on :8765 with a fresh data dir per run (never
// ~/.cache/topop). It serves the BUILT single-file viewer (topop/server/viewer/index.html, `make build`):
//   viewer.spec.ts  standalone mode, /viewer?project=<id>, REST transport
//   bridge.spec.ts  MCP Apps mode: a fake chat host page iframes the same file under the spec's default CSP and
//                   answers ui/initialize and tools/call (forwarded to the real server)
//   labels.spec.ts  unit tests of the label helpers (no browser)
export const API_PORT = 8765;
const reuse = process.env.PW_REUSE_SERVER === '1';

// The config is loaded again in every worker: only the main process creates the data dir; global-teardown removes it.
const inWorker = process.env.TEST_WORKER_INDEX !== undefined;
if (!inWorker) process.env.TOPOP_E2E_DATA_DIR ??= mkdtempSync(join(tmpdir(), 'topop-e2e-'));

export default defineConfig({
  testDir: 'e2e',
  globalSetup: './e2e/global-setup.ts',
  globalTeardown: './e2e/global-teardown.ts',
  reporter: 'list',
  use: { headless: true, trace: 'off' },
  projects: [
    {
      name: 'viewer',
      use: {
        ...devices['Desktop Chrome'],
        baseURL: `http://127.0.0.1:${API_PORT}`,
        launchOptions: { executablePath: chromiumPath() },
      },
    },
  ],
  webServer: [
    {
      command: `uv run topop serve --port ${API_PORT}`,
      cwd: '..',
      env: {
        TOPOP_DATA_DIR: process.env.TOPOP_E2E_DATA_DIR ?? '',
        TOPOP_CONFIG_DIR: join(process.env.TOPOP_E2E_DATA_DIR ?? tmpdir(), 'config'),
        TOPOP_LICENSE_KEY: '',
        TOPOP_UPDATE_CHECK: '0',
        TOPOP_PORT: String(API_PORT),
      },
      url: `http://127.0.0.1:${API_PORT}/api/health`,
      reuseExistingServer: reuse,
      timeout: 120_000,
    },
  ],
});
