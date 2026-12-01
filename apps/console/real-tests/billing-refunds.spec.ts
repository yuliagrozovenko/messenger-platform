import { test, expect, type BrowserContext, type Locator, type Page, type Request, type Response } from '@playwright/test';
import { randomUUID } from 'node:crypto';
import { resolve } from 'node:path';
import { ORIGIN, repository, api, register, inviteBillingViewer, type Actor } from './localIdentity';

type Price = { price_version_id: string; currency: string; base_amount_minor: number };
type Plan = { id: string; code: string; included_account_slots: number; included_operator_seats: number; prices: Price[] };
type Invoice = { id: string; currency: string; amount_minor: number; target_period_id: string; [key: string]: unknown };
type Payment = { id: string; invoice_id: string; invoice: Invoice; state: string; payment_status: string; synthetic: true };
type Refund = { id: string; payment_attempt_id: string; invoice_id: string; amount_minor: number; currency: string; state: string; provider_refund_id: string | null; synthetic: true };
type Dispute = { id: string; fact_id: string; payment_attempt_id: string; invoice_id: string; amount_minor: number; currency: string; status: string; revision: number; synthetic: true };
type Block = { id: string; invoice_id: string; kind: string; refund_fact_id: string | null; dispute_fact_id: string | null; synthetic: true };
type Balance = { paid_minor: number; refunded_minor: number; reserved_minor: number; available_minor: number };
type Financial = { payment_attempt_id: string; invoice_id: string; currency: string; balance: Balance; refund_blocked: boolean; dispute: Dispute | null; blocks: Block[]; synthetic: true };
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const pathOf = (request: Request) => new URL(request.url()).pathname;

async function financialJson(response: Response, expected: number, path: string) {
  if (response.status() !== expected) throw new Error(`${path}: expected HTTP ${expected}, received HTTP ${response.status()}`);
  return response.json();
}
function mutationScope(response: Response, workspace: string) {
  const headers = response.request().headers();
  expect(headers['x-workspace-id']).toBe(workspace);
  // Check presence only. Cookie, key, CSRF and factor values cannot enter an
  // assertion failure or an exported screenshot.
  expect(Boolean(headers['x-csrf-token'])).toBeTruthy();
  expect(Boolean(headers.authorization)).toBeFalsy();
}
const confirmation = (page: Page) => page.getByRole('dialog', { name: 'Подтверждение финансового действия', exact: true });
const financialRegion = (page: Page) => page.getByRole('region', { name: 'Возвраты и споры', exact: true });
const refundRows = (page: Page) => financialRegion(page).getByRole('region', { name: 'Возвраты', exact: true });
const disputeRows = (page: Page) => financialRegion(page).getByRole('region', { name: 'Споры', exact: true });
const amountInput = (page: Page) => financialRegion(page).getByRole('textbox', { name: 'Сумма возврата', exact: true });
const balanceRegion = (page: Page) => financialRegion(page).getByRole('region', { name: 'Остаток оплаты', exact: true });
const originalRefund = (page: Page, identifier: string) => refundRows(page).locator('article').filter({ hasText: identifier });

