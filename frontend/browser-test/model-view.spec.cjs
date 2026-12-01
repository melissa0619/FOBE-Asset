const { test, expect } = require('@playwright/test');
const { spawn } = require('node:child_process');
const net = require('node:net');
const path = require('node:path');
const fs = require('node:fs');

let server, base;
test.beforeAll(async () => {
  const socket = net.createServer(); await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve));
  const port = socket.address().port; await new Promise(resolve => socket.close(resolve));
  base = `http://127.0.0.1:${port}/AssetManagement/`;
  server = spawn(process.execPath, ['node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', String(port), '--strictPort'], { cwd: path.resolve(__dirname, '../..'), stdio: 'ignore' });
  for (let i = 0; i < 100; i++) { try { if ((await fetch(base)).ok) return; } catch {} await new Promise(resolve => setTimeout(resolve, 100)); }
  throw Error('Local viewer server did not start');
});
test.afterAll(() => { if (server) server.kill(); });

test('mapping reload keeps existing cards, coalesces requests, and retries after an error', async ({ page }) => {
  let calls = 0, release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route('**/api/**', async route => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname.endsWith('/mappings')) {
      calls++;
      if (calls === 2) { await pending; return route.fulfill({ status: 503, json: { detail: 'Unavailable' } }); }
      return route.fulfill({ json: [{ model_key: 'black', ifc_global_id: 'fixture', itemit_item_id: 'item', mapping_status: 'CONFIRMED', display_name: calls === 1 ? 'Original mapping' : 'Updated mapping' }] });
    }
    if (pathname.endsWith('/assets')) return route.fulfill({ json: [{ id: 'item', name: 'Asset' }] });
    return route.fulfill({ json: [] });
  });
  await page.goto(base); await expect(page.locator('.mapping-row')).toContainText('Original mapping', { timeout: 30000 });
  await page.evaluate(() => window.dispatchEvent(new StorageEvent('storage', { key: 'fobe.mapping-invalidation', newValue: 'changed' })));
  await expect.poll(() => calls).toBe(2); await expect(page.locator('.mapping-row')).toContainText('Original mapping');
  await expect(page.locator('#mapping-list .soft-skeleton-card')).toHaveCount(0);
  release(); await expect(page.locator('#mapping-load-notice')).toContainText('Refresh failed');
  await expect(page.locator('.mapping-row')).toContainText('Original mapping');
  await page.locator('#mapping-load-notice').getByRole('button', { name: 'Retry' }).click();
  await expect(page.locator('.mapping-row')).toContainText('Updated mapping');
  await expect(page.locator('#mapping-load-notice')).toBeHidden();
});

test('a mapping mutation during an in-flight reload triggers a fresh read', async ({ page }) => {
  let calls = 0, release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route('**/api/**', async route => {
    if (new URL(route.request().url()).pathname.endsWith('/mappings')) {
      calls++; const call = calls;
      if (call === 2) await pending;
      return route.fulfill({ json: [{ model_key: 'black', ifc_global_id: 'fixture', itemit_item_id: 'item', mapping_status: 'CONFIRMED', display_name: ['','Original','Stale','Latest'][call] }] });
    }
    return route.fulfill({ json: [] });
  });
  await page.goto(base); await expect(page.locator('.mapping-row')).toContainText('Original', { timeout: 30000 });
  const invalidate = () => page.evaluate(() => window.dispatchEvent(new StorageEvent('storage', { key: 'fobe.mapping-invalidation', newValue: 'updated' })));
  await invalidate(); await expect.poll(() => calls).toBe(2); await invalidate();
  expect(calls).toBe(2); release();
  await expect(page.locator('.mapping-row')).toContainText('Latest'); expect(calls).toBe(3);
});

test('export button downloads the complete workbook and reports failures', async ({ page }) => {
  let fail = false, requested = '', requestedFormat = '';
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/mapped-assets.csv')) { requested = url.searchParams.get('report'); requestedFormat = url.searchParams.get('format') || 'csv'; return fail ? route.fulfill({ status: 503, json: { detail: 'Report unavailable' } }) : route.fulfill({ contentType: requestedFormat === 'xlsx' ? 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' : 'text/csv', headers: { 'Content-Disposition': `attachment; filename="Server_name.${requestedFormat}"` }, body: requestedFormat === 'xlsx' ? Buffer.from([0x50, 0x4b, 0x03, 0x04, 1, 2]) : '\ufeffNo.,Record Type\r\n' }); }
    return route.fulfill({ json: [] });
  });
  await page.goto(base);
  const download = page.waitForEvent('download'); await page.getByRole('button', { name: 'Export Excel Report' }).click();
  expect((await download).suggestedFilename()).toBe('Server_name.xlsx'); expect(requested).toBe('complete'); expect(requestedFormat).toBe('xlsx');
  await expect(page.locator('.export-notice')).toContainText('download started');
  fail = true; await page.getByRole('button', { name: 'Export Excel Report' }).click();
  await expect(page.locator('.export-notice')).toContainText('Report unavailable');
  await expect(page.locator('dialog.export-dialog')).toHaveCount(0);
});

