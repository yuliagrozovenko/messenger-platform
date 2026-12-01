import { test, expect, type BrowserContext, type Request, type Response } from '@playwright/test';
import { randomUUID } from 'node:crypto';
import { resolve } from 'node:path';
import { ORIGIN, repository, api, register, inviteBillingViewer, type Actor } from './localIdentity';

type Price = { price_version_id: string; currency: string; precision: number; base_amount_minor: number; extra_slot_amount_minor: number; extra_seat_amount_minor: number };
type Plan = { id: string; code: string; name: string; included_account_slots: number; included_operator_seats: number; send_limit: number; storage_bytes_limit: number; period_days: number; prices: Price[] };
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const pathOf = (request: Request) => new URL(request.url()).pathname;
async function financialJson(response: Response, expected: number, path: string) {
  if (response.status() !== expected) throw new Error(`${path}: expected HTTP ${expected}, received HTTP ${response.status()}`);
  return response.json();
}
function mutationScope(response: Response, workspace: string) {
  const headers = response.request().headers();
  expect(headers['x-workspace-id']).toBe(workspace);
  // Assert presence only: factors, cookie values and CSRF plaintext stay private.
  expect(Boolean(headers['x-csrf-token'])).toBeTruthy();
  expect(headers.authorization).toBeUndefined();
}

