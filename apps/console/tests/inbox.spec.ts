import { test, expect, type Page, type Route } from '@playwright/test';

const WORKSPACE = '11111111-1111-4111-8111-111111111111';
const ACCOUNT = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const SECOND = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const THREAD = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc';
const OTHER = 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee';
const MEMBERSHIP = 'abababab-abab-4bab-8bab-abababababab';
const COLLEAGUE = 'cdcdcdcd-cdcd-4dcd-8dcd-cdcdcdcdcdcd';
const SESSION = 'dddddddd-dddd-4ddd-8ddd-dddddddddddd';
const CSRF = 'synthetic-inbox-csrf';
const location = (account = ACCOUNT) => `/?workspace=${WORKSPACE}&account=${account}&view=inbox`;
type Request = { path: string; method: string; body: Record<string, unknown>; key?: string; headers: Record<string, string> };
type Conversation = ReturnType<typeof conversation>;
function message(text = 'Synthetic incoming >2^53', sequence = 1) {
  return { message_id: `aaaaaaaa-0000-4000-8000-${String(sequence).padStart(12, '0')}`, conversation_sequence: sequence,
    destination: { kind: 'user', id: '9007199254740993' }, status: 'provider_accepted', direction: 'inbound',
    actor_origin: 'external', source: 'mock_max_raw', synthetic: true, content: { text },
    observed_provider_chat_id: '-9007199254740993', created_at: '2026-10-11T01:00:00Z' };
}
function conversation(id = THREAD, account = ACCOUNT) {
  return { id, account_id: account, destination: { kind: 'user', id: id === THREAD ? '9007199254740993' : '9007199254740994' },
    status: 'open', control_mode: 'shared', control_version: 1, assignee_membership_id: null as string | null,
    last_activity_at: '2026-10-11T01:00:00Z', history_only: false, synthetic: true,
    allowed_actions: ['claim', 'reply', 'resolve', 'assign'], last_message: message(),
    contact: { id: 'acacacac-acac-4cac-8cac-acacacacacac', provider_user_id: '9007199254740993', identity_evidence: 'authenticated_incoming' } };
}
async function backend(page: Page) {
  const state = {
    role: 'owner', sessionStatus: 200, threads: [conversation(), conversation(OTHER, SECOND)], messages: [message()],
    requests: [] as Request[], held: [] as Route[], holdDetail: '', holdControl: false,
    failControlOnce: false, failReplyOnce: false, conflict: false, accessStatus: 200,
    controlCommits: 0, replyCommits: 0, replyKeys: new Map<string, unknown>(), controlKeys: new Map<string, unknown>(),
    nextBefore: null as number | null, older: [] as ReturnType<typeof message>[], nextCursor: null as string | null,
    holdList: false, listRequests: 0,
  };
  function actions(item: Conversation) {
    if (!item.assignee_membership_id) item.allowed_actions = ['claim', 'reply', 'assign', item.status === 'open' ? 'resolve' : 'reopen'];
    else if (item.assignee_membership_id === MEMBERSHIP) item.allowed_actions = ['release', 'reply', 'assign', item.control_mode === 'shared' ? 'takeover' : 'resume_automation', item.status === 'open' ? 'resolve' : 'reopen'];
    else item.allowed_actions = ['assign', 'resolve', 'resume_automation'];
  }
  const me = { id: 'edededed-eded-4ded-8ded-edededededed', email: 'synthetic-operator@example.com', session_id: SESSION,
    mfa_verified: true, mfa_enrolled: true, csrf_token: CSRF, authentication_method: 'totp',
    expires_at: '2030-10-11T01:00:00Z', authenticated_at: '2026-10-11T01:00:00Z' };
  await page.route('**/v1/**', async route => {
    const req = route.request(), url = new URL(req.url()), path = url.pathname, method = req.method();
    const body = req.postDataJSON() ?? {};
    const request = { path, method, body, key: req.headers()['idempotency-key'], headers: req.headers() };
    state.requests.push(request);
    if (path.endsWith('/inbox-stream')) return route.fulfill({ status: 503, body: '' });
    if (path.endsWith('/presence')) return route.fulfill({ json: { conversation_id: path.split('/')[3], server_time: '2026-10-11T01:00:00Z', items: [], has_more: false } });
    if (path === '/v1/auth/session') return route.fulfill({ status: state.sessionStatus, json: state.sessionStatus === 200 ? me : { error: { code: 'session_invalid' } } });
    if (path === '/v1/auth/me') return route.fulfill({ json: me });
    if (path === '/v1/workspaces') return route.fulfill({ json: { items: [{ id: WORKSPACE, name: 'Synthetic inbox workspace', role: state.role, region: 'local' }] } });
    if (path === '/v1/accounts') return route.fulfill({ json: { items: [ACCOUNT, SECOND].map((id, i) => ({ id, name: i ? 'Second account' : 'First account', connector_type: 'simulator', status: 'connected' })) } });
    if (path === '/v1/auth/sessions') return route.fulfill({ json: { items: [{ id: SESSION, created_at: me.authenticated_at, expires_at: me.expires_at, last_seen_at: me.authenticated_at }] } });
    if (['/v1/api-keys', '/v1/invitations', '/v1/webhook-endpoints', '/v1/webhook-deliveries'].includes(path)) return route.fulfill({ json: { items: [] } });
    if (path === '/v1/auth/logout') { state.sessionStatus = 401; return route.fulfill({ status: 204 }); }
    if (path === '/v1/messages') return route.fulfill({ json: { items: [] } });
    if (path === '/v1/usage') return route.fulfill({ json: { synthetic: true } });
    if (path === '/v1/conversations') {
      state.listRequests += 1;
      if (state.holdList) { state.held.push(route); return; }
      if (state.accessStatus !== 200) return route.fulfill({ status: state.accessStatus, json: { error: { code: 'account_scope_revoked' } } });
      return route.fulfill({ json: { items: state.threads.filter(item => item.account_id === url.searchParams.get('account_id') && (url.searchParams.get('queue') !== 'unassigned' || !item.assignee_membership_id)), next_cursor: state.nextCursor } });
    }
    if (path.endsWith('/inbox-assignees')) return route.fulfill({ json: { items: [{ membership_id: MEMBERSHIP, user_id: me.id, email: me.email, role: 'operator' }, { membership_id: COLLEAGUE, email: 'synthetic-colleague@example.com', role: 'operator' }] } });
    const found = /^\/v1\/conversations\/([^/]+)(?:\/(.+))?$/.exec(path);
    if (found) {
      const item = state.threads.find(row => row.id === found[1])!;
      const action = found[2];
      if (!item) return route.fulfill({ status: 404, json: { error: { code: 'not_found' } } });
      if (method === 'GET' && !action) {
        if (state.holdDetail === item.id) { state.held.push(route); return; }
        return route.fulfill({ json: item });
      }
      if (method === 'GET' && action === 'messages') return route.fulfill({ json: { items: url.searchParams.has('before_sequence') ? state.older : item.id === THREAD ? state.messages : [message('Second account message')], next_before_sequence: url.searchParams.has('before_sequence') ? null : state.nextBefore } });
      if (method === 'POST' && action === 'messages') {
        if (state.replyKeys.has(request.key!)) return route.fulfill({ status: 202, json: state.replyKeys.get(request.key!) });
        state.replyCommits += 1;
        const result = { message_id: 'fafafafa-fafa-4afa-8afa-fafafafafafa', status: 'accepted' }; state.replyKeys.set(request.key!, result);
        state.messages.push({ ...message(body.text as string, 2), direction: 'outbound', actor_origin: 'operator', source: 'public_api', status: 'accepted' });
        if (state.failReplyOnce) { state.failReplyOnce = false; return route.abort('failed'); }
        return route.fulfill({ status: 202, json: result });
      }
      if (state.holdControl) { state.held.push(route); return; }
      if (state.controlKeys.has(request.key!)) return route.fulfill({ json: state.controlKeys.get(request.key!) });
      if (state.conflict || body.expected_control_version !== item.control_version) {
        state.conflict = false; item.control_version += 1; item.assignee_membership_id = COLLEAGUE; actions(item);
        return route.fulfill({ status: 409, json: { error: { code: 'ownership_conflict' }, conversation: item } });
      }
      state.controlCommits += 1;
      if (action === 'claim') item.assignee_membership_id = MEMBERSHIP;
      if (action === 'release') item.assignee_membership_id = null;
      if (action === 'assign') item.assignee_membership_id = body.assignee_membership_id as string | null;
      if (action === 'takeover') item.control_mode = 'manual';
      if (action === 'resume-automation') item.control_mode = 'shared';
      if (action === 'status') item.status = body.status as string;
      item.control_version += 1; actions(item);
      const result = { conversation: structuredClone(item) }; state.controlKeys.set(request.key!, result);
      if (state.failControlOnce) { state.failControlOnce = false; return route.abort('failed'); }
      return route.fulfill({ json: result });
    }
    return route.fulfill({ status: 404, json: { error: { code: 'undefined_mock_route' } } });
  });
  return state;
}
async function openThread(page: Page, account = ACCOUNT, text = account === ACCOUNT ? 'Synthetic incoming >2^53' : 'Second account message') {
  await page.goto(location(account));
  await expect(page.getByRole('heading', { name: 'Диалоги команды', exact: true })).toBeVisible();
  await page.locator('.inbox-conversation').first().click();
  await expect(page.getByLabel('Переписка диалога')).toContainText(text);
}

