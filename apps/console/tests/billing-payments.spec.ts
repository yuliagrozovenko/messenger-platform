import { test, expect, type Page } from '@playwright/test';
import { backend, defaultChoice, invoice, WORKSPACE, SECOND, TEAM_PLAN, TEAM_USD_PRICE, OTHER_INVOICE, CSRF, CREATED, SECOND_SUBSCRIPTION, type RecordedRequest } from './billing-payment-fixture';
type Backend = Awaited<ReturnType<typeof backend>>['state'];
const posts = (state: Backend, suffix: string) => state.requests.filter(item => item.method === 'POST' && item.path.endsWith(suffix));
const issues = (state: Backend) => posts(state, '/billing/checkouts');
const payment = (page: Page) => page.getByRole('region', { name: 'Тестовая оплата', exact: true });
const detail = (page: Page) => page.getByRole('region', { name: 'Статус checkout', exact: true });
async function openBilling(page: Page) {
  await page.goto(`/?workspace=${WORKSPACE}&view=billing`);
  await expect(page.getByRole('heading', { name: 'Подписка и лимиты', exact: true })).toBeVisible();
  await expect(page.getByLabel('Состояние подписки')).toContainText('Demo Starter');
  await expect(payment(page)).toBeVisible();
}
async function create(page: Page) {
  await payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true }).click();
  await expect(detail(page)).toBeVisible(); await expect(detail(page)).toContainText('pending');
}
function assertCookie(request: RecordedRequest, workspace = WORKSPACE) {
  expect(request.headers['x-workspace-id']).toBe(workspace); expect(request.headers['x-csrf-token']).toBe(CSRF); expect(request.headers.authorization).toBeUndefined();
}

test('plan, currency and finite caps create an immutable invoice; only explicit confirmation applies the period and survives reload', async ({ page }) => {
  const { state } = await backend(page); await openBilling(page);
  await payment(page).getByRole('combobox', { name: 'Тариф', exact: true }).selectOption(TEAM_PLAN);
  await payment(page).getByRole('combobox', { name: 'Валюта', exact: true }).selectOption('USD');
  await payment(page).getByRole('spinbutton', { name: 'Лимит аккаунтов', exact: true }).fill('5');
  await payment(page).getByRole('spinbutton', { name: 'Места команды', exact: true }).fill('8');
  await create(page);
  const request = issues(state)[0]; assertCookie(request); expect(request.key).toMatch(/^[0-9a-f-]{36}$/);
  expect(request.body).toEqual({ expected_version: 1, price_version_id: TEAM_USD_PRICE, account_slots: 5, operator_seats: 8, mode: 'purchase' });
  const frozen = [...state.invoices.values()][0], checkout = [...state.checkouts.values()][0];
  expect(frozen.amount_minor).toBe(4904); expect(frozen.currency).toBe('USD');
  await expect(detail(page)).toContainText('49,04'); await expect(detail(page)).toContainText('unpaid');
  expect(state.confirmations).toBe(0); expect(state.applications).toBe(0); expect(state.subscription.current_period.kind).toBe('trial');
  await detail(page).getByRole('button', { name: 'Подтвердить тестовую оплату', exact: true }).click();
  await expect(detail(page)).toContainText('applied'); await expect(detail(page)).toContainText('paid');
  expect(posts(state, '/simulate')[0].body).toEqual({ outcome: 'succeeded' }); assertCookie(posts(state, '/simulate')[0]);
  expect(state.applications).toBe(1); expect(state.subscription.current_period.id).toBe(frozen.target_period_id);
  await page.getByRole('button', { name: 'EN', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Test payments', exact: true }).getByRole('status')).toHaveText('Test payment was applied to the subscription.');
  await page.getByRole('button', { name: 'RU', exact: true }).click();
  await page.reload(); await expect(payment(page)).toBeVisible();
  await expect(page.getByLabel('Состояние подписки')).toContainText('Demo Team');
  await page.getByRole('button', { name: 'Открыть checkout', exact: true }).click();
  await expect(detail(page)).toContainText(checkout.id); await expect(detail(page)).toContainText('applied');
  expect(state.issues).toBe(1); expect(state.confirmations).toBe(1); expect(state.applications).toBe(1);
  expect(await page.evaluate(() => ({ local: localStorage.length, session: sessionStorage.length }))).toEqual({ local: 0, session: 0 });
});

test('cap controls reject below-minimum, fractional, exponent, empty and over-limit input without issuing a checkout', async ({ page }) => {
  const { state } = await backend(page); await openBilling(page);
  const slots = payment(page).getByRole('spinbutton', { name: 'Лимит аккаунтов', exact: true });
  const seats = payment(page).getByRole('spinbutton', { name: 'Места команды', exact: true });
  for (const value of ['1', '2.5', '2e2', '', '1001']) {
    await slots.fill(value); await expect(payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true })).toBeDisabled(); expect(issues(state)).toHaveLength(0);
  }
  await slots.fill('2');
  for (const value of ['2', '3.5', '3e1', '', '1001']) {
    await seats.fill(value); await expect(payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true })).toBeDisabled(); expect(issues(state)).toHaveLength(0);
  }
  await seats.fill('3'); await expect(payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true })).toBeEnabled();
});