test('export waits without duplicate requests and rejects invalid workbook bytes', async ({ page }) => {
  let release; let requests = 0;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route('**/api/**', async route => {
    if (new URL(route.request().url()).pathname.endsWith('/mapped-assets.csv')) {
      requests++; await pending;
      return route.fulfill({ status: 200, contentType: 'application/json', body: '{"detail":"upstream error"}' });
    }
    return route.fulfill({ json: [] });
  });
  await page.goto(base); await page.getByRole('button', { name: 'Export Excel Report' }).click();
  const button = page.getByRole('button', { name: 'Generating report...' });
  await expect(button).toBeDisabled(); await expect(button.locator('.export-spinner')).toBeVisible();
  await expect.poll(() => requests).toBe(1);
  release(); await expect(page.locator('.export-notice')).toContainText('invalid Excel file (application/json)');
  await expect(page.getByRole('button', { name: 'Export Excel Report' })).toBeEnabled();
  expect(requests).toBe(1);
});

test('actual building and room fragments load with isolated API data', async ({ page }) => {
  test.setTimeout(90000);
  await page.route('**/api/**', route => route.fulfill({ json: [] }));
  await page.goto(base);
  await expect(page.locator('#model-status')).toContainText('Building Overview ready', { timeout: 60000 });
  await expect(page.locator('#viewer canvas')).toBeVisible();
  await page.locator('#model-select').evaluate(el => { el.value = 'black'; el.dispatchEvent(new Event('change', { bubbles: true })); });
  await expect(page.locator('#model-status')).toContainText('Black Room ready', { timeout: 60000 });
  await expect(page.locator('#active-model')).toHaveText('Black Room');
});

test('mapping results uses the saved name even when it matches the itemit asset', async ({ page }) => {
  test.setTimeout(90000);
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/mappings')) return route.fulfill({ json: [{ model_key: 'black', ifc_global_id: '3yLFY3ub1ABgY8qqtQDlg8', itemit_item_id: 'asset', mapping_status: 'CONFIRMED', display_name: 'Saved asset', display_name_source: 'AUTO' }] });
    if (path.endsWith('/assets')) return route.fulfill({ json: [{ id: 'asset', name: 'Saved asset' }] });
    return route.fulfill({ json: [] });
  });
  await page.goto(base);
  const card = page.locator('.mapping-row').first();
  await expect(card).toBeVisible({ timeout: 60000 });
  await expect(card.locator('.mapping-summary strong')).toHaveText('Saved asset');
});

test('actual viewer loads fragments and locates a mapped element', async ({ page }) => {
  test.setTimeout(90000);
  const focusEvents = [];
  page.on('console', async message => {
    if (message.text().startsWith('[FOBE mapping focus]')) {
      const detail = await message.args()[1]?.jsonValue().catch(() => null);
      if (detail) focusEvents.push(detail);
    }
  });
  const index = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../../public/ifc-index/black.index.json')));
  const element = index.elements.find(item => item.identity?.globalId === '3yLFY3ub1ABgY8qqtQDlg8');
  expect(element).toBeTruthy();
  const guid = element.identity.globalId;
  await page.route('**/internal-access.json', route => route.fulfill({ status: 200, contentType: 'application/json', body: '{"mode":"internal"}' }));
  await page.route('**/api/**', route => {
    const p = new URL(route.request().url()).pathname;
    const result = p.endsWith('/mappings') ? [{ model_key: 'black', ifc_global_id: guid, itemit_item_id: 'fixture', mapping_status: 'CONFIRMED', display_name: 'Fixture mapping', verification_health: 'REVIEW_REQUIRED', itemit_verified_available: true, itemit_name: 'Verified asset', itemit_serial: 'SER-1', itemit_current_location: 'Black Box, D108C' }] : p.endsWith('/verification-capability') ? { can_verify: true } : p.endsWith('/assets') ? [{ id: 'fixture', name: 'Fixture asset' }] : [];
    return route.fulfill({ json: result });
  });
  await page.goto(base);
  await expect(page.locator('#model-status')).toContainText('Building Overview ready', { timeout: 60000 });
  await expect(page.locator('#viewer canvas')).toBeVisible();
  await expect(page.getByText('Fixture mapping').first()).toBeVisible();
  await page.getByRole('button', { name: /Locate in 3D/ }).first().click();
  await expect(page.locator('#active-model')).toHaveText('Black Room', { timeout: 30000 });
  await expect(page.locator('#asset-selection')).toContainText(guid, { timeout: 30000 });
  await expect(page.locator('#asset-selection')).toContainText('Confirmed');
  await expect(page.locator('#asset-selection')).toContainText('Fixture mapping');
  await expect(page.locator('#asset-selection')).toContainText('Verified asset');
  await expect(page.locator('#asset-selection')).toContainText('SER-1');
  await expect(page.locator('#asset-selection')).toContainText('Black Box, D108C');
  await expect.poll(() => focusEvents.some(event => event.event === 'focused' && event.focusSuccess && event.modelKey === 'black' && event.ifcGlobalId === guid)).toBe(true);
  await expect.poll(() => focusEvents.some(event => event.event === 'highlighted' && event.highlightSuccess && event.ifcGlobalId === guid)).toBe(true);
  await expect(page.locator('#asset-selection')).not.toContainText('Verification');
  await expect(page.getByRole('button', { name: 'View mapping', exact: true })).toBeVisible();
});
