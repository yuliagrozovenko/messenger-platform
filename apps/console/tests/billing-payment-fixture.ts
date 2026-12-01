import type { Page, Route } from '@playwright/test';

export const WORKSPACE = '11111111-1111-4111-8111-111111111111';
export const SECOND = '22222222-2222-4222-8222-222222222222';
export const SESSION = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
export const SUBSCRIPTION = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc';
export const SECOND_SUBSCRIPTION = 'cccccccc-cccc-4ccc-8ccc-cccccccccccd';
export const PLAN = 'dddddddd-dddd-4ddd-8ddd-dddddddddddd';
export const TEAM_PLAN = 'dddddddd-dddd-4ddd-8ddd-ddddddddddde';
export const RUB_PRICE = 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee1';
export const USD_PRICE = 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee2';
export const TEAM_RUB_PRICE = 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee3';
export const TEAM_USD_PRICE = 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee4';
export const PERIOD = 'ffffffff-ffff-4fff-8fff-fffffffffff1';
export const OTHER_INVOICE = '99999999-9999-4999-8999-999999999999';
export const CSRF = 'synthetic-payment-csrf';
export const CREATED = '2026-10-11T00:00:00Z';
export type RecordedRequest = { path: string; search: string; method: string; body: Record<string, unknown>; key?: string; headers: Record<string, string> };
export type Choice = { expected_version: number; price_version_id: string; account_slots: number; operator_seats: number; mode: 'purchase' | 'renewal' };

export function subscription(id = SUBSCRIPTION) {
  return { id, state: 'trialing', plan_version_id: PLAN, billing_mode: 'fake', synthetic: true, control_version: 1,
    cancel_at_period_end: false,
    current_period: { id: PERIOD, kind: 'trial', begins_at: CREATED, ends_at: '2026-10-18T00:00:00Z', send_limit: 500, reserved: 7, committed: 13 },
    entitlements: { account_slots: 2, operator_seats: 3, storage_bytes: 1073741824 },
    allocations: { accounts: { reserved: 0, allocated: 1, available: 1 }, seats: { reserved: 0, allocated: 1, available: 2 } },
    allowed_actions: ['cancel_at_period_end', 'checkout'] };
}
export const catalog = { billing_mode: 'fake', payment_available: true, items: [
  { id: PLAN, code: 'demo_starter', version: 1, name: 'Demo Starter', trial_days: 7, period_days: 30, included_account_slots: 2, included_operator_seats: 3, send_limit: 500, storage_bytes_limit: 1073741824, synthetic: true,
    prices: [
      { price_version_id: RUB_PRICE, currency: 'RUB', precision: 2, base_amount_minor: 10001, extra_slot_amount_minor: 2501, extra_seat_amount_minor: 1001, effective_from: CREATED },
      { price_version_id: USD_PRICE, currency: 'USD', precision: 2, base_amount_minor: 4001, extra_slot_amount_minor: 501, extra_seat_amount_minor: 201, effective_from: CREATED },
    ] },
  { id: TEAM_PLAN, code: 'demo_team', version: 1, name: 'Demo Team', trial_days: 7, period_days: 30, included_account_slots: 4, included_operator_seats: 6, send_limit: 2000, storage_bytes_limit: 2147483648, synthetic: true,
    prices: [
      { price_version_id: TEAM_RUB_PRICE, currency: 'RUB', precision: 2, base_amount_minor: 30001, extra_slot_amount_minor: 2501, extra_seat_amount_minor: 1001, effective_from: CREATED },
      { price_version_id: TEAM_USD_PRICE, currency: 'USD', precision: 2, base_amount_minor: 4001, extra_slot_amount_minor: 501, extra_seat_amount_minor: 201, effective_from: CREATED },
    ] },
] };

