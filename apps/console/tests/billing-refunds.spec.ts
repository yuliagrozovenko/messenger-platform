import { test, expect, type Page, type Route } from '@playwright/test';
import { backend, catalog, WORKSPACE, SECOND, CSRF, CREATED, defaultChoice, type Checkout, type RecordedRequest } from './billing-payment-fixture';

type Refund = { id: string; payment_attempt_id: string; invoice_id: string; state: string; amount_minor: number; currency: string; provider_refund_id: string | null; error_code: string | null; created_at: string; updated_at: string; provider: string; synthetic: boolean };
type Dispute = { id: string; fact_id: string; payment_attempt_id: string; invoice_id: string; status: string; revision: number; amount_minor: number; currency: string; occurred_at: string; created_at: string; provider: string; synthetic: boolean };
type Block = { id: string; invoice_id: string; kind: string; refund_fact_id: string | null; dispute_fact_id: string | null; occurred_at: string; synthetic: boolean };
const uuid = (prefix: string, index: number) => `${prefix.repeat(8)}-${prefix.repeat(4)}-4${prefix.repeat(3)}-8${prefix.repeat(3)}-${String(index).padStart(12, '0')}`;
const section = (page: Page) => page.getByRole('region', { name: 'Возвраты и споры', exact: true });
const balance = (page: Page) => section(page).getByRole('region', { name: 'Остаток оплаты', exact: true });
const refunds = (page: Page) => section(page).getByRole('region', { name: 'Возвраты', exact: true });
const disputes = (page: Page) => section(page).getByRole('region', { name: 'Споры', exact: true });
const confirmation = (page: Page) => page.getByRole('dialog', { name: 'Подтверждение финансового действия', exact: true });
const refundIssues = (requests: RecordedRequest[]) => requests.filter(item => item.method === 'POST' && item.path === '/v1/billing/refunds');

