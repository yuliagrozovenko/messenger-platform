import { expect, type Locator, type Page, type Response } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { readdir, readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { api, ORIGIN, repository, type Actor } from './localIdentity';

export const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export const pathOf = (response: Response) => new URL(response.url()).pathname;
export async function publicJson(response: Response, expected: number, path: string) {
  if (response.status() !== expected) throw new Error(`${path}: expected HTTP ${expected}, received HTTP ${response.status()}`);
  return response.json();
}
export async function scope(response: Response, workspace: string) {
  const headers = await response.request().allHeaders();
  // Presence only: no cookie, CSRF, password, factor or local mail token value
  // can enter an assertion output or a screenshot.
  expect(headers['x-workspace-id']).toBe(workspace); expect(Boolean(headers['x-csrf-token'])).toBeTruthy();
  expect(Boolean(headers.cookie)).toBeTruthy(); expect(Boolean(headers.authorization)).toBeFalsy();
}
export async function uiCommand(page: Page, path: string, method: string, trigger: Locator, workspace: string, expected = 200) {
  const returned = page.waitForResponse(response => pathOf(response) === path && response.request().method() === method);
  await expect(trigger).toBeEnabled(); await trigger.click(); const response = await returned;
  const value = await publicJson(response, expected, path); await scope(response, workspace); return { response, value };
}
export async function createAccount(owner: Actor, workspace: string, name: string) {
  const value = await api(owner, '/v1/accounts', 'POST', { name, connector_type: 'simulator' }, workspace, 201);
  await api(owner, `/v1/accounts/${value.id}/start`, 'POST', undefined, workspace); return value.id as string;
}
export async function inviteOperator(owner: Actor, actor: Actor, workspace: string, accounts: string[]) {
  const directory = resolve(repository, 'work/mail'), before = new Set(await readdir(directory));
  await api(owner, '/v1/invitations', 'POST', { email: actor.email, role: 'operator', all_accounts: false, account_ids: accounts }, workspace, 201);
  const deadline = Date.now() + 10_000; let token = '';
  while (Date.now() < deadline && !token) {
    for (const name of await readdir(directory)) {
      if (before.has(name) || !/^[0-9a-f-]{36}\.json$/i.test(name)) continue;
      const mail = JSON.parse(await readFile(resolve(directory, name), 'utf8'));
      if (mail.recipient === actor.email && mail.purpose === 'workspace_invitation' && mail.synthetic_delivery === true && typeof mail.token === 'string') { token = mail.token; break; }
    }
    if (!token) await new Promise(resolveDelay => setTimeout(resolveDelay, 100));
  }
  if (!token) throw new Error('Owned synthetic invitation mail did not arrive within the test deadline');
  const value = await api(actor, '/v1/invitations/accept', 'POST', { token }); expect(value.workspace_id).toBe(workspace); expect(value.role).toBe('operator');
}
export function seedIncoming(workspace: string, account: string, event: string) {
  // Executed only by the explicitly granted real browser run. The existing
  // seeder itself restricts execution to this owned development DB and simulator.
  try { execFileSync(resolve(repository, '.venv/Scripts/python.exe'), [resolve(repository, 'scripts/seed_inbox_event.py'), '--tenant', workspace, '--account', account, '--event-id', event], { cwd: repository, stdio: 'pipe', timeout: 30_000, maxBuffer: 1_048_576 }); }
  catch { throw new Error('Owned development synthetic Inbox seed helper failed'); }
}
export async function openThread(page: Page, workspace: string, account: string, thread: string, queue = 'all') {
  await page.goto(`/?workspace=${workspace}&account=${account}&view=inbox`);
  await expect(page.getByRole('heading', { name: 'Диалоги команды', exact: true })).toBeVisible();
  await page.getByRole('combobox', { name: 'Очередь', exact: true }).selectOption(queue);
  const item = page.locator('.inbox-conversation').filter({ hasText: thread });
  await expect(item).toBeVisible({ timeout: 15_000 });
  await item.click();
  await expect(page.getByRole('region', { name: 'Переписка диалога', exact: true })).toContainText(thread);
}
export const notes = (page: Page) => page.getByRole('region', { name: 'Внутренние заметки', exact: true });
export async function openNotes(page: Page) {
  const loaded = page.waitForResponse(response => /^\/v1\/conversations\/[0-9a-f-]+\/notes$/.test(new URL(response.url()).pathname) && response.request().method() === 'GET');
  await page.getByRole('button', { name: 'Внутренние заметки', exact: true }).click();
  const response = await loaded;
  const value = await publicJson(response, 200, '/v1/conversations/owned-thread/notes');
  if (!Array.isArray(value.items) || !('next_before_note_sequence' in value)) throw new Error('Owned notes read returned an unexpected pagination shape');
  const failure = notes(page).getByRole('alert');
  if (await failure.count()) throw new Error(`Owned notes panel error: ${(await failure.innerText()).slice(0, 100)}`);
  await expect(notes(page).getByRole('textbox', { name: 'Текст внутренней заметки', exact: true })).toBeEnabled();
}
export async function tools(page: Page, tab: string) {
  const region = page.getByRole('region', { name: 'Совместная работа', exact: true });
  if (!await region.isVisible()) await page.getByRole('button', { name: 'Совместная работа', exact: true }).click();
  await region.getByRole('button', { name: tab, exact: true }).click(); return region;
}
export function requestKey() { return { 'Idempotency-Key': randomUUID() }; }
export { api, ORIGIN, repository, type Actor };
