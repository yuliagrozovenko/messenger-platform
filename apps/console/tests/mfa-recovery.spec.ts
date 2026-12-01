import { test, expect, type Page, type Route } from '@playwright/test';

// Even synthetic recovery secrets are excluded from automatic screenshots/traces.
test.use({ screenshot: 'off', trace: 'off' });

const ALPHA = '11111111-1111-4111-8111-111111111111';
const BETA = '22222222-2222-4222-8222-222222222222';
const ACCOUNT = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const SECOND_ACCOUNT = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const SESSION = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc';
const NEW_SESSION = 'dddddddd-dddd-4ddd-8ddd-dddddddddddd';
const REPLACEMENT = 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee';
const PASSWORD = 'synthetic-password-1234';
const CSRF = 'synthetic-csrf';
const NEW_CSRF = 'synthetic-renewed-csrf';
const codes = Array.from({ length: 10 }, (_, index) => `mrc1-${index.toString(16).padStart(8, '0')}-01234567-89abcdef-01234567`);
const uri = 'otpauth://totp/Synthetic?secret=JBSWY3DPEHPK3PXP&issuer=Synthetic';
const future = () => new Date(Date.now() + 300_000).toISOString();

async function backend(page: Page, mfa = true) {
  const state = {
    authenticated: false, mfa, method: mfa ? 'totp' : 'password', remaining: mfa ? 10 : 0,
    session: SESSION, csrf: CSRF, recoveryWindow: null as string | null,
    replacement: null as { id: string; expires_at: string } | null,
    holdRotation: false, heldRotation: null as Route | null,
    holdReplacement: false, heldReplacement: null as Route | null,
    loseRotation: false, securityError: '', failAccounts: false,
    requests: [] as { path: string; method: string; body: Record<string, unknown> | null; headers: Record<string, string> }[],
  };
  const identity = () => ({ id: 'synthetic-user', email: 'owner@example.com', csrf_token: state.csrf, session_id: state.session,
    mfa_verified: state.mfa, mfa_enrolled: state.mfa, mfa_enrollment_expires_at: null,
    authentication_method: state.method, recovery_codes_remaining: state.remaining,
    recovery_replacement_expires_at: state.recoveryWindow, mfa_replacement: state.replacement });
  await page.route('**/v1/**', async route => {
    const request = route.request(); const path = new URL(request.url()).pathname;
    const body = request.postData() ? request.postDataJSON() as Record<string, unknown> : null;
    const headers = request.headers(); const method = request.method();
    state.requests.push({ path, method, body, headers });
    if (path === '/v1/auth/session') return route.fulfill({ status: state.authenticated ? 200 : 401, json: state.authenticated ? identity() : { error: { code: 'session_invalid' } } });
    if (path === '/v1/auth/me') return route.fulfill({ json: identity() });
    if (path === '/v1/auth/login') {
      if (body!.otp && body!.recovery_code) return route.fulfill({ status: 422, json: { error: { code: 'exclusive_factor_required' } } });
      state.authenticated = true;
      if (body!.recovery_code) { state.method = 'recovery_code'; state.remaining -= 1; state.recoveryWindow = future(); }
      return route.fulfill({ json: identity() });
    }
    if (path === '/v1/auth/logout' || (path.startsWith('/v1/auth/sessions/') && method === 'DELETE')) { state.authenticated = false; return route.fulfill({ status: 204 }); }
    if (path === '/v1/auth/sessions') return route.fulfill({ json: { items: [{ id: state.session, created_at: '2026-10-08T00:00:00Z', last_seen_at: '2026-10-08T00:00:00Z', expires_at: '2030-01-01T00:00:00Z' }] } });
    if (path === '/v1/auth/mfa/enroll') return route.fulfill({ json: { provisioning_uri: uri, expires_in: 300 } });
    if (path === '/v1/auth/mfa/confirm' || path === '/v1/auth/mfa/replacement/confirm') {
      state.mfa = true; state.method = 'totp'; state.remaining = 10; state.session = NEW_SESSION; state.csrf = NEW_CSRF;
      state.recoveryWindow = null; state.replacement = null;
      return route.fulfill({ json: { ...identity(), recovery_codes: codes } });
    }
    if (path === '/v1/auth/mfa/recovery-codes') return route.fulfill({ json: { remaining: state.remaining, total: 10, generated_at: '2026-10-08T00:00:00Z' } });
    if (path === '/v1/auth/mfa/recovery-codes/rotate') {
      if (state.securityError) return route.fulfill({ status: 401, json: { error: { code: state.securityError } } });
      state.remaining = 10;
      if (state.holdRotation) { state.heldRotation = route; return; }
      if (state.loseRotation) { state.loseRotation = false; return route.abort('failed'); }
      return route.fulfill({ json: { recovery_codes: codes, remaining: 10, generated_at: '2026-10-08T00:00:00Z' } });
    }
    if (path === '/v1/auth/mfa/replacement/start') {
      if (state.securityError) return route.fulfill({ status: 401, json: { error: { code: state.securityError } } });
      state.replacement = { id: REPLACEMENT, expires_at: future() };
      if (state.holdReplacement) { state.heldReplacement = route; return; }
      return route.fulfill({ json: { replacement_id: REPLACEMENT, provisioning_uri: uri, expires_in: 300, expires_at: state.replacement.expires_at, mfa_replacement: state.replacement } });
    }
    if (path === '/v1/auth/mfa/replacement/cancel') { state.replacement = null; return route.fulfill({ status: 204 }); }
    if (path === '/v1/workspaces') return route.fulfill({ json: { items: [{ id: ALPHA, name: 'Alpha', role: 'owner', region: 'local' }, { id: BETA, name: 'Beta', role: 'owner', region: 'local' }] } });
    if (path === '/v1/accounts') return route.fulfill(state.failAccounts ? { status: 503, json: { error: { code: 'storage_unavailable' } } } : { json: { items: [ACCOUNT, SECOND_ACCOUNT].map((id, index) => ({ id, name: index ? 'Second simulator' : 'First simulator', connector_type: 'simulator', status: 'connected' })) } });
    if (path === '/v1/invitations/accept') return route.fulfill({ json: { workspace_id: BETA, role: 'owner' } });
    if (['/v1/api-keys', '/v1/invitations', '/v1/messages', '/v1/webhook-endpoints', '/v1/webhook-deliveries'].includes(path)) return route.fulfill({ json: { items: [] } });
    if (path === '/v1/usage') return route.fulfill({ json: { synthetic: true } });
    return route.fulfill({ status: 404, json: { error: { code: 'mock_route_not_defined' } } });
  });
  return state;
}