async function financialBackend(page: Page, role = 'owner') {
  const base = await backend(page, role), state = { refunds: new Map<string, Refund>(), disputes: new Map<string, Dispute>(), blocks: [] as Block[],
    issueKeys: new Map<string, { body: unknown; response: unknown }>(), disputeKeys: new Map<string, { body: unknown; response: unknown }>(),
    truth: new Map<string, string>(), loseIssueOnce: false, malformedIssueOnce: false, loseConfirmOnce: false, deferProjection: false,
    loseReconcileOnce: false, loseOpenOnce: false, conflictOnce: false, financialOverride: undefined as unknown,
    holdFinancial: false, heldFinancial: [] as { route: Route; body: unknown }[], denyNext: 0, confirmations: 0, resolutions: 0 };
  function paid(workspace = WORKSPACE) {
    const result = base.seed(defaultChoice(), workspace), current = workspace === WORKSPACE ? base.state.subscription : base.state.second;
    result.checkout.state = 'applied'; result.checkout.payment_status = 'paid'; current.state = 'active'; current.control_version += 1;
    current.current_period = { id: result.checkout.invoice.target_period_id, kind: 'subscription', begins_at: result.checkout.invoice.target_begins_at,
      ends_at: result.checkout.invoice.target_ends_at, send_limit: result.checkout.invoice.send_limit, reserved: 7, committed: 13 };
    return result.checkout;
  }
  function owned(paymentId: string, workspace: string) { return base.state.scopes.get(paymentId) === workspace; }
  function scoped<T extends { payment_attempt_id: string }>(values: Map<string, T>, workspace: string) { return [...values.values()].filter(item => owned(item.payment_attempt_id, workspace)); }
  function currentFor(payment: Checkout) { return base.state.scopes.get(payment.id) === WORKSPACE ? base.state.subscription : base.state.second; }
  function block(payment: Checkout, kind: string, factId: string) {
    if (state.blocks.some(item => item.invoice_id === payment.invoice_id && item.kind === kind)) return;
    state.blocks.push({ id: uuid('a', state.blocks.length + 1), invoice_id: payment.invoice_id, kind, refund_fact_id: kind === 'full_refund' ? factId : null,
      dispute_fact_id: kind === 'dispute' ? factId : null, occurred_at: CREATED, synthetic: true });
    const current = currentFor(payment);
    if (current.current_period.id === payment.invoice.target_period_id && current.state !== 'suspended') { current.state = 'suspended'; current.control_version += 1; }
  }
  function project(refund: Refund) {
    const outcome = state.truth.get(refund.id); if (!outcome || ['confirmed', 'failed'].includes(refund.state)) return;
    refund.state = outcome === 'succeeded' ? 'confirmed' : 'failed'; refund.error_code = outcome === 'failed' ? 'refund_failed' : null;
    const payment = base.state.checkouts.get(refund.payment_attempt_id)!;
    const sum = [...state.refunds.values()].filter(item => item.payment_attempt_id === payment.id && item.state === 'confirmed').reduce((sum, item) => sum + item.amount_minor, 0);
    if (sum === payment.invoice.amount_minor) block(payment, 'full_refund', uuid('b', state.refunds.size));
  }
  function financial(payment: Checkout) {
    const all = [...state.refunds.values()].filter(item => item.payment_attempt_id === payment.id), refunded = all.filter(item => item.state === 'confirmed').reduce((sum, item) => sum + item.amount_minor, 0),
      reserved = all.filter(item => ['created', 'pending', 'unknown'].includes(item.state)).reduce((sum, item) => sum + item.amount_minor, 0),
      paid = payment.payment_status === 'paid' ? payment.invoice.amount_minor : 0, dispute = [...state.disputes.values()].find(item => item.payment_attempt_id === payment.id) ?? null;
    return { payment_attempt_id: payment.id, invoice_id: payment.invoice_id, currency: payment.invoice.currency,
      balance: { paid_minor: paid, refunded_minor: refunded, reserved_minor: reserved, available_minor: paid - refunded - reserved },
      refund_blocked: Boolean(dispute && ['opened', 'lost'].includes(dispute.status)), dispute, blocks: state.blocks.filter(item => item.invoice_id === payment.invoice_id), provider: 'fake', synthetic: true };
  }
  await page.route('**/v1/billing/**', async route => {
    const req = route.request(), url = new URL(req.url()), path = url.pathname, method = req.method(), workspace = req.headers()['x-workspace-id'] ?? WORKSPACE;
    const match = /^\/v1\/billing\/(refunds|disputes)\/([^/]+)(?:\/(simulate|reconcile))?$/.exec(path), paymentMatch = /^\/v1\/billing\/checkouts\/([^/]+)\/(financial|dispute)$/.exec(path);
    if (!['/v1/billing/refunds', '/v1/billing/disputes', '/v1/billing/financial-blocks'].includes(path) && !match && !paymentMatch) return route.fallback();
    const request: RecordedRequest = { path, search: url.search, method, body: req.postDataJSON() ?? {}, key: req.headers()['idempotency-key'], headers: req.headers() }; base.state.requests.push(request);
    if (state.denyNext) { const status = state.denyNext; state.denyNext = 0; return route.fulfill({ status, json: { error: { code: 'permission_denied' } } }); }
    const current = workspace === WORKSPACE ? base.state.subscription : base.state.second;
    if (method === 'GET' && path === '/v1/billing/refunds') return route.fulfill({ json: { items: scoped(state.refunds, workspace), synthetic: true } });
    if (method === 'GET' && path === '/v1/billing/disputes') return route.fulfill({ json: { items: scoped(state.disputes, workspace), synthetic: true } });
    if (method === 'GET' && path === '/v1/billing/financial-blocks') return route.fulfill({ json: { items: state.blocks.filter(item => base.state.scopes.get(item.invoice_id) === workspace), synthetic: true } });
    if (paymentMatch && method === 'GET' && paymentMatch[2] === 'financial') {
      const payment = base.state.checkouts.get(paymentMatch[1]); if (!payment || !owned(payment.id, workspace)) return route.fulfill({ status: 404, json: { error: { code: 'not_found' } } });
      const body = structuredClone(state.financialOverride ?? financial(payment));
      if (state.holdFinancial) { state.heldFinancial.push({ route, body }); return; }
      return route.fulfill({ json: body });
    }
    if (match && method === 'GET') {
      const value = match[1] === 'refunds' ? state.refunds.get(match[2]) : state.disputes.get(match[2]);
      return value && owned(value.payment_attempt_id, workspace) ? route.fulfill({ json: value }) : route.fulfill({ status: 404, json: { error: { code: 'not_found' } } });
    }
    if (role !== 'owner') return route.fulfill({ status: 403, json: { error: { code: 'permission_denied' } } });
    if (method === 'POST' && (path === '/v1/billing/refunds' || paymentMatch?.[2] === 'dispute')) {
      const kind = path === '/v1/billing/refunds' ? 'refund' : 'dispute', keys = kind === 'refund' ? state.issueKeys : state.disputeKeys, previous = keys.get(request.key!);
      if (previous) return route.fulfill({ status: JSON.stringify(previous.body) === JSON.stringify(request.body) ? 201 : 409, json: JSON.stringify(previous.body) === JSON.stringify(request.body) ? previous.response : { error: { code: 'idempotency_conflict' } } });
      if (state.conflictOnce || request.body.expected_version !== current.control_version) { state.conflictOnce = false; current.control_version += 1; return route.fulfill({ status: 409, json: { error: { code: 'billing_state_conflict' }, subscription: current } }); }
      const payment = base.state.checkouts.get(kind === 'refund' ? String(request.body.payment_attempt_id) : paymentMatch![1])!;
      if (!payment || !owned(payment.id, workspace)) return route.fulfill({ status: 404, json: { error: { code: 'not_found' } } });
      current.control_version += 1;
      if (kind === 'refund') {
        const id = uuid('1', state.refunds.size + 1), amount = Number(request.body.amount_minor), refund: Refund = { id, payment_attempt_id: payment.id, invoice_id: payment.invoice_id,
          state: 'pending', amount_minor: amount, currency: payment.invoice.currency, provider_refund_id: uuid('2', state.refunds.size + 1), error_code: null, created_at: CREATED, updated_at: CREATED, provider: 'fake', synthetic: true };
        state.refunds.set(id, refund); const response = { id, payment_attempt_id: payment.id, invoice_id: payment.invoice_id, control_version: current.control_version, provider: 'fake', synthetic: true }; keys.set(request.key!, { body: structuredClone(request.body), response });
        if (state.loseIssueOnce) { state.loseIssueOnce = false; return route.abort('failed'); }
        if (state.malformedIssueOnce) { state.malformedIssueOnce = false; return route.fulfill({ status: 201, json: { ...response, payment_attempt_id: uuid('3', 9) } }); }
        return route.fulfill({ status: 201, json: response });
      }
      const id = uuid('4', state.disputes.size + 1), fact = uuid('5', state.disputes.size + 1), dispute: Dispute = { id, fact_id: fact, payment_attempt_id: payment.id, invoice_id: payment.invoice_id, status: 'opened', revision: 1,
        amount_minor: payment.invoice.amount_minor, currency: payment.invoice.currency, occurred_at: CREATED, created_at: CREATED, provider: 'fake', synthetic: true };
      const response = { command_id: uuid('6', state.disputes.size + 1), payment_attempt_id: payment.id, invoice_id: payment.invoice_id, control_version: current.control_version, provider: 'fake', synthetic: true };
      keys.set(request.key!, { body: structuredClone(request.body), response }); state.disputes.set(id, dispute); block(payment, 'dispute', fact);
      if (state.loseOpenOnce) { state.loseOpenOnce = false; return route.abort('failed'); }
      return route.fulfill({ status: 201, json: response });
    }
    if (match && method === 'POST' && match[1] === 'refunds') {
      const refund = state.refunds.get(match[2]); if (!refund || !owned(refund.payment_attempt_id, workspace)) return route.fulfill({ status: 404, json: { error: { code: 'not_found' } } });
      if (match[3] === 'simulate') { state.confirmations += 1; state.truth.set(refund.id, String(request.body.outcome)); if (!state.deferProjection) project(refund); if (state.loseConfirmOnce) { state.loseConfirmOnce = false; return route.abort('failed'); } }
      if (match[3] === 'reconcile') { project(refund); if (state.loseReconcileOnce) { state.loseReconcileOnce = false; return route.abort('failed'); } }
      return route.fulfill({ json: refund });
    }
    if (match && method === 'POST' && match[1] === 'disputes') {
      const dispute = state.disputes.get(match[2]); if (!dispute || !owned(dispute.payment_attempt_id, workspace)) return route.fulfill({ status: 404, json: { error: { code: 'not_found' } } });
      state.resolutions += 1; dispute.status = String(request.body.outcome); dispute.revision = 2; dispute.fact_id = uuid('7', state.resolutions); return route.fulfill({ json: dispute });
    }
    return route.fulfill({ status: 404, json: { error: { code: 'undefined_financial_route' } } });
  });
  return { ...base, finance: state, paid, financial };
}

