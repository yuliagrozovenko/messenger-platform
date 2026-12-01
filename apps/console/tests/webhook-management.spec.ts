import { test, expect, type Page, type Route } from '@playwright/test';
import { createHmac } from 'node:crypto';
import { spawnSync } from 'node:child_process';

const ALPHA = '11111111-1111-4111-8111-111111111111';
const BETA = '22222222-2222-4222-8222-222222222222';
const ACCOUNT_A = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const ACCOUNT_A2 = 'abababab-abab-4bab-8bab-abababababab';
const ACCOUNT_B = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const ENDPOINT = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc';
const DELIVERY = 'dddddddd-dddd-4ddd-8ddd-dddddddddddd';
const SESSION = 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee';
const SECRET = 'synthetic-webhook-secret-shown-once';
const NOW = '2026-10-07T01:00:00Z';
type Endpoint = { id: string; account_id: string; url: string; enabled: boolean; secret_version: number; previous_secret_version: number | null; previous_secret_expires_at: string | null; created_at: string; transport_mode: string; verification_state: string; verified_at: string | null; schema_version: string };
type Delivery = { id: string; account_id: string; endpoint_id: string; event_id: string; state: string; attempts: number; replay_count: number; cycle_started_at: string; last_http_status: number | null; last_error: string | null };
type Verification = { id: string; endpoint_id: string; state: string; secret_version: number; expires_at: string; last_http_status: number | null; last_error: string | null; finished_at: string | null };