test('real fake payments persist immutable USD invoices, apply only on explicit confirmation, retain canceled renewal payment facts and allow a read-only viewer', async ({ browser }) => {
  test.setTimeout(180_000);
  const id = randomUUID(), contexts: BrowserContext[] = [], actors: Actor[] = [];
  try {
    contexts.push(await browser.newContext({ baseURL: ORIGIN, viewport: { width: 1440, height: 1000 }, locale: 'ru-RU' }));
    contexts.push(await browser.newContext({ baseURL: ORIGIN, viewport: { width: 1440, height: 1000 }, locale: 'ru-RU' }));
    const owner = await register(contexts[0], `payment-owner-${id}@example.com`, true); actors.push(owner);
    const viewer = await register(contexts[1], `payment-viewer-${id}@example.com`); actors.push(viewer);
    const workspace = (await api(owner, '/v1/workspaces', 'POST', { name: `Synthetic Payments ${id.slice(0, 8)}`, region: 'local' }, undefined, 201)).id as string;
    const catalog = await api(owner, '/v1/billing/catalog', 'GET', undefined, workspace);
    expect(catalog.billing_mode).toBe('fake'); expect(catalog.payment_available).toBe(true);
    const basic = (catalog.items as Plan[]).find(item => item.code === 'basic');
    if (!basic) throw new Error('Owned fake billing scenario requires the Basic demo plan');
    const usd = basic.prices.find(item => item.currency === 'USD');
    if (!usd) throw new Error('Owned fake billing scenario requires the Basic USD demo price');
    expect(usd.price_version_id).toMatch(UUID); expect(usd.precision).toBe(2);
    const initial = await api(owner, '/v1/billing/subscription', 'GET', undefined, workspace);
    expect(initial.state).toBe('trialing'); expect(initial.synthetic).toBe(true); expect(initial.allowed_actions).toContain('checkout');
    expect(initial.allocations.accounts.allocated).toBe(0); expect(initial.allocations.seats.allocated).toBe(1);
    const slots = basic.included_account_slots + 1, seats = basic.included_operator_seats + 1;
    const amount = usd.base_amount_minor + usd.extra_slot_amount_minor + usd.extra_seat_amount_minor;
    const page = await contexts[0].newPage(), confirmations: string[] = [];
    page.on('request', request => { if (request.method() === 'POST' && pathOf(request).endsWith('/simulate')) confirmations.push(pathOf(request)); });
    await page.goto(`/?workspace=${workspace}&view=billing`);
    await expect(page.getByRole('heading', { name: 'Подписка и лимиты', exact: true })).toBeVisible();
    const payment = page.getByRole('region', { name: 'Тестовая оплата', exact: true });
    const detail = page.getByRole('region', { name: 'Статус checkout', exact: true });
    await expect(payment).toContainText('реальные деньги не списываются');
    await payment.getByRole('combobox', { name: 'Тариф', exact: true }).selectOption(basic.id);
    await payment.getByRole('combobox', { name: 'Валюта', exact: true }).selectOption('USD');
    await payment.getByRole('spinbutton', { name: 'Лимит аккаунтов', exact: true }).fill(String(slots));
    await payment.getByRole('spinbutton', { name: 'Места команды', exact: true }).fill(String(seats));
    const createdPromise = page.waitForResponse(response => pathOf(response.request()) === '/v1/billing/checkouts' && response.request().method() === 'POST');
    await payment.getByRole('button', { name: 'Создать тестовый счёт', exact: true }).click();
    const createdResponse = await createdPromise, created = await financialJson(createdResponse, 201, '/v1/billing/checkouts');
    mutationScope(createdResponse, workspace); expect(createdResponse.request().headers()['idempotency-key']).toMatch(UUID);
    expect(createdResponse.request().postDataJSON()).toEqual({ expected_version: initial.control_version, price_version_id: usd.price_version_id, account_slots: slots, operator_seats: seats, mode: 'purchase' });
    expect(created.synthetic).toBe(true); expect(created.provider).toBe('fake'); expect(created.control_version).toBe(initial.control_version + 1);
    const frozenInvoice = await api(owner, `/v1/billing/invoices/${created.invoice_id}`, 'GET', undefined, workspace);
    const pending = await api(owner, `/v1/billing/checkouts/${created.id}`, 'GET', undefined, workspace);
    expect(frozenInvoice).toMatchObject({ id: created.invoice_id, subscription_id: initial.id, predecessor_period_id: initial.current_period.id,
      plan_version_id: basic.id, price_version_id: usd.price_version_id, kind: 'purchase', currency: 'USD', precision: 2,
      amount_minor: amount, account_slots: slots, operator_seats: seats, send_limit: basic.send_limit, storage_bytes: basic.storage_bytes_limit, synthetic: true });
    expect(frozenInvoice.target_period_id).toMatch(UUID);
    expect(frozenInvoice.price_snapshot).toEqual({ price_version_id: usd.price_version_id, plan_version_id: basic.id,
      base_amount_minor: usd.base_amount_minor, extra_slot_amount_minor: usd.extra_slot_amount_minor, extra_seat_amount_minor: usd.extra_seat_amount_minor,
      included_account_slots: basic.included_account_slots, included_operator_seats: basic.included_operator_seats,
      extra_slots: 1, extra_seats: 1, currency: 'USD', precision: 2 });
    expect((Date.parse(frozenInvoice.target_ends_at) - Date.parse(frozenInvoice.target_begins_at)) / 86_400_000).toBe(basic.period_days);
    expect(pending.invoice).toEqual(frozenInvoice); expect(pending.invoice_id).toBe(created.invoice_id); expect(pending.payment_status).toBe('unpaid'); expect(pending.state).toBe('pending');
    await expect(detail).toContainText(created.id); await expect(detail).toContainText('pending · unpaid');
    expect(confirmations).toEqual([]);
    const issued = await api(owner, '/v1/billing/subscription', 'GET', undefined, workspace);
    expect(issued.current_period).toEqual(initial.current_period); expect(issued.entitlements).toEqual(initial.entitlements);

    const confirmedPromise = page.waitForResponse(response => pathOf(response.request()) === `/v1/billing/checkouts/${created.id}/simulate` && response.request().method() === 'POST');
    await detail.getByRole('button', { name: 'Подтвердить тестовую оплату', exact: true }).click();
    const confirmedResponse = await confirmedPromise;
    const confirmed = await financialJson(confirmedResponse, 200, '/v1/billing/checkouts/{id}/simulate');
    mutationScope(confirmedResponse, workspace); expect(confirmedResponse.request().postDataJSON()).toEqual({ outcome: 'succeeded' });
    expect(confirmed.state).toBe('applied'); expect(confirmed.payment_status).toBe('paid'); expect(confirmed.invoice).toEqual(frozenInvoice);
    await expect(detail).toContainText('applied · paid');
    const active = await api(owner, '/v1/billing/subscription', 'GET', undefined, workspace);
    expect(active.state).toBe('active'); expect(active.current_period.id).toBe(frozenInvoice.target_period_id);
    expect(active.entitlements).toEqual({ account_slots: slots, operator_seats: seats, storage_bytes: basic.storage_bytes_limit });
    expect(active.current_period.send_limit).toBe(basic.send_limit); expect(active.current_period.committed).toBe(0); expect(active.current_period.reserved).toBe(0);
    expect(await api(owner, `/v1/billing/invoices/${created.invoice_id}`, 'GET', undefined, workspace)).toEqual(frozenInvoice);
    await page.reload(); await expect(detail).toContainText(created.id); await expect(detail).toContainText('applied · paid');
    await expect(page.getByRole('region', { name: 'Состояние подписки', exact: true })).toContainText(active.id);
    expect(new URL(page.url()).searchParams.get('account')).toBeNull();
    expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
    expect(confirmations).toHaveLength(1);

    // Renewal is a separately issued immutable invoice for the next period.
    await payment.getByRole('combobox', { name: 'Валюта', exact: true }).selectOption('USD');
    await payment.getByRole('combobox', { name: 'Начало периода', exact: true }).selectOption('renewal');
    await payment.getByRole('spinbutton', { name: 'Лимит аккаунтов', exact: true }).fill(String(slots));
    await payment.getByRole('spinbutton', { name: 'Места команды', exact: true }).fill(String(seats));
    const renewedPromise = page.waitForResponse(response => pathOf(response.request()) === '/v1/billing/checkouts' && response.request().method() === 'POST');
    await payment.getByRole('button', { name: 'Создать тестовый счёт', exact: true }).click();
    const renewedResponse = await renewedPromise, renewal = await financialJson(renewedResponse, 201, '/v1/billing/checkouts');
    mutationScope(renewedResponse, workspace);
    expect(renewedResponse.request().postDataJSON()).toEqual({ expected_version: active.control_version, price_version_id: usd.price_version_id, account_slots: slots, operator_seats: seats, mode: 'renewal' });
    expect(renewal.id).not.toBe(created.id); expect(renewal.invoice_id).not.toBe(created.invoice_id);
    const renewalInvoice = await api(owner, `/v1/billing/invoices/${renewal.invoice_id}`, 'GET', undefined, workspace);
    expect(renewalInvoice).toMatchObject({ kind: 'renewal', currency: 'USD', amount_minor: amount, predecessor_period_id: active.current_period.id,
      target_begins_at: active.current_period.ends_at, account_slots: slots, operator_seats: seats });
    await expect(detail).toContainText(renewal.id); await expect(detail).toContainText('pending · unpaid');
    const renewalConfirmationPromise = page.waitForResponse(response => pathOf(response.request()) === `/v1/billing/checkouts/${renewal.id}/simulate` && response.request().method() === 'POST');
    await detail.getByRole('button', { name: 'Подтвердить тестовую оплату', exact: true }).click();
    const renewalConfirmation = await financialJson(await renewalConfirmationPromise, 200, '/v1/billing/checkouts/{id}/simulate');
    expect(renewalConfirmation.state).toBe('awaiting_period'); expect(renewalConfirmation.payment_status).toBe('paid'); expect(renewalConfirmation.invoice).toEqual(renewalInvoice);
    await expect(detail).toContainText('awaiting_period · paid');
    const beforeCancel = await api(owner, '/v1/billing/subscription', 'GET', undefined, workspace);
    expect(beforeCancel.current_period).toEqual(active.current_period); expect(beforeCancel.entitlements).toEqual(active.entitlements);
    expect(confirmations).toHaveLength(2);
    const cancelPromise = page.waitForResponse(response => pathOf(response.request()) === '/v1/billing/subscription/cancel' && response.request().method() === 'POST');
    await page.getByRole('button', { name: 'Отменить на конец периода', exact: true }).click();
    const cancelResponse = await cancelPromise;
    const canceled = await financialJson(cancelResponse, 200, '/v1/billing/subscription/cancel');
    mutationScope(cancelResponse, workspace); expect(cancelResponse.request().postDataJSON()).toEqual({ expected_version: beforeCancel.control_version });
    expect(canceled.cancel_at_period_end).toBe(true); expect(canceled.current_period).toEqual(active.current_period);
    await expect(page.getByRole('region', { name: 'Состояние подписки', exact: true })).toContainText('Отмена запланирована на конец текущего периода.');
    const reconcilePromise = page.waitForResponse(response => pathOf(response.request()) === `/v1/billing/checkouts/${renewal.id}/reconcile` && response.request().method() === 'POST');
    await detail.getByRole('button', { name: 'Сверить статус', exact: true }).click();
    const reconcileResponse = await reconcilePromise;
    const unapplied = await financialJson(reconcileResponse, 200, '/v1/billing/checkouts/{id}/reconcile');
    mutationScope(reconcileResponse, workspace); expect(reconcileResponse.request().postDataJSON()).toEqual({}); expect(reconcileResponse.request().headers()['idempotency-key']).toMatch(UUID);
    expect(unapplied.state).toBe('paid_unapplied'); expect(unapplied.payment_status).toBe('paid'); expect(unapplied.error_code).toBe('subscription_canceled');
    expect(unapplied.invoice).toEqual(renewalInvoice); await expect(detail).toContainText('paid_unapplied · paid');
    const final = await api(owner, '/v1/billing/subscription', 'GET', undefined, workspace);
    expect(final.cancel_at_period_end).toBe(true); expect(final.current_period).toEqual(active.current_period); expect(final.entitlements).toEqual(active.entitlements);
    expect(await api(owner, `/v1/billing/invoices/${renewal.invoice_id}`, 'GET', undefined, workspace)).toEqual(renewalInvoice);

    const invitation = await inviteBillingViewer(owner, viewer, workspace);
    expect(invitation.role).toBe('billing_viewer'); expect(invitation.workspace_id).toBe(workspace);
    const viewerPage = await contexts[1].newPage(), forbiddenReads: string[] = [], viewerWrites: string[] = [];
    viewerPage.on('request', request => {
      const path = pathOf(request);
      if (['/v1/accounts', '/v1/messages', '/v1/usage'].includes(path)) forbiddenReads.push(path);
      if (request.method() !== 'GET' && path.startsWith('/v1/billing/')) viewerWrites.push(path);
    });
    await viewerPage.goto(`/?workspace=${workspace}&view=billing`);
    await expect(viewerPage.getByRole('heading', { name: 'Подписка и лимиты', exact: true })).toBeVisible();
    const viewerPayment = viewerPage.getByRole('region', { name: 'Тестовая оплата', exact: true });
    const viewerDetail = viewerPage.getByRole('region', { name: 'Статус checkout', exact: true });
    await expect(viewerDetail).toContainText(renewal.id); await expect(viewerDetail).toContainText('paid_unapplied · paid');
    await expect(viewerPayment.getByRole('button', { name: /Создать тестовый счёт|Подтвердить тестовую оплату|Симулировать отказ|Сверить статус/ })).toHaveCount(0);
    await expect(viewerPage.getByRole('button', { name: 'Отменить на конец периода', exact: true })).toHaveCount(0);
    await expect(viewerPage.getByRole('button', { name: 'Общий inbox', exact: true })).toHaveCount(0);
    await expect(viewerPage.getByRole('button', { name: 'Лаборатория сообщений', exact: true })).toHaveCount(0);
    const viewerInvoices = await api(viewer, '/v1/billing/invoices?limit=50', 'GET', undefined, workspace);
    expect(viewerInvoices.items).toHaveLength(2); expect(viewerInvoices.items).toContainEqual(frozenInvoice); expect(viewerInvoices.items).toContainEqual(renewalInvoice);
    const viewerState = await api(viewer, '/v1/billing/subscription', 'GET', undefined, workspace);
    expect(viewerState.allowed_actions).toEqual([]); expect(viewerState.allocations.seats.allocated).toBe(1); expect(viewerState.allocations.accounts.allocated).toBe(0);
    await viewerPage.getByRole('region', { name: 'Счета', exact: true }).locator('article').filter({ hasText: created.invoice_id }).getByRole('button', { name: 'Открыть счёт', exact: true }).click();
    await expect(viewerPage.getByRole('region', { name: 'Тестовый счёт', exact: true })).toContainText(created.invoice_id);
    await viewerPage.getByRole('region', { name: 'Checkout', exact: true }).locator('article').filter({ hasText: renewal.id }).getByRole('button', { name: 'Открыть checkout', exact: true }).click();
    await expect(viewerDetail).toContainText('paid_unapplied · paid'); expect(forbiddenReads).toEqual([]); expect(viewerWrites).toEqual([]);

    // Export only the final Billing UI. Auth, factors, local mail, key reveal and
    // recovery screens remain closed; config also disables automatic captures.
    await expect(page.getByRole('heading', { name: 'Пользователь и рабочие пространства', exact: true })).toHaveCount(0);
    await page.screenshot({ path: resolve(repository, 'work/billing-payments-real-e2e.png'), fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 }); await page.getByRole('button', { name: 'EN', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Subscription and limits', exact: true })).toBeVisible();
    await expect(page.getByRole('region', { name: 'Checkout status', exact: true })).toContainText('paid_unapplied · paid');
    await expect(page.getByRole('status')).toContainText(['Test payment is recorded, but the subscription was not activated.', 'Cancellation at period end was saved.']);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
    await page.screenshot({ path: resolve(repository, 'work/billing-payments-real-e2e-narrow.png'), fullPage: true });
  } finally {
    for (const actor of actors) await actor.context.request.post('/v1/auth/logout', { headers: { Origin: ORIGIN, 'X-CSRF-Token': actor.csrf } }).catch(() => undefined);
    for (const context of contexts) await context.close();
  }
});