async function open(page: Page) { await page.goto(`/?workspace=${WORKSPACE}&view=billing`); await expect(balance(page)).toBeVisible(); await expect(balance(page)).toContainText('100,01'); await expect(balance(page).getByRole('button', { name: 'Подготовить тестовый возврат', exact: true })).toBeDisabled(); }
async function issue(page: Page, amount: string) {
  await balance(page).getByRole('textbox', { name: 'Сумма возврата', exact: true }).fill(amount);
  await balance(page).getByRole('button', { name: 'Подготовить тестовый возврат', exact: true }).click();
  await expect(confirmation(page)).toBeVisible(); await confirmation(page).getByRole('button', { name: 'Подтвердить тестовое действие', exact: true }).click();
}
async function confirmRefund(page: Page, outcome: 'succeeded' | 'failed' = 'succeeded') {
  await refunds(page).getByRole('button', { name: outcome === 'succeeded' ? 'Подтвердить тестовый возврат' : 'Симулировать отказ возврата', exact: true }).last().click();
  await confirmation(page).getByRole('button', { name: 'Подтвердить тестовое действие', exact: true }).click();
}
function assertCookie(request: RecordedRequest) { expect(request.headers['x-workspace-id']).toBe(WORKSPACE); expect(request.headers['x-csrf-token']).toBe(CSRF); expect(request.headers.authorization).toBeUndefined(); }