for (const role of ['admin', 'billing_viewer']) test(`${role} reads invoice and checkout evidence without an owner effect or account/message/usage fetch`, async ({ page }) => {
  const { state, seed } = await backend(page, role); const seeded = seed(); await openBilling(page);
  await expect(payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'Открыть счёт', exact: true }).click();
  await expect(payment(page)).toContainText(seeded.checkout.invoice_id);
  await page.getByRole('button', { name: 'Открыть checkout', exact: true }).click(); await expect(detail(page)).toContainText(seeded.checkout.id);
  await expect(detail(page).getByRole('button', { name: /Подтвердить тестовую оплату|Симулировать отказ|Сверить статус/ })).toHaveCount(0);
  expect(state.requests.filter(item => ['/v1/accounts', '/v1/messages', '/v1/usage'].includes(item.path))).toHaveLength(0);
  expect(state.requests.filter(item => item.method === 'POST')).toHaveLength(0);
  for (const request of state.requests.filter(item => item.path.startsWith('/v1/billing/'))) assertCookie(request);
});

for (const failure of ['lost', 'malformed'] as const) test(`${failure} 201 keeps the original checkout body and key despite polled state`, async ({ page }) => {
  await page.clock.install(); const { state } = await backend(page); state.loseIssueOnce = failure === 'lost'; state.malformedIssueOnce = failure === 'malformed';
  await openBilling(page); await payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Повторить прежний checkout', exact: true })).toBeVisible();
  const original = issues(state)[0]; await page.clock.fastForward(5100);
  await expect(page.getByLabel('Состояние подписки')).toContainText('Версия состояния2');
  await expect(payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true })).toBeDisabled();
  await page.getByRole('button', { name: 'Повторить прежний checkout', exact: true }).click();
  await expect(detail(page)).toContainText('pending');
  expect(issues(state)).toHaveLength(2); expect(issues(state)[1].key).toBe(original.key); expect(issues(state)[1].body).toEqual(original.body);
  expect(state.issues).toBe(1); expect(state.confirmations).toBe(0); expect(state.applications).toBe(0); expect(state.subscription.current_period.kind).toBe('trial');
});

test('an invalid parent subscription read preserves the frozen checkout until the same request is confirmed', async ({ page }) => {
  const { state } = await backend(page); state.loseIssueOnce = true; await openBilling(page);
  await payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Повторить прежний checkout', exact: true })).toBeVisible();
  const original = issues(state)[0]; state.subscriptionResponse = {};
  await page.getByRole('button', { name: 'Обновить подписку', exact: true }).click();
  await expect(page.getByLabel('Состояние подписки')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Повторить прежний checkout', exact: true })).toBeVisible();
  await expect(payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true })).toBeDisabled();
  state.subscriptionResponse = undefined;
  await page.getByRole('button', { name: 'Обновить подписку', exact: true }).click();
  await expect(page.getByLabel('Состояние подписки')).toContainText('Версия состояния2');
  await page.getByRole('button', { name: 'Повторить прежний checkout', exact: true }).click();
  await expect(detail(page)).toContainText('pending');
  expect(issues(state)).toHaveLength(2); expect(issues(state)[1].key).toBe(original.key); expect(issues(state)[1].body).toEqual(original.body);
  expect(state.issues).toBe(1); expect(state.applications).toBe(0);
});