async function login(page: Page, recovery = false) {
  await page.goto('/');
  await page.getByRole('button', { name: 'Вход и регистрация', exact: true }).click();
  await page.getByLabel('Email', { exact: true }).fill('owner@example.com');
  await page.getByLabel('Пароль', { exact: true }).fill(PASSWORD);
  if (recovery) {
    await page.getByLabel('Код MFA, если включён', { exact: true }).fill('123456');
    await page.getByRole('combobox', { name: 'Способ подтверждения MFA', exact: true }).selectOption('recovery');
    await page.getByLabel('Одноразовый резервный код', { exact: true }).fill(codes[0]);
  }
  await page.getByRole('button', { name: 'Войти →', exact: true }).click();
  await expect(page.getByText('Эта сессия', { exact: true })).toBeVisible();
}
const recoveryPanel = (page: Page) => page.getByRole('region', { name: 'Восстановление MFA', exact: true });
const revealedCodes = (page: Page) => page.getByRole('textbox', { name: 'Резервные коды: сохраните сейчас', exact: true });
const securityRequests = (state: Awaited<ReturnType<typeof backend>>, suffix: string) => state.requests.filter(item => item.path.endsWith(suffix) && item.method === 'POST');
const settle = (page: Page) => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
async function rotate(page: Page, factor = 'otp') {
  await page.getByRole('button', { name: 'Заменить резервные коды', exact: true }).click();
  await page.getByLabel('Текущий пароль для изменения MFA', { exact: true }).fill(PASSWORD);
  await page.getByRole('combobox', { name: 'Подтверждение изменения MFA', exact: true }).selectOption(factor);
  if (factor === 'otp') await page.getByLabel('Текущий код аутентификатора', { exact: true }).fill('654321');
  else await page.getByLabel('Резервный код для изменения MFA', { exact: true }).fill(codes[0]);
  await page.getByRole('button', { name: 'Подтвердить замену резервных кодов', exact: true }).click();
}

