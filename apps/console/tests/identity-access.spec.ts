import { test, expect, type Page, type Route } from '@playwright/test';

const ALPHA = '11111111-1111-4111-8111-111111111111';
const BETA = '22222222-2222-4222-8222-222222222222';
const ACCOUNT_A = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const ACCOUNT_B = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const KEY_A = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc';
const KEY_NEW = 'dddddddd-dddd-4ddd-8ddd-dddddddddddd';
const SESSION = 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee';
const OTHER_SESSION = 'ffffffff-ffff-4fff-8fff-ffffffffffff';
const SECOND_SESSION = 'abababab-abab-4bab-8bab-abababababab';
const TOKEN = 'synthetic-reset-token-'.repeat(3);
const INVITATION = `inv_${'1'.repeat(32)}_${'2'.repeat(32)}_${'3'.repeat(64)}`;
const ROTATED_SECRET = 'synthetic-new-key-visible-once';
const future = '2030-09-29T01:00:00Z';
const past = '2026-09-29T01:00:00Z';

async function backend(page: Page, role = 'owner', initialMfa = true) {
  const key = (id: string, label: string, account: string) => ({ id, label, prefix: id.slice(0, 12), account_ids: [account], actions: ['accounts:read', 'messages:send'], expires_at: future, revoked_at: null as string | null, last_used_at: null });
  const state = {
    keys: { [ALPHA]: [key(KEY_A, 'Alpha integration', ACCOUNT_A)], [BETA]: [key('beta-key', 'Beta integration', ACCOUNT_B)] },
    sessions: [SESSION, OTHER_SESSION],
    requests: [] as { path: string; method: string; body: Record<string, unknown> | null; headers: Record<string, string> }[],
    invites: [] as { id: string; email: string; role: string; account_ids: string[]; all_accounts: boolean; expires_at: string; used_at: string | null; revoked_at: string | null; mail_state?: string }[],
    holdRotation: false, held: null as Route | null,
    holdCreation: false, heldCreation: null as Route | null,
    holdMfa: false, heldMfa: null as Route | null,
    loginCount: 0, currentSession: SESSION, mfaVerified: initialMfa,
  };
  await page.route('**/v1/**', async route => {
    const request = route.request(); const url = new URL(request.url()); const path = url.pathname;
    const method = request.method(); const headers = request.headers(); const workspace = headers['x-workspace-id'];
    const body = request.postData() ? request.postDataJSON() as Record<string, unknown> : null;
    state.requests.push({ path, method, headers, body });
    if (path === '/v1/auth/session') return route.fulfill({ status: 401, json: { error: { code: 'session_invalid' } } });
    if (path === '/v1/auth/login') {
      state.loginCount += 1;
      if (state.loginCount > 1) { state.currentSession = SECOND_SESSION; state.sessions = [SECOND_SESSION]; state.mfaVerified = true; }
      return route.fulfill({ json: { csrf_token: state.loginCount === 1 ? 'synthetic-csrf' : 'synthetic-csrf-2', mfa_verified: state.mfaVerified } });
    }
    if (path === '/v1/auth/me') return route.fulfill({ json: { session_id: state.currentSession, mfa_verified: state.mfaVerified, email: state.loginCount === 1 ? 'owner@example.com' : 'second@example.com' } });
    if (path === '/v1/auth/mfa/enroll' && state.holdMfa) { state.heldMfa = route; return; }
    if (path === '/v1/auth/mfa/enroll') return route.fulfill({ json: { provisioning_uri: 'otpauth://totp/Synthetic?secret=JBSWY3DPEHPK3PXP&issuer=Synthetic' } });
    if (path === '/v1/auth/mfa/confirm') { state.mfaVerified = true; return route.fulfill({ json: { csrf_token: 'synthetic-renewed-csrf', mfa_verified: true } }); }
    if (path === '/v1/auth/logout') return route.fulfill({ status: 204 });
    if (path === '/v1/auth/password-reset') return route.fulfill({ status: 202, json: { status: 'reset_requested' } });
    if (path === '/v1/auth/verification-request') return route.fulfill({ status: 202, json: { status: 'verification_requested' } });
    if (path === '/v1/auth/password-reset/complete') return route.fulfill({ json: { status: 'password_changed', sessions_revoked: true } });
    if (path === '/v1/workspaces') return route.fulfill({ json: { items: [{ id: ALPHA, name: 'Alpha', region: 'local', role }, { id: BETA, name: 'Beta', region: 'local', role }] } });
    if (path === '/v1/accounts') return route.fulfill({ json: { items: [{ id: workspace === ALPHA ? ACCOUNT_A : ACCOUNT_B, name: workspace === ALPHA ? 'Alpha simulator' : 'Beta simulator', connector_type: 'simulator', status: 'connected' }] } });
    if (path === '/v1/auth/sessions') return route.fulfill({ json: { items: state.sessions.map(id => ({ id, created_at: past, last_seen_at: past, expires_at: future })) } });
    if (path.startsWith('/v1/auth/sessions/') && method === 'DELETE') {
      state.sessions = state.sessions.filter(id => id !== path.split('/').at(-1));
      return route.fulfill({ status: 204 });
    }
    if (path === '/v1/api-keys' && method === 'GET') return route.fulfill({ json: { items: state.keys[workspace] ?? [] } });
    if (path === '/v1/api-keys' && method === 'POST' && state.holdCreation) { state.heldCreation = route; return; }
    if (path.endsWith('/rotate')) {
      const old = state.keys[workspace].find(item => item.id === path.split('/').at(-2))!;
      old.revoked_at = past;
      state.keys[workspace].push(key(KEY_NEW, 'Rotated integration', ACCOUNT_A));
      if (state.holdRotation) { state.held = route; return; }
      return route.fulfill({ status: 201, json: { id: KEY_NEW, secret: ROTATED_SECRET, expires_at: future, shown_once: true } });
    }
    if (path.startsWith('/v1/api-keys/') && method === 'DELETE') {
      state.keys[workspace].find(item => item.id === path.split('/').at(-1))!.revoked_at = past;
      return route.fulfill({ status: 204 });
    }
    if (path === '/v1/invitations' && method === 'GET') return route.fulfill({ json: { items: state.invites } });
    if (path === '/v1/invitations' && method === 'POST') {
      state.invites.push({ id: 'invite-id', email: body!.email as string, role: body!.role as string, account_ids: body!.account_ids as string[], all_accounts: body!.all_accounts as boolean, expires_at: future, used_at: null, revoked_at: null });
      return route.fulfill({ status: 201, json: { id: 'invite-id', expires_at: future, status: 'pending' } });
    }
    if (path === '/v1/invitations/accept') return route.fulfill({ json: { workspace_id: BETA, role: 'operator' } });
    if (path.startsWith('/v1/invitations/') && method === 'DELETE') {
      state.invites.find(item => item.id === path.split('/').at(-1))!.revoked_at = past;
      return route.fulfill({ status: 204 });
    }
    if (path === '/v1/messages') return route.fulfill({ json: { items: [] } });
    if (path === '/v1/webhook-endpoints' || path === '/v1/webhook-deliveries') return route.fulfill({ json: { items: [] } });
    if (path === '/v1/usage') return route.fulfill({ json: { synthetic: true } });
    return route.fulfill({ status: 404, json: { error: { code: 'mock_route_not_defined' } } });
  });
  return state;
}