test('a valid 201 with inconsistent invoice identity remains unconfirmed and retries the same checkout', async ({ page }) => {
  const { state } = await backend(page); state.wrongReceiptInvoiceOnce = true; await openBilling(page);
  await payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('response_unconfirmed');
  const original = issues(state)[0];
  await page.getByRole('button', { name: 'Повторить прежний checkout', exact: true }).click();
  await expect(detail(page)).toContainText('pending');
  expect(issues(state)[1].key).toBe(original.key); expect(issues(state)[1].body).toEqual(original.body); expect(state.issues).toBe(1); expect(state.applications).toBe(0);
});

test('an internally valid invoice that differs from the frozen caps and amount cannot confirm checkout issuance', async ({ page }) => {
  const { state } = await backend(page);
  const changed = invoice({ ...defaultChoice(), account_slots: 3 }, state.subscription);
  state.detailInvoiceOverride = changed; await openBilling(page);
  await payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('response_unconfirmed');
  await expect(page.getByRole('button', { name: 'Повторить прежний checkout', exact: true })).toBeVisible();
  expect(state.applications).toBe(0); expect(state.confirmations).toBe(0); expect(state.subscription.current_period.kind).toBe('trial');
  const original = issues(state)[0]; state.detailInvoiceOverride = undefined;
  await page.getByRole('button', { name: 'Повторить прежний checkout', exact: true }).click();
  await expect(detail(page)).toContainText('pending'); expect(issues(state)[1].key).toBe(original.key); expect(issues(state)[1].body).toEqual(original.body); expect(state.issues).toBe(1);
});

test('a checkout CAS conflict blocks a new action until subscription readback confirms the new version', async ({ page }) => {
  const { state } = await backend(page); await openBilling(page); state.conflictIssueOnce = true; state.holdSubscription = true;
  await payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true }).click();
  await expect.poll(() => state.heldSubscriptions.length).toBe(1);
  await expect(payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Отменить на конец периода', exact: true })).toBeDisabled();
  expect(issues(state)).toHaveLength(1); expect(state.issues).toBe(0);
  state.holdSubscription = false; await state.heldSubscriptions[0].fulfill({ json: state.subscription });
  await expect(page.getByLabel('Состояние подписки')).toContainText('Версия состояния2');
  await expect(payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true })).toBeEnabled();
  await create(page); expect(issues(state)).toHaveLength(2); expect(issues(state)[1].body.expected_version).toBe(2);
  expect(issues(state)[1].key).not.toBe(issues(state)[0].key); expect(state.issues).toBe(1);
});

test('a paid renewal waits for its future period and does not replace current limits or usage', async ({ page }) => {
  await page.clock.install({ time: new Date(CREATED) });
  const { state } = await backend(page); state.subscription.state = 'active'; state.subscription.current_period.kind = 'subscription';
  const oldPeriod = structuredClone(state.subscription.current_period); await openBilling(page);
  await payment(page).getByRole('combobox', { name: 'Начало периода', exact: true }).selectOption('renewal'); await create(page);
  expect(issues(state)[0].body.mode).toBe('renewal');
  await detail(page).getByRole('button', { name: 'Подтвердить тестовую оплату', exact: true }).click();
  await expect(detail(page)).toContainText('awaiting_period'); await expect(detail(page)).toContainText('paid');
  expect(state.subscription.current_period).toEqual(oldPeriod); expect(state.applications).toBe(0);
  const frozen = [...state.invoices.values()][0]; expect(frozen.target_begins_at).toBe(oldPeriod.ends_at);
});