test('partial then cumulative full refunds use confirmed balances and hold only their original funded period', async ({ page }) => {
  const mock = await financialBackend(page); const payment = mock.paid(); await open(page);
  await issue(page, '40,01'); await expect(refunds(page)).toContainText('сумма зарезервирована');
  const first = refundIssues(mock.state.requests)[0]; assertCookie(first); expect(first.body).toEqual({ expected_version: 3, payment_attempt_id: payment.id, amount_minor: 4001 });
  expect(mock.state.subscription.state).toBe('active'); await confirmRefund(page); await expect(refunds(page)).toContainText('Возврат подтверждён'); expect(mock.state.subscription.state).toBe('active');
  await expect(balance(page)).toContainText('60,00'); await issue(page, '60.00'); await confirmRefund(page);
  await expect(page.getByLabel('Состояние подписки')).toContainText('Приостановлена'); await expect(balance(page)).toContainText('Новые отправки текущего периода приостановлены');
  expect(mock.finance.blocks).toHaveLength(1); expect(mock.state.subscription.current_period.reserved).toBe(7); expect(mock.state.subscription.current_period.committed).toBe(13);
  await expect(balance(page).getByRole('textbox', { name: 'Сумма возврата', exact: true })).toBeDisabled(); await page.reload(); await expect(section(page)).toContainText(payment.invoice.target_period_id);
  expect(refundIssues(mock.state.requests)).toHaveLength(2); expect(mock.finance.confirmations).toBe(2); expect(await page.evaluate(() => ({ local: localStorage.length, session: sessionStorage.length }))).toEqual({ local: 0, session: 0 });
});