test('durable view restores thread identity and shows claim, takeover, reply and factual evidence', async ({ page }) => {
  const state = await backend(page); await openThread(page);
  const thread = page.getByLabel('Переписка диалога');
  await expect(thread).toContainText('user:9007199254740993');
  await expect(thread).toContainText('Наблюдаемый chat ID: -9007199254740993');
  await expect(thread).toContainText('Входящее · external · mock_max_raw');
  await expect(thread).toContainText('provider_accepted');
  await expect(thread).not.toContainText('delivered');
  await page.getByRole('button', { name: 'Взять диалог', exact: true }).click();
  await expect(thread).toContainText('Версия 2');
  await page.getByRole('button', { name: 'Перейти к ручному ответу', exact: true }).click();
  await expect(thread).toContainText('Автоматика приостановлена только в этом диалоге');
  await page.getByRole('textbox', { name: 'Ответ оператора', exact: true }).fill('Synthetic operator reply');
  await page.getByRole('button', { name: 'Отправить ответ', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Ответ сохранён' })).toContainText('Ответ сохранён и принят в очередь');
  await expect(thread).toContainText('Исходящее · operator · public_api');
  const send = state.requests.find(req => req.path.endsWith('/messages') && req.method === 'POST')!;
  expect(send.body).toEqual({ text: 'Synthetic operator reply', expected_control_version: 3 });
  expect(send.headers['x-workspace-id']).toBe(WORKSPACE); expect(send.headers['x-csrf-token']).toBe(CSRF);
  expect(send.body.destination).toBeUndefined(); expect(send.headers.authorization).toBeUndefined();
  expect(state.requests.filter(req => req.path === '/v1/messages')).toHaveLength(0);
  await page.reload(); await page.getByLabel('Очередь', { exact: true }).selectOption('mine');
  await page.locator('.inbox-conversation').first().click();
  await expect(thread).toContainText('Версия 3'); await expect(thread).toContainText('Synthetic operator reply');
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
});

test('lost control response retries the same key and CAS version without another commit', async ({ page }) => {
  const state = await backend(page); state.failControlOnce = true; await openThread(page);
  await page.getByRole('button', { name: 'Взять диалог', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Повторить прежний запрос', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Повторить прежний запрос', exact: true }).click();
  await expect(page.getByLabel('Переписка диалога')).toContainText('Версия 2');
  const requests = state.requests.filter(req => req.path.endsWith('/claim'));
  expect(requests).toHaveLength(2); expect(requests[0].key).toBe(requests[1].key); expect(requests[0].body).toEqual(requests[1].body);
  expect(state.controlCommits).toBe(1);
});

test('lost reply response retries only the original text and key', async ({ page }) => {
  const state = await backend(page); state.failReplyOnce = true; await openThread(page);
  await page.getByRole('textbox', { name: 'Ответ оператора', exact: true }).fill('Same synthetic reply');
  await page.getByRole('button', { name: 'Отправить ответ', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Повторить прежний запрос', exact: true })).toBeVisible();
  // Another operator control update must not turn the same text into a new send.
  state.threads[0].control_version = 2;
  await page.getByRole('button', { name: 'Обновить inbox', exact: true }).click();
  await expect(page.getByLabel('Переписка диалога')).toContainText('Версия 2');
  await expect(page.getByRole('button', { name: 'Взять диалог', exact: true })).toBeDisabled();
  await page.getByRole('button', { name: 'Отправить ответ', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Ответ сохранён' })).toContainText('Ответ сохранён');
  const requests = state.requests.filter(req => req.path.endsWith('/messages') && req.method === 'POST');
  expect(requests).toHaveLength(2); expect(requests[0].key).toBe(requests[1].key); expect(requests[0].body).toEqual(requests[1].body); expect(state.replyCommits).toBe(1);
  await expect(page.getByRole('textbox', { name: 'Ответ оператора', exact: true })).toHaveValue('');
});

test('editing uncertain reply clears the old retry and gives the changed text a new key', async ({ page }) => {
  const state = await backend(page); state.failReplyOnce = true; await openThread(page);
  await page.getByRole('textbox', { name: 'Ответ оператора', exact: true }).fill('First unknown reply');
  await page.getByRole('button', { name: 'Отправить ответ', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Повторить прежний запрос', exact: true })).toBeVisible();
  await page.getByRole('textbox', { name: 'Ответ оператора', exact: true }).fill('Explicit different reply');
  await expect(page.getByRole('button', { name: 'Повторить прежний запрос', exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'Отправить ответ', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Ответ сохранён' })).toContainText('Ответ сохранён');
  const requests = state.requests.filter(req => req.path.endsWith('/messages') && req.method === 'POST');
  expect(requests[0].key).not.toBe(requests[1].key); expect(requests[1].body.text).toBe('Explicit different reply');
});

test('409 ownership conflict refreshes current assignment and clears stale draft', async ({ page }) => {
  const state = await backend(page); state.conflict = true; await openThread(page);
  await page.getByRole('textbox', { name: 'Ответ оператора', exact: true }).fill('Draft under old ownership');
  await page.getByRole('button', { name: 'Взять диалог', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('Диалог изменился');
  await expect(page.getByLabel('Переписка диалога')).toContainText(COLLEAGUE);
  await expect(page.getByRole('textbox', { name: 'Ответ оператора', exact: true })).toHaveValue('');
  await expect(page.getByRole('button', { name: 'Отправить ответ', exact: true })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Повторить прежний запрос', exact: true })).toHaveCount(0);
});

test('late forbidden old-account detail cannot purge the newly selected account', async ({ page }) => {
  const state = await backend(page); state.holdDetail = THREAD; await page.goto(location());
  await page.locator('.inbox-conversation').first().click(); await expect.poll(() => state.held.length).toBeGreaterThan(0);
  await page.getByLabel('Аккаунт inbox', { exact: true }).selectOption(SECOND);
  await page.locator('.inbox-conversation').first().click();
  await expect(page.getByLabel('Переписка диалога')).toContainText('Second account message');
  await page.getByRole('textbox', { name: 'Ответ оператора', exact: true }).fill('New account draft');
  for (const route of state.held) await route.fulfill({ status: 403, json: { error: { code: 'old_scope_revoked' } } });
  await expect(page.getByLabel('Переписка диалога')).toContainText('Second account message');
  await expect(page.getByRole('textbox', { name: 'Ответ оператора', exact: true })).toHaveValue('New account draft');
  await expect(page.getByRole('alert')).toHaveCount(0);
});

test('late forbidden control from a previous thread cannot purge the current thread draft', async ({ page }) => {
  const state = await backend(page); state.threads[1].account_id = ACCOUNT; state.holdControl = true; await openThread(page);
  await page.getByRole('button', { name: 'Взять диалог', exact: true }).click(); await expect.poll(() => state.held.length).toBeGreaterThan(0);
  await page.locator('.inbox-conversation').nth(1).click();
  await expect(page.getByLabel('Переписка диалога')).toContainText('Second account message');
  await page.getByRole('textbox', { name: 'Ответ оператора', exact: true }).fill('New thread draft');
  for (const route of state.held) await route.fulfill({ status: 403, json: { error: { code: 'previous_thread_revoked' } } });
  await expect(page.getByRole('textbox', { name: 'Ответ оператора', exact: true })).toHaveValue('New thread draft');
  await expect(page.getByRole('alert')).toHaveCount(0);
});

for (const status of [403, 404]) {
  test(`current ${status} purges transcript, draft and retry, including a non-JSON response`, async ({ page }) => {
    const state = await backend(page); state.failReplyOnce = true; await openThread(page);
    await page.getByRole('textbox', { name: 'Ответ оператора', exact: true }).fill('Sensitive synthetic draft');
    await page.getByRole('button', { name: 'Отправить ответ', exact: true }).click();
    await expect(page.getByRole('button', { name: 'Повторить прежний запрос', exact: true })).toBeVisible();
    await page.route('**/v1/conversations?*', route => route.fulfill({ status, body: 'scope revoked' }));
    await page.getByRole('button', { name: 'Обновить inbox', exact: true }).click();
    await expect(page.getByRole('alert')).toContainText('История и черновик очищены');
    await expect(page.getByLabel('Переписка диалога')).not.toContainText('Synthetic incoming');
    await expect(page.getByRole('textbox', { name: 'Ответ оператора', exact: true })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Повторить прежний запрос', exact: true })).toHaveCount(0);
    expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
  });
}

test('current401 purges Inbox immediately and returns to password sign-in', async ({ page }) => {
  const state = await backend(page); await openThread(page); state.accessStatus = 401;
  await page.getByRole('textbox', { name: 'Ответ оператора', exact: true }).fill('Revoked session draft');
  await page.getByRole('button', { name: 'Обновить inbox', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Войти →', exact: true })).toBeVisible();
  await expect(page.getByLabel('Общий inbox', { exact: true })).toHaveCount(0);
  expect(new URL(page.url()).search).toBe('');
});

test('logout while control response is held cannot restore Inbox or draft', async ({ page }) => {
  const state = await backend(page); state.holdControl = true; await openThread(page);
  await page.getByRole('button', { name: 'Взять диалог', exact: true }).click(); await expect.poll(() => state.held.length).toBeGreaterThan(0);
  await page.getByRole('button', { name: 'Выйти', exact: true }).click();
  await expect(page.getByLabel('Ключ API тестового пространства', { exact: true })).toBeVisible();
  for (const route of state.held) await route.fulfill({ json: { conversation: state.threads[0] } });
  await expect(page.getByLabel('Общий inbox', { exact: true })).toHaveCount(0);
  await expect(page.getByText('Synthetic incoming >2^53', { exact: true })).toHaveCount(0);
});

for (const role of ['developer', 'billing_viewer']) {
  test(`role ${role} cannot restore Inbox or request transcripts`, async ({ page }) => {
    const state = await backend(page); state.role = role; await page.goto(location());
    await expect(page.getByRole('combobox', { name: 'Выбрать пространство', exact: true })).toHaveValue(WORKSPACE);
    await expect(page.getByRole('button', { name: 'Открыть общий inbox', exact: false })).toHaveCount(0);
    await expect(page.getByLabel('Общий inbox', { exact: true })).toHaveCount(0);
    expect(state.requests.filter(req => req.path.startsWith('/v1/conversations') || req.path === '/v1/messages')).toHaveLength(0);
  });
}

test('manager assignment and explicit resume/status send only allowed CAS operations', async ({ page }) => {
  const state = await backend(page); await openThread(page);
  await page.getByLabel('Назначить оператора', { exact: true }).selectOption(MEMBERSHIP);
  await page.getByRole('button', { name: 'Назначить', exact: true }).click();
  await expect(page.getByLabel('Переписка диалога')).toContainText('Версия 2');
  await page.getByRole('button', { name: 'Перейти к ручному ответу', exact: true }).click();
  await expect(page.getByLabel('Переписка диалога')).toContainText('Версия 3');
  await page.getByRole('button', { name: 'Возобновить автоматику', exact: true }).click();
  await expect(page.getByLabel('Переписка диалога')).toContainText('Версия 4');
  await page.getByRole('button', { name: 'Решить диалог', exact: true }).click();
  await expect(page.getByLabel('Переписка диалога')).toContainText('Версия 5');
  const assign = state.requests.find(req => req.path.endsWith('/assign'))!;
  expect(assign.body).toEqual({ expected_control_version: 1, assignee_membership_id: MEMBERSHIP });
  expect(state.requests.find(req => req.path.endsWith('/resume-automation'))!.body.expected_control_version).toBe(3);
  const status = state.requests.find(req => req.path.endsWith('/status'))!; expect(status.method).toBe('PATCH'); expect(status.body.status).toBe('resolved');
});

test('sequence pagination orders same timestamps and keeps import/provenance distinct', async ({ page }) => {
  const state = await backend(page);
  state.messages = [message('Newest same timestamp', 3), message('Middle same timestamp', 2)]; state.nextBefore = 2;
  state.older = [{ ...message('Imported real evidence', 1), synthetic: false, source: 'history_import', actor_origin: 'external' }];
  await openThread(page, ACCOUNT, 'Newest same timestamp');
  await page.getByRole('button', { name: 'Ранние сообщения', exact: true }).click();
  await expect(page.locator('.inbox-message > p')).toHaveText(['Imported real evidence', 'Middle same timestamp', 'Newest same timestamp']);
  const imported = page.locator('.inbox-message').filter({ hasText: 'Imported real evidence' });
  await expect(imported).toContainText('history_import'); await expect(imported).toContainText('Провайдер'); await expect(imported).not.toContainText('synthetic');
  state.messages[0].status = 'read';
  state.messages.push(message('New incoming after history page', 4));
  await page.getByRole('button', { name: 'Обновить inbox', exact: true }).click();
  await expect(page.locator('.inbox-message > p')).toHaveText(['Imported real evidence', 'Middle same timestamp', 'Newest same timestamp', 'New incoming after history page']);
  await expect(page.locator('.inbox-message').filter({ hasText: 'Newest same timestamp' }).getByText('read', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Ранние сообщения', exact: true })).toHaveCount(0);
  expect(await page.locator('.inbox-message').count()).toBe(4);
  expect(state.requests.find(req => req.path.endsWith('/messages') && req.method === 'GET')!.body).toEqual({});
});

test('English narrow Inbox stays usable and preserves IDs as strings', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 }); await backend(page); await openThread(page);
  await page.getByRole('button', { name: 'EN', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Team conversations', exact: true })).toBeVisible();
  await expect(page.getByLabel('Conversation thread')).toContainText('user:9007199254740993');
  await expect(page.getByRole('button', { name: 'Claim conversation', exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
});

test('bounded polling does not start another list request while the previous poll waits', async ({ page }) => {
  const state = await backend(page); await page.clock.install(); await openThread(page);
  state.holdList = true; const baseline = state.listRequests;
  await page.clock.fastForward(5100); await expect.poll(() => state.held.length).toBeGreaterThan(0);
  await page.clock.fastForward(6000); expect(state.listRequests).toBe(baseline + 1);
  state.holdList = false;
  for (const route of state.held) await route.fulfill({ json: { items: [state.threads[0]], next_cursor: null } });
});