test('recovery login sends password and only recovery factor, clears secret, and restores metadata after reload', async ({ page }) => {
  const state = await backend(page); state.remaining = 1; await login(page, true);
  expect(securityRequests(state, '/login')[0].body).toEqual({ email: 'owner@example.com', password: PASSWORD, recovery_code: codes[0] });
  await expect(recoveryPanel(page)).toContainText('Осталось резервных кодов: 0');
  await expect(page.getByLabel('Одноразовый резервный код', { exact: true })).toHaveCount(0);
  await page.reload();
  await expect(recoveryPanel(page)).toContainText('Осталось резервных кодов: 0');
  await expect(recoveryPanel(page)).toContainText('Вход выполнен с резервным кодом');
  await expect(revealedCodes(page)).toHaveCount(0);
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
  expect(page.url()).not.toContain(codes[0]);
});

test('enrollment shows ten one-time codes even if account refresh fails; copying requires its own click', async ({ page, context }) => {
  const state = await backend(page, false); await context.grantPermissions(['clipboard-read', 'clipboard-write']); await login(page);
  await page.evaluate(() => navigator.clipboard.writeText('unchanged-synthetic-clipboard'));
  await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(ALPHA);
  await page.getByRole('button', { name: 'Настроить MFA', exact: true }).click();
  await page.getByLabel('Код аутентификатора', { exact: true }).fill('123456'); state.failAccounts = true;
  await page.getByRole('button', { name: 'Подтвердить MFA', exact: true }).click();
  await expect(revealedCodes(page)).toHaveValue(codes.join('\n'));
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('unchanged-synthetic-clipboard');
  await page.getByRole('button', { name: 'Скопировать резервные коды', exact: true }).click();
  expect((await page.evaluate(() => navigator.clipboard.readText())).split(/\r?\n/)).toEqual(codes);
  await page.getByRole('button', { name: 'Скрыть резервные коды', exact: true }).click();
  await page.getByRole('button', { name: 'Обновить число кодов', exact: true }).click();
  await expect(revealedCodes(page)).toHaveCount(0);
  expect(securityRequests(state, '/mfa/confirm')).toHaveLength(1);
});

for (const factor of ['otp', 'recovery']) {
  test('code rotation requires fresh password plus ' + factor + ' and clears codes on workspace/account change', async ({ page }) => {
    const state = await backend(page); await login(page);
    await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(ALPHA);
    await rotate(page, factor); await expect(revealedCodes(page)).toHaveValue(codes.join('\n'));
    expect(securityRequests(state, '/recovery-codes/rotate')[0].body).toEqual({ password: PASSWORD, ...(factor === 'otp' ? { otp: '654321' } : { recovery_code: codes[0] }) });
    expect(securityRequests(state, '/recovery-codes/rotate')[0].headers['x-csrf-token']).toBe(CSRF);
    await page.getByRole('combobox', { name: 'Аккаунт', exact: true }).selectOption(SECOND_ACCOUNT);
    await expect(revealedCodes(page)).toHaveCount(0);
    await rotate(page, factor); await expect(revealedCodes(page)).toHaveValue(codes.join('\n'));
    await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(BETA);
    await expect(revealedCodes(page)).toHaveCount(0);
    expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
  });
}