async function backend(page: Page, role = 'owner') {
  const endpoint = (account = ACCOUNT_A): Endpoint => ({ id: account === ACCOUNT_A ? ENDPOINT : 'endpoint-' + account, account_id: account, url: 'http://127.0.0.1:9009/' + account, enabled: true, secret_version: 1, previous_secret_version: null, previous_secret_expires_at: null, created_at: NOW, transport_mode: 'development_loopback', verification_state: 'development_exempt', verified_at: null, schema_version: 'v1' });
  const delivery: Delivery = { id: DELIVERY, account_id: ACCOUNT_A, endpoint_id: ENDPOINT, event_id: 'synthetic-event', state: 'dead_letter', attempts: 12, replay_count: 0, cycle_started_at: NOW, last_http_status: 503, last_error: 'http_status_503' };
  const state = {
    endpoints: [endpoint(), endpoint(ACCOUNT_A2), endpoint(ACCOUNT_B)],
    deliveries: [delivery], replayKeys: new Map<string, number>(),
    loseReplayResponse: false, loseCreateResponse: false,
    holdRotation: false, heldRotation: null as Route | null,
    holdList: false, heldList: null as Route | null,
    verificationJobs: new Map<string, Verification>(), verificationKeys: new Map<string, string>(),
    loseVerificationResponse: false, verificationDisabled: false,
    holdVerification: false, heldVerification: null as Route | null,
    holdVerificationList: false, heldVerificationList: null as Route | null, failVerificationList: false,
    authenticated: false,
    requests: [] as { path: string; query: URLSearchParams; method: string; headers: Record<string, string>; body: Record<string, unknown> | null }[],
  };
  await page.route('**/v1/**', async route => {
    const request = route.request(); const url = new URL(request.url()); const path = url.pathname;
    const method = request.method(); const headers = request.headers(); const workspace = headers['x-workspace-id'];
    const body = request.postData() ? request.postDataJSON() as Record<string, unknown> : null;
    state.requests.push({ path, query: url.searchParams, method, headers, body });
    if (path === '/v1/auth/session') return route.fulfill({ status: state.authenticated ? 200 : 401, json: state.authenticated
      ? { session_id: SESSION, email: 'owner@example.com', csrf_token: 'synthetic-csrf', mfa_verified: true, mfa_enrolled: true }
      : { error: { code: 'session_invalid' } } });
    if (path === '/v1/auth/login') { state.authenticated = true; return route.fulfill({ json: { csrf_token: 'synthetic-csrf', mfa_verified: true } }); }
    if (path === '/v1/auth/me') return route.fulfill({ json: { session_id: SESSION, mfa_verified: true, email: 'owner@example.com' } });
    if (path === '/v1/auth/sessions') return route.fulfill({ json: { items: [{ id: SESSION, created_at: NOW, last_seen_at: NOW, expires_at: '2030-10-07T01:00:00Z' }] } });
    if (path === '/v1/auth/logout' || path === '/v1/auth/sessions/' + SESSION) { state.authenticated = false; return route.fulfill({ status: 204 }); }
    if (path === '/v1/workspaces') return route.fulfill({ json: { items: [{ id: ALPHA, name: 'Alpha', region: 'local', role }, { id: BETA, name: 'Beta', region: 'local', role }] } });
    if (path === '/v1/accounts') return route.fulfill({ json: { items: (workspace === ALPHA ? [ACCOUNT_A, ACCOUNT_A2] : [ACCOUNT_B]).map(id => ({ id, name: 'Account ' + id, connector_type: 'simulator', status: 'connected' })) } });
    if (path === '/v1/api-keys' || path === '/v1/invitations') return route.fulfill({ json: { items: [] } });
    if (path === '/v1/webhook-endpoints' && method === 'GET') {
      if (state.holdList && url.searchParams.get('account_id') === ACCOUNT_A) { state.heldList = route; return; }
      return route.fulfill({ json: { items: state.endpoints.filter(item => item.account_id === url.searchParams.get('account_id')) } });
    }
    if (path === '/v1/webhook-endpoints' && method === 'POST') {
      const created = { ...endpoint(body!.account_id as string), id: 'created-endpoint', url: body!.url as string };
      if (created.url.startsWith('https:')) { created.transport_mode = 'public_https'; created.verification_state = 'pending'; }
      state.endpoints.push(created);
      if (state.loseCreateResponse) { state.loseCreateResponse = false; return route.abort('failed'); }
      return route.fulfill({ status: 201, json: { id: created.id, secret: SECRET, secret_version: 1 } });
    }
    if (path.startsWith('/v1/webhook-endpoints/') && method === 'PATCH') {
      const row = state.endpoints.find(item => item.id === path.split('/').at(-1))!;
      row.enabled = body!.enabled as boolean;
      if (!row.enabled) for (const job of state.verificationJobs.values()) if (job.endpoint_id === row.id && ['pending', 'verifying'].includes(job.state)) { job.state = 'cancelled'; job.last_error = 'endpoint_disabled'; job.finished_at = NOW; }
      return route.fulfill({ json: row });
    }
    if (path.endsWith('/rotate-secret')) {
      const row = state.endpoints.find(item => item.id === path.split('/').at(-2))!;
      row.secret_version += 1;
      row.previous_secret_version = body!.overlap_seconds ? row.secret_version - 1 : null;
      row.previous_secret_expires_at = body!.overlap_seconds ? '2030-10-07T01:00:00Z' : null;
      for (const job of state.verificationJobs.values()) if (job.endpoint_id === row.id && ['pending', 'verifying'].includes(job.state)) { job.state = 'cancelled'; job.last_error = 'secret_rotated'; job.finished_at = NOW; }
      if (state.holdRotation) { state.heldRotation = route; return; }
      return route.fulfill({ json: { id: row.id, secret: SECRET, secret_version: row.secret_version, previous_secret_expires_at: row.previous_secret_expires_at } });
    }
    if (path.endsWith('/verify')) {
      const key = headers['idempotency-key']; const previous = state.verificationKeys.get(key);
      if (state.verificationDisabled && !previous) return route.fulfill({ status: 503, json: { error: { code: 'public_webhooks_disabled' } } });
      const row = state.endpoints.find(item => item.id === path.split('/').at(-2))!;
      if (!previous && Array.from(state.verificationJobs.values()).some(job => job.endpoint_id === row.id && ['pending', 'verifying'].includes(job.state))) return route.fulfill({ status: 409, json: { error: { code: 'verification_in_progress' } } });
      const id = previous ?? 'verification-' + (state.verificationJobs.size + 1);
      if (!previous) {
        state.verificationKeys.set(key, id);
        state.verificationJobs.set(id, { id, endpoint_id: row.id, state: 'pending', secret_version: row.secret_version, expires_at: '2030-10-07T01:05:00Z', last_http_status: null, last_error: null, finished_at: null });
      }
      if (state.holdVerification) { state.heldVerification = route; return; }
      if (state.loseVerificationResponse) { state.loseVerificationResponse = false; return route.abort('failed'); }
      return route.fulfill({ status: 202, json: { ...state.verificationJobs.get(id)!, duplicate: Boolean(previous) } });
    }
    if (path.endsWith('/verifications') && method === 'GET') {
      if (state.holdVerificationList && path.includes(ENDPOINT)) { state.heldVerificationList = route; return; }
      if (state.failVerificationList) return route.fulfill({ status: 503, json: { error: { code: 'storage_unavailable' } } });
      const endpointId = path.split('/').at(-2)!;
      const items = Array.from(state.verificationJobs.values()).filter(job => job.endpoint_id === endpointId).reverse().slice(0, Number(url.searchParams.get('limit') ?? 10));
      return route.fulfill({ json: { items } });
    }
    if (path.includes('/verifications/') && method === 'GET') return route.fulfill({ json: state.verificationJobs.get(path.split('/').at(-1)!) });
    if (path === '/v1/webhook-deliveries') return route.fulfill({ json: { items: state.deliveries.filter(item => item.account_id === url.searchParams.get('account_id')) } });
    if (path.startsWith('/v1/webhook-deliveries/') && method === 'GET') return route.fulfill({ json: state.deliveries.find(item => item.id === path.split('/').at(-1)) });
    if (path.endsWith('/replay')) {
      const row = state.deliveries.find(item => item.id === path.split('/').at(-2))!;
      const key = headers['idempotency-key']; const previous = state.replayKeys.get(key);
      if (!previous) {
        row.replay_count += 1; row.state = 'pending'; row.attempts = 0; row.last_error = null; row.last_http_status = null;
        state.replayKeys.set(key, row.replay_count);
      }
      if (state.loseReplayResponse) { state.loseReplayResponse = false; return route.abort('failed'); }
      return route.fulfill({ status: 202, json: { ...row, replay_number: previous ?? row.replay_count, duplicate: Boolean(previous) } });
    }
    return route.fulfill({ status: 404, json: { error: { code: 'mock_route_not_defined' } } });
  });
  return state;
}