export function invoice(choice: Choice, current: ReturnType<typeof subscription>, index = 1) {
  const plan = catalog.items.find(item => item.prices.some(price => price.price_version_id === choice.price_version_id))!;
  const price = plan.prices.find(item => item.price_version_id === choice.price_version_id)!;
  const extraSlots = choice.account_slots - plan.included_account_slots, extraSeats = choice.operator_seats - plan.included_operator_seats;
  const targetBegins = choice.mode === 'renewal' ? current.current_period.ends_at : CREATED;
  return { id: `77777777-7777-4777-8777-${String(index).padStart(12, '0')}`, subscription_id: current.id,
    predecessor_period_id: current.current_period.id, target_period_id: `88888888-8888-4888-8888-${String(index).padStart(12, '0')}`,
    plan_version_id: plan.id, price_version_id: price.price_version_id, kind: choice.mode, currency: price.currency, precision: 2,
    amount_minor: price.base_amount_minor + extraSlots * price.extra_slot_amount_minor + extraSeats * price.extra_seat_amount_minor,
    account_slots: choice.account_slots, operator_seats: choice.operator_seats, send_limit: plan.send_limit, storage_bytes: plan.storage_bytes_limit,
    price_snapshot: { price_version_id: price.price_version_id, plan_version_id: plan.id, base_amount_minor: price.base_amount_minor,
      extra_slot_amount_minor: price.extra_slot_amount_minor, extra_seat_amount_minor: price.extra_seat_amount_minor,
      extra_slots: extraSlots, extra_seats: extraSeats, included_account_slots: plan.included_account_slots,
      included_operator_seats: plan.included_operator_seats, currency: price.currency, precision: 2 },
    target_begins_at: targetBegins, target_ends_at: new Date(Date.parse(targetBegins) + plan.period_days * 86_400_000).toISOString(),
    expires_at: '2026-10-11T00:30:00Z', created_at: CREATED, synthetic: true };
}
export type Invoice = ReturnType<typeof invoice>;
export type Checkout = { id: string; invoice_id: string; state: string; payment_status: string; provider: string; synthetic: boolean; provider_object_id: string | null; error_code: string | null; created_at: string; invoice: Invoice };
export type IssueReceipt = { id: string; invoice_id: string; control_version: number; provider: string; synthetic: boolean };
export const defaultChoice = (): Choice => ({ expected_version: 1, price_version_id: RUB_PRICE, account_slots: 2, operator_seats: 3, mode: 'purchase' });