test('wrong fresh password shows rejection, clears password/factor and does not reveal codes', async ({ page }) => {
  const state = await backend(page); state.securityError = 'reauthentication_failed'; await login(page); await rotate(page);
  await expect(page.getByRole('alert')).toContainText('reauthentication_failed');
  await expect(page.getByLabel('Текущий пароль для изменения MFA', { exact: true })).toHaveValue('');
  await expect(page.getByLabel('Текущий код аутентификатора', { exact: true })).toHaveValue('');
  await expect(revealedCodes(page)).toHaveCount(0);
  expect(securityRequests(state, '/recovery-codes/rotate')).toHaveLength(1);
});

test('uncertain code rotation never repeats POST or claims success after read-only count refresh', async ({ page }) => {
  const state = await backend(page); state.loseRotation = true; await login(page); await rotate(page);
  await expect(page.getByRole('alert')).toContainText('Результат изменения MFA неизвестен');
  await expect(revealedCodes(page)).toHaveCount(0);
  await page.getByRole('button', { name: 'Обновить число кодов', exact: true }).click();
  await expect(recoveryPanel(page)).toContainText('Осталось резервных кодов: 10');
  await expect(revealedCodes(page)).toHaveCount(0);
  expect(securityRequests(state, '/recovery-codes/rotate')).toHaveLength(1);
});

test('last-code recovery session replaces a lost authenticator with fresh password and renews outer CSRF', async ({ page }) => {
  const state = await backend(page); state.remaining = 1; await login(page, true); await page.reload();
  await page.getByRole('button', { name: 'Заменить аутентификатор', exact: true }).click();
  await expect(page.getByRole('combobox', { name: 'Подтверждение изменения MFA', exact: true })).toHaveValue('recovery_session');
  await page.getByLabel('Текущий пароль для изменения MFA', { exact: true }).fill(PASSWORD);
  await page.getByRole('button', { name: 'Получить QR нового аутентификатора', exact: true }).click();
  await expect(page.getByAltText('QR нового аутентификатора', { exact: true })).toBeVisible();
  expect(securityRequests(state, '/replacement/start')[0].body).toEqual({ password: PASSWORD });
  await page.getByLabel('Код нового аутентификатора', { exact: true }).fill('123456');
  await page.getByRole('button', { name: 'Подтвердить новый аутентификатор', exact: true }).click();
  await expect(revealedCodes(page)).toHaveValue(codes.join('\n'));
  await expect(page.getByAltText('QR нового аутентификатора', { exact: true })).toHaveCount(0);
  await expect(recoveryPanel(page)).toContainText('Осталось резервных кодов: 10');
  expect(securityRequests(state, '/replacement/confirm')[0].body).toEqual({ replacement_id: REPLACEMENT, otp: '123456' });
  await page.getByRole('button', { name: 'Выйти', exact: true }).click();
  await expect(revealedCodes(page)).toHaveCount(0);
  expect(securityRequests(state, '/logout').at(-1)!.headers['x-csrf-token']).toBe(NEW_CSRF);
});

