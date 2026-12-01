import { test, expect, type BrowserContext, type APIResponse, type APIRequestContext } from '@playwright/test';
import { createHmac, randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { readdir, readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const ORIGIN = 'http://127.0.0.1:5173';
const repository = fileURLToPath(new URL('../../../', import.meta.url));
const mailDirectory = resolve(repository, 'work/mail');
type Actor = { context: BrowserContext; csrf: string; userId: string; email: string };
type Conversation = { id: string; account_id: string; destination: { kind: string; id: string };
  control_version: number; control_mode: string; assignee_membership_id: string | null;
  primary_contact_id: string | null; contact?: { id: string; identity_evidence: string }; history_only: boolean };

// Independent RFC6238 client. Factor/key/password/token values stay in this process;
// real-test tracing and automatic screenshots are disabled by the shared config.
function currentOtp(secret: string) {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'; let bits = '';
  for (const char of secret.replace(/=+$/, '')) bits += alphabet.indexOf(char).toString(2).padStart(5, '0');
  const key = Buffer.from(Array.from({ length: Math.floor(bits.length / 8) }, (_, index) => parseInt(bits.slice(index * 8, index * 8 + 8), 2)));
  const counter = Buffer.alloc(8); counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000)));
  const hash = createHmac('sha1', key).update(counter).digest(); const offset = hash[19] & 15;
  return ((hash.readUInt32BE(offset) & 0x7fffffff) % 1000000).toString().padStart(6, '0');
}

async function status(response: APIResponse, expected: number, path: string) {
  // Never attach an auth/mint response body to an assertion: it may contain secrets.
  if (response.status() !== expected) throw new Error(`${path}: expected HTTP ${expected}, received HTTP ${response.status()}`);
  return response.status() === 204 ? {} : await response.json();
}
async function api(actor: Actor, path: string, method = 'GET', data?: unknown, workspace?: string, expected = 200) {
  const response = await actor.context.request.fetch(path, { method, data,
    headers: { Origin: ORIGIN, 'X-CSRF-Token': actor.csrf, ...(workspace ? { 'X-Workspace-ID': workspace } : {}) } });
  return status(response, expected, path);
}
async function localToken(recipient: string, purpose: string, priorNames: Set<string>) {
  const deadline = Date.now() + 10_000;
  while (Date.now() < deadline) {
    for (const name of await readdir(mailDirectory)) {
      if (priorNames.has(name) || !/^[0-9a-f-]{36}\.json$/i.test(name)) continue;
      const mail = JSON.parse(await readFile(resolve(mailDirectory, name), 'utf8'));
      if (mail.recipient === recipient && mail.purpose === purpose && mail.synthetic_delivery === true && typeof mail.token === 'string') return mail.token as string;
    }
    await new Promise(resolveDelay => setTimeout(resolveDelay, 100));
  }
  throw new Error('Owned synthetic local mail was not delivered within the test deadline');
}
async function register(context: BrowserContext, email: string, owner = false): Promise<Actor> {
  const password = `Synthetic-Inbox-${randomUUID()}!`;
  const priorNames = new Set(await readdir(mailDirectory));
  await status(await context.request.post('/v1/auth/register', { headers: { Origin: ORIGIN }, data: { email, password } }), 202, '/v1/auth/register');
  const token = await localToken(email, 'verify_email', priorNames);
  await status(await context.request.post('/v1/auth/verify-email', { headers: { Origin: ORIGIN }, data: { token } }), 200, '/v1/auth/verify-email');
  const login = await status(await context.request.post('/v1/auth/login', { headers: { Origin: ORIGIN }, data: { email, password } }), 200, '/v1/auth/login');
  const actor: Actor = { context, csrf: login.csrf_token, userId: '', email };
  actor.userId = (await api(actor, '/v1/auth/me')).id;
  if (owner) {
    const provision = await api(actor, '/v1/auth/mfa/enroll', 'POST');
    const factor = new URL(provision.provisioning_uri).searchParams.get('secret')!;
    const confirmed = await api(actor, '/v1/auth/mfa/confirm', 'POST', { otp: currentOtp(factor) });
    actor.csrf = confirmed.csrf_token;
  }
  return actor;
}
async function createAccount(owner: Actor, workspace: string, name: string) {
  const created = await api(owner, '/v1/accounts', 'POST', { name, connector_type: 'simulator' }, workspace, 201);
  await api(owner, `/v1/accounts/${created.id}/start`, 'POST', undefined, workspace);
  return created.id as string;
}
async function invite(owner: Actor, actor: Actor, workspace: string, accountIds: string[]) {
  const priorNames = new Set(await readdir(mailDirectory));
  await api(owner, '/v1/invitations', 'POST', { email: actor.email, role: 'operator', all_accounts: false, account_ids: accountIds }, workspace, 201);
  const token = await localToken(actor.email, 'workspace_invitation', priorNames);
  const accepted = await api(actor, '/v1/invitations/accept', 'POST', { token });
  expect(accepted.workspace_id).toBe(workspace); expect(accepted.role).toBe('operator');
}
function seed(workspace: string, account: string, eventId: string, userReference = false) {
  try {
    execFileSync(resolve(repository, '.venv/Scripts/python.exe'), [resolve(repository, 'scripts/seed_inbox_event.py'),
      '--tenant', workspace, '--account', account, '--event-id', eventId, ...(userReference ? ['--seed-user-reference'] : [])],
    { cwd: repository, stdio: 'pipe' });
  } catch { throw new Error('Owned development synthetic Inbox seed helper failed'); }
}

