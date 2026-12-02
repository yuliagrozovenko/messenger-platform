import { test, expect, type BrowserContext } from '@playwright/test';
import { randomUUID } from 'node:crypto';
import { ORIGIN, api, register, inviteBillingViewer, type Actor } from './localIdentity';

test('real finite trial enforces slots, preserves a deallocated transcript and persists owner cancellation with a read-only viewer', async ({ browser }) => {
  test.setTimeout(180_000);
  const id = randomUUID(), contexts: BrowserContext[] = [], actors: Actor[] = [];
  try {
    contexts.push(await browser.newContext({ baseURL: ORIGIN, viewport: { width: 1440, height: 1000 }, locale: 'ru-RU' }));
    contexts.push(await browser.newContext({ baseURL: ORIGIN, viewport: { width: 1440, height: 1000 }, locale: 'ru-RU' }));
    const owner = await register(contexts[0], `billing-owner-${id}@example.com`, true); actors.push(owner);
    const viewer = await register(contexts[1], `billing-viewer-${id}@example.com`); actors.push(viewer);
    const workspace = (await api(owner, '/v1/workspaces', 'POST', { name: `Synthetic Billing ${id.slice(0, 8)}`, region: 'local' }, undefined, 201)).id as string;
    const catalog = await api(owner, '/v1/billing/catalog', 'GET', undefined, workspace);
    const initial = await api(owner, '/v1/billing/subscription', 'GET', undefined, workspace);
    expect(initial.billing_mode).toBe('fake'); expect(initial.synthetic).toBe(true); expect(initial.state).toBe('trialing');
    expect(initial.entitlements.account_slots).toBe(2); expect(initial.entitlements.operator_seats).toBe(3);
    expect(initial.allocations.accounts).toEqual({ reserved: 0, allocated: 0, available: 2 });
    expect(initial.allocations.seats).toEqual({ reserved: 0, allocated: 1, available: 2 });
    const periodDays = (Date.parse(initial.current_period.ends_at) - Date.parse(initial.current_period.begins_at)) / 86_400_000;
    expect(periodDays).toBe(7);
    expect(initial.current_period.reserved).toBe(0); expect(initial.current_period.committed).toBe(0);

    const page = await contexts[0].newPage();
    await page.goto(`/?workspace=${workspace}&view=billing`);
    await expect(page.getByRole('heading', { name: 'Подписка и лимиты', exact: true })).toBeVisible();
    await expect(page.getByRole('region', { name: 'Состояние подписки', exact: true })).toContainText(initial.id);
    await expect(page.getByRole('region', { name: 'Подписка и лимиты', exact: true })).toContainText(catalog.payment_available ? 'Реальные деньги не списываются.' : 'Новые счета и денежные действия отключены');
    await expect(page.locator('.billing-allocation').filter({ has: page.getByRole('heading', { name: 'Аккаунты', exact: true }) })).toContainText('0 / 2');
    expect(new URL(page.url()).searchParams.get('account')).toBeNull();
    expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
    await expect(page.getByRole('button', { name: /Оплатить|Купить|Создать счёт/ })).toHaveCount(0);

    async function createAccount(name: string) {
      const created = await api(owner, '/v1/accounts', 'POST', { name, connector_type: 'simulator' }, workspace, 201,
        { 'Idempotency-Key': randomUUID() });
      await api(owner, `/v1/accounts/${created.id}/start`, 'POST', undefined, workspace);
      return created.id as string;
    }
    const first = await createAccount(`Synthetic Billing A1 ${id.slice(0, 8)}`);
    const second = await createAccount(`Synthetic Billing A2 ${id.slice(0, 8)}`);
    const text = `Synthetic retained billing transcript ${id}`;
    const sent = await api(owner, '/v1/messages', 'POST', { account_id: first,
      destination: { kind: 'chat', id: `synthetic-billing-${id}` }, content: { type: 'text', text } }, workspace, 202,
      { 'Idempotency-Key': randomUUID() });
    await expect.poll(async () => (await api(owner, `/v1/messages/${sent.message_id}`, 'GET', undefined, workspace)).status,
      { timeout: 20_000 }).toBe('provider_accepted');
    await page.getByRole('button', { name: 'Обновить подписку', exact: true }).click();
    const accounts = page.locator('.billing-allocation').filter({ has: page.getByRole('heading', { name: 'Аккаунты', exact: true }) });
    await expect(accounts).toContainText('2 / 2');
    await page.getByRole('button', { name: 'Управление доступом', exact: true }).click();
    await expect(page.getByRole('combobox', { name: 'Выбрать пространство', exact: true })).toHaveValue(workspace);
    await page.getByRole('textbox', { name: 'Новый симулятор', exact: true }).fill(`Synthetic blocked third ${id.slice(0, 8)}`);
    const blockedRequest = page.waitForResponse(response => new URL(response.url()).pathname === '/v1/accounts' && response.request().method() === 'POST');
    await page.getByRole('button', { name: 'Добавить симулятор', exact: true }).click();
    expect((await blockedRequest).status()).toBe(409);
    await expect(page.getByRole('alert')).toContainText('account_slot_limit');
    expect((await api(owner, '/v1/accounts', 'GET', undefined, workspace)).items.length).toBe(2);
    await api(owner, `/v1/accounts/${first}/stop`, 'POST', undefined, workspace);
    expect((await api(owner, '/v1/billing/subscription', 'GET', undefined, workspace)).allocations.accounts).toEqual({ reserved: 0, allocated: 2, available: 0 });
    await api(owner, `/v1/accounts/${first}/deallocate`, 'POST', undefined, workspace);
    expect((await api(owner, '/v1/billing/subscription', 'GET', undefined, workspace)).allocations.accounts).toEqual({ reserved: 0, allocated: 1, available: 1 });
    const third = await createAccount(`Synthetic Billing A3 ${id.slice(0, 8)}`);
    expect(new Set([first, second, third]).size).toBe(3);
    const retained = await api(owner, `/v1/messages/${sent.message_id}`, 'GET', undefined, workspace);
    expect(retained.content.text).toBe(text); expect(retained.status).toBe('provider_accepted'); expect(retained.synthetic).toBe(true);
    const listed = await api(owner, `/v1/messages?account_id=${first}`, 'GET', undefined, workspace);
    expect(listed.items.filter((message: { message_id: string }) => message.message_id === sent.message_id).length).toBe(1);

    const invitation = await inviteBillingViewer(owner, viewer, workspace);
    expect(invitation.workspace_id).toBe(workspace); expect(invitation.role).toBe('billing_viewer');
    const beforeCancel = await api(owner, '/v1/billing/subscription', 'GET', undefined, workspace);
    expect(beforeCancel.allocations.accounts).toEqual({ reserved: 0, allocated: 2, available: 0 });
    expect(beforeCancel.allocations.seats).toEqual({ reserved: 0, allocated: 1, available: 2 });
    expect(beforeCancel.current_period.committed).toBe(1); expect(beforeCancel.current_period.reserved).toBe(0);
    await page.getByRole('button', { name: 'Открыть подписку', exact: false }).click();
    await expect(accounts).toContainText('2 / 2');
    const canceledResponse = page.waitForResponse(response => new URL(response.url()).pathname === '/v1/billing/subscription/cancel' && response.request().method() === 'POST');
    await page.getByRole('button', { name: 'Отменить на конец периода', exact: true }).click();
    const canceled = await canceledResponse;
    expect(canceled.status()).toBe(200);
    expect(canceled.request().postDataJSON()).toEqual({ expected_version: beforeCancel.control_version });
    expect(Boolean(canceled.request().headers()['idempotency-key'])).toBeTruthy();
    expect(canceled.request().headers().authorization).toBeUndefined();
    await expect(page.getByRole('status')).toContainText('Отмена на конец периода сохранена.');
    await page.reload();
    await expect(page.getByRole('region', { name: 'Состояние подписки', exact: true })).toContainText('Отмена запланирована на конец текущего периода.');
    expect(new URL(page.url()).searchParams.get('view')).toBe('billing');
    const ownerState = await api(owner, '/v1/billing/subscription', 'GET', undefined, workspace);
    expect(ownerState.id).toBe(initial.id); expect(ownerState.control_version).toBe(beforeCancel.control_version + 1);
    expect(ownerState.cancel_at_period_end).toBe(true); expect(ownerState.current_period.id).toBe(initial.current_period.id);
    expect(ownerState.current_period.committed).toBe(1); expect(ownerState.current_period.reserved).toBe(0);

    const viewerPage = await contexts[1].newPage(), disallowedReads: string[] = [];
    viewerPage.on('request', request => {
      if (['/v1/accounts', '/v1/messages', '/v1/usage'].includes(new URL(request.url()).pathname)) disallowedReads.push(new URL(request.url()).pathname);
    });
    await viewerPage.goto(`/?workspace=${workspace}&view=billing`);
    await expect(viewerPage.getByRole('heading', { name: 'Подписка и лимиты', exact: true })).toBeVisible();
    await expect(viewerPage.getByRole('region', { name: 'Состояние подписки', exact: true })).toContainText(initial.id);
    await expect(viewerPage.getByRole('button', { name: 'Отменить на конец периода', exact: true })).toHaveCount(0);
    await expect(viewerPage.getByRole('button', { name: 'Лаборатория сообщений', exact: true })).toHaveCount(0);
    await expect(viewerPage.getByRole('button', { name: 'Общий inbox', exact: true })).toHaveCount(0);
    expect(disallowedReads).toEqual([]);
    const viewerState = await api(viewer, '/v1/billing/subscription', 'GET', undefined, workspace);
    expect(viewerState.allowed_actions).toEqual([]); expect(viewerState.allocations.seats.allocated).toBe(1);
    expect((await viewer.context.request.post('/v1/billing/subscription/cancel', { headers: { Origin: ORIGIN,
      'X-CSRF-Token': viewer.csrf, 'X-Workspace-ID': workspace, 'Idempotency-Key': randomUUID() }, data: { expected_version: ownerState.control_version } })).status()).toBe(403);

    // Only the final public subscription view is exported. No auth, token, QR,
    // recovery-code, key reveal or mailbox screen can enter these screenshots.
    await page.screenshot({ path: '../../work/billing-real-e2e.png', fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole('button', { name: 'EN', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Subscription and limits', exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
    await page.screenshot({ path: '../../work/billing-real-e2e-narrow.png', fullPage: true });
  } finally {
    for (const actor of actors) await actor.context.request.post('/v1/auth/logout', { headers: { Origin: ORIGIN, 'X-CSRF-Token': actor.csrf } }).catch(() => undefined);
    for (const context of contexts) await context.close();
  }
});