export async function backend(page: Page, role = 'owner') {
  const state = { role, requests: [] as RecordedRequest[], subscription: subscription(), second: subscription(SECOND_SUBSCRIPTION),
    invoices: new Map<string, Invoice>(), checkouts: new Map<string, Checkout>(), scopes: new Map<string, string>(),
    issueKeys: new Map<string, { body: Choice; response: IssueReceipt }>(), providerTruth: new Map<string, string>(),
    reconcileKeys: new Map<string, string>(), issues: 0, confirmations: 0, applications: 0, reconciliations: 0,
    loseIssueOnce: false, malformedIssueOnce: false, wrongReceiptInvoiceOnce: false, loseConfirmationOnce: false, deferProjection: false,
    loseReconcileOnce: false, detailInvoiceOverride: undefined as Invoice | undefined, detailOnlyInvoiceOverride: undefined as Invoice | undefined,
    detailOnlyCheckoutOverride: undefined as Checkout | undefined,
    catalogResponse: undefined as unknown, subscriptionResponse: undefined as unknown,
    invoiceListResponse: undefined as unknown, checkoutListResponse: undefined as unknown,
    holdInvoiceList: false, holdIssue: false, holdSubscription: false, conflictIssueOnce: false, heldLists: [] as Route[], heldIssues: [] as Route[], heldSubscriptions: [] as Route[], invoiceReads: 0 };
  const me = { id: 'abababab-abab-4bab-8bab-abababababab', email: 'synthetic-payments@example.com', csrf_token: CSRF, session_id: SESSION,
    mfa_verified: true, mfa_enrolled: true, authentication_method: 'totp', expires_at: '2030-10-11T00:00:00Z', authenticated_at: CREATED };
  function project(checkout: Checkout, current: ReturnType<typeof subscription>) {
    const truth = state.providerTruth.get(checkout.id);
    if (truth === 'failed') { checkout.state = 'failed'; checkout.error_code = 'payment_failed'; return; }
    if (truth !== 'succeeded') return;
    checkout.payment_status = 'paid';
    if (current.cancel_at_period_end) { checkout.state = 'paid_unapplied'; checkout.error_code = 'subscription_canceled'; return; }
    if (checkout.invoice.kind === 'renewal') { checkout.state = 'awaiting_period'; checkout.error_code = null; return; }
    if (checkout.state === 'applied') return;
    const frozen = checkout.invoice;
    checkout.state = 'applied'; checkout.error_code = null; state.applications += 1;
    current.state = 'active'; current.control_version += 1; current.plan_version_id = frozen.plan_version_id;
    current.current_period = { id: frozen.target_period_id, kind: 'subscription', begins_at: frozen.target_begins_at, ends_at: frozen.target_ends_at, send_limit: frozen.send_limit, reserved: 0, committed: 0 };
    current.entitlements = { account_slots: frozen.account_slots, operator_seats: frozen.operator_seats, storage_bytes: frozen.storage_bytes };
    current.allocations.accounts.available = frozen.account_slots - current.allocations.accounts.allocated - current.allocations.accounts.reserved;
    current.allocations.seats.available = frozen.operator_seats - current.allocations.seats.allocated - current.allocations.seats.reserved;
  }
  function issue(choice = defaultChoice(), workspace = WORKSPACE) {
    const current = workspace === SECOND ? state.second : state.subscription;
    const frozen = invoice(choice, current, ++state.issues);
    const identifier = `66666666-6666-4666-8666-${String(state.issues).padStart(12, '0')}`;
    const checkout: Checkout = { id: identifier, invoice_id: frozen.id, state: 'pending', payment_status: 'unpaid', provider: 'fake', synthetic: true,
      provider_object_id: `55555555-5555-4555-8555-${String(state.issues).padStart(12, '0')}`, error_code: null, created_at: CREATED, invoice: frozen };
    state.invoices.set(frozen.id, frozen); state.checkouts.set(identifier, checkout); state.scopes.set(identifier, workspace); state.scopes.set(frozen.id, workspace);
    state.providerTruth.set(identifier, 'pending'); current.control_version += 1; current.cancel_at_period_end = false;
    return { checkout, response: { id: identifier, invoice_id: frozen.id, control_version: current.control_version, provider: 'fake', synthetic: true } };
  }
  const scoped = <T extends { id: string }>(values: Map<string, T>, workspace: string) => [...values.values()].filter(value => state.scopes.get(value.id) === workspace);
  const view = (value: Checkout): Checkout => ({ ...value, invoice: state.detailInvoiceOverride ?? value.invoice });
  await page.route('**/v1/**', async route => {
    const req = route.request(), url = new URL(req.url()), path = url.pathname, method = req.method();
    const request: RecordedRequest = { path, search: url.search, method, body: req.postDataJSON() ?? {}, key: req.headers()['idempotency-key'], headers: req.headers() };
    state.requests.push(request);
    const workspace = request.headers['x-workspace-id'] ?? WORKSPACE;
    const current = workspace === SECOND ? state.second : state.subscription;
    current.allowed_actions = state.role === 'owner' ? [...(!current.cancel_at_period_end && !['suspended', 'canceled'].includes(current.state) ? ['cancel_at_period_end'] : []), 'checkout'] : [];
    if (path === '/v1/auth/session' || path === '/v1/auth/me') return route.fulfill({ json: me });
    if (path === '/v1/workspaces') return route.fulfill({ json: { items: [WORKSPACE, SECOND].map((id, index) => ({ id, name: index ? 'Second workspace' : 'Payments workspace', region: 'local', role: state.role })) } });
    if (path === '/v1/auth/sessions') return route.fulfill({ json: { items: [{ id: SESSION, expires_at: me.expires_at, created_at: CREATED, last_seen_at: CREATED }] } });
    if (path === '/v1/accounts' || ['/v1/api-keys', '/v1/invitations', '/v1/webhook-endpoints', '/v1/webhook-deliveries', '/v1/messages'].includes(path)) return route.fulfill({ json: { items: [] } });
    if (path === '/v1/usage') return route.fulfill({ json: { synthetic: true } });
    if (path === '/v1/billing/catalog') return route.fulfill({ json: state.catalogResponse ?? catalog });
    if (path === '/v1/billing/subscription') {
      if (state.holdSubscription) { state.heldSubscriptions.push(route); return; }
      return route.fulfill({ json: state.subscriptionResponse ?? current });
    }
    if (path === '/v1/billing/invoices' && method === 'GET') {
      state.invoiceReads += 1;
      if (state.holdInvoiceList) { state.heldLists.push(route); return; }
      return route.fulfill({ json: state.invoiceListResponse ?? { items: scoped(state.invoices, workspace), synthetic: true } });
    }
    if (path === '/v1/billing/checkouts' && method === 'GET') return route.fulfill({ json: state.checkoutListResponse ?? { items: scoped(state.checkouts, workspace).map(view), synthetic: true } });
    if (method === 'GET' && ['/v1/billing/refunds', '/v1/billing/disputes', '/v1/billing/financial-blocks'].includes(path)) return route.fulfill({ json: { items: [], synthetic: true } });
    const financialId = /^\/v1\/billing\/checkouts\/([^/]+)\/financial$/.exec(path)?.[1];
    if (financialId && method === 'GET') {
      const value = state.checkouts.get(financialId);
      if (!value || state.scopes.get(financialId) !== workspace) return route.fulfill({ status: 404, json: { error: { code: 'not_found' } } });
      const amount = value.payment_status === 'paid' ? value.invoice.amount_minor : 0;
      return route.fulfill({ json: { payment_attempt_id: value.id, invoice_id: value.invoice_id, currency: value.invoice.currency,
        balance: { paid_minor: amount, refunded_minor: 0, reserved_minor: 0, available_minor: amount }, refund_blocked: false,
        dispute: null, blocks: [], provider: 'fake', synthetic: true } });
    }
    const invoiceId = /^\/v1\/billing\/invoices\/([^/]+)$/.exec(path)?.[1];
    if (invoiceId && method === 'GET') {
      if (invoiceId === OTHER_INVOICE && state.invoices.size) return route.fulfill({ json: { ...[...state.invoices.values()][0], id: OTHER_INVOICE } });
      const value = state.invoices.get(invoiceId);
      return value && state.scopes.get(invoiceId) === workspace ? route.fulfill({ json: state.detailOnlyInvoiceOverride ?? state.detailInvoiceOverride ?? value }) : route.fulfill({ status: 404, json: { error: { code: 'not_found' } } });
    }
    const checkoutMatch = /^\/v1\/billing\/checkouts\/([^/]+)(?:\/(simulate|reconcile))?$/.exec(path);
    if (checkoutMatch) {
      const [, id, action] = checkoutMatch, checkout = state.checkouts.get(id);
      if (!checkout || state.scopes.get(id) !== workspace) return route.fulfill({ status: 404, json: { error: { code: 'not_found' } } });
      if (method === 'GET' && !action) return route.fulfill({ json: state.detailOnlyCheckoutOverride ?? { ...view(checkout), invoice: state.detailOnlyInvoiceOverride ?? view(checkout).invoice } });
      if (state.role !== 'owner') return route.fulfill({ status: 403, json: { error: { code: 'permission_denied' } } });
      if (method === 'POST' && action === 'simulate') {
        state.confirmations += 1; state.providerTruth.set(id, String(request.body.outcome));
        if (!state.deferProjection) project(checkout, current);
        if (state.loseConfirmationOnce) { state.loseConfirmationOnce = false; return route.abort('failed'); }
        return route.fulfill({ json: view(checkout) });
      }
      if (method === 'POST' && action === 'reconcile') {
        if (!state.reconcileKeys.has(request.key!)) { state.reconcileKeys.set(request.key!, id); state.reconciliations += 1; }
        project(checkout, current);
        if (state.loseReconcileOnce) { state.loseReconcileOnce = false; return route.abort('failed'); }
        return route.fulfill({ json: view(checkout) });
      }
    }
    if (path === '/v1/billing/checkouts' && method === 'POST') {
      if (state.holdIssue) { state.heldIssues.push(route); return; }
      if (state.role !== 'owner') return route.fulfill({ status: 403, json: { error: { code: 'permission_denied' } } });
      if (state.conflictIssueOnce) { state.conflictIssueOnce = false; current.control_version += 1; return route.fulfill({ status: 409, json: { error: { code: 'billing_state_conflict' }, subscription: current } }); }
      const previous = state.issueKeys.get(request.key!);
      if (previous) {
        if (JSON.stringify(previous.body) !== JSON.stringify(request.body)) return route.fulfill({ status: 409, json: { error: { code: 'idempotency_conflict' } } });
        return route.fulfill({ status: 201, json: previous.response });
      }
      if (request.body.expected_version !== current.control_version) return route.fulfill({ status: 409, json: { error: { code: 'billing_state_conflict' }, subscription: current } });
      const result = issue(request.body as Choice, workspace);
      state.issueKeys.set(request.key!, { body: structuredClone(request.body as Choice), response: result.response });
      if (state.loseIssueOnce) { state.loseIssueOnce = false; return route.abort('failed'); }
      if (state.malformedIssueOnce) { state.malformedIssueOnce = false; return route.fulfill({ status: 201, body: '{' }); }
      if (state.wrongReceiptInvoiceOnce) { state.wrongReceiptInvoiceOnce = false; return route.fulfill({ status: 201, json: { ...result.response, invoice_id: OTHER_INVOICE } }); }
      return route.fulfill({ status: 201, json: result.response });
    }
    if (path === '/v1/billing/subscription/cancel' && method === 'POST') {
      current.cancel_at_period_end = true; current.control_version += 1; current.allowed_actions = ['checkout'];
      return route.fulfill({ json: current });
    }
    return route.fulfill({ status: 404, json: { error: { code: 'undefined_mock_route' } } });
  });
  return { state, seed: issue };
}