test('refund preparation requires an explicit confirmation and parses decimal digits without rounding', async ({ page }) => {
  const mock = await financialBackend(page); mock.paid(); await open(page);
  const input = balance(page).getByRole('textbox', { name: 'Сумма возврата', exact: true }), button = balance(page).getByRole('button', { name: 'Подготовить тестовый возврат', exact: true });
  for (const value of ['0', '-1', '1.001', '1e2', 'Infinity', ' 1.00', '01', '100.02', '10000000000.01', '']) { await input.fill(value); await expect(button).toBeDisabled(); }
  await input.fill('0.01'); await button.click(); await expect(confirmation(page)).toContainText('0,01'); expect(refundIssues(mock.state.requests)).toHaveLength(0);
  await confirmation(page).getByRole('button', { name: 'Назад', exact: true }).click(); await expect(confirmation(page)).not.toBeVisible(); expect(refundIssues(mock.state.requests)).toHaveLength(0);
  await input.fill('1,2'); await button.click(); await confirmation(page).getByRole('button', { name: 'Подтвердить тестовое действие', exact: true }).click(); await expect(refunds(page)).toContainText('1,20'); expect(refundIssues(mock.state.requests)[0].body.amount_minor).toBe(120);
});

for (const failure of ['lost', 'malformed'] as const) test(`${failure} refund issuance preserves the exact key and original version while the server holds the reserve`, async ({ page }) => {
  const mock = await financialBackend(page); mock.paid(); if (failure === 'lost') mock.finance.loseIssueOnce = true; else mock.finance.malformedIssueOnce = true; await open(page); await issue(page, '50.00');
  await expect(section(page).getByRole('button', { name: 'Повторить прежнее финансовое действие', exact: true })).toBeVisible(); await expect(balance(page)).toContainText('50,00');
  await expect(balance(page).getByRole('button', { name: 'Подготовить тестовый спор', exact: true })).toBeDisabled(); await expect(page.getByRole('button', { name: 'Создать тестовый счёт', exact: true })).toBeDisabled();
  const first = refundIssues(mock.state.requests)[0]; await section(page).getByRole('button', { name: 'Повторить прежнее финансовое действие', exact: true }).click();
  await expect(section(page).getByRole('button', { name: 'Повторить прежнее финансовое действие', exact: true })).not.toBeVisible(); const repeated = refundIssues(mock.state.requests)[1]; expect(repeated.key).toBe(first.key); expect(repeated.body).toEqual(first.body); expect(mock.finance.refunds.size).toBe(1);
});

test('unknown confirmation keeps reserve and reconciles the original refund without a second provider effect', async ({ page }) => {
  const mock = await financialBackend(page); mock.paid(); mock.finance.loseConfirmOnce = true; mock.finance.deferProjection = true; await open(page); await issue(page, '20'); await confirmRefund(page);
  await expect(section(page).getByRole('button', { name: 'Сверить прежний возврат', exact: true })).toBeVisible(); await expect(balance(page)).toContainText('80,01'); expect(mock.finance.confirmations).toBe(1);
  await section(page).getByRole('button', { name: 'Сверить прежний возврат', exact: true }).click(); await expect(refunds(page)).toContainText('Возврат подтверждён');
  await expect(section(page).getByRole('button', { name: 'Повторить прежнее финансовое действие', exact: true })).not.toBeVisible(); expect(mock.finance.confirmations).toBe(1);
  const request = mock.state.requests.find(item => item.path.endsWith('/reconcile') && item.path.includes('/refunds/'))!; assertCookie(request); expect(request.body).toEqual({}); expect(request.key).toMatch(/^[0-9a-f-]{36}$/);
});

test('confirmed refund failure releases the reserve and permits a new amount', async ({ page }) => {
  const mock = await financialBackend(page); mock.paid(); await open(page); await issue(page, '100.01'); await confirmRefund(page, 'failed');
  await expect(refunds(page)).toContainText('Отказ подтверждён, резерв освобождён'); await expect(balance(page)).toContainText('100,01'); expect(mock.finance.blocks).toHaveLength(0); expect(mock.state.subscription.state).toBe('active');
  await balance(page).getByRole('textbox', { name: 'Сумма возврата', exact: true }).fill('100.01'); await expect(balance(page).getByRole('button', { name: 'Подготовить тестовый возврат', exact: true })).toBeEnabled();
});

