import { test, expect, type Page, type Route } from '@playwright/test';

const WORKSPACE = '11111111-1111-4111-8111-111111111111';
const SECOND = '22222222-2222-4222-8222-222222222222';
const ACCOUNT = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const SESSION = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const SUBSCRIPTION = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc';
const PLAN = 'dddddddd-dddd-4ddd-8ddd-dddddddddddd';
const CSRF = 'synthetic-billing-csrf';
type Request = { path: string; method: string; body: Record<string, unknown>; key?: string; headers: Record<string, string> };
function subscription(id = SUBSCRIPTION) {
  return { id, state: 'trialing', plan_version_id: PLAN, billing_mode: 'fake', synthetic: true, control_version: 1,
    cancel_at_period_end: false, current_period: { id: 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee', kind: 'trial', begins_at: '2026-10-11T00:00:00Z', ends_at: '2026-10-25T00:00:00Z', send_limit: 500, reserved: 7, committed: 13 },
    entitlements: { account_slots: 3, operator_seats: 4, storage_bytes: 1073741824 },
    allocations: { accounts: { reserved: 1, allocated: 1, available: 1 }, seats: { reserved: 1, allocated: 2, available: 1 } },
    allowed_actions: ['cancel_at_period_end'] };
}
const catalog = { billing_mode: 'fake', payment_available: false, items: [{ id: PLAN, code: 'demo_team', version: 1, name: 'Demo Team', trial_days: 14, period_days: 30, included_account_slots: 3, included_operator_seats: 4, send_limit: 500, storage_bytes_limit: 1073741824, synthetic: true,
  prices: ['RUB', 'USD'].map(currency => ({ currency, precision: 2, base_amount_minor: 10001, extra_slot_amount_minor: 2501, extra_seat_amount_minor: 1001, effective_from: '2026-10-11T00:00:00Z' })) }] };
async function backend(page: Page, role = 'owner') {
  const state = { role, meStatus: 200, mfaVerified: true, accessStatus: 200, requests: [] as Request[], subscription: subscription(), second: subscription('fafafafa-fafa-4afa-8afa-fafafafafafa'),
    holdSubscription: false, held: [] as Route[], failCancelOnce: false, malformedOnce: false, conflict: false,
    catalogResponse: undefined as unknown, subscriptionResponse: undefined as unknown, invalidCancelOnce: undefined as unknown,
    holdCancel: false, commits: 0, keys: new Map<string, ReturnType<typeof subscription>>(), reads: 0 };
  const me = { id: 'abababab-abab-4bab-8bab-abababababab', email: 'synthetic-billing@example.com', csrf_token: CSRF, session_id: SESSION,
    mfa_verified: true, mfa_enrolled: true, authentication_method: 'totp', expires_at: '2030-10-11T00:00:00Z', authenticated_at: '2026-10-11T00:00:00Z' };
  await page.route('**/v1/**', async route => {
    const req = route.request(), path = new URL(req.url()).pathname, method = req.method();
    const request = { path, method, body: req.postDataJSON() ?? {}, key: req.headers()['idempotency-key'], headers: req.headers() };
    state.requests.push(request);
    if (path === '/v1/auth/session' || path === '/v1/auth/me') return route.fulfill({ status: state.meStatus, json: state.meStatus === 200 ? { ...me, mfa_verified: state.mfaVerified } : { error: { code: 'session_invalid' } } });
    if (path === '/v1/workspaces') return route.fulfill({ json: { items: [WORKSPACE, SECOND].map((id, i) => ({ id, name: i ? 'Second workspace' : 'Billing workspace', region: 'local', role: state.role })) } });
    if (path === '/v1/accounts') return route.fulfill({ json: { items: [{ id: ACCOUNT, name: 'Synthetic account', connector_type: 'simulator', status: 'connected' }] } });
    if (path === '/v1/auth/sessions') return route.fulfill({ json: { items: [{ id: SESSION, expires_at: me.expires_at, created_at: me.authenticated_at, last_seen_at: me.authenticated_at }] } });
    if (['/v1/api-keys', '/v1/invitations', '/v1/webhook-endpoints', '/v1/webhook-deliveries', '/v1/messages'].includes(path)) return route.fulfill({ json: { items: [] } });
    if (path === '/v1/usage') return route.fulfill({ json: { synthetic: true } });
    if (path === '/v1/auth/logout') { state.meStatus = 401; return route.fulfill({ status: 204 }); }
    if (path.startsWith('/v1/billing/')) {
      if (state.accessStatus !== 200) return route.fulfill({ status: state.accessStatus, json: { error: { code: 'billing_access_changed' } } });
      if (path === '/v1/billing/catalog') return route.fulfill({ json: state.catalogResponse ?? catalog });
      if (method === 'GET' && ['/v1/billing/invoices', '/v1/billing/checkouts', '/v1/billing/refunds', '/v1/billing/disputes', '/v1/billing/financial-blocks'].includes(path)) return route.fulfill({ json: { items: [], synthetic: true } });
      const current = request.headers['x-workspace-id'] === SECOND ? state.second : state.subscription;
      current.allowed_actions = state.role === 'owner' && !current.cancel_at_period_end ? ['cancel_at_period_end'] : [];
      if (path === '/v1/billing/subscription' && method === 'GET') {
        state.reads += 1;
        if (state.holdSubscription) { state.held.push(route); return; }
        return route.fulfill({ json: state.subscriptionResponse ?? current });
      }
      if (path === '/v1/billing/subscription/cancel' && method === 'POST') {
        if (state.holdCancel) { state.held.push(route); return; }
        if (state.keys.has(request.key!)) return route.fulfill({ json: state.keys.get(request.key!) });
        if (state.conflict || request.body.expected_version !== current.control_version) {
          state.conflict = false; current.control_version += 1;
          return route.fulfill({ status: 409, json: { error: { code: 'billing_state_conflict' }, subscription: current } });
        }
        state.commits += 1; current.cancel_at_period_end = true; current.control_version += 1; current.allowed_actions = [];
        const result = structuredClone(current); state.keys.set(request.key!, result);
        if (state.failCancelOnce) { state.failCancelOnce = false; return route.abort('failed'); }
        if (state.malformedOnce) { state.malformedOnce = false; return route.fulfill({ status: 200, body: '{' }); }
        if (state.invalidCancelOnce !== undefined) {
          const invalid = state.invalidCancelOnce; state.invalidCancelOnce = undefined;
          return route.fulfill({ json: invalid });
        }
        return route.fulfill({ json: result });
      }
    }
    return route.fulfill({ status: 404, json: { error: { code: 'undefined_mock_route' } } });
  });
  return state;
}
async function openBilling(page: Page, workspace = WORKSPACE) {
  await page.goto(`/?workspace=${workspace}&view=billing`);
  await expect(page.getByRole('heading', { name: 'Подписка и лимиты', exact: true })).toBeVisible();
  await expect(page.getByLabel('Состояние подписки')).toContainText('Demo Team');
}
const cancels = (state: Awaited<ReturnType<typeof backend>>) => state.requests.filter(item => item.method === 'POST' && item.path.endsWith('/subscription/cancel'));

test('finite demo subscription renders factual caps, period usage and honest payment availability', async ({ page }) => {
  const state = await backend(page); await openBilling(page);
  const view = page.getByLabel('Подписка и лимиты', { exact: true });
  await expect(view).toContainText('Локальный тестовый режим. Новые счета и денежные действия отключены; сохранённая история доступна.');
  await expect(view).toContainText('fake · synthetic');
  await expect(view).toContainText('Пробный период');
  await expect(view).toContainText('13 / 500');
  await expect(view).toContainText('480');
  await expect(view).toContainText('Объём хранения пока не измеряется.');
  await expect(view).toContainText('RUB · тестовая цена');
  await expect(view).toContainText('USD · тестовая цена');
  await expect(view).toContainText('100,01');
  await expect(view.getByRole('button', { name: /Оплатить|Купить|Создать счёт/ })).toHaveCount(0);
  const reads = state.requests.filter(item => item.path.startsWith('/v1/billing/'));
  expect(reads.length).toBeGreaterThanOrEqual(2);
  for (const request of reads) { expect(request.headers['x-workspace-id']).toBe(WORKSPACE); expect(request.headers.authorization).toBeUndefined(); }
  expect(await page.evaluate(() => ({ local: localStorage.length, session: sessionStorage.length }))).toEqual({ local: 0, session: 0 });
});

test('English currency precision and dates remain readable on a narrow screen', async ({ page }) => {
  await backend(page); await page.setViewportSize({ width: 390, height: 844 }); await openBilling(page);
  await page.getByRole('button', { name: 'EN', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Subscription and limits', exact: true })).toBeVisible();
  await expect(page.getByLabel('Demo plans')).toContainText('$100.01');
  await expect(page.getByLabel('Subscription state')).toContainText('UTC');
  await expect(page.getByLabel('Subscription and limits', { exact: true })).toContainText('Storage usage is not currently measured.');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
});

test('owner cancellation uses cookie scope, CSRF, CAS and one persisted request key', async ({ page }) => {
  const state = await backend(page); await openBilling(page);
  await page.getByRole('button', { name: 'Отменить на конец периода', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('Отмена на конец периода сохранена.');
  await expect(page.getByLabel('Состояние подписки')).toContainText('Отмена запланирована на конец текущего периода.');
  expect(cancels(state)).toHaveLength(1);
  const request = cancels(state)[0]; expect(request.body).toEqual({ expected_version: 1 });
  expect(request.key).toMatch(/^[0-9a-f-]{36}$/); expect(request.headers['x-csrf-token']).toBe(CSRF); expect(request.headers['x-workspace-id']).toBe(WORKSPACE); expect(request.headers.authorization).toBeUndefined();
  await page.reload();
  await expect(page.getByLabel('Состояние подписки')).toContainText('Отмена запланирована на конец текущего периода.');
  await expect(page.getByRole('button', { name: 'Отменить на конец периода', exact: true })).toHaveCount(0);
  expect(state.commits).toBe(1);
});

for (const failure of ['lost', 'malformed'] as const) test(`${failure} cancellation response retries the frozen version and key after status poll`, async ({ page }) => {
  await page.clock.install(); const state = await backend(page); state.failCancelOnce = failure === 'lost'; state.malformedOnce = failure === 'malformed';
  await openBilling(page); await page.getByRole('button', { name: 'Отменить на конец периода', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Повторить прежний запрос', exact: true })).toBeVisible();
  const original = cancels(state)[0]; await page.clock.fastForward(5100);
  await expect(page.getByLabel('Состояние подписки')).toContainText('Отмена запланирована на конец текущего периода.');
  await page.getByRole('button', { name: 'Повторить прежний запрос', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('Отмена на конец периода сохранена.');
  expect(cancels(state)).toHaveLength(2); expect(cancels(state)[1].body).toEqual(original.body); expect(cancels(state)[1].key).toBe(original.key); expect(state.commits).toBe(1);
});

const canceled = () => ({ ...subscription(), cancel_at_period_end: true, control_version: 2, allowed_actions: [] });
const invalidCancellations: [string, () => unknown][] = [
  ['empty object', () => ({})],
  ['another subscription', () => ({ ...canceled(), id: SECOND })],
  ['unconfirmed cancellation', () => ({ ...canceled(), cancel_at_period_end: false })],
  ['unexpected version', () => ({ ...canceled(), control_version: 3 })],
  ['unsafe integer version', () => ({ ...canceled(), control_version: Number.MAX_SAFE_INTEGER + 1 })],
];
for (const [name, invalid] of invalidCancellations) test(`200 cancellation with ${name} retains the exact request for a confirmed replay`, async ({ page }) => {
  const state = await backend(page); state.invalidCancelOnce = invalid(); await openBilling(page);
  await page.getByRole('button', { name: 'Отменить на конец периода', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('response_unconfirmed');
  await expect(page.getByRole('status')).toHaveCount(0);
  const original = cancels(state)[0]; expect(state.commits).toBe(1);
  await page.getByRole('button', { name: 'Повторить прежний запрос', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('Отмена на конец периода сохранена.');
  await expect(page.getByRole('button', { name: 'Повторить прежний запрос', exact: true })).toHaveCount(0);
  expect(cancels(state)).toHaveLength(2);
  expect(cancels(state)[1].body).toEqual(original.body); expect(cancels(state)[1].key).toBe(original.key);
  expect(state.commits).toBe(1);
});

test('an older confirmed replay preserves a newer polled subscription view', async ({ page }) => {
  await page.clock.install(); const state = await backend(page); state.failCancelOnce = true; await openBilling(page);
  await page.getByRole('button', { name: 'Отменить на конец периода', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Повторить прежний запрос', exact: true })).toBeVisible();
  const original = cancels(state)[0]; state.subscription.control_version = 4;
  await page.clock.fastForward(5100);
  await expect(page.getByLabel('Состояние подписки')).toContainText('Версия состояния4');
  await page.getByRole('button', { name: 'Повторить прежний запрос', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('Отмена на конец периода сохранена.');
  await expect(page.getByLabel('Состояние подписки')).toContainText('Версия состояния4');
  expect(cancels(state)[1].body).toEqual(original.body); expect(cancels(state)[1].key).toBe(original.key); expect(state.commits).toBe(1);
});

type MockState = Awaited<ReturnType<typeof backend>>;
const invalidReads: [string, (state: MockState) => void][] = [
  ['empty catalog', state => { state.catalogResponse = {}; }],
  ['missing period', state => { const value = { ...subscription() } as Record<string, unknown>; delete value.current_period; state.subscriptionResponse = value; }],
  ['unsafe version', state => { state.subscription.control_version = Number.MAX_SAFE_INTEGER + 1; }],
  ['negative allocation', state => { state.subscription.allocations.accounts.reserved = -1; }],
  ['non UTC date', state => { state.subscription.current_period.begins_at = '2026-10-11T00:00:00+03:00'; }],
  ['impossible date', state => { state.subscription.current_period.begins_at = '2026-02-30T00:00:00Z'; }],
  ['missing synthetic marker', state => { state.subscriptionResponse = { ...subscription(), synthetic: false }; }],
  ['invalid identifier', state => { state.subscription.id = 'not-a-uuid'; }],
  ['fractional money', state => { const value = structuredClone(catalog); value.items[0].prices[0].base_amount_minor = 1.25; state.catalogResponse = value; }],
  ['excessive money', state => { const value = structuredClone(catalog); value.items[0].prices[0].base_amount_minor = 10**12 + 1; state.catalogResponse = value; }],
  ['invalid currency', state => { const value = structuredClone(catalog); value.items[0].prices[0].currency = 'XYZ'; state.catalogResponse = value; }],
  ['invalid precision', state => { const value = structuredClone(catalog); value.items[0].prices[0].precision = 3; state.catalogResponse = value; }],
];
for (const [name, invalidate] of invalidReads) test(`malformed GET ${name} shows a safe error without a render crash or mutation`, async ({ page }) => {
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
  const state = await backend(page); invalidate(state);
  await page.goto(`/?workspace=${WORKSPACE}&view=billing`);
  await expect(page.getByRole('heading', { name: 'Подписка и лимиты', exact: true })).toBeVisible();
  await expect(page.getByRole('alert')).toContainText('response_unconfirmed');
  await expect(page.getByLabel('Состояние подписки')).toHaveCount(0);
  await expect(page.getByLabel('Демонстрационные тарифы')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Отменить на конец периода', exact: true })).toHaveCount(0);
  expect(errors).toEqual([]); expect(cancels(state)).toHaveLength(0);
});

test('an unsafe refreshed version clears the previously actionable subscription', async ({ page }) => {
  const state = await backend(page); await openBilling(page);
  state.subscription.control_version = Number.MAX_SAFE_INTEGER + 1;
  await page.getByRole('button', { name: 'Обновить подписку', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('response_unconfirmed');
  await expect(page.getByRole('button', { name: 'Отменить на конец периода', exact: true })).toHaveCount(0);
  expect(cancels(state)).toHaveLength(0);
});

test('a maximum safe control version can be read but cannot create an unsafe CAS version', async ({ page }) => {
  const state = await backend(page); state.subscription.control_version = Number.MAX_SAFE_INTEGER; await openBilling(page);
  await expect(page.getByRole('button', { name: 'Отменить на конец периода', exact: true })).toBeDisabled();
  expect(cancels(state)).toHaveLength(0);
});

test('a version conflict refreshes state and requires a new explicit cancellation', async ({ page }) => {
  const state = await backend(page); state.conflict = true; await openBilling(page);
  await page.getByRole('button', { name: 'Отменить на конец периода', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('billing_state_conflict');
  await expect(page.getByLabel('Состояние подписки')).toContainText('Версия состояния2');
  await expect(page.getByRole('button', { name: 'Повторить прежний запрос', exact: true })).toHaveCount(0);
  expect(cancels(state)).toHaveLength(1); expect(state.commits).toBe(0);
  await page.getByRole('button', { name: 'Отменить на конец периода', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('Отмена на конец периода сохранена.');
  expect(cancels(state)[1].body).toEqual({ expected_version: 2 }); expect(cancels(state)[1].key).not.toBe(cancels(state)[0].key);
});

for (const role of ['admin', 'billing_viewer']) test(`${role} can read billing without receiving an owner cancellation action`, async ({ page }) => {
  const state = await backend(page, role); await openBilling(page);
  await expect(page.getByRole('button', { name: 'Отменить на конец периода', exact: true })).toHaveCount(0);
  expect(cancels(state)).toHaveLength(0);
  if (role === 'billing_viewer') expect(state.requests.filter(item => ['/v1/messages', '/v1/usage', '/v1/accounts'].includes(item.path))).toHaveLength(0);
});

for (const role of ['developer', 'supervisor', 'operator']) test(`${role} is not granted billing by a navigation URL`, async ({ page }) => {
  const state = await backend(page, role); await page.goto(`/?workspace=${WORKSPACE}&view=billing`);
  await expect(page.getByRole('heading', { name: 'Пользователь и рабочие пространства', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Подписка и лимиты', exact: true })).toHaveCount(0);
  expect(state.requests.filter(item => item.path.startsWith('/v1/billing/'))).toHaveLength(0);
});

for (const status of [401, 403, 404]) test(`${status} on refresh immediately clears subscription, catalog and uncertain cancellation`, async ({ page }) => {
  const state = await backend(page); state.failCancelOnce = true; await openBilling(page);
  await page.getByRole('button', { name: 'Отменить на конец периода', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Повторить прежний запрос', exact: true })).toBeVisible();
  state.accessStatus = status;
  await page.getByRole('button', { name: 'Обновить подписку', exact: true }).click();
  await expect(page.getByLabel('Состояние подписки')).toHaveCount(0);
  await expect(page.getByLabel('Демонстрационные тарифы')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Повторить прежний запрос', exact: true })).toHaveCount(0);
  if (status !== 401) await expect(page.getByRole('alert')).toContainText('Данные подписки очищены.');
  expect(state.commits).toBe(1);
});

test('polling waits for an outstanding read and uses a bounded response deadline', async ({ page }) => {
  await page.clock.install(); const state = await backend(page); await openBilling(page);
  const baseline = state.reads; state.holdSubscription = true;
  await page.clock.fastForward(5100); await expect.poll(() => state.held.length).toBe(1);
  await page.clock.fastForward(10000); expect(state.reads).toBe(baseline + 1);
  await page.clock.fastForward(6000);
  await expect(page.getByRole('alert')).toContainText('response_unconfirmed');
  state.holdSubscription = false;
  await page.clock.fastForward(5100);
  await expect.poll(() => state.reads).toBe(baseline + 2);
});

test('a slow initial read is joined by polling and releases the refresh button at its deadline', async ({ page }) => {
  await page.clock.install(); const state = await backend(page); state.holdSubscription = true;
  await page.goto(`/?workspace=${WORKSPACE}&view=billing`);
  await expect(page.getByRole('heading', { name: 'Подписка и лимиты', exact: true })).toBeVisible();
  await expect.poll(() => state.held.length).toBe(1);
  await page.clock.fastForward(5100); expect(state.reads).toBe(1);
  await expect(page.getByRole('button', { name: 'Обновить подписку', exact: true })).toBeDisabled();
  await page.clock.fastForward(10000);
  await expect(page.getByRole('alert')).toContainText('response_unconfirmed');
  await expect(page.getByRole('button', { name: 'Обновить подписку', exact: true })).toBeEnabled();
  expect(state.reads).toBe(1); state.holdSubscription = false;
  await page.getByRole('button', { name: 'Обновить подписку', exact: true }).click();
  await expect(page.getByLabel('Состояние подписки')).toContainText('Demo Team');
  expect(state.reads).toBe(2);
});

test('manual refresh joins an outstanding poll and ends loading when that read completes', async ({ page }) => {
  await page.clock.install(); const state = await backend(page); await openBilling(page);
  const baseline = state.reads; state.holdSubscription = true;
  await page.clock.fastForward(5100); await expect.poll(() => state.held.length).toBe(1);
  await page.getByRole('button', { name: 'Обновить подписку', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Обновить подписку', exact: true })).toBeDisabled();
  expect(state.reads).toBe(baseline + 1); state.holdSubscription = false;
  await state.held[0].fulfill({ json: state.subscription });
  await expect(page.getByRole('button', { name: 'Обновить подписку', exact: true })).toBeEnabled();
  await expect(page.getByLabel('Состояние подписки')).toContainText('Demo Team');
  expect(state.reads).toBe(baseline + 1);
});

test('legacy synthetic accounting is labeled without a paid subscription claim', async ({ page }) => {
  const state = await backend(page); state.subscription.billing_mode = 'legacy_synthetic'; await openBilling(page);
  await expect(page.getByLabel('Состояние подписки')).toContainText('legacy_synthetic · synthetic');
  await expect(page.getByLabel('Состояние подписки')).toContainText('Он не подтверждает оплату или коммерческую подписку.');
});

test('workspace switch discards an uncertain mutation and fences a late denied response', async ({ page }) => {
  const state = await backend(page); state.holdCancel = true; await openBilling(page);
  await page.getByRole('button', { name: 'Отменить на конец периода', exact: true }).click();
  await expect.poll(() => state.held.length).toBe(1);
  await page.getByRole('button', { name: 'Управление доступом', exact: true }).click();
  await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(SECOND);
  await page.getByRole('button', { name: 'Открыть подписку', exact: false }).click();
  await expect(page.getByLabel('Состояние подписки')).toContainText(state.second.id);
  await state.held[0].fulfill({ status: 403, json: { error: { code: 'old_workspace_denied' } } }).catch(() => undefined);
  await expect(page.getByLabel('Состояние подписки')).toContainText(state.second.id);
  await expect(page.getByRole('alert')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Повторить прежний запрос', exact: true })).toHaveCount(0);
});

test('API key message lab never acquires a billing view or sends a billing request', async ({ page }) => {
  const state = await backend(page); state.meStatus = 401;
  await page.goto(`/?workspace=${WORKSPACE}&view=billing`);
  await page.getByRole('button', { name: 'API key', exact: true }).click();
  await page.getByRole('textbox', { name: 'Ключ API тестового пространства', exact: true }).fill('mp_synthetic_billing_isolation');
  await page.getByRole('button', { name: /^Открыть пространство/ }).click();
  await expect(page.getByRole('heading', { name: 'История отправок', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Подписка и лимиты', exact: true })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: 'Подписка и лимиты', exact: true })).toHaveCount(0);
  expect(state.requests.filter(item => item.path.startsWith('/v1/billing/'))).toHaveLength(0);
});

test('owner billing restoration waits for current MFA verification', async ({ page }) => {
  const state = await backend(page); state.mfaVerified = false;
  await page.goto(`/?workspace=${WORKSPACE}&view=billing`);
  await expect(page.getByRole('heading', { name: 'Пользователь и рабочие пространства', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Подписка и лимиты', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Открыть подписку', exact: false })).toHaveCount(0);
  expect(state.requests.filter(item => item.path.startsWith('/v1/billing/'))).toHaveLength(0);
});