async function readFinancial(actor: Actor, workspace: string, payment: Payment): Promise<Financial> {
  return api(actor, `/v1/billing/checkouts/${payment.id}/financial`, 'GET', undefined, workspace);
}
async function financialPost(page: Page, path: string, trigger: Locator, workspace: string, expected = 200) {
  const returned = page.waitForResponse(response => pathOf(response.request()) === path && response.request().method() === 'POST');
  await expect(trigger).toBeEnabled();
  await trigger.click();
  const response = await returned, result = await financialJson(response, expected, path);
  mutationScope(response, workspace);
  return { response, result };
}
async function confirmDraft(page: Page, path: string, workspace: string, expected = 200) {
  await expect(confirmation(page)).toBeVisible();
  await expect(confirmation(page)).toContainText('Только локальная симуляция. Реальных денежных операций нет.');
  const result = await financialPost(page, path,
    confirmation(page).getByRole('button', { name: 'Подтвердить тестовое действие', exact: true }), workspace, expected);
  await expect(confirmation(page)).toHaveCount(0);
  return result;
}
async function issueRefund(page: Page, owner: Actor, workspace: string, payment: Payment, minor: number) {
  const before = await api(owner, '/v1/billing/subscription', 'GET', undefined, workspace);
  await expect(amountInput(page)).toBeEnabled();
  await amountInput(page).fill((minor / 100).toFixed(2));
  await financialRegion(page).getByRole('button', { name: 'Подготовить тестовый возврат', exact: true }).click();
  const result = await confirmDraft(page, '/v1/billing/refunds', workspace, 201);
  expect(result.response.request().postDataJSON()).toEqual({ expected_version: before.control_version, payment_attempt_id: payment.id, amount_minor: minor });
  expect(result.response.request().headers()['idempotency-key']).toMatch(UUID);
  expect(result.result).toMatchObject({ payment_attempt_id: payment.id, invoice_id: payment.invoice_id, control_version: before.control_version + 1, provider: 'fake', synthetic: true });
  await expect(originalRefund(page, result.result.id)).toContainText('Ожидает подтверждения, сумма зарезервирована');
  return result.result.id as string;
}
async function refundOutcome(page: Page, workspace: string, identifier: string, outcome: 'succeeded' | 'failed') {
  const name = outcome === 'succeeded' ? 'Подтвердить тестовый возврат' : 'Симулировать отказ возврата';
  await originalRefund(page, identifier).getByRole('button', { name, exact: true }).click();
  await expect(confirmation(page)).toContainText(outcome === 'succeeded' ? 'Выбранный исход: Успех' : 'Выбранный исход: Отказ');
  const result = await confirmDraft(page, `/v1/billing/refunds/${identifier}/simulate`, workspace);
  expect(result.response.request().postDataJSON()).toEqual({ outcome });
  expect(result.result).toMatchObject({ id: identifier, state: outcome === 'succeeded' ? 'confirmed' : 'failed', provider: 'fake', synthetic: true });
  expect(result.result.provider_refund_id).toMatch(UUID);
  await expect(originalRefund(page, identifier)).toContainText(outcome === 'succeeded' ? 'Возврат подтверждён' : 'Отказ подтверждён, резерв освобождён');
  return result.result as Refund;
}

async function fundViaUi(page: Page, owner: Actor, workspace: string, currency: 'RUB' | 'USD') {
  const catalog = await api(owner, '/v1/billing/catalog', 'GET', undefined, workspace);
  expect(catalog.payment_available).toBe(true);
  const plan = (catalog.items as Plan[]).find(item => item.code === 'basic'), price = plan?.prices.find(item => item.currency === currency);
  if (!plan || !price) throw new Error(`Owned refund scenario requires the Basic ${currency} demo price`);
  const initial = await api(owner, '/v1/billing/subscription', 'GET', undefined, workspace);
  await page.goto(`/?workspace=${workspace}&view=billing`);
  await expect(page.getByRole('heading', { name: 'Подписка и лимиты', exact: true })).toBeVisible();
  const checkout = page.getByRole('region', { name: 'Тестовая оплата', exact: true });
  await checkout.getByRole('combobox', { name: 'Тариф', exact: true }).selectOption(plan.id);
  await checkout.getByRole('combobox', { name: 'Валюта', exact: true }).selectOption(currency);
  await checkout.getByRole('spinbutton', { name: 'Лимит аккаунтов', exact: true }).fill(String(plan.included_account_slots));
  await checkout.getByRole('spinbutton', { name: 'Места команды', exact: true }).fill(String(plan.included_operator_seats));
  const issued = await financialPost(page, '/v1/billing/checkouts', checkout.getByRole('button', { name: 'Создать тестовый счёт', exact: true }), workspace, 201);
  expect(issued.response.request().postDataJSON()).toEqual({ expected_version: initial.control_version, price_version_id: price.price_version_id,
    account_slots: plan.included_account_slots, operator_seats: plan.included_operator_seats, mode: 'purchase' });
  const invoice = await api(owner, `/v1/billing/invoices/${issued.result.invoice_id}`, 'GET', undefined, workspace) as Invoice;
  expect(invoice.currency).toBe(currency); expect(invoice.amount_minor).toBe(price.base_amount_minor);
  expect(invoice.amount_minor).toBeGreaterThan(0);
  const detail = page.getByRole('region', { name: 'Статус checkout', exact: true });
  await expect(detail).toContainText(issued.result.id);
  const paid = await financialPost(page, `/v1/billing/checkouts/${issued.result.id}/simulate`,
    detail.getByRole('button', { name: 'Подтвердить тестовую оплату', exact: true }), workspace);
  expect(paid.result).toMatchObject({ id: issued.result.id, invoice_id: invoice.id, state: 'applied', payment_status: 'paid', synthetic: true });
  expect(paid.result.invoice).toEqual(invoice);
  const active = await api(owner, '/v1/billing/subscription', 'GET', undefined, workspace);
  expect(active.state).toBe('active'); expect(active.current_period.id).toBe(invoice.target_period_id);
  await expect(balanceRegion(page)).toContainText(paid.result.id);
  await expect(amountInput(page)).toBeEnabled();
  return { payment: paid.result as Payment, invoice, active };
}