test('payment after cancellation is paid_unapplied and retains the predecessor period', async ({ page }) => {
  const { state } = await backend(page); await openBilling(page); await create(page);
  const oldPeriod = structuredClone(state.subscription.current_period);
  await page.getByRole('button', { name: 'Отменить на конец периода', exact: true }).click();
  await expect(page.getByLabel('Состояние подписки')).toContainText('Отмена запланирована на конец текущего периода.');
  await detail(page).getByRole('button', { name: 'Подтвердить тестовую оплату', exact: true }).click();
  await expect(detail(page)).toContainText('paid_unapplied'); await expect(detail(page)).toContainText('paid');
  expect(state.subscription.current_period).toEqual(oldPeriod); expect(state.subscription.cancel_at_period_end).toBe(true); expect(state.applications).toBe(0);
  await page.getByRole('button', { name: 'EN', exact: true }).click();
  await expect(page.getByRole('status')).toContainText(['Test payment is recorded, but the subscription was not activated.', 'Cancellation at period end was saved.']);
});

test('a lost confirmation response triggers no automatic second effect; explicit reconciliation reads independent provider truth', async ({ page }) => {
  await page.clock.install(); const { state } = await backend(page); state.loseConfirmationOnce = true; state.deferProjection = true;
  await openBilling(page); await create(page);
  await detail(page).getByRole('button', { name: 'Подтвердить тестовую оплату', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('response_unconfirmed');
  await page.clock.fastForward(10_100);
  expect(posts(state, '/simulate')).toHaveLength(1); expect(state.confirmations).toBe(1); expect(state.applications).toBe(0);
  await detail(page).getByRole('button', { name: 'Сверить статус', exact: true }).click();
  await expect(detail(page)).toContainText('applied'); await expect(detail(page)).toContainText('paid');
  expect(posts(state, '/simulate')).toHaveLength(1); expect(state.applications).toBe(1);
  expect(posts(state, '/reconcile')[0].body).toEqual({}); assertCookie(posts(state, '/reconcile')[0]);
});

test('lost reconciliation retains its empty body and key until an explicit exact replay', async ({ page }) => {
  const { state } = await backend(page); state.deferProjection = true; await openBilling(page); await create(page);
  await detail(page).getByRole('button', { name: 'Подтвердить тестовую оплату', exact: true }).click();
  await expect(detail(page)).toContainText('pending'); state.loseReconcileOnce = true;
  await detail(page).getByRole('button', { name: 'Сверить статус', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Повторить прежнюю сверку', exact: true })).toBeVisible();
  const original = posts(state, '/reconcile')[0];
  await page.getByRole('button', { name: 'Повторить прежнюю сверку', exact: true }).click();
  await expect(detail(page)).toContainText('applied');
  expect(posts(state, '/reconcile')).toHaveLength(2); expect(posts(state, '/reconcile')[1].key).toBe(original.key); expect(posts(state, '/reconcile')[1].body).toEqual({});
  expect(state.reconciliations).toBe(1); expect(state.applications).toBe(1);
});

for (const malformed of ['fractional invoice money', 'checkout identity mismatch'] as const) test(`malformed financial GET ${malformed} is safe to render and exposes no confirmation`, async ({ page }) => {
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
  const { state, seed } = await backend(page); const seeded = seed();
  if (malformed === 'fractional invoice money') state.invoiceListResponse = { items: [{ ...seeded.checkout.invoice, amount_minor: 100.5 }], synthetic: true };
  else state.checkoutListResponse = { items: [{ ...seeded.checkout, invoice_id: OTHER_INVOICE }], synthetic: true };
  await openBilling(page); await expect(page.getByRole('alert')).toContainText('response_unconfirmed');
  await expect(page.getByRole('button', { name: 'Подтвердить тестовую оплату', exact: true })).toHaveCount(0);
  expect(errors).toEqual([]); expect(state.requests.filter(item => item.method === 'POST')).toHaveLength(0);
});

test('a selected checkout detail cannot alter a known invoice with the same ID and internally consistent money', async ({ page }) => {
  const { state, seed } = await backend(page); seed(); const second = seed(); await openBilling(page);
  state.detailOnlyInvoiceOverride = invoice({ ...defaultChoice(), account_slots: 3 }, state.subscription, 2);
  await payment(page).getByRole('region', { name: 'Checkout', exact: true }).locator('article').filter({ hasText: second.checkout.id }).getByRole('button', { name: 'Открыть checkout', exact: true }).click();
  await expect(payment(page).getByRole('alert')).toContainText('response_unconfirmed');
  await expect(detail(page)).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Подтвердить тестовую оплату', exact: true })).toHaveCount(0);
  expect(state.confirmations).toBe(0); expect(state.applications).toBe(0);
});

test('a selected checkout retains its known invoice binding even after that checkout leaves the latest list page', async ({ page }) => {
  const { state, seed } = await backend(page); const first = seed(), second = seed(); await openBilling(page);
  await expect(detail(page)).toContainText(first.checkout.id);
  state.checkoutListResponse = { items: [first.checkout], synthetic: true };
  state.detailOnlyCheckoutOverride = { ...second.checkout, invoice_id: first.checkout.invoice_id, invoice: first.checkout.invoice };
  await payment(page).getByRole('region', { name: 'Checkout', exact: true }).locator('article').filter({ hasText: second.checkout.id }).getByRole('button', { name: 'Открыть checkout', exact: true }).click();
  await expect(payment(page).getByRole('alert')).toContainText('response_unconfirmed');
  await expect(detail(page)).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Подтвердить тестовую оплату', exact: true })).toHaveCount(0);
  expect(state.confirmations).toBe(0); expect(state.applications).toBe(0);
});

test('manual financial refresh joins an outstanding list poll and releases loading at the response deadline', async ({ page }) => {
  await page.clock.install(); const { state } = await backend(page); await openBilling(page);
  const baseline = state.invoiceReads; state.holdInvoiceList = true;
  await page.clock.fastForward(5100); await expect.poll(() => state.heldLists.length).toBe(1);
  await page.getByRole('button', { name: 'Обновить счета', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Обновить счета', exact: true })).toBeDisabled();
  expect(state.invoiceReads).toBe(baseline + 1); await page.clock.fastForward(15_100);
  await expect(page.getByRole('alert')).toContainText('response_unconfirmed');
  await expect(page.getByRole('button', { name: 'Обновить счета', exact: true })).toBeEnabled(); expect(state.invoiceReads).toBe(baseline + 1);
  state.holdInvoiceList = false; await page.getByRole('button', { name: 'Обновить счета', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Обновить счета', exact: true })).toBeEnabled(); expect(state.invoiceReads).toBe(baseline + 2);
});

test('an old workspace checkout response cannot clear financial evidence in the selected workspace', async ({ page }) => {
  const { state, seed } = await backend(page); const second = seed(defaultChoice(), SECOND); state.holdIssue = true; await openBilling(page);
  await payment(page).getByRole('button', { name: 'Создать тестовый счёт', exact: true }).click(); await expect.poll(() => state.heldIssues.length).toBe(1);
  await page.getByRole('button', { name: 'Управление доступом', exact: true }).click();
  await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(SECOND);
  await page.getByRole('button', { name: 'Открыть подписку', exact: false }).click();
  await expect(page.getByLabel('Состояние подписки')).toContainText(SECOND_SUBSCRIPTION);
  await page.getByRole('button', { name: 'Открыть checkout', exact: true }).click(); await expect(detail(page)).toContainText(second.checkout.id);
  await state.heldIssues[0].fulfill({ status: 403, json: { error: { code: 'old_workspace_denied' } } }).catch(() => undefined);
  await expect(detail(page)).toContainText(second.checkout.id); await expect(page.getByLabel('Состояние подписки')).toContainText(SECOND_SUBSCRIPTION);
  await expect(page.getByRole('alert')).toHaveCount(0); await expect(page.getByRole('button', { name: 'Повторить прежний checkout', exact: true })).toHaveCount(0);
});
