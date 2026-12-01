import { test, expect, type Page, type Route } from '@playwright/test';

const WORKSPACE = '11111111-1111-4111-8111-111111111111';
const ACCOUNT = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const SECOND = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const FOREIGN = 'ffffffff-ffff-4fff-8fff-ffffffffffff';
const SESSION = 'dddddddd-dddd-4ddd-8ddd-dddddddddddd';
const CSRF = 'synthetic-stable-bootstrap-csrf-token';

async function backend(page: Page) {
  const state = {
    status: 200, holdBootstrap: false, heldBootstrap: [] as Route[],
    holdWorkspaces: false, heldWorkspaces: null as Route | null,
    me: { id: 'synthetic-user', email: 'restored@example.com', session_id: SESSION,
      locale: 'ru', timezone: 'UTC', mfa_verified: true, mfa_enrolled: true,
      mfa_enrollment_expires_at: null as string | null, csrf_token: CSRF,
      expires_at: '2030-10-07T10:00:00Z', authenticated_at: '2026-10-07T01:00:00Z' },
    requests: [] as { path: string; method: string; headers: Record<string, string>; account: string | null }[],
  };
  await page.route('**/v1/**', async route => {
    const request = route.request(); const url = new URL(request.url()); const path = url.pathname;
    state.requests.push({ path, method: request.method(), headers: request.headers(), account: url.searchParams.get('account_id') });
    if (path === '/v1/auth/session') {
      if (state.holdBootstrap) { state.heldBootstrap.push(route); return; }
      return route.fulfill({ status: state.status, json: state.status === 200 ? state.me : { error: {
        code: state.status === 409 ? 'session_reauthentication_required' : state.status === 401 ? 'session_invalid' : 'storage_unavailable',
      } } });
    }
    if (path === '/v1/auth/me') return route.fulfill({ json: state.me });
    if (path === '/v1/workspaces') {
      if (state.holdWorkspaces) { state.heldWorkspaces = route; return; }
      return route.fulfill({ json: { items: [{ id: WORKSPACE, name: 'Restored workspace', region: 'local', role: 'owner' }] } });
    }
    if (path === '/v1/accounts') return route.fulfill({ json: { items: [ACCOUNT, SECOND].map((id, i) => ({ id, name: i ? 'Second account' : 'First account', connector_type: 'simulator', status: 'connected' })) } });
    if (path === '/v1/messages' && request.method() === 'GET') return route.fulfill({ json: { items: [{ message_id: 'synthetic-message', status: 'provider_accepted', content: { text: 'Restored synthetic conversation' }, created_at: '2026-10-07T01:00:00Z' }] } });
    if (path === '/v1/messages' && request.method() === 'POST') return route.fulfill({ status: 202, json: { message_id: 'new-synthetic-message', status: 'accepted' } });
    if (path === '/v1/usage') return route.fulfill({ json: { synthetic: true } });
    if (path === '/v1/auth/logout') { state.status = 401; return route.fulfill({ status: 204 }); }
    if (path === '/v1/auth/sessions') return route.fulfill({ json: { items: [{ id: SESSION, created_at: state.me.authenticated_at, last_seen_at: state.me.authenticated_at, expires_at: state.me.expires_at }] } });
    if (['/v1/api-keys', '/v1/invitations', '/v1/webhook-endpoints', '/v1/webhook-deliveries'].includes(path)) return route.fulfill({ json: { items: [] } });
    return route.fulfill({ status: 404, json: { error: { code: 'mock_route_not_defined' } } });
  });
  return state;
}
const location = (workspace = WORKSPACE, account = SECOND, view = 'messages') => '/?workspace=' + workspace + '&account=' + account + '&view=' + view;
const settle = (page: Page) => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));

test('reload restores validated workspace/account and sends with recovered CSRF, then logout clears navigation', async ({ page }) => {
  const state = await backend(page);
  await page.goto(location());
  await expect(page.getByText('Restored synthetic conversation', { exact: true })).toBeVisible();
  await expect(page.getByRole('combobox', { name: 'Аккаунт', exact: true })).toHaveValue(SECOND);
  await page.reload();
  await expect(page.getByText('Restored synthetic conversation', { exact: true })).toBeVisible();
  await expect(page.getByRole('combobox', { name: 'Аккаунт', exact: true })).toHaveValue(SECOND);
  await page.getByRole('textbox', { name: /^Текст сообщения/ }).fill('Synthetic restored-session send');
  await page.getByRole('button', { name: 'Отправить в симулятор', exact: false }).click();
  await expect(page.getByRole('status')).toContainText('new-synthetic-message');
  const send = state.requests.find(item => item.path === '/v1/messages' && item.method === 'POST')!;
  expect(send.headers['x-workspace-id']).toBe(WORKSPACE);
  expect(send.headers['x-csrf-token']).toBe(CSRF);
  expect(send.headers.authorization).toBeUndefined();
  expect(state.requests.filter(item => item.path === '/v1/messages' && item.method === 'GET').every(item => item.account === SECOND)).toBeTruthy();
  expect(state.requests.filter(item => item.path === '/v1/auth/session').every(item => item.headers['x-mp-bootstrap'] === '1')).toBeTruthy();
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
  expect(page.url()).not.toContain(CSRF);
  await page.getByRole('button', { name: 'Выйти', exact: true }).click();
  await expect(page.getByLabel('Ключ API тестового пространства', { exact: true })).toBeVisible();
  expect(new URL(page.url()).search).toBe('');
});