test('real synthetic refunds and disputes keep durable money evidence, explicit confirmation, reservations and read-only financial access across two workspaces', async ({ browser }) => {
  test.setTimeout(240_000);
  const id = randomUUID(), contexts: BrowserContext[] = [], actors: Actor[] = [];
  try {
    contexts.push(await browser.newContext({ baseURL: ORIGIN, viewport: { width: 1440, height: 1000 }, locale: 'ru-RU' }));
    contexts.push(await browser.newContext({ baseURL: ORIGIN, viewport: { width: 1440, height: 1000 }, locale: 'ru-RU' }));
    const owner = await register(contexts[0], `refund-owner-${id}@example.com`, true); actors.push(owner);
    const viewer = await register(contexts[1], `refund-viewer-${id}@example.com`); actors.push(viewer);
    const rubWorkspace = (await api(owner, '/v1/workspaces', 'POST', { name: `Synthetic Refund RUB ${id.slice(0, 8)}`, region: 'local' }, undefined, 201)).id as string;
    const usdWorkspace = (await api(owner, '/v1/workspaces', 'POST', { name: `Synthetic Dispute USD ${id.slice(0, 8)}`, region: 'local' }, undefined, 201)).id as string;
    for (const workspace of [rubWorkspace, usdWorkspace]) {
      const invitation = await inviteBillingViewer(owner, viewer, workspace);
      expect(invitation.role).toBe('billing_viewer'); expect(invitation.workspace_id).toBe(workspace);
      expect((await api(viewer, '/v1/billing/subscription', 'GET', undefined, workspace)).allowed_actions).toEqual([]);
    }
    const rubPage = await contexts[0].newPage(), usdPage = await contexts[0].newPage();
    const rub = await fundViaUi(rubPage, owner, rubWorkspace, 'RUB');
    const usd = await fundViaUi(usdPage, owner, usdWorkspace, 'USD');
    expect(rub.payment.id).not.toBe(usd.payment.id); expect(rub.invoice.currency).toBe('RUB'); expect(usd.invoice.currency).toBe('USD');
    expect(rub.invoice.amount_minor).toBeGreaterThan(1000);
    await expect(financialRegion(rubPage)).toContainText('Реальные деньги не возвращаются; реальные споры не открываются.');
    const refundPosts: Array<{ path: string; body: unknown; key: string | undefined }> = [];
    rubPage.on('request', request => {
      if (request.method() === 'POST' && pathOf(request).startsWith('/v1/billing/refunds'))
        refundPosts.push({ path: pathOf(request), body: request.postDataJSON(), key: request.headers()['idempotency-key'] });
    });

    // Preparing and dismissing a native confirmation dialog sends no command.
    await amountInput(rubPage).fill('10,00');
    await financialRegion(rubPage).getByRole('button', { name: 'Подготовить тестовый возврат', exact: true }).click();
    await expect(confirmation(rubPage)).toContainText('Сумма будет зарезервирована');
    expect(refundPosts).toEqual([]);
    await confirmation(rubPage).getByRole('button', { name: 'Назад', exact: true }).click();
    await expect(confirmation(rubPage)).toHaveCount(0);
    expect((await api(owner, '/v1/billing/refunds?limit=50', 'GET', undefined, rubWorkspace)).items).toEqual([]);

    // Real HTTP fault injection: route.fetch commits through the actual API,
    // then only its browser response is lost. No endpoint or response is mocked.
    // This is client uncertainty; it does not claim provider-side unknown truth.
    let responseLost = false;
    let finishFault!: () => void, rejectFault!: (error: Error) => void;
    const faultCompleted = new Promise<void>((resolveFault, reject) => { finishFault = resolveFault; rejectFault = reject; });
    await rubPage.route(url => url.pathname === '/v1/billing/refunds', async route => {
      if (route.request().method() !== 'POST' || responseLost) { await route.continue(); return; }
      responseLost = true;
      try {
        const response = await route.fetch();
        if (response.status() !== 201) throw new Error(`Actual refund issuance fault requires HTTP 201, received ${response.status()}`);
        await response.dispose();
        await route.abort('failed');
        finishFault();
      } catch (error) { rejectFault(error as Error); }
    });
    await amountInput(rubPage).fill('10.00');
    await financialRegion(rubPage).getByRole('button', { name: 'Подготовить тестовый возврат', exact: true }).click();
    await confirmation(rubPage).getByRole('button', { name: 'Подтвердить тестовое действие', exact: true }).click();
    await expect(financialRegion(rubPage)).toContainText('Ответ не подтверждён. Прежние данные и ключ сохранены.');
    await faultCompleted;
    expect(responseLost).toBe(true); expect(refundPosts).toHaveLength(1);
    expect(refundPosts[0].key).toMatch(UUID);
    const originalCommand = { ...refundPosts[0] };
    const issuedRefunds = (await api(owner, '/v1/billing/refunds?limit=50', 'GET', undefined, rubWorkspace)).items as Refund[];
    expect(issuedRefunds).toHaveLength(1);
    const firstId = issuedRefunds[0].id;
    expect(issuedRefunds[0]).toMatchObject({ payment_attempt_id: rub.payment.id, invoice_id: rub.invoice.id, state: 'pending', amount_minor: 1000, currency: 'RUB', synthetic: true });
    expect((await readFinancial(owner, rubWorkspace, rub.payment)).balance).toEqual({ paid_minor: rub.invoice.amount_minor,
      refunded_minor: 0, reserved_minor: 1000, available_minor: rub.invoice.amount_minor - 1000 });
    await expect(financialRegion(rubPage).getByRole('button', { name: 'Подготовить тестовый возврат', exact: true })).toBeDisabled();
    await expect(originalRefund(rubPage, firstId).getByRole('button', { name: 'Подтвердить тестовый возврат', exact: true })).toBeDisabled();
    await rubPage.unrouteAll({ behavior: 'wait' });
    const replayed = await financialPost(rubPage, '/v1/billing/refunds', financialRegion(rubPage).getByRole('button', { name: 'Повторить прежнее финансовое действие', exact: true }), rubWorkspace, 201);
    expect(replayed.result.id).toBe(firstId);
    expect(replayed.response.request().postDataJSON()).toEqual(originalCommand.body);
    expect(replayed.response.request().headers()['idempotency-key']).toBe(originalCommand.key);
    expect(refundPosts).toHaveLength(2);
    expect((await api(owner, '/v1/billing/refunds?limit=50', 'GET', undefined, rubWorkspace)).items).toHaveLength(1);
    await expect(financialRegion(rubPage).getByRole('button', { name: 'Повторить прежнее финансовое действие', exact: true })).toHaveCount(0);

    await refundOutcome(rubPage, rubWorkspace, firstId, 'succeeded');
    const partial = await api(owner, '/v1/billing/subscription', 'GET', undefined, rubWorkspace);
    expect(partial.state).toBe('active'); expect(partial.current_period).toEqual(rub.active.current_period);
    expect(partial.entitlements).toEqual(rub.active.entitlements);
    expect((await readFinancial(owner, rubWorkspace, rub.payment)).balance).toEqual({ paid_minor: rub.invoice.amount_minor,
      refunded_minor: 1000, reserved_minor: 0, available_minor: rub.invoice.amount_minor - 1000 });

    const remaining = rub.invoice.amount_minor - 1000;
    const failedId = await issueRefund(rubPage, owner, rubWorkspace, rub.payment, remaining);
    expect((await readFinancial(owner, rubWorkspace, rub.payment)).balance).toEqual({ paid_minor: rub.invoice.amount_minor,
      refunded_minor: 1000, reserved_minor: remaining, available_minor: 0 });
    await expect(amountInput(rubPage)).toBeDisabled();
    await refundOutcome(rubPage, rubWorkspace, failedId, 'failed');
    expect((await readFinancial(owner, rubWorkspace, rub.payment)).balance).toEqual({ paid_minor: rub.invoice.amount_minor,
      refunded_minor: 1000, reserved_minor: 0, available_minor: remaining });
    expect((await api(owner, '/v1/billing/subscription', 'GET', undefined, rubWorkspace)).state).toBe('active');

    const finalId = await issueRefund(rubPage, owner, rubWorkspace, rub.payment, remaining);
    expect(finalId).not.toBe(failedId);
    await refundOutcome(rubPage, rubWorkspace, finalId, 'succeeded');
    const refunded = await readFinancial(owner, rubWorkspace, rub.payment);
    expect(refunded.balance).toEqual({ paid_minor: rub.invoice.amount_minor, refunded_minor: rub.invoice.amount_minor, reserved_minor: 0, available_minor: 0 });
    expect(refunded.blocks).toHaveLength(1); expect(refunded.blocks[0]).toMatchObject({ invoice_id: rub.invoice.id, kind: 'full_refund', dispute_fact_id: null, synthetic: true });
    expect(refunded.blocks[0].refund_fact_id).toMatch(UUID);
    const suspended = await api(owner, '/v1/billing/subscription', 'GET', undefined, rubWorkspace);
    expect(suspended.state).toBe('suspended'); expect(suspended.current_period).toEqual(rub.active.current_period);
    expect(suspended.entitlements).toEqual(rub.active.entitlements);
    const checked = await financialPost(rubPage, `/v1/billing/refunds/${finalId}/reconcile`, originalRefund(rubPage, finalId).getByRole('button', { name: 'Сверить возврат', exact: true }), rubWorkspace);
    expect(checked.response.request().postDataJSON()).toEqual({}); expect(checked.response.request().headers()['idempotency-key']).toMatch(UUID);
    expect(checked.result.state).toBe('confirmed');
    expect((await api(owner, '/v1/billing/subscription', 'GET', undefined, rubWorkspace)).control_version).toBe(suspended.control_version);
    expect(await api(owner, `/v1/billing/invoices/${rub.invoice.id}`, 'GET', undefined, rubWorkspace)).toEqual(rub.invoice);
    expect((await api(owner, `/v1/billing/checkouts/${rub.payment.id}`, 'GET', undefined, rubWorkspace)).payment_status).toBe('paid');
    await rubPage.reload();
    await expect(originalRefund(rubPage, firstId)).toContainText('Возврат подтверждён');
    await expect(originalRefund(rubPage, failedId)).toContainText('Отказ подтверждён, резерв освобождён');
    await expect(originalRefund(rubPage, finalId)).toContainText('Возврат подтверждён');
    await expect(financialRegion(rubPage).getByRole('region', { name: 'Ограничения оплаченных периодов', exact: true })).toContainText('Новые отправки текущего периода приостановлены. История остаётся доступной.');

    // The other workspace/currency keeps its own funded subscription until its
    // independently confirmed dispute. Draft cancellation has no provider effect.
    expect((await api(owner, '/v1/billing/subscription', 'GET', undefined, usdWorkspace)).state).toBe('active');
    expect((await api(owner, '/v1/billing/financial-blocks?limit=50', 'GET', undefined, usdWorkspace)).items).toEqual([]);
    await financialRegion(usdPage).getByRole('button', { name: 'Подготовить тестовый спор', exact: true }).click();
    await expect(confirmation(usdPage)).toContainText('Выигранный спор не снимает ограничение автоматически.');
    await confirmation(usdPage).getByRole('button', { name: 'Назад', exact: true }).click();
    expect((await api(owner, '/v1/billing/disputes?limit=50', 'GET', undefined, usdWorkspace)).items).toEqual([]);
    const beforeDispute = await api(owner, '/v1/billing/subscription', 'GET', undefined, usdWorkspace);
    await financialRegion(usdPage).getByRole('button', { name: 'Подготовить тестовый спор', exact: true }).click();
    const opened = await confirmDraft(usdPage, `/v1/billing/checkouts/${usd.payment.id}/dispute`, usdWorkspace, 201);
    expect(opened.response.request().postDataJSON()).toEqual({ expected_version: beforeDispute.control_version });
    expect(opened.response.request().headers()['idempotency-key']).toMatch(UUID);
    expect(opened.result).toMatchObject({ payment_attempt_id: usd.payment.id, invoice_id: usd.invoice.id, provider: 'fake', synthetic: true });
    const disputed = await readFinancial(owner, usdWorkspace, usd.payment);
    expect(disputed.dispute).toMatchObject({ payment_attempt_id: usd.payment.id, invoice_id: usd.invoice.id, currency: 'USD', amount_minor: usd.invoice.amount_minor, status: 'opened', revision: 1, synthetic: true });
    expect(disputed.refund_blocked).toBe(true); expect(disputed.blocks).toHaveLength(1);
    expect(disputed.blocks[0].kind).toBe('dispute'); expect(disputed.blocks[0].dispute_fact_id).toMatch(UUID);
    await expect(amountInput(usdPage)).toBeDisabled();
    const disputeId = disputed.dispute!.id;
    const disputeRow = disputeRows(usdPage).locator('article').filter({ hasText: disputeId });
    await expect(disputeRow).toContainText('Спор открыт');
    await disputeRow.getByRole('button', { name: 'Симулировать выигранный спор', exact: true }).click();
    await expect(confirmation(usdPage)).toContainText('Выбранный исход: Выигран');
    const won = await confirmDraft(usdPage, `/v1/billing/disputes/${disputeId}/simulate`, usdWorkspace);
    expect(won.response.request().postDataJSON()).toEqual({ outcome: 'won' });
    expect(won.result).toMatchObject({ id: disputeId, status: 'won', revision: 2, currency: 'USD', synthetic: true });
    const resolved = await readFinancial(owner, usdWorkspace, usd.payment);
    expect(resolved.refund_blocked).toBe(false); expect(resolved.blocks).toEqual(disputed.blocks);
    expect(resolved.dispute?.revision).toBe(2);
    const usdSuspended = await api(owner, '/v1/billing/subscription', 'GET', undefined, usdWorkspace);
    expect(usdSuspended.state).toBe('suspended'); expect(usdSuspended.current_period).toEqual(usd.active.current_period);
    expect(usdSuspended.entitlements).toEqual(usd.active.entitlements);
    expect(await api(owner, `/v1/billing/invoices/${usd.invoice.id}`, 'GET', undefined, usdWorkspace)).toEqual(usd.invoice);
    await usdPage.reload();
    await expect(disputeRows(usdPage).locator('article').filter({ hasText: disputeId })).toContainText('Спор выигран; ограничение периода сохраняется');
    await expect(financialRegion(usdPage).getByRole('region', { name: 'Ограничения оплаченных периодов', exact: true })).toContainText(usd.invoice.target_period_id);
    expect((await api(owner, '/v1/billing/refunds?limit=50', 'GET', undefined, usdWorkspace)).items).toEqual([]);
    expect((await api(owner, '/v1/billing/disputes?limit=50', 'GET', undefined, rubWorkspace)).items).toEqual([]);
    await api(owner, `/v1/billing/refunds/${firstId}`, 'GET', undefined, usdWorkspace, 404);
    await api(owner, `/v1/billing/disputes/${disputeId}`, 'GET', undefined, rubWorkspace, 404);

    const viewerPage = await contexts[1].newPage(), forbiddenReads: string[] = [], viewerWrites: string[] = [];
    viewerPage.on('request', request => {
      const path = pathOf(request);
      if (['/v1/accounts', '/v1/messages', '/v1/usage'].includes(path)) forbiddenReads.push(path);
      if (request.method() !== 'GET' && path.startsWith('/v1/billing/')) viewerWrites.push(path);
    });
    const writeNames = /Подготовить тестовый возврат|Подтвердить тестовый возврат|Симулировать отказ возврата|Сверить возврат|Подготовить тестовый спор|Симулировать выигранный спор|Симулировать проигранный спор/;
    for (const [workspace, payment] of [[rubWorkspace, rub.payment], [usdWorkspace, usd.payment]] as const) {
      await viewerPage.goto(`/?workspace=${workspace}&view=billing`);
      await expect(viewerPage.getByRole('heading', { name: 'Подписка и лимиты', exact: true })).toBeVisible();
      await expect(balanceRegion(viewerPage)).toContainText(payment.id);
      await expect(financialRegion(viewerPage).getByRole('button', { name: writeNames })).toHaveCount(0);
      await expect(amountInput(viewerPage)).toHaveCount(0);
      await expect(viewerPage.getByRole('button', { name: 'Общий inbox', exact: true })).toHaveCount(0);
      await expect(viewerPage.getByRole('button', { name: 'Лаборатория сообщений', exact: true })).toHaveCount(0);
      const viewerState = await api(viewer, '/v1/billing/subscription', 'GET', undefined, workspace);
      expect(viewerState.allowed_actions).toEqual([]);
      expect(viewerState.allocations.accounts.allocated).toBe(0); expect(viewerState.allocations.seats.allocated).toBe(1);
      if (workspace === rubWorkspace) {
        await expect(refundRows(viewerPage).locator('article')).toHaveCount(3);
        await expect(originalRefund(viewerPage, firstId)).toContainText('Возврат подтверждён');
        await expect(originalRefund(viewerPage, failedId)).toContainText('Отказ подтверждён, резерв освобождён');
        await expect(originalRefund(viewerPage, finalId)).toContainText('Возврат подтверждён');
        expect((await api(viewer, '/v1/billing/refunds?limit=50', 'GET', undefined, workspace)).items).toHaveLength(3);
      } else {
        await expect(disputeRows(viewerPage).locator('article')).toHaveCount(1);
        await expect(disputeRows(viewerPage)).toContainText('Спор выигран; ограничение периода сохраняется');
        expect((await api(viewer, '/v1/billing/disputes?limit=50', 'GET', undefined, workspace)).items).toHaveLength(1);
      }
      await expect(financialRegion(viewerPage).getByRole('region', { name: 'Ограничения оплаченных периодов', exact: true })).toContainText(payment.invoice.target_period_id);
      await api(viewer, '/v1/billing/refunds', 'POST', { expected_version: viewerState.control_version,
        payment_attempt_id: payment.id, amount_minor: 1 }, workspace, 403, { 'Idempotency-Key': randomUUID() });
    }
    expect(forbiddenReads).toEqual([]); expect(viewerWrites).toEqual([]);

    // Keep nonempty refund attempts/facts, dispute facts, holds and both
    // independent provider object tables for root's actual encrypted restore.
    // Only safe financial pages are exported; all auth/factor dialogs are closed.
    await expect(confirmation(rubPage)).toHaveCount(0);
    await expect(rubPage.getByRole('heading', { name: 'Пользователь и рабочие пространства', exact: true })).toHaveCount(0);
    await expect(rubPage.locator('input[type=password]')).toHaveCount(0);
    await expect(rubPage.getByRole('region', { name: 'Состояние подписки', exact: true })).toContainText('Приостановлена');
    expect(await rubPage.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
    await rubPage.screenshot({ path: resolve(repository, 'work/billing-refunds-real-e2e.png'), fullPage: true });
    await usdPage.setViewportSize({ width: 390, height: 844 });
    await usdPage.getByRole('button', { name: 'EN', exact: true }).click();
    await expect(usdPage.getByRole('heading', { name: 'Subscription and limits', exact: true })).toBeVisible();
    const narrow = usdPage.getByRole('region', { name: 'Refunds and disputes', exact: true });
    await expect(narrow.getByRole('region', { name: 'Disputes', exact: true })).toContainText('Dispute won; the period hold remains');
    await expect(narrow.getByRole('region', { name: 'Funded period holds', exact: true })).toContainText(usd.invoice.target_period_id);
    await expect(usdPage.getByRole('dialog')).toHaveCount(0);
    await expect(usdPage.locator('input[type=password]')).toHaveCount(0);
    expect(await usdPage.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
    await usdPage.screenshot({ path: resolve(repository, 'work/billing-refunds-real-e2e-narrow.png'), fullPage: true });
  } finally {
    for (const actor of actors) await actor.context.request.post('/v1/auth/logout', {
      headers: { Origin: ORIGIN, 'X-CSRF-Token': actor.csrf },
    }).catch(() => undefined);
    for (const context of contexts) await context.close();
  }
});
