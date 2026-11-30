const { test, expect } = require('@playwright/test');
const { spawn } = require('node:child_process');
const path = require('node:path');
const fs = require('node:fs');

test('capture historical and current Asset Mapping at the same viewport', async ({ browser }) => {
  test.skip(!process.env.FOBE_UI_REFERENCE_DIR, 'Historical checkout is required');
  test.setTimeout(60000);
  const root = path.resolve(__dirname, '../..');
  fs.mkdirSync(path.join(root, 'ui-comparison'), { recursive: true });
  const servers = [];
  try {
    for (const [name, dir, port] of [['before', process.env.FOBE_UI_REFERENCE_DIR, 51931], ['after', root, 51932]]) {
      const child = spawn(process.execPath, [path.join(root, 'node_modules/vite/bin/vite.js'), '--config', path.join(dir, 'vite.config.js'), '--host', '127.0.0.1', '--port', String(port), '--strictPort'], { cwd: dir, stdio: 'ignore', env: { ...process.env, VITE_API_BASE_URL: '' } }); servers.push(child);
      const base = `http://127.0.0.1:${port}/AssetManagement/`;
      for (let i = 0; i < 100; i++) { try { if ((await fetch(base)).ok) break; } catch {} await new Promise(resolve => setTimeout(resolve, 100)); }
      const context = await browser.newContext({ viewport: { width: 1440, height: 900 } }); const page = await context.newPage();
      await page.route('**/api/**', route => {
        const p = new URL(route.request().url()).pathname;
        const asset = { id: 'fixture', name: 'Fixture asset', serial: 'SERIAL', is_active: true };
        const result = p.endsWith('/verification-capability') ? { can_read: true, can_verify: true } : p.endsWith('/resolution-capability') ? {} : p.endsWith('/assets') ? [asset] : p.endsWith('/assets/fixture') ? asset : [];
        return route.fulfill({ json: result });
      });
      await page.goto(base + 'asset-mapping.html'); await expect(page.locator('#ifc-list .list-row').first()).toBeVisible({ timeout: 20000 });
      await page.locator('#ifc-list .list-row').first().click(); await page.locator('#asset-list .list-row').first().click();
      await page.screenshot({ path: path.join(root, `ui-comparison/asset-mapping-${name}.png`) }); await context.close();
    }
  } finally { for (const server of servers) server.kill(); }
});
