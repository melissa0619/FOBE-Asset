const { test, expect } = require('@playwright/test');
const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const net = require('node:net');
const http = require('node:http');
const https = require('node:https');
const crypto = require('node:crypto');
const { spawn, spawnSync } = require('node:child_process');

test.setTimeout(180000);
test('isolated browser, gateway, FastAPI, SQLite and Firestore mapping lifecycle', async ({ page }) => {
  test.skip(process.env.FOBE_RUN_LIFECYCLE_E2E !== '1', 'Explicit isolated lifecycle opt-in required');
  const root = path.resolve(__dirname, '../..'); const build = process.env.FOBE_BROWSER_STATIC_DIR;
  if (!build || !fs.existsSync(path.join(build, 'asset-mapping.html'))) throw Error('An isolated Vite build is required');
  const temp = await fsp.mkdtemp(path.join(os.tmpdir(), 'fobe-isolated-e2e-'));
  const python = path.join(root, '.venv', 'Scripts', 'python.exe');
  const emulatorJar = path.join(process.env.USERPROFILE, '.cache', 'firebase', 'emulators', 'cloud-firestore-emulator-v1.22.0.jar');
  const openssl = 'C:\\Program Files\\Git\\usr\\bin\\openssl.exe';
  if (!fs.existsSync(emulatorJar) || !fs.existsSync(openssl)) throw Error('Isolated test requires cached Firestore emulator JAR and Git OpenSSL');
  for (const dir of ['FOBE-API', 'api', 'storage', 'handlers']) await fsp.cp(path.join(root, dir), path.join(temp, dir), { recursive: true, filter: source => !/(__pycache__|[\\/]tests(?:[\\/]|$))/.test(source) });
  await fsp.copyFile(path.join(root, 'main.py'), path.join(temp, 'main.py'));
  await fsp.mkdir(path.join(temp, 'config')); await fsp.copyFile(path.join(root, 'config', 'rooms.json'), path.join(temp, 'config', 'rooms.json'));
  await fsp.mkdir(path.join(temp, 'data'), { recursive: true }); await fsp.mkdir(path.join(temp, 'public', 'ifc-index'), { recursive: true });
  const guid = '0abcdefghijklmnopqrstu'; const sourceHash = 'a'.repeat(64);
  const index = { schemaVersion: '1.0', modelKey: 'black', sourceSha256: sourceHash, elementCount: 1, elements: [{ identity: { modelKey: 'black', globalId: guid }, name: 'Fixture Desk', ifcType: 'IFCFURNISHINGELEMENT', candidate: { classification: 'LIKELY_ASSET' } }] };
  const indexTexts = Object.fromEntries(['building', 'foyer', 'black', 'white', 'research'].map(key => [key, JSON.stringify({ ...index, modelKey: key, elements: [{ ...index.elements[0], identity: { modelKey: key, globalId: guid } }] })]));
  const indexText = indexTexts.black; const manifest = JSON.stringify({ schemaVersion: '1.0', generatedAt: new Date().toISOString(), models: Object.entries(indexTexts).map(([key, content]) => ({ key, name: key === 'black' ? 'Black Room' : key, file: `${key}.index.json`, sourceSha256: sourceHash, indexSha256: crypto.createHash('sha256').update(content).digest('hex'), elementCount: 1 })) });
  await fsp.writeFile(path.join(temp, 'public', 'ifc-index', 'manifest.json'), manifest); for (const [key, content] of Object.entries(indexTexts)) await fsp.writeFile(path.join(temp, 'public', 'ifc-index', `${key}.index.json`), content);
  const key = path.join(temp, 'test-key.pem'), cert = path.join(temp, 'test-cert.pem');
  const certResult = spawnSync(openssl, ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', key, '-out', cert, '-days', '1', '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1'], { stdio: 'ignore' });
  if (certResult.status !== 0) throw Error('Could not create temporary TLS certificate');
  const adc = path.join(temp, 'fake-adc.json'); await fsp.writeFile(adc, JSON.stringify({ type: 'authorized_user', client_id: 'test', client_secret: 'test', refresh_token: 'test' }));
  const items = [{ id: 'old-asset', name: 'Original Asset', serial: 'OLD', collections: { total: 0, results: [] } }, { id: 'replacement-asset', name: 'Replacement Asset', serial: 'NEW', collections: { total: 0, results: [] } }];
  const collections = [{ id: 'test-collection', name: 'Test Collection' }];
  let sourceItems = structuredClone(items);
  const itemit = http.createServer((req, res) => { const pathname = new URL(req.url, 'http://localhost').pathname; let data = [];
    if (pathname === '/v1/items') data = sourceItems;
    else if (pathname === '/v1/collections') data = collections;
    else if (pathname === '/v1/collection-profiles') data = [{ id: 'test-collection', items: { total: 0, results: [] } }];
    else if (pathname === '/v1/items/usage/locations') data = sourceItems.map(item => ({ id: item.id, usage: { location: 'Black Box, D108C', to: null } }));
    else { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ total: data.length, results: data })); });
  const indexServer = https.createServer({ key: fs.readFileSync(key), cert: fs.readFileSync(cert) }, (req, res) => { if (req.url === '/manifest.json') res.end(manifest); else if (req.url.endsWith('.index.json') && indexTexts[req.url.slice(1, -11)]) res.end(indexTexts[req.url.slice(1, -11)]); else { res.writeHead(404); res.end(); } });
  const reservePort = async () => { const s = net.createServer(); await new Promise(resolve => s.listen(0, '127.0.0.1', resolve)); const port = s.address().port; await new Promise(resolve => s.close(resolve)); return port; };
  const listen = server => new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  await listen(itemit); await listen(indexServer);
  const emulatorPort = await reservePort(), apiPort = await reservePort(), gatewayPort = await reservePort();
  const project = 'demo-fobe-lifecycle'; const children = []; let diagnostics = ''; let stage = 'starting emulator';
  const forwarding = http.createServer((req, res) => {
    const upstream = http.request({ hostname: '127.0.0.1', port: apiPort, path: req.url.replace(/^\/api(?=\/)/, ''), method: req.method, headers: { ...req.headers, host: `127.0.0.1:${apiPort}` } }, response => { res.writeHead(response.statusCode, response.headers); response.pipe(res); });
    upstream.on('error', () => { res.writeHead(502); res.end(); }); req.pipe(upstream);
  });
  await listen(forwarding);
  const env = { ...process.env, FIRESTORE_EMULATOR_HOST: `127.0.0.1:${emulatorPort}`, FOBE_FIREBASE_PROJECT_ID: project, FOBE_FIREBASE_CREDENTIALS: '', GOOGLE_APPLICATION_CREDENTIALS: adc,
    FOBE_ASSET_DB: path.join(temp, 'data', 'asset_sync.db'), FOBE_API_PORT: String(apiPort),
    FOBE_ENABLE_MAPPING_WRITES: 'true', FOBE_MANUAL_REFRESH_ENABLED: 'true', FOBE_MANUAL_RESOLUTION_ENABLED: 'true',
    FOBE_PUBLISHED_IFC_INDEX_URL: `https://127.0.0.1:${indexServer.address().port}/`, SSL_CERT_FILE: cert, ITEMIT_BASE_URL: `http://127.0.0.1:${itemit.address().port}/v1`,
    ITEMIT_API_KEY: 'test', ITEMIT_USER_ID: 'test', ITEMIT_USER_TOKEN: 'test', ITEMIT_WORKSPACE_ID: 'test', ITEMIT_REQUESTS_PER_MINUTE: '100', FOBE_NODE_RED_TARGET: `http://127.0.0.1:${forwarding.address().port}`, VITE_API_BASE_URL: '', NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost', HTTP_PROXY: 'http://127.0.0.1:9', HTTPS_PROXY: 'http://127.0.0.1:9', ALL_PROXY: 'http://127.0.0.1:9' };
  if (!temp.startsWith(os.tmpdir()) || !project.startsWith('demo-') || !env.ITEMIT_BASE_URL.startsWith('http://127.0.0.1:') || !env.FOBE_PUBLISHED_IFC_INDEX_URL.startsWith('https://127.0.0.1:')) throw Error('Isolation checks failed');
  const start = (command, args, cwd = temp) => { const child = spawn(command, args, { cwd, env, stdio: ['ignore', 'pipe', 'pipe'] }); for (const stream of [child.stdout, child.stderr]) stream.on('data', data => { diagnostics = (diagnostics + data.toString()).slice(-12000); }); children.push(child); return child; };
  const wait = async (url, timeout = 30000) => { const until = Date.now() + timeout; while (Date.now() < until) { try { const response = await fetch(url); if (response.ok) return; } catch {} await new Promise(resolve => setTimeout(resolve, 150)); } throw Error(`Isolated service unavailable: ${url}`); };
  try {
    start('java', ['-jar', emulatorJar, '--host', '127.0.0.1', '--port', String(emulatorPort), '--project_id', project, '--single_project_mode', 'true']);
    await wait(`http://127.0.0.1:${emulatorPort}/`);
    stage = 'seeding SQLite'; const seed = 'from storage.database import save_initial_baseline; import json; from datetime import datetime,timezone; save_initial_baseline(json.loads(' + JSON.stringify(JSON.stringify(items)) + '), json.loads(' + JSON.stringify(JSON.stringify(collections)) + '), {"old-asset":"Black Box, D108C", "replacement-asset":"Black Box, D108C"}, run_started_at=datetime.now(timezone.utc).isoformat())';
    const seeded = spawnSync(python, ['-c', seed], { cwd: temp, env, encoding: 'utf8' }); if (seeded.status !== 0) throw Error(`Isolated SQLite seed failed: ${seeded.stderr}`);
    stage = 'starting FastAPI'; start(python, ['-m', 'uvicorn', 'main:app', '--app-dir', path.join(temp, 'FOBE-API'), '--host', '127.0.0.1', '--port', String(apiPort)]);
    await wait(`http://127.0.0.1:${apiPort}/health`);
    stage = 'starting Vite'; start(process.execPath, [path.join(root, 'node_modules/vite/bin/vite.js'), '--config', path.join(root, 'vite.config.js'), '--host', '127.0.0.1', '--port', String(gatewayPort), '--strictPort'], root); await wait(`http://127.0.0.1:${gatewayPort}/AssetManagement/`);
    stage = 'creating mapping';
    await page.route('**/ifc-index/manifest.json*', route => route.fulfill({ contentType: 'application/json', body: manifest }));
    await page.route('**/ifc-index/*.index.json*', route => { const key = new URL(route.request().url()).pathname.split('/').pop().replace('.index.json', ''); return route.fulfill({ contentType: 'application/json', body: indexTexts[key] }); });
    await page.goto(`http://127.0.0.1:${gatewayPort}/AssetManagement/asset-mapping.html`);
    await expect(page.locator('#model option[value="black"]')).toHaveCount(1); await page.locator('#model').evaluate(el => { el.value = 'black'; el.dispatchEvent(new Event('change', { bubbles: true })); }); await page.locator('#ifc-list .list-row').first().click(); await page.locator('#asset-list .list-row').filter({ hasText: 'Original Asset' }).click();
    await expect(page.locator('#confirm')).toBeEnabled(); await page.locator('#confirm').click(); await expect(page.locator('#message')).toContainText('1 mapping confirmed');
    const firestoreUrl = `http://127.0.0.1:${emulatorPort}/v1/projects/${project}/databases/(default)/documents/ifc_item_mappings`;
    const getDocs = async (collectionUrl = firestoreUrl) => { const r = await fetch(collectionUrl); if (!r.ok) throw Error(`Emulator read failed ${r.status}`); return (await r.json()).documents || []; };
    const itemitFields = doc => doc.fields.itemit?.mapValue?.fields;
    const itemId = doc => itemitFields(doc)?.asset_id?.stringValue || doc.fields.itemit_item_id.stringValue;
    const itemSnapshot = doc => itemitFields(doc)?.verified_snapshot?.mapValue?.fields || doc.fields.verified_snapshots.mapValue.fields.itemit.mapValue.fields;
    const verificationHistory = doc => doc.fields.legacy_fields?.mapValue?.fields?.verification_history || doc.fields.verification_history;
    let docs = await getDocs(); expect(docs).toHaveLength(1); expect(itemSnapshot(docs[0]).name.stringValue).toBe('Original Asset');
    stage = 'detecting serial modification'; sourceItems = sourceItems.map(item => item.id === 'old-asset' ? { ...item, serial: 'UPDATED-SERIAL' } : item);
    await page.getByRole('button', { name: 'Refresh data' }).click(); await expect(page.getByText(/Refresh: COMPLETED/)).toBeVisible({ timeout: 45000 });
    await page.locator('.change-review-row').filter({ hasText: 'Fixture Desk' }).click();
    await expect(page.locator('.change-review-table')).toContainText('OLD'); await expect(page.locator('.change-review-table')).toContainText('UPDATED-SERIAL');
    docs = await getDocs(); expect(itemId(docs[0])).toBe('old-asset');
    await page.getByRole('button', { name: 'Review later' }).click(); await expect(page.getByText('Review saved for later.')).toBeVisible();
    await page.getByRole('button', { name: 'Refresh data' }).click();
    await page.locator('.change-review-row').filter({ hasText: 'Fixture Desk' }).click();
    page.once('dialog', dialog => dialog.accept()); await page.getByRole('button', { name: 'Verify changes' }).click();
    await expect(page.getByText('Verification saved. The mapping relationship is unchanged.')).toBeVisible();
    docs = await getDocs(); expect(itemSnapshot(docs[0]).serial.stringValue).toBe('UPDATED-SERIAL');
    expect(itemId(docs[0])).toBe('old-asset'); expect(verificationHistory(docs[0]).arrayValue.values.length).toBeGreaterThan(0);
    stage = 'detecting deletion'; sourceItems = sourceItems.filter(item => item.id !== 'old-asset');
    await page.getByRole('button', { name: 'Refresh data' }).click(); await expect(page.getByText(/Refresh: COMPLETED/)).toBeVisible({ timeout: 45000 });
    await page.locator('.change-review-row').filter({ hasText: 'Fixture Desk' }).click();
    await page.getByLabel('Resolution reason').fill('Fixture item removed'); await page.getByLabel('Replacement itemit asset').selectOption('replacement-asset');
    page.once('dialog', dialog => dialog.accept()); await page.getByRole('button', { name: 'Remap asset' }).click(); await expect(page.getByText('Mapping replaced and archived.')).toBeVisible();
    docs = await getDocs(); expect(docs).toHaveLength(1); expect(itemId(docs[0])).toBe('replacement-asset');
    const history = await getDocs(`http://127.0.0.1:${emulatorPort}/v1/projects/${project}/databases/(default)/documents/ifc_item_mapping_history`); expect(history).toHaveLength(1);
    expect(JSON.stringify(history[0])).toContain('UPDATED-SERIAL');
    const reservations = await getDocs(`http://127.0.0.1:${emulatorPort}/v1/projects/${project}/databases/(default)/documents/ifc_item_mapping_assignments`); expect(reservations).toHaveLength(1); expect(reservations[0].fields.itemit_item_id.stringValue).toBe('replacement-asset');
    const apiHistory = await page.evaluate(async () => (await fetch('/api/mappings/history')).json()); expect(JSON.stringify(apiHistory)).toContain('Fixture item removed');
    await page.reload(); await expect(page.getByRole('heading', { name: 'Mapping review' })).toBeVisible();
  } catch (error) {
    throw Error(`Lifecycle test failed during ${stage}: ${error.message}\nIsolated service output:\n${diagnostics}`);
  } finally {
    for (const child of children.reverse()) if (child.pid) spawnSync('taskkill.exe', ['/pid', String(child.pid), '/t', '/f'], { stdio: 'ignore' });
    itemit.closeAllConnections(); indexServer.closeAllConnections(); forwarding.closeAllConnections();
    await Promise.all([new Promise(resolve => itemit.close(resolve)), new Promise(resolve => indexServer.close(resolve)), new Promise(resolve => forwarding.close(resolve))]);
  }
});