test('access view restores selection without requesting messages', async ({ page }) => {
  const state = await backend(page);
  await page.goto(location(WORKSPACE, SECOND, 'access'));
  await expect(page.getByRole('combobox', { name: 'Выбрать пространство', exact: true })).toHaveValue(WORKSPACE);
  await expect(page.getByRole('combobox', { name: 'Аккаунт', exact: true })).toHaveValue(SECOND);
  await expect(page.getByText('Эта сессия', { exact: true })).toBeVisible();
  expect(state.requests.filter(item => item.path === '/v1/messages')).toHaveLength(0);
});

test('unavailable workspace URL is cleared before tenant data is fetched', async ({ page }) => {
  const state = await backend(page);
  await page.goto(location(FOREIGN));
  await expect(page.getByRole('status')).toContainText('Пространство из ссылки недоступно');
  await expect(page.getByRole('combobox', { name: 'Выбрать пространство', exact: true })).toHaveValue('');
  expect(state.requests.filter(item => ['/v1/accounts', '/v1/messages', '/v1/api-keys', '/v1/webhook-endpoints'].includes(item.path))).toHaveLength(0);
  expect(new URL(page.url()).search).toBe('');
});

test('legacy session asks for reauthentication without sending logout', async ({ page }) => {
  const state = await backend(page); state.status = 409;
  await page.goto(location());
  await expect(page.getByRole('status')).toContainText('выход на сервере не выполнялся');
  await expect(page.getByRole('button', { name: 'Войти →', exact: true })).toBeVisible();
  expect(state.requests.filter(item => item.path === '/v1/auth/logout' || item.path === '/v1/accounts')).toHaveLength(0);
});

test('storage failure remains an unknown session state and can be retried', async ({ page }) => {
  const state = await backend(page); state.status = 503;
  await page.goto(location());
  await expect(page.getByRole('heading', { name: 'Не удалось проверить сессию', exact: true })).toBeVisible();
  await expect(page.getByLabel('Ключ API тестового пространства', { exact: true })).toHaveCount(0);
  expect(state.requests.filter(item => item.path === '/v1/auth/logout' || item.path === '/v1/accounts')).toHaveLength(0);
  state.status = 200;
  await page.getByRole('button', { name: 'Повторить проверку сессии', exact: true }).click();
  await expect(page.getByText('Restored synthetic conversation', { exact: true })).toBeVisible();
});

test('late bootstrap cannot replace explicitly chosen API-key mode', async ({ page }) => {
  const state = await backend(page); state.holdBootstrap = true;
  await page.goto(location());
  await expect.poll(() => state.heldBootstrap.length).toBeGreaterThan(0);
  await page.getByRole('button', { name: 'Использовать API key', exact: true }).click();
  await expect(page.getByLabel('Ключ API тестового пространства', { exact: true })).toBeVisible();
  for (const route of state.heldBootstrap) await route.fulfill({ json: state.me });
  await settle(page);
  await expect(page.getByLabel('Ключ API тестового пространства', { exact: true })).toBeVisible();
  await expect(page.getByText('restored@example.com', { exact: true })).toHaveCount(0);
  expect(state.requests.filter(item => item.path === '/v1/workspaces')).toHaveLength(0);
});

for (const mfa of ['not_enrolled', 'pending', 'reauthenticate']) {
  test('restored MFA state ' + mfa + ' does not fetch owner workspace data or recover a QR', async ({ page }) => {
    const state = await backend(page);
    state.me.mfa_verified = false;
    state.me.mfa_enrolled = mfa === 'reauthenticate';
    state.me.mfa_enrollment_expires_at = mfa === 'pending' ? '2030-10-07T01:05:00Z' : null;
    await page.goto(location());
    await expect(page.getByRole('combobox', { name: 'Выбрать пространство', exact: true })).toHaveValue(WORKSPACE);
    await expect(page.getByRole('button', { name: 'Создать в локальном регионе', exact: true })).toBeDisabled();
    await expect(page.getByAltText('QR для настройки MFA', { exact: true })).toHaveCount(0);
    const button = mfa === 'not_enrolled' ? 'Настроить MFA' : mfa === 'pending' ? 'Начать настройку MFA заново' : 'Перейти к повторному входу';
    await expect(page.getByRole('button', { name: button, exact: true })).toBeVisible();
    expect(state.requests.filter(item => ['/v1/accounts', '/v1/messages', '/v1/api-keys', '/v1/invitations', '/v1/auth/mfa/enroll'].includes(item.path))).toHaveLength(0);
  });
}

test('late workspace restoration cannot repopulate identity after header logout', async ({ page }) => {
  const state = await backend(page); state.holdWorkspaces = true;
  await page.goto(location());
  await expect.poll(() => Boolean(state.heldWorkspaces)).toBeTruthy();
  await page.getByRole('button', { name: 'Выйти', exact: true }).click();
  await expect(page.getByLabel('Ключ API тестового пространства', { exact: true })).toBeVisible();
  await state.heldWorkspaces!.fulfill({ json: { items: [{ id: WORKSPACE, name: 'Late old workspace', region: 'local', role: 'owner' }] } });
  await settle(page);
  await expect(page.getByText('restored@example.com', { exact: true })).toHaveCount(0);
  await expect(page.getByText('Late old workspace', { exact: true })).toHaveCount(0);
  expect(state.requests.filter(item => item.path === '/v1/accounts')).toHaveLength(0);
});
