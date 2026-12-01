import { useEffect, useRef, useState } from 'react';
import BillingRefunds from './BillingRefunds';

type Price = { price_version_id?: string; currency: string; precision: number; base_amount_minor: number; extra_slot_amount_minor: number; extra_seat_amount_minor: number; effective_from: string };
type Plan = { id: string; name: string; included_account_slots: number; included_operator_seats: number; send_limit: number; storage_bytes_limit: number; prices: Price[] };
type Subscription = { id: string; control_version: number; cancel_at_period_end: boolean; current_period: { id: string; kind: string; ends_at: string }; allowed_actions: string[] };
type Props = {
  lang: 'ru' | 'en'; workspace: string; csrf: string; sessionId: string; plans: Plan[]; subscription: Subscription;
  busy: boolean; mutationsBlocked: boolean; newActionsBlocked: boolean; fakeEnabled: boolean;
  request: (path: string, init?: RequestInit) => Promise<unknown>;
  beginMutation: () => (() => void) | null; onPendingChange: (pending: boolean) => void;
};
type Snapshot = { price_version_id: string; plan_version_id: string; currency: string; precision: 2; base_amount_minor: number; extra_slot_amount_minor: number; extra_seat_amount_minor: number; included_account_slots: number; included_operator_seats: number; extra_slots: number; extra_seats: number };
type Invoice = { id: string; subscription_id: string; predecessor_period_id: string; target_period_id: string; kind: 'purchase' | 'renewal'; plan_version_id: string; price_version_id: string; currency: string; precision: 2; amount_minor: number; account_slots: number; operator_seats: number; send_limit: number; storage_bytes: number; price_snapshot: Snapshot; target_begins_at: string; target_ends_at: string; expires_at: string; created_at: string; synthetic: true };
type Checkout = { id: string; invoice_id: string; state: string; payment_status: 'unpaid' | 'paid'; provider_object_id: string | null; error_code: string | null; created_at: string; provider: 'fake'; synthetic: true; invoice: Invoice };
type Body = { expected_version: number; price_version_id: string; account_slots: number; operator_seats: number; mode: 'purchase' | 'renewal' };
type Issue = { kind: 'checkout'; key: string; body: Body; subscriptionId: string; periodId: string; planId: string; currency: string; amount: number; sendLimit: number; storageBytes: number };
type Simulate = { kind: 'simulate'; id: string; invoice: Invoice; body: { outcome: 'succeeded' | 'failed' }; reconcileKey?: string };
type Reconcile = { kind: 'reconcile'; id: string; invoice: Invoice; key: string; body: Record<string, never> };
type Pending = Issue | Simulate | Reconcile;
type Selection = { kind: 'checkout' | 'invoice'; id: string };
type Scope = { epoch: number; context: string };
class Replaced extends Error {}
class Unconfirmed extends Error { readonly status = 200; readonly code = 'response_unconfirmed'; constructor() { super('200 · response_unconfirmed'); } }
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const checkoutStates = new Set(['created', 'pending', 'unknown', 'applied', 'awaiting_period', 'awaiting_capacity', 'paid_unapplied', 'failed']);
const paidStates = new Set(['applied', 'awaiting_period', 'awaiting_capacity', 'paid_unapplied']);
const errorCodes = new Set(['checkout_superseded', 'subscription_canceled', 'checkout_expired', 'checkout_predecessor_changed', 'billing_target_capacity', 'billing_financial_block', 'financial_evidence_pending', 'payment_provider_unknown', 'payment_failed']);
const snapshotKeys = new Set(['price_version_id', 'plan_version_id', 'currency', 'precision', 'base_amount_minor', 'extra_slot_amount_minor', 'extra_seat_amount_minor', 'included_account_slots', 'included_operator_seats', 'extra_slots', 'extra_seats']);
const record = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === 'object' && !Array.isArray(value);
const integer = (value: unknown, min = 0, max = Number.MAX_SAFE_INTEGER): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value >= min && value <= max;
const identifier = (value: unknown): value is string => typeof value === 'string' && UUID.test(value);
function utcDate(value: unknown): value is string {
  if (typeof value !== 'string') return false;
  const parts = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,6})?(?:Z|\+00:00)$/.exec(value);
  if (!parts) return false;
  const date = new Date(value);
  return Number.isFinite(date.getTime()) && [date.getUTCFullYear(), date.getUTCMonth() + 1, date.getUTCDate(), date.getUTCHours(), date.getUTCMinutes(), date.getUTCSeconds()]
    .every((part, index) => part === Number(parts[index + 1]));
}
function invoiceView(value: unknown, subscriptionId: string): Invoice {
  if (!record(value) || !identifier(value.id) || value.subscription_id !== subscriptionId || !identifier(value.predecessor_period_id)
      || !identifier(value.target_period_id) || !identifier(value.plan_version_id) || !identifier(value.price_version_id)
      || !['purchase', 'renewal'].includes(typeof value.kind === 'string' ? value.kind : '')
      || !['RUB', 'USD'].includes(typeof value.currency === 'string' ? value.currency : '') || value.precision !== 2 || value.synthetic !== true
      || !integer(value.amount_minor, 0, 10**12) || !integer(value.account_slots, 1, 1000) || !integer(value.operator_seats, 1, 1000)
      || !integer(value.send_limit, 0, 2**31 - 1) || !integer(value.storage_bytes)
      || !utcDate(value.target_begins_at) || !utcDate(value.target_ends_at) || !utcDate(value.expires_at) || !utcDate(value.created_at)
      || Date.parse(value.target_ends_at) <= Date.parse(value.target_begins_at)
      || Date.parse(value.target_ends_at) - Date.parse(value.target_begins_at) > 366 * 86_400_000
      || Date.parse(value.expires_at) <= Date.parse(value.created_at) || !record(value.price_snapshot)) throw new Unconfirmed();
  const snapshot = value.price_snapshot;
  if (Object.keys(snapshot).some(key => !snapshotKeys.has(key)) || snapshot.price_version_id !== value.price_version_id || snapshot.plan_version_id !== value.plan_version_id
      || snapshot.currency !== value.currency || snapshot.precision !== 2 || !integer(snapshot.base_amount_minor, 0, 10**12)
      || !integer(snapshot.extra_slot_amount_minor, 0, 10**12) || !integer(snapshot.extra_seat_amount_minor, 0, 10**12)
      || !integer(snapshot.included_account_slots, 1, 1000) || !integer(snapshot.included_operator_seats, 1, 1000)
      || !integer(snapshot.extra_slots, 0, 999) || !integer(snapshot.extra_seats, 0, 999)
      || snapshot.included_account_slots + snapshot.extra_slots !== value.account_slots
      || snapshot.included_operator_seats + snapshot.extra_seats !== value.operator_seats
      || snapshot.base_amount_minor + snapshot.extra_slots * snapshot.extra_slot_amount_minor + snapshot.extra_seats * snapshot.extra_seat_amount_minor !== value.amount_minor) throw new Unconfirmed();
  return value as unknown as Invoice;
}
function checkoutView(value: unknown, subscriptionId: string, expectedId?: string): Checkout {
  if (!record(value) || !identifier(value.id) || (expectedId && value.id !== expectedId) || !identifier(value.invoice_id)
      || value.provider !== 'fake' || value.synthetic !== true || typeof value.state !== 'string' || !checkoutStates.has(value.state)
      || !['unpaid', 'paid'].includes(typeof value.payment_status === 'string' ? value.payment_status : '')
      || (value.provider_object_id !== null && !identifier(value.provider_object_id))
      || (value.error_code !== null && (typeof value.error_code !== 'string' || !errorCodes.has(value.error_code)))
      || !utcDate(value.created_at)) throw new Unconfirmed();
  const invoice = invoiceView(value.invoice, subscriptionId);
  if (invoice.id !== value.invoice_id || (paidStates.has(value.state) && value.payment_status !== 'paid')
      || (value.state === 'failed' && value.payment_status !== 'unpaid')) throw new Unconfirmed();
  return { ...value, invoice } as unknown as Checkout;
}
function listView<T>(value: unknown, parse: (item: unknown) => T, id: (item: T) => string): T[] {
  if (!record(value) || value.synthetic !== true || !Array.isArray(value.items) || value.items.length > 100) throw new Unconfirmed();
  const items = value.items.map(parse);
  if (new Set(items.map(id)).size !== items.length) throw new Unconfirmed();
  return items;
}
function sameInvoice(left: Invoice, right: Invoice) {
  // An existing invoice is immutable; a matching ID alone is not financial proof.
  return ['id', 'subscription_id', 'predecessor_period_id', 'target_period_id', 'kind', 'plan_version_id', 'price_version_id', 'currency', 'precision', 'amount_minor', 'account_slots', 'operator_seats', 'send_limit', 'storage_bytes', 'target_begins_at', 'target_ends_at', 'expires_at', 'created_at']
    .every(key => left[key as keyof Invoice] === right[key as keyof Invoice])
    && Object.keys(left.price_snapshot).every(key => left.price_snapshot[key as keyof Snapshot] === right.price_snapshot[key as keyof Snapshot]);
}