test('two real cookie operators race one claim, manual reply persists and tenant/account scopes stay isolated', async ({ browser, playwright }) => {
  test.setTimeout(180_000);
  const id = randomUUID(), eventId = randomUUID();
  const contexts: BrowserContext[] = []; const actors: Actor[] = [];
  let integration: APIRequestContext | null = null;
  let owner: Actor | null = null, keyId = '', workspaceA = '';
  try {
    for (let index = 0; index < 3; index += 1) contexts.push(await browser.newContext({ baseURL: ORIGIN, viewport: { width: 1440, height: 1000 }, locale: 'ru-RU' }));
    owner = await register(contexts[0], `inbox-owner-${id}@example.com`, true); actors.push(owner);
    const operator1 = await register(contexts[1], `inbox-operator1-${id}@example.com`); actors.push(operator1);
    const operator2 = await register(contexts[2], `inbox-operator2-${id}@example.com`); actors.push(operator2);
    workspaceA = (await api(owner, '/v1/workspaces', 'POST', { name: `Synthetic Inbox A ${id.slice(0, 8)}`, region: 'local' }, undefined, 201)).id;
    const workspaceB = (await api(owner, '/v1/workspaces', 'POST', { name: `Synthetic Inbox B ${id.slice(0, 8)}`, region: 'local' }, undefined, 201)).id as string;
    const accountA1 = await createAccount(owner, workspaceA, `Synthetic A1 ${id.slice(0, 8)}`);
    const accountA2 = await createAccount(owner, workspaceA, `Synthetic A2 ${id.slice(0, 8)}`);
    const accountB1 = await createAccount(owner, workspaceB, `Synthetic B1 ${id.slice(0, 8)}`);
    await invite(owner, operator1, workspaceA, [accountA1, accountA2]);
    await invite(owner, operator2, workspaceA, [accountA1]);
    const members = (await api(owner, '/v1/memberships', 'GET', undefined, workspaceA)).items as { id: string; user_id: string }[];
    const membership1 = members.find(member => member.user_id === operator1.userId)!.id;
    const membership2 = members.find(member => member.user_id === operator2.userId)!.id;
    const minted = await api(owner, '/v1/api-keys', 'POST', { label: `Synthetic inbox automation ${id.slice(0, 8)}`,
      account_ids: [accountA1, accountA2], actions: ['accounts:read', 'messages:read', 'messages:send', 'usage:read'], expires_in_days: 1 }, workspaceA, 201);
    keyId = minted.id;
    integration = await playwright.request.newContext({ baseURL: ORIGIN, extraHTTPHeaders: { Authorization: `Bearer ${minted.secret}` } });
    seed(workspaceA, accountA1, eventId); seed(workspaceA, accountA2, eventId); seed(workspaceB, accountB1, eventId, true);
    const destination = { kind: 'chat', id: `synthetic-inbox-${eventId}` };
    const rowsA = (await api(owner, '/v1/conversations?queue=all', 'GET', undefined, workspaceA)).items as Conversation[];
    const rowsB = (await api(owner, '/v1/conversations?queue=all', 'GET', undefined, workspaceB)).items as Conversation[];
    const threadA1 = rowsA.find(row => row.account_id === accountA1 && row.destination.id === destination.id)!;
    const threadA2 = rowsA.find(row => row.account_id === accountA2 && row.destination.id === destination.id)!;
    const threadB1 = rowsB.find(row => row.account_id === accountB1 && row.destination.id === destination.id)!;
    expect(new Set([threadA1.id, threadA2.id, threadB1.id]).size).toBe(3);
    expect([threadA1, threadA2, threadB1].every(row => row.destination.kind === 'chat' && row.primary_contact_id === null)).toBeTruthy();
    for (const [workspace, thread] of [[workspaceA, threadA1], [workspaceA, threadA2], [workspaceB, threadB1]] as const) {
      const timeline = await api(owner, `/v1/conversations/${thread.id}/messages`, 'GET', undefined, workspace);
      expect(timeline.items.length).toBe(1); expect(timeline.items[0].provider_message_id).toBe(eventId);
      expect(timeline.items[0].synthetic).toBe(true); expect(timeline.items[0].conversation_sequence).toBe(1);
    }
    const foreignReference = rowsB.find(row => row.destination.kind === 'user' && row.destination.id === `synthetic-user-${eventId}`)!;
    expect(Boolean(foreignReference)).toBeTruthy(); expect(foreignReference.history_only).toBe(true);
    const foreignDetail = await api(owner, `/v1/conversations/${foreignReference.id}`, 'GET', undefined, workspaceB);
    const foreignContact = foreignDetail.contact.id as string;
    expect((await api(owner, `/v1/contacts/${foreignContact}`, 'GET', undefined, workspaceB)).identity_evidence).toBe('requested_destination');
    for (const path of [`/v1/conversations/${threadB1.id}`, `/v1/conversations/${threadB1.id}/messages`, `/v1/contacts/${foreignContact}`]) {
      expect((await operator1.context.request.get(path, { headers: { 'X-Workspace-ID': workspaceA } })).status()).toBe(404);
    }
    expect((await operator2.context.request.get(`/v1/conversations?account_id=${accountA2}`, { headers: { 'X-Workspace-ID': workspaceA } })).status()).toBe(404);
    expect((await operator2.context.request.get(`/v1/conversations/${threadA2.id}`, { headers: { 'X-Workspace-ID': workspaceA } })).status()).toBe(404);

    const page1 = await contexts[1].newPage(), page2 = await contexts[2].newPage();
    const pages = [page1, page2];
    await Promise.all(pages.map(page => page.goto(`/?workspace=${workspaceA}&account=${accountA1}&view=inbox`)));
    await Promise.all(pages.map(async page => {
      await expect(page.getByRole('heading', { name: 'Диалоги команды', exact: true })).toBeVisible();
      await page.locator('.inbox-conversation').filter({ hasText: `Synthetic inbox incoming ${eventId}` }).click();
      await expect(page.getByRole('region', { name: 'Переписка диалога', exact: true })).toContainText(threadA1.id);
      await expect(page.getByRole('button', { name: 'Взять диалог', exact: true })).toBeVisible();
      await expect(page.getByRole('button', { name: 'Отправить ответ', exact: true })).toBeDisabled();
    }));
    const claims = pages.map(page => page.waitForResponse(response => new URL(response.url()).pathname === `/v1/conversations/${threadA1.id}/claim` && response.request().method() === 'POST'));
    await Promise.all(pages.map(page => page.getByRole('button', { name: 'Взять диалог', exact: true }).click()));
    const claimResponses = await Promise.all(claims);
    expect(claimResponses.map(response => response.status()).sort()).toEqual([200, 409]);
    const claimKeys = claimResponses.map(response => response.request().headers()['idempotency-key']);
    expect(claimKeys.every(Boolean)).toBeTruthy(); expect(claimKeys[0]).not.toBe(claimKeys[1]);
    expect(claimResponses.every(response => response.request().postDataJSON().expected_control_version === 1)).toBeTruthy();
    const winnerIndex = claimResponses.findIndex(response => response.status() === 200), loserIndex = 1 - winnerIndex;
    const winner = pages[winnerIndex], loser = pages[loserIndex];
    const winnerMembership = winnerIndex === 0 ? membership1 : membership2;
    const winnerThread = winner.getByRole('region', { name: 'Переписка диалога', exact: true });
    await expect(loser.getByRole('alert')).toContainText('Диалог изменился');
    await expect(loser.getByRole('region', { name: 'Переписка диалога', exact: true })).toContainText(winnerMembership);
    await expect(loser.getByRole('textbox', { name: 'Ответ оператора', exact: true })).toBeDisabled();
    await expect(loser.getByRole('button', { name: 'Взять диалог', exact: true })).toHaveCount(0);
    await expect(winnerThread).toContainText('Версия 2');
    await winner.getByRole('button', { name: 'Перейти к ручному ответу', exact: true }).click();
    await expect(winnerThread).toContainText('Версия 3');
    await expect(winnerThread).toContainText('Автоматика приостановлена только в этом диалоге');
    const text = `Synthetic two-operator reply ${eventId}`;
    await winner.getByRole('textbox', { name: 'Ответ оператора', exact: true }).fill(text);
    const replyRequest = winner.waitForRequest(request => new URL(request.url()).pathname === `/v1/conversations/${threadA1.id}/messages` && request.method() === 'POST');
    await winner.getByRole('button', { name: 'Отправить ответ', exact: true }).click();
    expect((await replyRequest).postDataJSON()).toEqual({ text, expected_control_version: 3 });
    const reply = winner.locator('.inbox-message').filter({ hasText: text });
    await expect(reply.getByText('provider_accepted', { exact: true })).toBeVisible({ timeout: 20_000 });
    await expect(reply).toContainText('Исходящее · operator'); await expect(reply).not.toContainText('delivered');
    const committed = await api(owner, `/v1/conversations/${threadA1.id}`, 'GET', undefined, workspaceA);
    expect(committed.assignee_membership_id).toBe(winnerMembership); expect(committed.control_mode).toBe('manual'); expect(committed.control_version).toBe(3);
    const quotaBefore = await api(owner, '/v1/usage', 'GET', undefined, workspaceA);
    const blocked = await integration.post('/v1/messages', { headers: { 'Idempotency-Key': randomUUID() }, data: {
      account_id: accountA1, destination, content: { type: 'text', text: 'Synthetic blocked automation' } } });
    expect(blocked.status()).toBe(409); expect((await blocked.json()).error.code).toBe('automation_paused');
    const quotaAfter = await api(owner, '/v1/usage', 'GET', undefined, workspaceA);
    expect({ reserved: quotaAfter.reserved, committed: quotaAfter.committed }).toEqual({ reserved: quotaBefore.reserved, committed: quotaBefore.committed });
    const allowed = await status(await integration.post('/v1/messages', { headers: { 'Idempotency-Key': randomUUID() }, data: {
      account_id: accountA2, destination, content: { type: 'text', text: `Synthetic other-account automation ${eventId}` } } }), 202, '/v1/messages other-account automation');
    await expect.poll(async () => (await (await integration!.get(`/v1/messages?account_id=${accountA2}`)).json()).items.find((item: { message_id: string }) => item.message_id === allowed.message_id)?.status,
      { timeout: 20_000 }).toBe('provider_accepted');
    expect((await api(owner, `/v1/conversations/${threadA2.id}`, 'GET', undefined, workspaceA)).control_mode).toBe('shared');
    const acceptedTimeline = await api(owner, `/v1/conversations/${threadA1.id}/messages`, 'GET', undefined, workspaceA);
    expect(acceptedTimeline.items.filter((item: { content: { text: string } }) => item.content.text === text).length).toBe(1);
    expect(acceptedTimeline.items.length).toBe(2);

    await winner.reload();
    await expect(winner.getByRole('heading', { name: 'Диалоги команды', exact: true })).toBeVisible();
    expect(new URL(winner.url()).searchParams.get('view')).toBe('inbox');
    await winner.getByRole('combobox', { name: 'Очередь', exact: true }).selectOption('mine');
    await winner.locator('.inbox-conversation').filter({ hasText: text }).click();
    await expect(winnerThread).toContainText(threadA1.id); await expect(winnerThread).toContainText(winnerMembership);
    await expect(winnerThread).toContainText('Версия 3'); await expect(winnerThread).toContainText('Автоматика приостановлена только в этом диалоге');
    await expect(winner.locator('.inbox-message').filter({ hasText: text }).getByText('provider_accepted', { exact: true })).toBeVisible();
    expect(await winner.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
    await expect(page2.getByRole('combobox', { name: 'Аккаунт inbox', exact: true }).getByRole('option', { name: `Synthetic A2 ${id.slice(0, 8)}`, exact: true })).toHaveCount(0);
  } finally {
    if (owner && keyId && workspaceA) await owner.context.request.delete(`/v1/api-keys/${keyId}`, { headers: { Origin: ORIGIN, 'X-CSRF-Token': owner.csrf, 'X-Workspace-ID': workspaceA } });
    for (const actor of actors) await actor.context.request.post('/v1/auth/logout', { headers: { Origin: ORIGIN, 'X-CSRF-Token': actor.csrf } });
    await integration?.dispose();
    for (const context of contexts) await context.close();
  }
});