test('a dispute requires confirmation, blocks new refunds, and a won outcome retains the period hold', async ({ page }) => {
  const mock = await financialBackend(page); const payment = mock.paid(); await open(page);
  await balance(page).getByRole('button', { name: 'Подготовить тестовый спор', exact: true }).click(); await expect(confirmation(page)).toContainText('Выигранный спор не снимает');
  expect(mock.finance.disputes.size).toBe(0); await confirmation(page).getByRole('button', { name: 'Подтвердить тестовое действие', exact: true }).click();
  await expect(disputes(page)).toContainText('Спор открыт'); await expect(balance(page)).toContainText('Новый возврат недоступен'); await expect(page.getByLabel('Состояние подписки')).toContainText('Приостановлена');
  await disputes(page).getByRole('button', { name: 'Симулировать выигранный спор', exact: true }).click(); await expect(confirmation(page)).toContainText('Выигран'); await confirmation(page).getByRole('button', { name: 'Подтвердить тестовое действие', exact: true }).click();
  await expect(disputes(page)).toContainText('Спор выигран; ограничение периода сохраняется'); expect(mock.finance.blocks).toHaveLength(1); expect(mock.state.subscription.state).toBe('suspended');
  await balance(page).getByRole('textbox', { name: 'Сумма возврата', exact: true }).fill('1'); await expect(balance(page).getByRole('button', { name: 'Подготовить тестовый возврат', exact: true })).toBeEnabled();
  const openRequest = mock.state.requests.find(item => item.path === `/v1/billing/checkouts/${payment.id}/dispute` && item.method === 'POST')!; assertCookie(openRequest); expect(openRequest.body).toEqual({ expected_version: 3 });
});

for (const role of ['admin', 'billing_viewer']) test(`${role} reads only bounded financial data and never sees refund or dispute effects`, async ({ page }) => {
  const mock = await financialBackend(page, role); mock.paid(); await page.goto(`/?workspace=${WORKSPACE}&view=billing`); await expect(balance(page)).toContainText('100,01');
  await expect(section(page).getByRole('button', { name: 'Подготовить тестовый возврат', exact: true })).toHaveCount(0); await expect(section(page).getByRole('button', { name: 'Подготовить тестовый спор', exact: true })).toHaveCount(0);
  expect(mock.state.requests.filter(item => item.method === 'POST')).toHaveLength(0); expect(mock.state.requests.filter(item => item.path.startsWith('/v1/accounts') || item.path.startsWith('/v1/messages') || item.path === '/v1/usage')).toHaveLength(0);
  for (const request of mock.state.requests.filter(item => ['/v1/billing/refunds', '/v1/billing/disputes', '/v1/billing/financial-blocks'].includes(item.path))) { expect(request.search).toBe('?limit=50'); assertCookie(request); }
});

for (const fault of ['foreign payment', 'fractional money', 'inconsistent balance', 'non-synthetic', 'wrong currency'] as const) test(`unconfirmed financial GET rejects ${fault} and disables all new effects`, async ({ page }) => {
  const mock = await financialBackend(page); const payment = mock.paid(), view = mock.financial(payment);
  if (fault === 'foreign payment') view.payment_attempt_id = uuid('d', 9);
  if (fault === 'fractional money') view.balance.paid_minor += .1;
  if (fault === 'inconsistent balance') view.balance.available_minor -= 1;
  if (fault === 'non-synthetic') view.synthetic = false;
  if (fault === 'wrong currency') view.currency = 'USD';
  mock.finance.financialOverride = view; await page.goto(`/?workspace=${WORKSPACE}&view=billing`); await expect(section(page).getByRole('alert')).toContainText('response_unconfirmed'); await expect(balance(page)).toContainText('Остаток не подтверждён'); expect(refundIssues(mock.state.requests)).toHaveLength(0);
});