async function identity(page: Page) {
  await page.goto('/'); await page.getByRole('button', { name: 'Вход и регистрация', exact: true }).click();
}
async function login(page: Page, expectsKeys = true) {
  await identity(page);
  await page.getByLabel('Email', { exact: true }).fill('owner@example.com');
  await page.getByLabel('Пароль', { exact: true }).fill('synthetic-password-1234');
  await page.getByRole('button', { name: 'Войти →', exact: true }).click();
  await expect(page.getByText('Эта сессия', { exact: true })).toBeVisible();
  await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(ALPHA);
  if (expectsKeys) await expect(page.getByRole('article', { name: 'Ключ Alpha integration', exact: true })).toBeVisible();
  else await expect(page.getByRole('option', { name: 'Alpha simulator · connected', exact: true })).toHaveCount(1);
}

test('password reset accepts pasted token and clears sensitive fields after completion', async ({ page }) => {
  const state = await backend(page); await identity(page);
  await page.getByRole('button', { name: 'Сброс пароля', exact: true }).click();
  await page.getByLabel('Email', { exact: true }).fill('owner@example.com');
  await page.getByRole('button', { name: 'Запросить сброс →', exact: true }).click();
  await page.getByLabel('Код сброса из письма', { exact: true }).fill(TOKEN);
  await page.getByLabel('Новый пароль', { exact: true }).fill('synthetic-new-password-1234');
  await page.getByRole('button', { name: 'Сохранить новый пароль →', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('Все прежние сессии завершены');
  await expect(page.getByLabel('Пароль', { exact: true })).toHaveValue('');
  const completion = state.requests.find(item => item.path.endsWith('/password-reset/complete'))!;
  expect(completion.body).toEqual({ token: TOKEN, password: 'synthetic-new-password-1234' });
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
});

test('reset file purpose is validated and verification mail can be requested again', async ({ page }) => {
  const state = await backend(page); await identity(page);
  await page.getByRole('button', { name: 'Проверка email', exact: true }).click();
  await page.getByLabel('Код из проверочного письма', { exact: true }).fill(TOKEN);
  await page.getByLabel('Email для повторного письма', { exact: true }).fill('owner@example.com');
  await page.getByRole('button', { name: 'Запросить новое проверочное письмо', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('Прежний код больше не действует');
  await expect(page.getByLabel('Код из проверочного письма', { exact: true })).toHaveValue('');
  expect(state.requests.find(item => item.path === '/v1/auth/verification-request')!.body).toEqual({ email: 'owner@example.com' });
  await page.getByRole('button', { name: 'Сброс пароля', exact: true }).click();
  await page.getByRole('button', { name: 'У меня уже есть код сброса', exact: true }).click();
  const fileInput = page.getByLabel('Или открыть файл локального письма', { exact: true });
  await fileInput.setInputFiles({ name: 'wrong.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify({ purpose: 'verify_email', token: TOKEN })) });
  await expect(page.getByRole('alert')).toContainText('не содержит подходящий код');
  await expect(page.getByLabel('Код сброса из письма', { exact: true })).toHaveValue('');
  await fileInput.setInputFiles({ name: 'reset.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify({ purpose: 'reset_password', token: TOKEN, recipient: 'owner@example.com' })) });
  await expect(page.getByLabel('Код сброса из письма', { exact: true })).toHaveValue(TOKEN);
  await page.getByRole('button', { name: 'EN', exact: true }).click();
  await expect(page.getByLabel('New password', { exact: true })).toBeVisible();
  await page.getByLabel('New password', { exact: true }).fill('synthetic-new-password-1234');
  await page.getByRole('button', { name: 'Save new password →', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('All previous sessions were revoked');
});

test('key list, rotation and revocation use workspace/CSRF and one-time secret', async ({ page }) => {
  const state = await backend(page); await login(page);
  await page.getByRole('article', { name: 'Ключ Alpha integration', exact: true }).getByRole('button', { name: 'Заменить ключ', exact: true }).click();
  await expect(page.getByLabel('Сохраните новый ключ: он показывается один раз', { exact: true })).toHaveValue(ROTATED_SECRET);
  const mutation = state.requests.find(item => item.path.endsWith('/rotate'))!;
  expect(mutation.headers['x-workspace-id']).toBe(ALPHA);
  expect(mutation.headers['x-csrf-token']).toBe('synthetic-csrf');
  await expect(page.getByRole('article', { name: 'Ключ Alpha integration', exact: true })).toContainText('Отозван');
  await page.getByRole('article', { name: 'Ключ Rotated integration', exact: true }).getByRole('button', { name: 'Отозвать ключ', exact: true }).click();
  await expect(page.getByRole('article', { name: 'Ключ Rotated integration', exact: true })).toContainText('Отозван');
  await expect(page.getByLabel('Сохраните новый ключ: он показывается один раз', { exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'EN', exact: true }).click();
  await expect(page.getByRole('region', { name: 'API keys', exact: true })).toBeVisible();
  await expect(page.getByRole('region', { name: 'Active sessions', exact: true })).toBeVisible();
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
  await page.screenshot({ path: '../../work/console-identity-access.png', fullPage: true, animations: 'disabled' });
});

test('late rotated secret cannot appear after switching workspace', async ({ page }) => {
  const state = await backend(page); await login(page); state.holdRotation = true;
  await page.getByRole('article', { name: 'Ключ Alpha integration', exact: true }).getByRole('button', { name: 'Заменить ключ', exact: true }).click();
  await expect.poll(() => Boolean(state.held)).toBeTruthy();
  await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(BETA);
  await expect(page.getByRole('article', { name: 'Ключ Beta integration', exact: true })).toBeVisible();
  await state.held!.fulfill({ status: 201, json: { id: KEY_NEW, secret: ROTATED_SECRET, expires_at: future } });
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(page.getByRole('article', { name: 'Ключ Alpha integration', exact: true })).toHaveCount(0);
  await expect(page.getByLabel('Сохраните новый ключ: он показывается один раз', { exact: true })).toHaveCount(0);
});

test('other/current session revocation removes session and clears signed-in UI', async ({ page }) => {
  const state = await backend(page); await login(page);
  await page.getByRole('button', { name: 'Завершить сессию', exact: true }).click();
  await expect(page.getByText('Другая сессия', { exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'Завершить эту сессию', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Войти →', exact: true })).toBeVisible();
  await expect(page.getByRole('region', { name: 'Ключи API', exact: true })).toHaveCount(0);
  expect(state.sessions).toEqual([]);
});

test('invitation create/revoke uses explicit account scope; accept uses local file token', async ({ page }) => {
  const state = await backend(page); await login(page);
  await expect(page.getByRole('heading', { name: 'Пригласить коллегу', exact: true })).toBeVisible();
  await page.getByLabel('Email коллеги', { exact: true }).fill('operator@example.com');
  await page.getByRole('checkbox', { name: 'Alpha simulator', exact: true }).check();
  await page.getByRole('button', { name: 'Создать приглашение', exact: true }).click();
  const invitation = state.requests.find(item => item.path === '/v1/invitations' && item.method === 'POST')!;
  expect(invitation.body).toEqual({ email: 'operator@example.com', role: 'operator', all_accounts: false, account_ids: [ACCOUNT_A] });
  await expect(page.getByRole('article', { name: 'Приглашение operator@example.com', exact: true })).toContainText('Ожидает ответа');
  await page.getByRole('button', { name: 'Отозвать приглашение', exact: true }).click();
  await expect(page.getByRole('article', { name: 'Приглашение operator@example.com', exact: true })).toContainText('Отозвано');
  await page.getByLabel('Файл письма с приглашением', { exact: true }).setInputFiles({ name: 'invitation.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify({ purpose: 'workspace_invitation', token: INVITATION })) });
  await page.getByRole('button', { name: 'Принять приглашение', exact: true }).click();
  await expect(page.getByRole('combobox', { name: 'Выбрать пространство', exact: true })).toHaveValue(BETA);
  await expect(page.getByLabel('Код приглашения', { exact: true })).toHaveValue('');
  expect(state.requests.find(item => item.path === '/v1/invitations/accept')!.body).toEqual({ token: INVITATION });
});

test('invitation mail delivery status is separate from acceptance and refreshes in RU and EN', async ({ page }) => {
  const state = await backend(page);
  state.invites.push({id:'queued-invite',email:'queued@example.com',role:'billing_viewer',account_ids:[],
    all_accounts:false,expires_at:future,used_at:null,revoked_at:null,mail_state:'pending'});
  await login(page);
  const row = page.getByRole('article',{name:'Приглашение queued@example.com',exact:true});
  await expect(row).toContainText('Письмо ждёт отправки');
  await expect(row).toContainText('Ожидает ответа');
  state.invites[0].mail_state = 'delivered';
  await page.getByRole('button',{name:'Обновить приглашения',exact:true}).click();
  await expect(row).toContainText('Письмо передано для доставки');
  await expect(row).toContainText('Ожидает ответа');
  state.invites[0].mail_state = 'dead_letter';
  await page.getByRole('button',{name:'EN',exact:true}).click();
  await page.getByRole('button',{name:'Refresh invitations',exact:true}).click();
  await expect(page.getByRole('article',{name:'Invitation queued@example.com',exact:true})).toContainText('Mail could not be sent');
  expect(state.requests.filter(item=>item.method==='POST'&&item.path==='/v1/invitations')).toHaveLength(0);
});

for (const role of ['developer', 'operator']) {
  test(`${role} sees only role-appropriate key/message/account actions`, async ({ page }) => {
    await backend(page, role); await login(page, role === 'developer');
    await expect(page.getByRole('button', { name: 'Добавить симулятор', exact: true })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Создать приглашение', exact: true })).toHaveCount(0);
    if (role === 'developer') {
      await expect(page.getByRole('button', { name: 'Открыть кабинет →', exact: true })).toHaveCount(0);
      await expect(page.getByRole('button', { name: 'Создать ключ на 30 дней', exact: true })).toBeVisible();
    } else {
      await expect(page.getByRole('button', { name: 'Открыть кабинет →', exact: true })).toBeVisible();
      await expect(page.getByRole('button', { name: 'Создать ключ на 30 дней', exact: true })).toHaveCount(0);
    }
  });
}

test('cookie console returns to access management and applies changed workspace', async ({ page }) => {
  const state = await backend(page); await login(page);
  await page.getByRole('button', { name: 'Открыть кабинет →', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Управление доступом', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Управление доступом', exact: true }).click();
  await expect(page.getByRole('article', { name: 'Ключ Alpha integration', exact: true })).toBeVisible();
  await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(BETA);
  await expect(page.getByRole('article', { name: 'Ключ Beta integration', exact: true })).toBeVisible();
  const messagesTab = page.getByRole('navigation', { name: 'Разделы кабинета' })
    .getByRole('button', { name: 'Лаборатория сообщений', exact: true });
  await messagesTab.click();
  await expect(messagesTab).toHaveAttribute('aria-current', 'page');
  await expect(page.getByRole('option', { name: 'Beta simulator', exact: true })).toHaveCount(1);
  const messages = state.requests.filter(item => item.path === '/v1/messages').at(-1)!;
  expect(messages.headers['x-workspace-id']).toBe(BETA);
  expect(messages.headers['x-csrf-token']).toBe('synthetic-csrf');
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
});

test('deferred key creation cannot reveal a prior workspace secret after accepting an invitation', async ({ page }) => {
  const state = await backend(page); await login(page); state.holdCreation = true;
  await page.getByRole('button', { name: 'Создать ключ на 30 дней', exact: true }).click();
  await expect.poll(() => Boolean(state.heldCreation)).toBeTruthy();
  await page.getByLabel('Код приглашения', { exact: true }).fill(INVITATION);
  await page.getByRole('button', { name: 'Принять приглашение', exact: true }).click();
  await expect(page.getByRole('combobox', { name: 'Выбрать пространство', exact: true })).toHaveValue(BETA);
  await expect(page.getByRole('article', { name: 'Ключ Beta integration', exact: true })).toBeVisible();
  await state.heldCreation!.fulfill({ status: 201, json: { id: 'old-alpha-key', secret: 'SYNTHETIC-ALPHA-SECRET', shown_once: true } });
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(page.getByLabel('Сохраните ключ: он показывается один раз', { exact: true })).toHaveCount(0);
  await expect(page.getByRole('article', { name: 'Ключ Alpha integration', exact: true })).toHaveCount(0);
  await expect(page.getByRole('alert')).toHaveCount(0);
  expect(state.requests.filter(item => item.path === '/v1/api-keys' && item.method === 'POST')).toHaveLength(1);
});

test('self-revoke invalidates a deferred key result before a different login and workspace', async ({ page }) => {
  const state = await backend(page); await login(page); state.holdCreation = true;
  await page.getByRole('button', { name: 'Создать ключ на 30 дней', exact: true }).click();
  await expect.poll(() => Boolean(state.heldCreation)).toBeTruthy();
  await page.getByRole('button', { name: 'Завершить эту сессию', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Войти →', exact: true })).toBeEnabled();
  await page.getByLabel('Email', { exact: true }).fill('second@example.com');
  await page.getByLabel('Пароль', { exact: true }).fill('second-synthetic-password-1234');
  await page.getByRole('button', { name: 'Войти →', exact: true }).click();
  await expect(page.getByRole('article', { name: `Сессия ${SECOND_SESSION}`, exact: true })).toBeVisible();
  await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(BETA);
  await expect(page.getByRole('article', { name: 'Ключ Beta integration', exact: true })).toBeVisible();
  await state.heldCreation!.fulfill({ status: 201, json: { id: 'old-alpha-key', secret: 'SYNTHETIC-ALPHA-SECRET', shown_once: true } });
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(page.getByLabel('Сохраните ключ: он показывается один раз', { exact: true })).toHaveCount(0);
  await expect(page.getByRole('article', { name: `Сессия ${SESSION}`, exact: true })).toHaveCount(0);
  await expect(page.getByRole('article', { name: 'Ключ Alpha integration', exact: true })).toHaveCount(0);
  await expect(page.getByRole('alert')).toHaveCount(0);
  expect(state.requests.filter(item => item.path === '/v1/api-keys' && item.method === 'POST')).toHaveLength(1);
});

test('late MFA enrollment cannot restore an old authenticator QR after session replacement', async ({ page }) => {
  const state = await backend(page, 'owner', false); state.holdMfa = true;
  await identity(page);
  await page.getByLabel('Email', { exact: true }).fill('owner@example.com');
  await page.getByLabel('Пароль', { exact: true }).fill('synthetic-password-1234');
  await page.getByRole('button', { name: 'Войти →', exact: true }).click();
  await expect(page.getByText('Эта сессия', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Настроить MFA', exact: true }).click();
  await expect.poll(() => Boolean(state.heldMfa)).toBeTruthy();
  await page.getByRole('button', { name: 'Завершить эту сессию', exact: true }).click();
  await page.getByLabel('Email', { exact: true }).fill('second@example.com');
  await page.getByLabel('Пароль', { exact: true }).fill('second-synthetic-password-1234');
  await page.getByRole('button', { name: 'Войти →', exact: true }).click();
  await expect(page.getByText('MFA подтверждена', { exact: true })).toBeVisible();
  await state.heldMfa!.fulfill({ json: { provisioning_uri: 'otpauth://totp/Synthetic?secret=JBSWY3DPEHPK3PXP&issuer=Synthetic' } });
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(page.getByAltText('QR для настройки MFA', { exact: true })).toHaveCount(0);
  await expect(page.getByRole('alert')).toHaveCount(0);
});

test('MFA session renewal updates the outer console CSRF used by header logout', async ({ page }) => {
  const state = await backend(page, 'operator', false); await login(page, false);
  await page.getByRole('button', { name: 'Открыть кабинет →', exact: true }).click();
  await page.getByRole('button', { name: 'Управление доступом', exact: true }).click();
  await page.getByRole('button', { name: 'Настроить MFA', exact: true }).click();
  await page.getByLabel('Код аутентификатора', { exact: true }).fill('123456');
  await page.getByRole('button', { name: 'Подтвердить MFA', exact: true }).click();
  await expect(page.getByText('MFA включена. Сессия обновлена.', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Лаборатория сообщений', exact: true }).click();
  await page.getByRole('button', { name: 'Выйти', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Вход и регистрация', exact: true })).toBeVisible();
  expect(state.requests.find(item => item.path === '/v1/auth/logout')!.headers['x-csrf-token']).toBe('synthetic-renewed-csrf');
});
