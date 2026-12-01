import type { APIResponse, BrowserContext } from '@playwright/test';
import { createHmac, randomUUID } from 'node:crypto';
import { readdir, readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

export const ORIGIN = 'http://127.0.0.1:5173';
export const repository = fileURLToPath(new URL('../../../', import.meta.url));
const mailDirectory = resolve(repository, 'work/mail');
export type Actor = { context: BrowserContext; csrf: string; userId: string; email: string };

// Factors, passwords, local mail tokens and cookies remain process-local.
// Real-test tracing and automatic failure screenshots are disabled in config.
function currentOtp(secret: string) {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'; let bits = '';
  for (const char of secret.replace(/=+$/, '')) bits += alphabet.indexOf(char).toString(2).padStart(5, '0');
  const key = Buffer.from(Array.from({ length: Math.floor(bits.length / 8) }, (_, index) => parseInt(bits.slice(index * 8, index * 8 + 8), 2)));
  const counter = Buffer.alloc(8); counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000)));
  const hash = createHmac('sha1', key).update(counter).digest(); const offset = hash[19] & 15;
  return ((hash.readUInt32BE(offset) & 0x7fffffff) % 1000000).toString().padStart(6, '0');
}

export async function status(response: APIResponse, expected: number, path: string) {
  // Never attach a mint/auth body to an assertion: it may contain credentials.
  if (response.status() !== expected) throw new Error(`${path}: expected HTTP ${expected}, received HTTP ${response.status()}`);
  return response.status() === 204 ? {} : await response.json();
}

export async function api(actor: Actor, path: string, method = 'GET', data?: unknown, workspace?: string,
  expected = 200, extraHeaders: Record<string, string> = {}) {
  return status(await actor.context.request.fetch(path, { method, data,
    headers: { Origin: ORIGIN, 'X-CSRF-Token': actor.csrf, ...(workspace ? { 'X-Workspace-ID': workspace } : {}), ...extraHeaders } }), expected, path);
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

export async function register(context: BrowserContext, email: string, owner = false): Promise<Actor> {
  const password = `Synthetic-Billing-${randomUUID()}!`, priorNames = new Set(await readdir(mailDirectory));
  await status(await context.request.post('/v1/auth/register', { headers: { Origin: ORIGIN }, data: { email, password } }), 202, '/v1/auth/register');
  const token = await localToken(email, 'verify_email', priorNames);
  await status(await context.request.post('/v1/auth/verify-email', { headers: { Origin: ORIGIN }, data: { token } }), 200, '/v1/auth/verify-email');
  const signedIn = await status(await context.request.post('/v1/auth/login', { headers: { Origin: ORIGIN }, data: { email, password } }), 200, '/v1/auth/login');
  const actor: Actor = { context, csrf: signedIn.csrf_token, userId: '', email };
  actor.userId = (await api(actor, '/v1/auth/me')).id;
  if (owner) {
    const provision = await api(actor, '/v1/auth/mfa/enroll', 'POST');
    const factor = new URL(provision.provisioning_uri).searchParams.get('secret')!;
    const confirmed = await api(actor, '/v1/auth/mfa/confirm', 'POST', { otp: currentOtp(factor) });
    actor.csrf = confirmed.csrf_token;
  }
  return actor;
}

export async function inviteBillingViewer(owner: Actor, actor: Actor, workspace: string) {
  const priorNames = new Set(await readdir(mailDirectory));
  await api(owner, '/v1/invitations', 'POST', { email: actor.email, role: 'billing_viewer', all_accounts: false, account_ids: [] }, workspace, 201);
  const token = await localToken(actor.email, 'workspace_invitation', priorNames);
  return api(actor, '/v1/invitations/accept', 'POST', { token });
}