test('a stale state conflict refreshes the version and requires preparing a new action', async ({ page }) => {
  const mock = await financialBackend(page); mock.paid(); mock.finance.conflictOnce = true; await open(page); await issue(page, '10');
  await expect(section(page).getByRole('alert')).toContainText('billing_state_conflict'); await expect(section(page).getByRole('button', { name: 'Повторить прежнее финансовое действие', exact: true })).not.toBeVisible();
  await issue(page, '10'); await expect(refunds(page)).toContainText('сумма зарезервирована'); const requests = refundIssues(mock.state.requests); expect(requests[0].key).not.toBe(requests[1].key); expect(requests[1].body.expected_version).toBe(4);
});

test('historical-period hold leaves a separately paid current period and its usage unchanged', async ({ page }) => {
  const mock = await financialBackend(page); const old = mock.paid(); const current = mock.paid(); mock.finance.blocks.push({ id: uuid('a', 1), invoice_id: old.invoice_id, kind: 'dispute', refund_fact_id: null, dispute_fact_id: uuid('5', 1), occurred_at: CREATED, synthetic: true });
  const version = mock.state.subscription.control_version; await page.goto(`/?workspace=${WORKSPACE}&view=billing`); await expect(section(page)).toContainText('Независимо оплаченный новый период не изменяется');
  expect(mock.state.subscription.current_period.id).toBe(current.invoice.target_period_id); expect(mock.state.subscription.control_version).toBe(version); expect(mock.state.subscription.current_period.committed).toBe(13);
});

test('an old workspace balance response cannot restore evidence or issue a command in the new workspace', async ({ page }) => {
  const mock = await financialBackend(page); const first = mock.paid(), second = mock.paid(SECOND); mock.finance.holdFinancial = true;
  await page.goto(`/?workspace=${WORKSPACE}&view=billing`); await expect.poll(() => mock.finance.heldFinancial.length).toBeGreaterThan(0); mock.finance.holdFinancial = false;
  await page.getByRole('button', { name: 'Управление доступом', exact: true }).click();
  await page.getByRole('combobox', { name: 'Выбрать пространство', exact: true }).selectOption(SECOND);
  await page.getByRole('button', { name: 'Открыть подписку', exact: false }).click(); await expect(balance(page)).toContainText(second.id);
  for (const held of mock.finance.heldFinancial) await held.route.fulfill({ json: held.body }).catch(() => undefined);
  await expect(balance(page)).not.toContainText(first.id); expect(refundIssues(mock.state.requests)).toHaveLength(0);
});