async function login(page: Page) {
  await page.goto('/');
  await page.getByRole('button', { name: 'Вход и регистрация', exact: true }).click();
  await page.getByLabel('Email', { exact: true }).fill('owner@example.com');
  await page.getByLabel('Пароль', { exact: true }).fill('synthetic-password-1234');
  await page.getByRole('button', { name: 'Войти →', exact: true }).click();
  await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(ALPHA);
}
const panel = (page: Page) => page.getByRole('region', { name: 'Управление webhook', exact: true });
const endpointRow = (page: Page, id = ENDPOINT) => panel(page).getByRole('article', { name: 'Адрес webhook ' + id, exact: true });
const deliveryRow = (page: Page, id = DELIVERY) => panel(page).getByRole('article', { name: 'Доставка ' + id, exact: true });
const settle = (page: Page) => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));

test('webhook create, rotate, disable and details are account scoped and secrets stay in memory', async ({ page }) => {
  const state = await backend(page); await login(page);
  await expect(endpointRow(page)).toBeVisible();
  await panel(page).getByLabel('URL webhook', { exact: true }).fill('http://127.0.0.1:9009/new');
  await panel(page).getByRole('button', { name: 'Создать адрес webhook', exact: true }).click();
  await expect(panel(page).getByLabel('Секрет webhook: сохраните сейчас', { exact: true })).toHaveValue(SECRET);
  await expect(endpointRow(page, 'created-endpoint')).toBeVisible();
  await panel(page).getByRole('button', { name: 'Скрыть секрет webhook', exact: true }).click();
  await panel(page).getByRole('button', { name: 'Обновить webhook', exact: true }).click();
  await expect(panel(page).getByLabel('Секрет webhook: сохраните сейчас', { exact: true })).toHaveCount(0);
  const overlap = panel(page).getByRole('spinbutton', { name: /^Срок действия прежнего секрета после замены, секунды/ });
  await overlap.fill('3601'); await expect(endpointRow(page).getByRole('button', { name: 'Заменить секрет webhook', exact: true })).toBeDisabled();
  await overlap.fill('0');
  await endpointRow(page).getByRole('button', { name: 'Заменить секрет webhook', exact: true }).click();
  await expect(panel(page).getByLabel('Секрет webhook: сохраните сейчас', { exact: true })).toHaveValue(SECRET);
  await expect(endpointRow(page)).toContainText('Версия секрета: 2');
  await endpointRow(page).getByRole('button', { name: 'Отключить адрес', exact: true }).click();
  await expect(endpointRow(page).getByRole('button', { name: 'Включить адрес', exact: true })).toBeVisible();
  await expect(deliveryRow(page).getByRole('button', { name: 'Запросить replay', exact: true })).toBeDisabled();
  await endpointRow(page).getByRole('button', { name: 'Включить адрес', exact: true }).click();
  await expect(deliveryRow(page).getByRole('button', { name: 'Запросить replay', exact: true })).toBeEnabled();
  await deliveryRow(page).getByRole('button', { name: 'Подробности доставки', exact: true }).click();
  await expect(panel(page).getByLabel('Подробности webhook', { exact: true })).toContainText('synthetic-event');
  await page.getByRole('button', { name: 'EN', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Webhook management', exact: true })).toBeVisible();
  const mutations = state.requests.filter(item => item.path.includes('/webhook-') && item.method !== 'GET');
  expect(mutations.map(item => item.body)).toEqual([{ account_id: ACCOUNT_A, url: 'http://127.0.0.1:9009/new' }, { overlap_seconds: 0 }, { enabled: false }, { enabled: true }]);
  for (const request of mutations) {
    expect(request.headers['x-workspace-id']).toBe(ALPHA);
    expect(request.headers['x-csrf-token']).toBe('synthetic-csrf');
    expect(request.headers.authorization).toBeUndefined();
  }
  expect(state.requests.filter(item => ['/v1/webhook-endpoints', '/v1/webhook-deliveries'].includes(item.path) && item.method === 'GET').every(item => item.query.get('account_id') === ACCOUNT_A)).toBeTruthy();
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
  await page.getByRole('button', { name: 'Dismiss webhook secret', exact: true }).click();
  await page.screenshot({ path: '../../work/console-webhook-management.png', fullPage: true, animations: 'disabled' });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await expect(page.getByRole('button', { name: 'Refresh webhooks', exact: true })).toBeVisible();
  await page.screenshot({ path: '../../work/console-webhook-management-mobile.png', fullPage: true, animations: 'disabled' });
});

test('an uncertain replay preserves its key across refresh and pending state, then a new cycle gets a new key', async ({ page }) => {
  const state = await backend(page); state.loseReplayResponse = true; await login(page);
  await deliveryRow(page).getByRole('button', { name: 'Запросить replay', exact: true }).click();
  await expect(panel(page).getByRole('alert')).toContainText('Запрос мог быть принят');
  expect(state.requests.filter(item => item.path.endsWith('/replay'))).toHaveLength(1);
  await panel(page).getByRole('button', { name: 'Обновить webhook', exact: true }).click();
  await expect(deliveryRow(page)).toContainText('pending');
  await deliveryRow(page).getByRole('button', { name: 'Повторить тот же запрос', exact: true }).click();
  await expect(panel(page).getByRole('status')).toContainText('Прежний запрос подтверждён');
  await expect(deliveryRow(page).getByRole('button', { name: 'Запросить replay', exact: true })).toBeDisabled();
  const replays = state.requests.filter(item => item.path.endsWith('/replay'));
  expect(replays).toHaveLength(2);
  expect(replays[0].headers['idempotency-key']).toBeTruthy();
  expect(replays[1].headers['idempotency-key']).toBe(replays[0].headers['idempotency-key']);
  expect(state.replayKeys.size).toBe(1);
  state.deliveries[0].state = 'delivered';
  await panel(page).getByRole('button', { name: 'Обновить webhook', exact: true }).click();
  await deliveryRow(page).getByRole('button', { name: 'Запросить replay', exact: true }).click();
  await expect(panel(page).getByRole('status')).toContainText('Номер replay: 2');
  expect(state.requests.filter(item => item.path.endsWith('/replay'))[2].headers['idempotency-key']).not.toBe(replays[0].headers['idempotency-key']);
  expect(state.replayKeys.size).toBe(2);
});

test('lost create response does not auto-create twice and gives reconciliation instructions', async ({ page }) => {
  const state = await backend(page); state.loseCreateResponse = true; await login(page);
  await panel(page).getByLabel('URL webhook', { exact: true }).fill('http://127.0.0.1:9009/lost-response');
  await panel(page).getByRole('button', { name: 'Создать адрес webhook', exact: true }).click();
  await expect(panel(page).getByRole('alert')).toContainText('Результат изменения неизвестен');
  await expect(panel(page).getByLabel('Секрет webhook: сохраните сейчас', { exact: true })).toHaveCount(0);
  await panel(page).getByRole('button', { name: 'Обновить webhook', exact: true }).click();
  await expect(endpointRow(page, 'created-endpoint')).toContainText('lost-response');
  expect(state.requests.filter(item => item.path === '/v1/webhook-endpoints' && item.method === 'POST')).toHaveLength(1);
});

test('retry confirmation reports the current completed delivery without starting another cycle', async ({ page }) => {
  const state = await backend(page, 'admin'); state.loseReplayResponse = true; await login(page);
  await deliveryRow(page).getByRole('button', { name: 'Запросить replay', exact: true }).click();
  await expect(panel(page).getByRole('alert')).toContainText('Запрос мог быть принят');
  state.deliveries[0].state = 'delivered';
  state.deliveries[0].last_http_status = 204;
  await deliveryRow(page).getByRole('button', { name: 'Повторить тот же запрос', exact: true }).click();
  await expect(panel(page).getByRole('status')).toContainText('Сервер подтвердил доставку');
  await expect(panel(page).getByRole('status')).not.toContainText('Доставка ещё не подтверждена');
  expect(state.replayKeys.size).toBe(1);
  expect(state.deliveries[0].replay_count).toBe(1);
});

for (const context of ['account', 'workspace', 'session'] as const) {
  test('late rotation response cannot reveal a secret after ' + context + ' changes', async ({ page }) => {
    const state = await backend(page); state.holdRotation = true; await login(page);
    await endpointRow(page).getByRole('button', { name: 'Заменить секрет webhook', exact: true }).click();
    await expect.poll(() => Boolean(state.heldRotation)).toBeTruthy();
    if (context === 'account') {
      await page.getByRole('combobox', { name: 'Аккаунт', exact: true }).selectOption(ACCOUNT_A2);
      await expect(endpointRow(page, 'endpoint-' + ACCOUNT_A2)).toBeVisible();
    } else if (context === 'workspace') {
      await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(BETA);
      await expect(endpointRow(page, 'endpoint-' + ACCOUNT_B)).toBeVisible();
    } else {
      await page.getByRole('button', { name: 'Завершить эту сессию', exact: true }).click();
      await expect(page.getByRole('button', { name: 'Войти →', exact: true })).toBeVisible();
    }
    await state.heldRotation!.fulfill({ json: { id: ENDPOINT, secret: SECRET, secret_version: 2 } });
    await settle(page);
    await expect(page.getByLabel('Секрет webhook: сохраните сейчас', { exact: true })).toHaveCount(0);
    await expect(endpointRow(page)).toHaveCount(0);
    await expect(page.getByRole('alert')).toHaveCount(0);
    expect(state.requests.filter(item => item.path.endsWith('/rotate-secret'))).toHaveLength(1);
  });
}

test('a late account list cannot replace the selected account webhook data', async ({ page }) => {
  const state = await backend(page); await login(page);
  await expect(endpointRow(page)).toBeVisible();
  state.holdList = true;
  await panel(page).getByRole('button', { name: 'Обновить webhook', exact: true }).click();
  await expect.poll(() => Boolean(state.heldList)).toBeTruthy();
  await page.getByRole('combobox', { name: 'Аккаунт', exact: true }).selectOption(ACCOUNT_A2);
  await expect(endpointRow(page, 'endpoint-' + ACCOUNT_A2)).toBeVisible();
  await state.heldList!.fulfill({ json: { items: state.endpoints.filter(item => item.account_id === ACCOUNT_A) } });
  await settle(page);
  await expect(endpointRow(page)).toHaveCount(0);
  await expect(deliveryRow(page)).toHaveCount(0);
});

test('new replay is unavailable for pending, exhausted and disabled-endpoint deliveries', async ({ page }) => {
  const state = await backend(page);
  state.deliveries = [
    { ...state.deliveries[0], id: 'pending', state: 'pending' },
    { ...state.deliveries[0], id: 'exhausted', replay_count: 10 },
    { ...state.deliveries[0], id: 'disabled', endpoint_id: 'disabled-endpoint' },
  ];
  state.endpoints.push({ ...state.endpoints[0], id: 'disabled-endpoint', enabled: false });
  await login(page);
  for (const id of ['pending', 'exhausted', 'disabled']) await expect(deliveryRow(page, id).getByRole('button', { name: 'Запросить replay', exact: true })).toBeDisabled();
  expect(state.requests.filter(item => item.path.endsWith('/replay'))).toHaveLength(0);
});

for (const role of ['operator', 'developer', 'billing_viewer']) {
  test(role + ' does not mount or fetch webhook management', async ({ page }) => {
    const state = await backend(page, role); await login(page);
    await expect(page.getByRole('combobox', { name: 'Выбрать пространство', exact: true })).toHaveValue(ALPHA);
    await expect(panel(page)).toHaveCount(0);
    expect(state.requests.filter(item => item.path.startsWith('/v1/webhook-'))).toHaveLength(0);
  });
}

type BackendState = Awaited<ReturnType<typeof backend>>;
function publicEndpoint(state: BackendState) {
  Object.assign(state.endpoints[0], { url: 'https://receiver.example/webhook', transport_mode: 'public_https', verification_state: 'pending' });
}
function verificationJob(state: BackendState, status = 'pending', id = 'restored-verification') {
  const job: Verification = { id, endpoint_id: ENDPOINT, state: status, secret_version: 1, expires_at: '2030-10-07T01:05:00Z', last_http_status: null, last_error: null, finished_at: null };
  state.verificationJobs.set(id, job);
  return job;
}
const verifyButton = (page: Page, id = ENDPOINT) => endpointRow(page, id).getByRole('button', { name: 'Отправить подписанное тестовое событие', exact: true });
const verificationPosts = (state: BackendState) => state.requests.filter(item => item.path.endsWith('/verify'));
async function readyReceiver(page: Page, id = ENDPOINT) {
  await endpointRow(page, id).getByRole('checkbox', { name: /^Секрет сохранён и установлен на получателе/ }).check();
}

test('public HTTPS creation sends no verification until secret copied, receiver configured and explicit start', async ({ page, context }) => {
  const state = await backend(page); await context.grantPermissions(['clipboard-read', 'clipboard-write']); await login(page);
  await panel(page).getByLabel('URL webhook', { exact: true }).fill('https://receiver.example/new');
  await panel(page).getByRole('button', { name: 'Создать адрес webhook', exact: true }).click();
  const row = endpointRow(page, 'created-endpoint');
  await expect(row).toContainText('public_https');
  await expect(row).toContainText('pending');
  expect(verificationPosts(state)).toHaveLength(0);
  await expect(verifyButton(page, 'created-endpoint')).toBeDisabled();
  await expect(row.getByRole('checkbox')).toBeDisabled();
  await panel(page).getByRole('button', { name: 'Скопировать секрет webhook', exact: true }).click();
  await expect(row.getByRole('checkbox')).toBeEnabled();
  await expect(verifyButton(page, 'created-endpoint')).toBeDisabled();
  await readyReceiver(page, 'created-endpoint');
  await verifyButton(page, 'created-endpoint').click();
  await expect(panel(page).getByRole('status')).toContainText('Владение ещё не подтверждено');
  await expect(verifyButton(page, 'created-endpoint')).toBeDisabled();
  expect(verificationPosts(state)).toHaveLength(1);
  const request = verificationPosts(state)[0];
  expect(request.headers['idempotency-key']).toBeTruthy();
  expect(request.headers['x-workspace-id']).toBe(ALPHA);
  expect(request.headers['x-csrf-token']).toBe('synthetic-csrf');
  const job = Array.from(state.verificationJobs.values())[0];
  Object.assign(job, { state: 'succeeded', last_http_status: 204, finished_at: NOW });
  Object.assign(state.endpoints.find(item => item.id === 'created-endpoint')!, { verification_state: 'verified', verified_at: NOW });
  await row.getByRole('button', { name: 'Обновить статус проверки', exact: true }).click();
  await expect(row).toContainText('verified');
  await expect(row).toContainText('succeeded');
  expect(verificationPosts(state)).toHaveLength(1);
  await panel(page).getByRole('button', { name: 'Скрыть секрет webhook', exact: true }).click();
  await panel(page).getByText('Как настроить получатель проверки', { exact: true }).click();
  await expect(panel(page).locator('pre')).toContainText('mp-webhook-verification-v1\\n');
  await expect(panel(page).locator('pre')).toContainText('hmac.compare_digest');
  const receiverCode = await panel(page).locator('pre').innerText();
  const timestamp = String(Math.floor(Date.now() / 1000));
  const event = { schema_version: 'v1', event_type: 'webhook.verification', synthetic: true, endpoint_id: ENDPOINT,
    verification_id: 'synthetic-verification-id', challenge: 'synthetic-challenge', expires_at: new Date(Date.now() + 300_000).toISOString() };
  const signedCase = (body: object, stamp: string, invalid = false) => {
    const raw = Buffer.from(JSON.stringify(body));
    return { body_hex: raw.toString('hex'), timestamp: stamp, signature: invalid ? 'v1=' + '0'.repeat(64)
      : 'v1=' + createHmac('sha256', SECRET).update(Buffer.concat([Buffer.from('v1.' + stamp + '.'), raw])).digest('hex') };
  };
  const fixture = { secret: SECRET, cases: [signedCase(event, timestamp), signedCase(event, timestamp, true),
    signedCase(event, String(Number(timestamp) - 600)), signedCase({ ...event, expires_at: '2020-01-01T00:00:00Z' }, timestamp)] };
  // Execute the actual rendered, copyable snippet with assertions disabled.
  const execution = spawnSync('../../.venv/Scripts/python.exe', ['-O', '-c', receiverCode + '\nimport sys\nf=json.load(sys.stdin)\nresults=[]\nfor c in f["cases"]:\n    try:\n        results.append(verification_proof(bytes.fromhex(c["body_hex"]), c["timestamp"], c["signature"], f["secret"]))\n    except (ValueError, KeyError, TypeError):\n        results.append("rejected")\nprint(json.dumps(results))\n'], { input: JSON.stringify(fixture), encoding: 'utf8' });
  expect(execution.status, execution.stderr).toBe(0);
  const proofInput = ['mp-webhook-verification-v1', event.endpoint_id, event.verification_id, event.challenge].join('\n');
  expect(JSON.parse(execution.stdout)).toEqual(['v1=' + createHmac('sha256', SECRET).update(proofInput).digest('hex'), 'rejected', 'rejected', 'rejected']);
  await page.screenshot({ path: '../../work/console-webhook-verification.png', fullPage: true, animations: 'disabled' });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({ path: '../../work/console-webhook-verification-mobile.png', fullPage: true, animations: 'disabled' });
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
});

test('reload restores latest active verification by GET and never sends a new test', async ({ page }) => {
  const state = await backend(page); publicEndpoint(state);
  verificationJob(state, 'failed', 'old-failed'); verificationJob(state, 'verifying', 'new-active');
  await login(page);
  await expect(endpointRow(page)).toContainText('new-active');
  await expect(endpointRow(page)).not.toContainText('old-failed');
  await page.reload();
  await expect(endpointRow(page)).toContainText('new-active');
  await readyReceiver(page);
  await expect(verifyButton(page)).toBeDisabled();
  await expect(deliveryRow(page).getByRole('button', { name: 'Запросить replay', exact: true })).toBeDisabled();
  const reads = state.requests.filter(item => item.path.endsWith('/verifications'));
  expect(reads.length).toBeGreaterThanOrEqual(2);
  expect(reads.every(item => item.method === 'GET' && item.query.get('limit') === '1' && item.headers['x-workspace-id'] === ALPHA)).toBeTruthy();
  expect(verificationPosts(state)).toHaveLength(0);
});

test('uncertain verification keeps one idempotency key across GET refresh and confirms existing completed job', async ({ page }) => {
  const state = await backend(page); publicEndpoint(state); state.loseVerificationResponse = true; await login(page);
  await readyReceiver(page); await verifyButton(page).click();
  await expect(panel(page).getByRole('alert')).toContainText('Задание могло быть принято');
  expect(verificationPosts(state)).toHaveLength(1);
  await panel(page).getByRole('button', { name: 'Обновить webhook', exact: true }).click();
  await expect(endpointRow(page)).toContainText('verification-1');
  const job = state.verificationJobs.get('verification-1')!;
  Object.assign(job, { state: 'succeeded', last_http_status: 204, finished_at: NOW });
  Object.assign(state.endpoints[0], { verification_state: 'verified', verified_at: NOW });
  await endpointRow(page).getByRole('button', { name: 'Повторить тот же запрос проверки', exact: true }).click();
  await expect(panel(page).getByRole('status')).toContainText('Сервер подтвердил проверку получателя');
  await expect(endpointRow(page)).toContainText('succeeded');
  expect(verificationPosts(state)).toHaveLength(2);
  expect(verificationPosts(state)[0].headers['idempotency-key']).toBe(verificationPosts(state)[1].headers['idempotency-key']);
  expect(state.verificationKeys.size).toBe(1);
});

test('default-off public delivery explains 503 and does not claim verification was queued', async ({ page }) => {
  const state = await backend(page); publicEndpoint(state); state.verificationDisabled = true; await login(page);
  await readyReceiver(page); await verifyButton(page).click();
  await expect(panel(page).getByRole('alert')).toContainText('Публичные webhook отключены на сервере');
  await expect(panel(page).getByRole('alert')).toContainText('новое задание не создано');
  await expect(panel(page).getByRole('status')).toHaveCount(0);
  await expect(endpointRow(page).getByLabel('Задание проверки ' + ENDPOINT, { exact: true })).toHaveCount(0);
  expect(state.verificationJobs.size).toBe(0);
  await expect(verifyButton(page)).toBeEnabled();
  expect(verificationPosts(state)).toHaveLength(1);
});

test('failed proof stays pending and only a new explicit test gets a fresh key', async ({ page }) => {
  const state = await backend(page); publicEndpoint(state); await login(page);
  await readyReceiver(page); await verifyButton(page).click();
  await expect(endpointRow(page)).toContainText('verification-1');
  const first = state.verificationJobs.get('verification-1')!;
  Object.assign(first, { state: 'failed', last_http_status: 204, last_error: 'verification_proof_invalid', finished_at: NOW });
  await endpointRow(page).getByRole('button', { name: 'Обновить статус проверки', exact: true }).click();
  await expect(endpointRow(page)).toContainText('verification_proof_invalid');
  await expect(endpointRow(page)).toContainText('pending');
  expect(verificationPosts(state)).toHaveLength(1);
  await verifyButton(page).click();
  await expect(endpointRow(page)).toContainText('verification-2');
  expect(verificationPosts(state)[1].headers['idempotency-key']).not.toBe(verificationPosts(state)[0].headers['idempotency-key']);
  expect(state.verificationKeys.size).toBe(2);
});

for (const action of ['rotate', 'disable'] as const) {
  test(action + ' cancels pending verification and requires receiver setup before another test', async ({ page, context }) => {
    const state = await backend(page); publicEndpoint(state); await context.grantPermissions(['clipboard-read', 'clipboard-write']); await login(page);
    await readyReceiver(page); await verifyButton(page).click();
    await expect(endpointRow(page)).toContainText('verification-1');
    if (action === 'rotate') {
      await endpointRow(page).getByRole('button', { name: 'Заменить секрет webhook', exact: true }).click();
      await expect(endpointRow(page)).toContainText('secret_rotated');
      await expect(endpointRow(page).getByRole('checkbox')).not.toBeChecked();
      await expect(endpointRow(page).getByRole('checkbox')).toBeDisabled();
      await panel(page).getByRole('button', { name: 'Скопировать секрет webhook', exact: true }).click();
    } else {
      await endpointRow(page).getByRole('button', { name: 'Отключить адрес', exact: true }).click();
      await expect(endpointRow(page)).toContainText('endpoint_disabled');
      await expect(verifyButton(page)).toBeDisabled();
      await endpointRow(page).getByRole('button', { name: 'Включить адрес', exact: true }).click();
    }
    await expect(verifyButton(page)).toBeDisabled();
    await expect(endpointRow(page)).toContainText('cancelled');
    expect(verificationPosts(state)).toHaveLength(1);
    await readyReceiver(page); await verifyButton(page).click();
    await expect(endpointRow(page)).toContainText('verification-2');
    expect(verificationPosts(state)[1].headers['idempotency-key']).not.toBe(verificationPosts(state)[0].headers['idempotency-key']);
  });
}

for (const changed of ['account', 'workspace', 'session'] as const) {
  test('late verification result cannot restore state after ' + changed + ' changes', async ({ page }) => {
    const state = await backend(page); publicEndpoint(state); state.holdVerification = true; await login(page);
    await readyReceiver(page); await verifyButton(page).click();
    await expect.poll(() => Boolean(state.heldVerification)).toBeTruthy();
    if (changed === 'account') await page.getByRole('combobox', { name: 'Аккаунт', exact: true }).selectOption(ACCOUNT_A2);
    else if (changed === 'workspace') await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(BETA);
    else await page.getByRole('button', { name: 'Завершить эту сессию', exact: true }).click();
    await expect(endpointRow(page)).toHaveCount(0);
    await state.heldVerification!.fulfill({ status: 202, json: { ...state.verificationJobs.get('verification-1')!, duplicate: false } });
    await settle(page);
    await expect(page.getByLabel('Задание проверки ' + ENDPOINT, { exact: true })).toHaveCount(0);
    await expect(page.getByRole('alert')).toHaveCount(0);
    expect(verificationPosts(state)).toHaveLength(1);
  });
}

test('late verification list cannot leak old workspace job after switching', async ({ page }) => {
  const state = await backend(page); publicEndpoint(state); verificationJob(state); state.holdVerificationList = true; await login(page);
  await expect.poll(() => Boolean(state.heldVerificationList)).toBeTruthy();
  await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(BETA);
  await expect(endpointRow(page, 'endpoint-' + ACCOUNT_B)).toBeVisible();
  await state.heldVerificationList!.fulfill({ json: { items: Array.from(state.verificationJobs.values()) } });
  await settle(page);
  await expect(page.getByLabel('Задание проверки ' + ENDPOINT, { exact: true })).toHaveCount(0);
  await expect(page.getByRole('alert')).toHaveCount(0);
  expect(verificationPosts(state)).toHaveLength(0);
});

test('unreadable verification history prevents a new test until a successful manual refresh', async ({ page }) => {
  const state = await backend(page); publicEndpoint(state); state.failVerificationList = true; await login(page);
  await expect(panel(page).getByRole('alert')).toContainText('storage_unavailable');
  await readyReceiver(page); await expect(verifyButton(page)).toBeDisabled();
  state.failVerificationList = false;
  await panel(page).getByRole('button', { name: 'Обновить webhook', exact: true }).click();
  await expect(verifyButton(page)).toBeEnabled();
  expect(verificationPosts(state)).toHaveLength(0);
});