test('pending replacement reload exposes only metadata and supports explicit cancellation without a new QR', async ({ page }) => {
  const state = await backend(page); await login(page);
  await page.getByRole('button', { name: 'Заменить аутентификатор', exact: true }).click();
  await page.getByLabel('Текущий пароль для изменения MFA', { exact: true }).fill(PASSWORD);
  await page.getByLabel('Текущий код аутентификатора', { exact: true }).fill('123456');
  await page.getByRole('button', { name: 'Получить QR нового аутентификатора', exact: true }).click();
  await expect(page.getByAltText('QR нового аутентификатора', { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByLabel('Ожидающая замена аутентификатора', { exact: true })).toContainText('QR больше не показывается');
  await expect(page.getByAltText('QR нового аутентификатора', { exact: true })).toHaveCount(0);
  expect(securityRequests(state, '/replacement/start')).toHaveLength(1);
  await page.getByRole('button', { name: 'Отменить замену аутентификатора', exact: true }).click();
  await expect(page.getByLabel('Ожидающая замена аутентификатора', { exact: true })).toHaveCount(0);
  expect(securityRequests(state, '/replacement/cancel')[0].body).toEqual({ replacement_id: REPLACEMENT });
});

test('expired recovery session cannot omit a factor for replacement', async ({ page }) => {
  const state = await backend(page); await login(page, true);
  state.recoveryWindow = '2020-01-01T00:00:00Z'; await page.reload();
  await page.getByRole('button', { name: 'Заменить аутентификатор', exact: true }).click();
  await expect(page.getByRole('combobox', { name: 'Подтверждение изменения MFA', exact: true })).toHaveValue('otp');
  await expect(page.getByRole('option', { name: 'Недавний вход с резервным кодом (5 минут)', exact: true })).toHaveJSProperty('disabled', true);
  expect(securityRequests(state, '/replacement/start')).toHaveLength(0);
});

for (const kind of ['codes', 'qr'] as const) {
  test('late ' + kind + ' response cannot restore secrets after self-revocation', async ({ page }) => {
    const state = await backend(page); await login(page);
    if (kind === 'codes') { state.holdRotation = true; await rotate(page); await expect.poll(() => Boolean(state.heldRotation)).toBeTruthy(); }
    else {
      state.holdReplacement = true;
      await page.getByRole('button', { name: 'Заменить аутентификатор', exact: true }).click();
      await page.getByLabel('Текущий пароль для изменения MFA', { exact: true }).fill(PASSWORD);
      await page.getByLabel('Текущий код аутентификатора', { exact: true }).fill('123456');
      await page.getByRole('button', { name: 'Получить QR нового аутентификатора', exact: true }).click();
      await expect.poll(() => Boolean(state.heldReplacement)).toBeTruthy();
    }
    await page.getByRole('button', { name: 'Завершить эту сессию', exact: true }).click();
    await expect(page.getByRole('button', { name: 'Войти →', exact: true })).toBeEnabled();
    if (kind === 'codes') await state.heldRotation!.fulfill({ json: { recovery_codes: codes, remaining: 10, generated_at: future() } });
    else await state.heldReplacement!.fulfill({ json: { replacement_id: REPLACEMENT, provisioning_uri: uri, expires_in: 300, expires_at: future() } });
    await settle(page);
    await expect(revealedCodes(page)).toHaveCount(0);
    await expect(page.getByAltText('QR нового аутентификатора', { exact: true })).toHaveCount(0);
    await expect(page.getByRole('alert')).toHaveCount(0);
  });
}

test('late codes cannot appear after invitation changes workspace while rotation is pending', async ({ page }) => {
  const state = await backend(page); await login(page);
  await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(ALPHA);
  state.holdRotation = true; await rotate(page);
  await expect.poll(() => Boolean(state.heldRotation)).toBeTruthy();
  await page.getByLabel('Код приглашения', { exact: true }).fill('synthetic-invitation-'.repeat(6));
  await page.getByRole('button', { name: 'Принять приглашение', exact: true }).click();
  await expect(page.getByRole('combobox', { name: 'Выбрать пространство', exact: true })).toHaveValue(BETA);
  await state.heldRotation!.fulfill({ json: { recovery_codes: codes, remaining: 10, generated_at: future() } });
  await settle(page);
  await expect(revealedCodes(page)).toHaveCount(0);
  await expect(page.getByRole('alert')).toHaveCount(0);
});

test('RU/EN recovery controls stay within a narrow viewport with no persisted secrets', async ({ page }) => {
  await backend(page); await login(page); await rotate(page);
  await page.getByRole('button', { name: 'EN', exact: true }).click();
  await expect(page.getByRole('region', { name: 'MFA recovery', exact: true })).toBeVisible();
  await expect(page.getByRole('textbox', { name: 'Recovery codes: save now', exact: true })).toHaveValue(codes.join('\n'));
  await page.getByRole('button', { name: 'Dismiss recovery codes', exact: true }).click();
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({ path: '../../work/console-mfa-recovery-mobile.png', fullPage: true, animations: 'disabled' });
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
});