test('RU and narrow EN show the same reserve policy and financial confirmation without overflow', async ({ page }) => {
  const mock = await financialBackend(page); mock.paid(); await open(page); await page.getByRole('button', { name: 'EN', exact: true }).click(); await page.setViewportSize({ width: 390, height: 844 });
  const english = page.getByRole('region', { name: 'Refunds and disputes', exact: true }); await expect(english).toContainText('An unknown outcome keeps the reservation');
  await english.getByRole('textbox', { name: 'Refund amount', exact: true }).fill('1.01'); await english.getByRole('button', { name: 'Prepare test refund', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Confirm financial action', exact: true })).toContainText('Local simulation only'); expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.getByRole('dialog').getByRole('button', { name: 'Back', exact: true }).click(); expect(refundIssues(mock.state.requests)).toHaveLength(0);
});

test('turning fake effects off retains paid invoice and financial history without any POST controls', async ({ page }) => {
  const mock = await financialBackend(page); const payment = mock.paid(); mock.state.catalogResponse = { ...catalog, payment_available: false };
  await page.goto(`/?workspace=${WORKSPACE}&view=billing`); await expect(page.getByRole('region', { name: 'История счетов и оплаты', exact: true })).toContainText(payment.invoice.id);
  await expect(balance(page)).toContainText('100,01'); await expect(section(page)).toContainText('Реальные деньги не возвращаются');
  await expect(page.getByRole('button', { name: 'Создать тестовый счёт', exact: true })).toHaveCount(0); await expect(section(page).getByRole('button', { name: 'Подготовить тестовый возврат', exact: true })).toHaveCount(0);
  await expect(section(page).getByRole('button', { name: 'Подготовить тестовый спор', exact: true })).toHaveCount(0); expect(mock.state.requests.filter(item => item.method === 'POST')).toHaveLength(0);
});

test('a lost reconciliation preserves its empty body and stable key until an explicit replay', async ({ page }) => {
  const mock = await financialBackend(page); mock.paid(); await open(page); await issue(page, '10'); mock.finance.loseReconcileOnce = true;
  await refunds(page).getByRole('button', { name: 'Сверить возврат', exact: true }).click(); await expect(section(page).getByRole('button', { name: 'Повторить прежнее финансовое действие', exact: true })).toBeVisible();
  const original = mock.state.requests.find(item => item.path.includes('/refunds/') && item.path.endsWith('/reconcile'))!;
  await section(page).getByRole('button', { name: 'Повторить прежнее финансовое действие', exact: true }).click(); await expect(section(page).getByRole('button', { name: 'Повторить прежнее финансовое действие', exact: true })).not.toBeVisible();
  const requests = mock.state.requests.filter(item => item.path === original.path && item.method === 'POST'); expect(requests).toHaveLength(2); expect(requests[1].key).toBe(original.key); expect(requests[1].body).toEqual({}); expect(mock.finance.confirmations).toBe(0);
});

test('a lost dispute issuance replays its frozen command without opening a second dispute', async ({ page }) => {
  const mock = await financialBackend(page); const payment = mock.paid(); mock.finance.loseOpenOnce = true; await open(page);
  await balance(page).getByRole('button', { name: 'Подготовить тестовый спор', exact: true }).click(); await confirmation(page).getByRole('button', { name: 'Подтвердить тестовое действие', exact: true }).click();
  await expect(section(page).getByRole('button', { name: 'Повторить прежнее финансовое действие', exact: true })).toBeVisible(); await expect(disputes(page)).toContainText('Спор открыт');
  const original = mock.state.requests.find(item => item.path === `/v1/billing/checkouts/${payment.id}/dispute` && item.method === 'POST')!;
  await section(page).getByRole('button', { name: 'Повторить прежнее финансовое действие', exact: true }).click(); await expect(section(page).getByRole('button', { name: 'Повторить прежнее финансовое действие', exact: true })).not.toBeVisible();
  const repeated = mock.state.requests.filter(item => item.path === original.path && item.method === 'POST')[1]; expect(repeated.key).toBe(original.key); expect(repeated.body).toEqual(original.body); expect(mock.finance.disputes.size).toBe(1); expect(mock.finance.blocks).toHaveLength(1);
});

for (const denial of [401, 403]) test(`financial ${denial} clears retained billing data and frozen commands`, async ({ page }) => {
  const mock = await financialBackend(page); mock.paid(); await open(page); await issue(page, '10'); await expect(refunds(page)).toContainText('сумма зарезервирована');
  mock.finance.denyNext = denial; await section(page).getByRole('button', { name: 'Обновить финансовые данные', exact: true }).click();
  await expect(section(page)).toHaveCount(0); await expect(page.getByRole('region', { name: 'Статус checkout', exact: true })).toHaveCount(0); expect(refundIssues(mock.state.requests)).toHaveLength(1);
});

test('a terminal refund cannot regress or change its immutable amount through a later GET', async ({ page }) => {
  const mock = await financialBackend(page); mock.paid(); await open(page); await issue(page, '10'); await confirmRefund(page); await expect(refunds(page)).toContainText('Возврат подтверждён');
  const refund = [...mock.finance.refunds.values()][0]; refund.state = 'pending'; refund.amount_minor = 999;
  await section(page).getByRole('button', { name: 'Обновить финансовые данные', exact: true }).click(); await expect(section(page).getByRole('alert')).toContainText('response_unconfirmed');
  await expect(refunds(page).getByRole('button', { name: 'Подтвердить тестовый возврат', exact: true })).toHaveCount(0); expect(mock.finance.confirmations).toBe(1);
});