export default function BillingPayments({ lang, workspace, csrf, sessionId, plans, subscription, busy, mutationsBlocked, newActionsBlocked, fakeEnabled, request, beginMutation, onPendingChange }: Props) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const [invoices, setInvoices] = useState<Invoice[]>([]), [checkouts, setCheckouts] = useState<Checkout[]>([]);
  const [detail, setDetail] = useState<Checkout | Invoice | null>(null), [selection, setSelection] = useState<Selection | null>(null);
  const [verified, setVerified] = useState(false), [loading, setLoading] = useState(false), [working, setWorking] = useState(false);
  const [pending, setPending] = useState<Pending | null>(null), [error, setError] = useState(''), [notice, setNotice] = useState('');
  const [financialPending, setFinancialPending] = useState(false);
  const financialPendingRef = useRef(false);
  const [planId, setPlanId] = useState(plans[0]?.id ?? ''), [currency, setCurrency] = useState(lang === 'ru' ? 'RUB' : 'USD');
  const [slots, setSlots] = useState(String(plans[0]?.included_account_slots ?? 1)), [seats, setSeats] = useState(String(plans[0]?.included_operator_seats ?? 1));
  const activePaidPeriod = subscription.current_period.kind === 'subscription' && Date.parse(subscription.current_period.ends_at) > Date.now();
  const [mode, setMode] = useState<'purchase' | 'renewal'>(activePaidPeriod ? 'renewal' : 'purchase');
  const context = JSON.stringify([workspace, csrf, sessionId, subscription.id]);
  const activeContext = useRef(context); activeContext.current = context;
  const services = useRef({ request, beginMutation, onPendingChange, busy, mutationsBlocked, newActionsBlocked, subscription, fakeEnabled }); services.current = { request, beginMutation, onPendingChange, busy, mutationsBlocked, newActionsBlocked, subscription, fakeEnabled };
  const epoch = useRef(0), mounted = useRef(true), version = useRef(0), workingRef = useRef(false);
  const pendingRef = useRef<Pending | null>(null), selectionRef = useRef<Selection | null>(null), detailRef = useRef<Checkout | Invoice | null>(null);
  const readController = useRef<AbortController | null>(null), reading = useRef<Promise<void> | null>(null);
  const knownInvoices = useRef(new Map<string, Invoice>());
  const knownCheckoutInvoices = useRef(new Map<string, Invoice>());
  const dataContext = useRef('');
  const capture = (): Scope => ({ epoch: epoch.current, context });
  const current = (scope: Scope) => mounted.current && scope.epoch === epoch.current && scope.context === activeContext.current;
  function assertCurrent(scope: Scope) { if (!current(scope)) throw new Replaced(); }
  function savePending(value: Pending | null) { pendingRef.current = value; setPending(value); services.current.onPendingChange(Boolean(value) || financialPendingRef.current); }
  function saveFinancialPending(value: boolean) { financialPendingRef.current = value; setFinancialPending(value); services.current.onPendingChange(value || Boolean(pendingRef.current)); }
  function saveDetail(value: Checkout | Invoice | null) { detailRef.current = value; setDetail(value); }
  function invalidateRead() { version.current += 1; readController.current?.abort('request_replaced'); readController.current = null; reading.current = null; setLoading(false); }
  async function api(path: string, scope: Scope, init: RequestInit = {}) { assertCurrent(scope); const value = await services.current.request(path, init); assertCurrent(scope); return value; }
  const statusMessage = (state: string) => ({ created: t('Счёт создан. Тестовая оплата ещё не подтверждена.', 'Invoice created. Test payment has not been confirmed.'), pending: t('Ожидает явного тестового подтверждения.', 'Awaiting explicit test confirmation.'), unknown: t('Ответ провайдера не подтверждён. Сверьте статус; активация не подтверждена.', 'Provider response is unconfirmed. Reconcile status; activation is unconfirmed.'), applied: t('Тестовая оплата применена к подписке.', 'Test payment was applied to the subscription.'), awaiting_period: t('Тестовая оплата сохранена. Новый период начнётся в указанное время.', 'Test payment is recorded. The new period starts at the specified time.'), awaiting_capacity: t('Тестовая оплата сохранена. Для применения освободите аккаунты или места команды и сверьте статус.', 'Test payment is recorded. Free accounts or team seats and reconcile status to apply it.'), paid_unapplied: t('Факт тестовой оплаты сохранён, но подписка не активирована.', 'Test payment is recorded, but the subscription was not activated.'), failed: t('Тестовая оплата отклонена. Подписка не активирована.', 'Test payment failed. The subscription was not activated.') }[state] ?? state);
  function confirmsOutcome(value: Checkout, attempt: Simulate) {
    return attempt.body.outcome === 'succeeded' ? value.payment_status === 'paid' : value.state === 'failed' && value.payment_status === 'unpaid';
  }
  function acceptCheckout(value: Checkout, attempt?: Simulate | Reconcile) {
    const previous = attempt?.invoice ?? (detailRef.current && 'invoice' in detailRef.current && detailRef.current.id === value.id ? detailRef.current.invoice : null);
    if (previous && !sameInvoice(previous, value.invoice)) throw new Unconfirmed();
    const known = knownInvoices.current.get(value.invoice_id);
    if (known && !sameInvoice(known, value.invoice)) throw new Unconfirmed();
    const binding = knownCheckoutInvoices.current.get(value.id);
    if (binding && !sameInvoice(binding, value.invoice)) throw new Unconfirmed();
    knownInvoices.current.set(value.invoice_id, value.invoice);
    if (knownInvoices.current.size > 200) knownInvoices.current.delete(knownInvoices.current.keys().next().value!);
    knownCheckoutInvoices.current.set(value.id, value.invoice);
    if (knownCheckoutInvoices.current.size > 200) knownCheckoutInvoices.current.delete(knownCheckoutInvoices.current.keys().next().value!);
    saveDetail(value); selectionRef.current = { kind: 'checkout', id: value.id }; setSelection(selectionRef.current);
    if (attempt?.kind === 'simulate' && confirmsOutcome(value, attempt)) savePending(null);
  }
  async function refresh(showLoading = false) {
    if (workingRef.current || services.current.busy) return;
    if (reading.current) { if (showLoading) setLoading(true); await reading.current; return; }
    const scope = capture(), stamp = ++version.current, selected = selectionRef.current;
    const controller = new AbortController(); readController.current = controller;
    if (showLoading) setLoading(true);
    const flight = (async () => {
      try {
        const paths = ['/v1/billing/invoices?limit=50', '/v1/billing/checkouts?limit=50'];
        if (selected) paths.push(`/v1/billing/${selected.kind === 'checkout' ? 'checkouts' : 'invoices'}/${selected.id}`);
        const results = await Promise.all(paths.map(path => api(path, scope, { signal: controller.signal })));
        assertCurrent(scope); if (stamp !== version.current) return;
        const nextInvoices = listView(results[0], item => invoiceView(item, subscription.id), item => item.id);
        const nextCheckouts = listView(results[1], item => checkoutView(item, subscription.id), item => item.id);
        const invoiceById = new Map(nextInvoices.map(item => [item.id, item]));
        const checkoutInvoiceById = new Map<string, Invoice>();
        for (const item of nextCheckouts) {
          const listed = invoiceById.get(item.invoice_id), binding = knownCheckoutInvoices.current.get(item.id);
          if ((listed && !sameInvoice(listed, item.invoice)) || (binding && !sameInvoice(binding, item.invoice))) throw new Unconfirmed();
          invoiceById.set(item.invoice_id, item.invoice); checkoutInvoiceById.set(item.id, item.invoice);
        }
        for (const item of invoiceById.values()) { const prior = knownInvoices.current.get(item.id); if (prior && !sameInvoice(prior, item)) throw new Unconfirmed(); }
        let nextDetail: Checkout | Invoice | null = null;
        if (selected) {
          nextDetail = selected.kind === 'checkout' ? checkoutView(results[2], subscription.id, selected.id) : invoiceView(results[2], subscription.id);
          if (nextDetail.id !== selected.id) throw new Unconfirmed();
          const selectedInvoice = 'invoice' in nextDetail ? nextDetail.invoice : nextDetail;
          const listedInvoice = invoiceById.get(selectedInvoice.id) ?? knownInvoices.current.get(selectedInvoice.id);
          if (listedInvoice && !sameInvoice(listedInvoice, selectedInvoice)) throw new Unconfirmed();
          if ('invoice' in nextDetail) {
            const binding = checkoutInvoiceById.get(nextDetail.id) ?? knownCheckoutInvoices.current.get(nextDetail.id);
            if (binding && !sameInvoice(binding, nextDetail.invoice)) throw new Unconfirmed();
            checkoutInvoiceById.set(nextDetail.id, nextDetail.invoice);
          }
          const prior = detailRef.current && detailRef.current.id === nextDetail.id ? detailRef.current : null;
          if (prior) {
            const priorInvoice = 'invoice' in prior ? prior.invoice : prior, nextInvoice = 'invoice' in nextDetail ? nextDetail.invoice : nextDetail;
            if (!sameInvoice(priorInvoice, nextInvoice)) throw new Unconfirmed();
          }
        } else if (nextCheckouts.length) {
          nextDetail = nextCheckouts[0]; selectionRef.current = { kind: 'checkout', id: nextDetail.id }; setSelection(selectionRef.current);
        }
        if (nextDetail) { const item = 'invoice' in nextDetail ? nextDetail.invoice : nextDetail; invoiceById.set(item.id, item); }
        for (const [id, item] of invoiceById) knownInvoices.current.set(id, item);
        for (const [id, item] of checkoutInvoiceById) knownCheckoutInvoices.current.set(id, item);
        for (const cache of [knownInvoices.current, knownCheckoutInvoices.current]) while (cache.size > 200) cache.delete(cache.keys().next().value!);
        dataContext.current = context; setInvoices(nextInvoices); setCheckouts(nextCheckouts); saveDetail(nextDetail); setVerified(true);
        const frozen = pendingRef.current;
        if (!frozen) setError('');
        if (frozen?.kind === 'simulate') {
          const value = nextCheckouts.find(item => item.id === frozen.id) ?? (nextDetail && 'invoice' in nextDetail && nextDetail.id === frozen.id ? nextDetail : undefined);
          if (value && sameInvoice(frozen.invoice, value.invoice) && confirmsOutcome(value, frozen)) {
            savePending(frozen.reconcileKey ? { kind: 'reconcile', id: frozen.id, invoice: frozen.invoice, key: frozen.reconcileKey, body: {} } : null);
            if (!frozen.reconcileKey) setError(''); setNotice(value.state);
          }
        }
      } catch (cause) {
        if (current(scope) && stamp === version.current && !(cause instanceof Replaced) && (cause as Error).message !== 'request_replaced') {
          setVerified(false); setInvoices([]); setCheckouts([]); saveDetail(null); setError((cause as Error).message.slice(0, 256));
        }
      } finally {
        if (stamp === version.current) { reading.current = null; readController.current = null; if (current(scope)) setLoading(false); }
      }
    })();
    reading.current = flight; await flight;
  }
  useEffect(() => {
    mounted.current = true; epoch.current += 1; invalidateRead(); dataContext.current = '';
    knownInvoices.current.clear(); knownCheckoutInvoices.current.clear(); setInvoices([]); setCheckouts([]); saveDetail(null); selectionRef.current = null; setSelection(null); setVerified(false); savePending(null); setError(''); setNotice(''); workingRef.current = false; setWorking(false);
    void refresh(true);
    let stopped = false, timer: number;
    const tick = async () => { if (stopped) return; await refresh(); if (!stopped) timer = window.setTimeout(tick, 5000); };
    timer = window.setTimeout(tick, 5000);
    return () => { stopped = true; clearTimeout(timer); mounted.current = false; epoch.current += 1; version.current += 1; readController.current?.abort('request_replaced'); reading.current = null; pendingRef.current = null; services.current.onPendingChange(false); };
  }, [workspace, csrf, sessionId, subscription.id]);
  useEffect(() => { if (!busy) void refresh(); }, [busy]);
  useEffect(() => {
    if (!plans.some(item => item.id === planId)) { const first = plans[0]; setPlanId(first?.id ?? ''); setSlots(String(first?.included_account_slots ?? 1)); setSeats(String(first?.included_operator_seats ?? 1)); }
  }, [plans, planId]);
  useEffect(() => { setMode(activePaidPeriod ? 'renewal' : 'purchase'); }, [activePaidPeriod]);
  const plan = plans.find(item => item.id === planId), price = plan?.prices.find(item => item.currency === currency) ?? plan?.prices[0];
  const canCheckout = fakeEnabled && subscription.allowed_actions.includes('checkout');
  const readable = dataContext.current === context;
  const visibleInvoices = readable ? invoices : [], visibleCheckouts = readable ? checkouts : [], visibleDetail = readable ? detail : null;
  const writeDisabled = busy || working || mutationsBlocked || newActionsBlocked || Boolean(pending) || financialPending || !verified;
  const number = (value: number) => new Intl.NumberFormat(lang === 'ru' ? 'ru-RU' : 'en-US').format(value);
  const date = (value: string) => new Date(value).toLocaleString(lang === 'ru' ? 'ru-RU' : 'en-US');
  const money = (value: { currency: string; precision: number }, amount: number) => new Intl.NumberFormat(lang === 'ru' ? 'ru-RU' : 'en-US', { style: 'currency', currency: value.currency, minimumFractionDigits: value.precision, maximumFractionDigits: value.precision }).format(amount / 10**value.precision);
  function cap(value: string, minimum: number) { return /^[1-9]\d{0,3}$/.test(value) && integer(Number(value), minimum, 1000) ? Number(value) : null; }
  const slotCount = plan ? cap(slots, plan.included_account_slots) : null, seatCount = plan ? cap(seats, plan.included_operator_seats) : null;
  const amount = plan && price && slotCount !== null && seatCount !== null ? price.base_amount_minor + (slotCount - plan.included_account_slots) * price.extra_slot_amount_minor + (seatCount - plan.included_operator_seats) * price.extra_seat_amount_minor : null;
  const validForm = amount !== null && integer(amount, 0, 10**12) && identifier(price?.price_version_id) && integer(subscription.control_version, 1, Number.MAX_SAFE_INTEGER - 1);
  async function mutate(attempt: Pending, reconcileSimulate = false) {
    if (workingRef.current || services.current.busy || services.current.mutationsBlocked || financialPendingRef.current || !services.current.fakeEnabled || !services.current.subscription.allowed_actions.includes('checkout')) return;
    const finish = services.current.beginMutation(); if (!finish) return;
    const scope = capture(); invalidateRead(); workingRef.current = true; setWorking(true); savePending(attempt); setError(''); setNotice('');
    try {
      if (attempt.kind === 'checkout') {
        const response = await api('/v1/billing/checkouts', scope, { method: 'POST', headers: { 'Idempotency-Key': attempt.key }, body: JSON.stringify(attempt.body) });
        if (!record(response) || !identifier(response.id) || !identifier(response.invoice_id) || response.provider !== 'fake' || response.synthetic !== true || !integer(response.control_version, 1) || response.control_version !== attempt.body.expected_version + 1) throw new Unconfirmed();
        const value = checkoutView(await api(`/v1/billing/checkouts/${response.id}`, scope), attempt.subscriptionId, response.id);
        const invoice = value.invoice;
        if (invoice.id !== response.invoice_id || invoice.subscription_id !== attempt.subscriptionId || invoice.predecessor_period_id !== attempt.periodId || invoice.plan_version_id !== attempt.planId || invoice.price_version_id !== attempt.body.price_version_id || invoice.kind !== attempt.body.mode || invoice.account_slots !== attempt.body.account_slots || invoice.operator_seats !== attempt.body.operator_seats || invoice.currency !== attempt.currency || invoice.amount_minor !== attempt.amount || invoice.send_limit !== attempt.sendLimit || invoice.storage_bytes !== attempt.storageBytes) throw new Unconfirmed();
        dataContext.current = context; acceptCheckout(value); savePending(null); setNotice('invoice_created');
      } else {
        const isReconcile = attempt.kind === 'reconcile' || reconcileSimulate;
        const key = attempt.kind === 'reconcile' ? attempt.key : attempt.reconcileKey;
        const value = checkoutView(await api(`/v1/billing/checkouts/${attempt.id}/${isReconcile ? 'reconcile' : 'simulate'}`, scope, {
          method: 'POST', ...(isReconcile ? { headers: { 'Idempotency-Key': key! } } : {}), body: JSON.stringify(isReconcile ? {} : attempt.body),
        }), subscription.id, attempt.id);
        if (!sameInvoice(attempt.invoice, value.invoice)) throw new Unconfirmed();
        dataContext.current = context; acceptCheckout(value, attempt);
        if (attempt.kind === 'reconcile') savePending(null);
        else if (!confirmsOutcome(value, attempt)) {
          if (reconcileSimulate) savePending({ ...attempt, reconcileKey: undefined });
          else throw new Unconfirmed();
        }
        setNotice(value.state);
      }
    } catch (cause) {
      if (!current(scope) || cause instanceof Replaced || (cause as Error).message === 'context_changed' || (cause as Error).message === 'request_replaced') return;
      const failure = cause as { status?: number; code?: string; message: string };
      if (failure.status && failure.status < 500 && failure.code !== 'response_unconfirmed' && !(attempt.kind === 'simulate' && reconcileSimulate)) savePending(null);
      setError(failure.message.slice(0, 256));
    } finally {
      if (current(scope)) { workingRef.current = false; setWorking(false); finish(); }
    }
  }
  function create() {
    if (writeDisabled || services.current.newActionsBlocked || !canCheckout || !validForm || !plan || !price || slotCount === null || seatCount === null || amount === null || !price.price_version_id || pendingRef.current) return;
    void mutate({ kind: 'checkout', key: crypto.randomUUID(), body: { expected_version: subscription.control_version, price_version_id: price.price_version_id, account_slots: slotCount, operator_seats: seatCount, mode }, subscriptionId: subscription.id, periodId: subscription.current_period.id, planId: plan.id, currency: price.currency, amount, sendLimit: plan.send_limit, storageBytes: plan.storage_bytes_limit });
  }
  function simulate(outcome: 'succeeded' | 'failed') {
    if (writeDisabled || services.current.newActionsBlocked || !visibleDetail || !('invoice' in visibleDetail) || visibleDetail.payment_status !== 'unpaid' || !['created', 'pending', 'unknown'].includes(visibleDetail.state)) return;
    void mutate({ kind: 'simulate', id: visibleDetail.id, invoice: visibleDetail.invoice, body: { outcome } });
  }
  function reconcile() {
    const frozen = pendingRef.current;
    if (frozen?.kind === 'simulate') { void mutate({ ...frozen, reconcileKey: frozen.reconcileKey ?? crypto.randomUUID() }, true); return; }
    if (frozen?.kind === 'reconcile') { void mutate(frozen); return; }
    if (frozen || writeDisabled || !visibleDetail || !('invoice' in visibleDetail)) return;
    void mutate({ kind: 'reconcile', id: visibleDetail.id, invoice: visibleDetail.invoice, key: crypto.randomUUID(), body: {} });
  }
  function select(value: Selection) { if (workingRef.current || busy) return; invalidateRead(); selectionRef.current = value; setSelection(value); saveDetail(null); void refresh(true); }
  function choosePlan(id: string) { const next = plans.find(item => item.id === id); setPlanId(id); setSlots(String(next?.included_account_slots ?? 1)); setSeats(String(next?.included_operator_seats ?? 1)); if (next && !next.prices.some(item => item.currency === currency)) setCurrency(next.prices[0]?.currency ?? ''); }
  const shownInvoice = visibleDetail && ('invoice' in visibleDetail ? visibleDetail.invoice : visibleDetail);
  return <section className="billing-payments" aria-label={fakeEnabled ? t('Тестовая оплата', 'Test payments') : t('История счетов и оплаты', 'Invoice and payment history')}>
    <div className="billing-payments-title"><div><h2>{fakeEnabled ? t('Тестовая оплата', 'Test payments') : t('История счетов и оплаты', 'Invoice and payment history')}</h2><p className="billing-note">{fakeEnabled ? t('Только fake-провайдер: реальные деньги не списываются. Тестовый счёт не является фискальным документом.', 'Fake provider only: no real money is charged. A test invoice is not a fiscal document.') : t('Сохранённая синтетическая история доступна. Новые тестовые счета и денежные действия отключены.', 'Retained synthetic history remains available. New test invoices and financial actions are disabled.')}</p></div><button className="secondary" disabled={busy || working || loading} onClick={() => void refresh(true)}>{t('Обновить счета', 'Refresh invoices')}</button></div>
    {canCheckout && <form className="panel billing-checkout-form" onSubmit={event => { event.preventDefault(); create(); }}>
      <h3>{t('Новый тестовый счёт', 'New test invoice')}</h3><div className="billing-checkout-fields">
        <label>{t('Тариф', 'Plan')}<select value={planId} disabled={writeDisabled} onChange={event => choosePlan(event.target.value)}>{plans.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <label>{t('Валюта', 'Currency')}<select value={price?.currency ?? ''} disabled={writeDisabled} onChange={event => setCurrency(event.target.value)}>{plan?.prices.map(item => <option key={item.price_version_id} value={item.currency}>{item.currency}</option>)}</select></label>
        <label>{t('Начало периода', 'Period start')}<select value={mode} disabled={writeDisabled} onChange={event => setMode(event.target.value as 'purchase' | 'renewal')}><option value="purchase" disabled={activePaidPeriod}>{t('Новый период сейчас', 'New period now')}</option><option value="renewal" disabled={!activePaidPeriod}>{t('После текущего периода', 'After the current period')}</option></select></label>
        <label>{t('Лимит аккаунтов', 'Account limit')}<input type="number" min={plan?.included_account_slots ?? 1} max={1000} step={1} value={slots} disabled={writeDisabled} onChange={event => setSlots(event.target.value)} /></label>
        <label>{t('Места команды', 'Team seats')}<input type="number" min={plan?.included_operator_seats ?? 1} max={1000} step={1} value={seats} disabled={writeDisabled} onChange={event => setSeats(event.target.value)} /></label>
      </div><p className="billing-note">{t('Минимум тарифа', 'Plan minimum')}: {number(plan?.included_account_slots ?? 0)} {t('аккаунтов', 'accounts')} · {number(plan?.included_operator_seats ?? 0)} {t('мест команды', 'team seats')}. {t('Только целые числа, не более 1000.', 'Whole numbers only, at most 1,000.')}</p>
      <p className="billing-note">{activePaidPeriod ? t('Изменение действующего оплаченного периода не поддерживается. Счёт создаётся на следующий период.', 'Changes to a current paid period are unsupported. This invoice is for the next period.') : t('Новый период начнётся после подтверждения тестовой оплаты по условиям счёта.', 'The new period is applied after test payment confirmation under the invoice terms.')}</p>
      {subscription.cancel_at_period_end && <p className="billing-note">{t('Создание нового checkout снимет запланированную отмену подписки.', 'Creating a new checkout clears the scheduled subscription cancellation.')}</p>}
      <div className="billing-checkout-total"><strong>{price && amount !== null && integer(amount, 0, 10**12) ? money(price, amount) : '—'}</strong><button type="submit" className="primary" disabled={writeDisabled || !validForm}>{t('Создать тестовый счёт', 'Create test invoice')}</button></div>
    </form>}
    <div className="billing-payment-lists"><section className="panel billing-financial-list" aria-label={t('Счета', 'Invoices')}><h3>{t('Счета', 'Invoices')}</h3><p className="billing-note">{t('Последние 50 тестовых счетов.', 'Latest 50 test invoices.')}</p>{visibleInvoices.map(item => <article key={item.id}><div><strong>{money(item, item.amount_minor)}</strong><small>{date(item.created_at)} · {item.kind}</small><code>{item.id}</code></div><button className="quiet" disabled={busy || working} onClick={() => select({ kind: 'invoice', id: item.id })}>{t('Открыть счёт', 'Open invoice')}</button></article>)}{!visibleInvoices.length && <p className="billing-note">{loading ? t('Загрузка…', 'Loading…') : t('Счета не найдены.', 'No invoices found.')}</p>}</section>
      <section className="panel billing-financial-list" aria-label="Checkout"><h3>Checkout</h3><p className="billing-note">{t('Статус оплаты и применения учитываются отдельно.', 'Payment and application status are recorded separately.')}</p>{visibleCheckouts.map(item => <article key={item.id}><div><strong>{money(item.invoice, item.invoice.amount_minor)}</strong><small>{item.state} · {item.payment_status}</small><code>{item.id}</code></div><button className="quiet" disabled={busy || working} onClick={() => select({ kind: 'checkout', id: item.id })}>{t('Открыть checkout', 'Open checkout')}</button></article>)}{!visibleCheckouts.length && <p className="billing-note">{loading ? t('Загрузка…', 'Loading…') : t('Checkout не найдены.', 'No checkouts found.')}</p>}</section></div>
    {shownInvoice && <section className="panel billing-payment-detail" aria-label={selection?.kind === 'checkout' ? t('Статус checkout', 'Checkout status') : t('Тестовый счёт', 'Test invoice')}>
      <h3>{selection?.kind === 'checkout' ? t('Статус checkout', 'Checkout status') : t('Тестовый счёт', 'Test invoice')}</h3>
      {visibleDetail && 'invoice' in visibleDetail && <><p>{statusMessage(visibleDetail.state)}</p><p className="billing-evidence"><code>{visibleDetail.state} · {visibleDetail.payment_status} · fake · synthetic</code></p>{visibleDetail.error_code && <p className="billing-evidence">{visibleDetail.error_code}</p>}</>}
      <dl className="billing-period"><dt>{t('Счёт', 'Invoice')}</dt><dd><code>{shownInvoice.id}</code></dd>{visibleDetail && 'invoice' in visibleDetail && <><dt>Checkout</dt><dd><code>{visibleDetail.id}</code></dd></>}<dt>{t('Сумма', 'Amount')}</dt><dd>{money(shownInvoice, shownInvoice.amount_minor)}</dd><dt>{t('Лимиты', 'Limits')}</dt><dd>{number(shownInvoice.account_slots)} {t('аккаунтов', 'accounts')} · {number(shownInvoice.operator_seats)} {t('мест команды', 'team seats')} · {number(shownInvoice.send_limit)} {t('отправок', 'sends')}</dd><dt>{t('Целевой период', 'Target period')}</dt><dd>{date(shownInvoice.target_begins_at)} — {date(shownInvoice.target_ends_at)}</dd><dt>{t('Срок счёта', 'Invoice expiry')}</dt><dd>{date(shownInvoice.expires_at)}</dd><dt>{t('Версия цены', 'Price version')}</dt><dd><code>{shownInvoice.price_version_id}</code></dd></dl>
      {canCheckout && visibleDetail && 'invoice' in visibleDetail && <div className="billing-payment-actions">{visibleDetail.payment_status === 'unpaid' && ['created', 'pending', 'unknown'].includes(visibleDetail.state) && <><button className="primary" disabled={writeDisabled} onClick={() => simulate('succeeded')}>{t('Подтвердить тестовую оплату', 'Confirm test payment')}</button><button className="secondary" disabled={writeDisabled} onClick={() => simulate('failed')}>{t('Симулировать отказ', 'Simulate failure')}</button></>}<button className="secondary" disabled={busy || working || mutationsBlocked || financialPending || (pending === null && (newActionsBlocked || !verified)) || (pending !== null && pending.kind === 'checkout')} onClick={reconcile}>{t('Сверить статус', 'Reconcile status')}</button></div>}
    </section>}
    <BillingRefunds lang={lang} workspace={workspace} csrf={csrf} sessionId={sessionId} subscription={subscription}
      checkout={visibleDetail && 'invoice' in visibleDetail ? visibleDetail : null} invoices={visibleInvoices}
      busy={busy || working} mutationsBlocked={mutationsBlocked || Boolean(pending)} newActionsBlocked={newActionsBlocked || !verified} effectsEnabled={fakeEnabled}
      request={request} beginMutation={beginMutation} onPendingChange={saveFinancialPending}
      onSelectCheckout={id => select({ kind: 'checkout', id })} />
    {pending && fakeEnabled && <div className="retry billing-retry"><p>{t('Ответ не подтверждён. Прежний запрос сохранён; новый checkout или противоположное подтверждение недоступны.', 'Response unconfirmed. The original request is preserved; a new checkout or opposite confirmation is unavailable.')}</p><button className="secondary" disabled={busy || working || mutationsBlocked} onClick={() => void mutate(pending, pending.kind === 'simulate' && Boolean(pending.reconcileKey))}>{pending.kind === 'checkout' ? t('Повторить прежний checkout', 'Retry previous checkout') : pending.kind === 'reconcile' || pending.reconcileKey ? t('Повторить прежнюю сверку', 'Retry previous reconciliation') : t('Повторить прежнее подтверждение', 'Retry previous confirmation')}</button>{pending.kind === 'simulate' && <button className="secondary" disabled={busy || working || mutationsBlocked} onClick={reconcile}>{t('Сверить прежнее подтверждение', 'Reconcile previous confirmation')}</button>}</div>}
    {error && <div role="alert" className="feedback error">{error}</div>}{notice && <div role="status" className="feedback success">{notice === 'invoice_created' ? t('Тестовый счёт создан. Оплата и активация подтверждаются отдельно.', 'Test invoice created. Payment and activation are confirmed separately.') : statusMessage(notice)}</div>}
  </section>;
}
