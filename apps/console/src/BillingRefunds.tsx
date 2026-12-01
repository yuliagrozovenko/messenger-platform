import { useEffect, useId, useRef, useState } from 'react';
import './BillingRefunds.css';

type Invoice = { id: string; target_period_id: string; currency: string; precision: 2; amount_minor: number; target_begins_at: string; target_ends_at: string };
type Checkout = { id: string; invoice_id: string; payment_status: string; invoice: Invoice };
type Subscription = { id: string; control_version: number; current_period: { id: string }; allowed_actions: string[] };
type Refund = { id: string; payment_attempt_id: string; invoice_id: string; state: 'created' | 'pending' | 'unknown' | 'confirmed' | 'failed'; amount_minor: number; currency: string; provider_refund_id: string | null; error_code: string | null; created_at: string; updated_at: string; provider: 'fake'; synthetic: true };
type Dispute = { id: string; fact_id: string; payment_attempt_id: string; invoice_id: string; status: 'opened' | 'won' | 'lost'; revision: number; amount_minor: number; currency: string; occurred_at: string; created_at: string; provider: 'fake'; synthetic: true };
type Block = { id: string; invoice_id: string; kind: 'full_refund' | 'dispute'; refund_fact_id: string | null; dispute_fact_id: string | null; occurred_at: string; synthetic: true };
type Financial = { payment_attempt_id: string; invoice_id: string; currency: string; balance: { paid_minor: number; refunded_minor: number; reserved_minor: number; available_minor: number }; refund_blocked: boolean; dispute: Dispute | null; blocks: Block[]; provider: 'fake'; synthetic: true };
type Issue = { kind: 'refund'; key: string; payment: Checkout; body: { expected_version: number; payment_attempt_id: string; amount_minor: number } };
type OpenDispute = { kind: 'open'; key: string; payment: Checkout; body: { expected_version: number } };
type Confirm = { kind: 'confirm'; refund: Refund; body: { outcome: 'succeeded' | 'failed' }; reconcileKey?: string };
type Reconcile = { kind: 'reconcile'; refund: Refund; key: string; body: Record<string, never> };
type Resolve = { kind: 'resolve'; dispute: Dispute; body: { outcome: 'won' | 'lost' } };
type Pending = Issue | OpenDispute | Confirm | Reconcile | Resolve;
type Props = {
  lang: 'ru' | 'en'; workspace: string; csrf: string; sessionId: string; subscription: Subscription;
  checkout: Checkout | null; invoices: Invoice[]; busy: boolean; mutationsBlocked: boolean; newActionsBlocked: boolean; effectsEnabled: boolean;
  request: (path: string, init?: RequestInit) => Promise<unknown>;
  beginMutation: () => (() => void) | null; onPendingChange: (pending: boolean) => void; onSelectCheckout: (id: string) => void;
};
type Scope = { epoch: number; context: string };
class Replaced extends Error {}
class Unconfirmed extends Error { readonly status = 200; readonly code = 'response_unconfirmed'; constructor() { super('200 · response_unconfirmed'); } }
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const record = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === 'object' && !Array.isArray(value);
const integer = (value: unknown, min = 0, max = 10**12): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value >= min && value <= max;
const identifier = (value: unknown): value is string => typeof value === 'string' && UUID.test(value);
const currency = (value: unknown): value is string => value === 'RUB' || value === 'USD';
function utc(value: unknown): value is string {
  if (typeof value !== 'string') return false;
  const parts = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,6})?(?:Z|\+00:00)$/.exec(value), date = new Date(value);
  return Boolean(parts) && Number.isFinite(date.getTime()) && [date.getUTCFullYear(), date.getUTCMonth() + 1, date.getUTCDate(), date.getUTCHours(), date.getUTCMinutes(), date.getUTCSeconds()]
    .every((part, index) => part === Number(parts![index + 1]));
}
function refundView(value: unknown): Refund {
  if (!record(value) || !identifier(value.id) || !identifier(value.payment_attempt_id) || !identifier(value.invoice_id)
      || !['created', 'pending', 'unknown', 'confirmed', 'failed'].includes(String(value.state)) || !integer(value.amount_minor, 1) || !currency(value.currency)
      || (value.provider_refund_id !== null && !identifier(value.provider_refund_id)) || value.provider !== 'fake' || value.synthetic !== true
      || (value.error_code !== null && !['refund_provider_unknown', 'refund_failed'].includes(String(value.error_code)))
      || !utc(value.created_at) || !utc(value.updated_at) || Date.parse(value.updated_at) < Date.parse(value.created_at)
      || (['confirmed', 'failed'].includes(String(value.state)) && !identifier(value.provider_refund_id))) throw new Unconfirmed();
  return value as unknown as Refund;
}
function disputeView(value: unknown): Dispute {
  if (!record(value) || !identifier(value.id) || !identifier(value.fact_id) || !identifier(value.payment_attempt_id) || !identifier(value.invoice_id)
      || !integer(value.amount_minor, 1) || !currency(value.currency) || value.provider !== 'fake' || value.synthetic !== true
      || !['opened', 'won', 'lost'].includes(String(value.status)) || value.revision !== (value.status === 'opened' ? 1 : 2)
      || !utc(value.created_at) || !utc(value.occurred_at)) throw new Unconfirmed();
  return value as unknown as Dispute;
}
function blockView(value: unknown): Block {
  if (!record(value) || !identifier(value.id) || !identifier(value.invoice_id) || value.synthetic !== true || !utc(value.occurred_at)
      || !['full_refund', 'dispute'].includes(String(value.kind))
      || (value.kind === 'full_refund' ? !identifier(value.refund_fact_id) || value.dispute_fact_id !== null : !identifier(value.dispute_fact_id) || value.refund_fact_id !== null)) throw new Unconfirmed();
  return value as unknown as Block;
}
function listView<T extends { id: string }>(value: unknown, parse: (item: unknown) => T): T[] {
  if (!record(value) || value.synthetic !== true || !Array.isArray(value.items) || value.items.length > 100) throw new Unconfirmed();
  const items = value.items.map(parse);
  if (new Set(items.map(item => item.id)).size !== items.length) throw new Unconfirmed();
  return items;
}
function financialView(value: unknown, payment: Checkout): Financial {
  if (!record(value) || value.payment_attempt_id !== payment.id || value.invoice_id !== payment.invoice_id || value.currency !== payment.invoice.currency
      || value.provider !== 'fake' || value.synthetic !== true || typeof value.refund_blocked !== 'boolean' || !record(value.balance)
      || !Array.isArray(value.blocks) || value.blocks.length > 2) throw new Unconfirmed();
  const balance = value.balance;
  if (![balance.paid_minor, balance.refunded_minor, balance.reserved_minor, balance.available_minor].every(part => integer(part))
      || balance.paid_minor !== (payment.payment_status === 'paid' ? payment.invoice.amount_minor : 0)
      || (balance.refunded_minor as number) + (balance.reserved_minor as number) + (balance.available_minor as number) !== balance.paid_minor) throw new Unconfirmed();
  const dispute = value.dispute === null ? null : disputeView(value.dispute), blocks = value.blocks.map(blockView);
  if ((dispute && (dispute.payment_attempt_id !== payment.id || dispute.invoice_id !== payment.invoice_id || dispute.currency !== payment.invoice.currency || dispute.amount_minor > payment.invoice.amount_minor))
      || value.refund_blocked !== Boolean(dispute && ['opened', 'lost'].includes(dispute.status))
      || blocks.some(item => item.invoice_id !== payment.invoice_id)
      || new Set(blocks.map(item => item.kind)).size !== blocks.length
      || blocks.some(item => item.kind === 'full_refund' && (balance.paid_minor === 0 || balance.refunded_minor !== balance.paid_minor))) throw new Unconfirmed();
  return { ...value, dispute, blocks } as unknown as Financial;
}
function sameRefund(left: Refund, right: Refund) {
  return ['id', 'payment_attempt_id', 'invoice_id', 'amount_minor', 'currency', 'created_at'].every(key => left[key as keyof Refund] === right[key as keyof Refund])
    && (!left.provider_refund_id || left.provider_refund_id === right.provider_refund_id)
    && (!['confirmed', 'failed'].includes(left.state) || left.state === right.state);
}
function sameDispute(left: Dispute, right: Dispute) {
  return ['id', 'payment_attempt_id', 'invoice_id', 'amount_minor', 'currency'].every(key => left[key as keyof Dispute] === right[key as keyof Dispute])
    && right.revision >= left.revision && (right.revision !== left.revision || ['status', 'fact_id', 'occurred_at', 'created_at'].every(key => left[key as keyof Dispute] === right[key as keyof Dispute]));
}
// Parse digits into minor units directly. Exponents, extra precision and floating-point rounding are never accepted.
function minorAmount(input: string): number | null {
  const parts = /^(0|[1-9]\d{0,10})(?:[.,](\d{1,2}))?$/.exec(input);
  if (!parts) return null;
  const result = BigInt(parts[1]) * 100n + BigInt((parts[2] ?? '').padEnd(2, '0'));
  return result > 0n && result <= 1_000_000_000_000n ? Number(result) : null;
}

export default function BillingRefunds(props: Props) {
  const { lang, workspace, csrf, sessionId, subscription, checkout, invoices, busy, mutationsBlocked, newActionsBlocked } = props;
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const context = JSON.stringify([workspace, csrf, sessionId, subscription.id]), activeContext = useRef(context); activeContext.current = context;
  const services = useRef(props); services.current = props;
  const epoch = useRef(0), stamp = useRef(0), mounted = useRef(true), workingRef = useRef(false), controller = useRef<AbortController | null>(null), reading = useRef<Promise<void> | null>(null);
  const pendingRef = useRef<Pending | null>(null), dataContext = useRef(''), knownRefunds = useRef(new Map<string, Refund>()), knownDisputes = useRef(new Map<string, Dispute>());
  const [refunds, setRefunds] = useState<Refund[]>([]), [disputes, setDisputes] = useState<Dispute[]>([]), [blocks, setBlocks] = useState<Block[]>([]), [financial, setFinancial] = useState<Financial | null>(null);
  const [pending, setPending] = useState<Pending | null>(null), [confirmation, setConfirmation] = useState<Pending | null>(null), dialog = useRef<HTMLDialogElement | null>(null);
  const [amount, setAmount] = useState(''), [loading, setLoading] = useState(false), [working, setWorking] = useState(false), [verified, setVerified] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('');
  const amountId = useId(), amountHelpId = useId();
  const capture = (): Scope => ({ epoch: epoch.current, context });
  const current = (scope: Scope) => mounted.current && scope.epoch === epoch.current && scope.context === activeContext.current;
  function assertCurrent(scope: Scope) { if (!current(scope)) throw new Replaced(); }
  function savePending(value: Pending | null) { pendingRef.current = value; setPending(value); services.current.onPendingChange(Boolean(value)); }
  function invalidate() { stamp.current += 1; controller.current?.abort('request_replaced'); controller.current = null; reading.current = null; }
  async function api(path: string, scope: Scope, init: RequestInit = {}) { assertCurrent(scope); const result = await services.current.request(path, init); assertCurrent(scope); return result; }
  function acceptRefund(value: Refund, previous?: Refund) {
    const known = previous ?? knownRefunds.current.get(value.id);
    if (known && !sameRefund(known, value)) throw new Unconfirmed();
    const invoice = services.current.invoices.find(item => item.id === value.invoice_id) ?? (services.current.checkout?.invoice.id === value.invoice_id ? services.current.checkout.invoice : null);
    if (invoice && (value.currency !== invoice.currency || value.amount_minor > invoice.amount_minor)) throw new Unconfirmed();
  }
  function acceptDispute(value: Dispute, previous?: Dispute) {
    const known = previous ?? knownDisputes.current.get(value.id);
    if (known && !sameDispute(known, value)) throw new Unconfirmed();
    const invoice = services.current.invoices.find(item => item.id === value.invoice_id) ?? (services.current.checkout?.invoice.id === value.invoice_id ? services.current.checkout.invoice : null);
    if (invoice && (value.currency !== invoice.currency || value.amount_minor > invoice.amount_minor)) throw new Unconfirmed();
  }
  function remember<T extends { id: string }>(cache: Map<string, T>, values: T[]) { for (const item of values) cache.set(item.id, item); while (cache.size > 200) cache.delete(cache.keys().next().value!); }
  async function refresh(showLoading = false, clearError = false) {
    if (workingRef.current || services.current.busy) return;
    if (reading.current) { if (showLoading) setLoading(true); await reading.current; return; }
    const scope = capture(), version = ++stamp.current, payment = services.current.checkout, abort = new AbortController(); controller.current = abort;
    if (showLoading) setLoading(true);
    const flight = (async () => {
      try {
        const paths = ['/v1/billing/refunds?limit=50', '/v1/billing/disputes?limit=50', '/v1/billing/financial-blocks?limit=50'];
        if (payment) paths.push(`/v1/billing/checkouts/${payment.id}/financial`);
        const results = await Promise.all(paths.map(path => api(path, scope, { signal: abort.signal })));
        assertCurrent(scope); if (version !== stamp.current || payment?.id !== services.current.checkout?.id) return;
        const nextRefunds = listView(results[0], refundView), nextDisputes = listView(results[1], disputeView), nextBlocks = listView(results[2], blockView);
        nextRefunds.forEach(item => acceptRefund(item)); nextDisputes.forEach(item => acceptDispute(item));
        const nextFinancial = payment ? financialView(results[3], payment) : null;
        if (nextFinancial?.dispute) acceptDispute(nextFinancial.dispute);
        remember(knownRefunds.current, nextRefunds); remember(knownDisputes.current, nextDisputes);
        if (nextFinancial?.dispute) remember(knownDisputes.current, [nextFinancial.dispute]);
        dataContext.current = context; setRefunds(nextRefunds); setDisputes(nextDisputes); setBlocks(nextBlocks); setFinancial(nextFinancial); setVerified(true);
        if (clearError && !pendingRef.current) setError('');
      } catch (cause) {
        if (current(scope) && version === stamp.current && !(cause instanceof Replaced) && !['context_changed', 'request_replaced', 'access_changed'].includes((cause as Error).message)) {
          setVerified(false); setFinancial(null); setError((cause as Error).message.slice(0, 256));
        }
      } finally { if (version === stamp.current && current(scope)) { setLoading(false); controller.current = null; reading.current = null; } }
    })(); reading.current = flight; await flight;
  }
  useEffect(() => {
    mounted.current = true; epoch.current += 1; invalidate(); dataContext.current = ''; knownRefunds.current.clear(); knownDisputes.current.clear();
    setRefunds([]); setDisputes([]); setBlocks([]); setFinancial(null); setVerified(false); savePending(null); setConfirmation(null); setAmount(''); setError(''); setNotice(''); workingRef.current = false; setWorking(false);
    void refresh(true); let stopped = false, timer: number;
    const tick = async () => { if (stopped) return; await refresh(); if (!stopped) timer = window.setTimeout(tick, 5000); }; timer = window.setTimeout(tick, 5000);
    return () => { stopped = true; clearTimeout(timer); mounted.current = false; epoch.current += 1; invalidate(); pendingRef.current = null; services.current.onPendingChange(false); };
  }, [workspace, csrf, sessionId, subscription.id]);
  useEffect(() => { invalidate(); setFinancial(null); setVerified(false); setConfirmation(null); setAmount(''); void refresh(true); }, [checkout?.id, checkout?.payment_status]);
  useEffect(() => { if (!busy) void refresh(); }, [busy, subscription.control_version]);
  useEffect(() => { if (confirmation && dialog.current && !dialog.current.open) dialog.current.showModal(); }, [confirmation, props.effectsEnabled, subscription.allowed_actions.join(',')]);
  const readable = dataContext.current === context, shownRefunds = readable ? refunds : [], shownDisputes = readable ? disputes : [], shownBlocks = readable ? blocks : [];
  const selected = readable && checkout && financial?.payment_attempt_id === checkout.id ? financial : null;
  const owner = props.effectsEnabled && subscription.allowed_actions.includes('checkout'), disabled = busy || working || mutationsBlocked || newActionsBlocked || Boolean(pending) || !verified;
  const minor = minorAmount(amount), validAmount = minor !== null && Boolean(selected && minor <= selected.balance.available_minor && !selected.refund_blocked);
  const money = (value: { currency: string }, minor: number) => new Intl.NumberFormat(lang === 'ru' ? 'ru-RU' : 'en-US', { style: 'currency', currency: value.currency, minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(minor / 100);
  const date = (value: string) => new Date(value).toLocaleString(lang === 'ru' ? 'ru-RU' : 'en-US');
  const refundName = (state: string) => ({ created: t('Создан, сумма зарезервирована', 'Created, amount reserved'), pending: t('Ожидает подтверждения, сумма зарезервирована', 'Awaiting confirmation, amount reserved'), unknown: t('Исход неизвестен, сумма зарезервирована', 'Outcome unknown, amount reserved'), confirmed: t('Возврат подтверждён', 'Refund confirmed'), failed: t('Отказ подтверждён, резерв освобождён', 'Failure confirmed, reservation released') }[state] ?? state);
  const disputeName = (status: string) => ({ opened: t('Спор открыт', 'Dispute opened'), won: t('Спор выигран; ограничение периода сохраняется', 'Dispute won; the period hold remains'), lost: t('Спор проигран', 'Dispute lost') }[status] ?? status);
  function outcomeConfirmed(value: Refund, attempt: Confirm) { return value.state === (attempt.body.outcome === 'succeeded' ? 'confirmed' : 'failed'); }
  async function mutate(attempt: Pending, reconcileConfirmation = false) {
    if (workingRef.current || services.current.busy || services.current.mutationsBlocked || !services.current.effectsEnabled || !services.current.subscription.allowed_actions.includes('checkout')) return;
    const finish = services.current.beginMutation(); if (!finish) return;
    const scope = capture(); invalidate(); workingRef.current = true; setWorking(true); setLoading(false); savePending(attempt); setError(''); setNotice(''); setConfirmation(null);
    try {
      if (attempt.kind === 'refund' || attempt.kind === 'open') {
        const response = await api(attempt.kind === 'refund' ? '/v1/billing/refunds' : `/v1/billing/checkouts/${attempt.payment.id}/dispute`, scope, { method: 'POST', headers: { 'Idempotency-Key': attempt.key }, body: JSON.stringify(attempt.body) });
        if (!record(response) || !identifier(attempt.kind === 'refund' ? response.id : response.command_id) || response.payment_attempt_id !== attempt.payment.id || response.invoice_id !== attempt.payment.invoice_id
            || response.provider !== 'fake' || response.synthetic !== true || response.control_version !== attempt.body.expected_version + 1) throw new Unconfirmed();
        if (attempt.kind === 'refund') {
          const value = refundView(await api(`/v1/billing/refunds/${response.id}`, scope)); acceptRefund(value);
          if (value.id !== response.id || value.payment_attempt_id !== attempt.payment.id || value.invoice_id !== attempt.payment.invoice_id || value.amount_minor !== attempt.body.amount_minor || value.currency !== attempt.payment.invoice.currency) throw new Unconfirmed();
          remember(knownRefunds.current, [value]); setNotice('issued');
        } else {
          const value = financialView(await api(`/v1/billing/checkouts/${attempt.payment.id}/financial`, scope), attempt.payment);
          if (!value.dispute) throw new Unconfirmed(); acceptDispute(value.dispute); remember(knownDisputes.current, [value.dispute]); setNotice('opened');
        }
        savePending(null);
      } else if (attempt.kind === 'resolve') {
        const value = disputeView(await api(`/v1/billing/disputes/${attempt.dispute.id}/simulate`, scope, { method: 'POST', body: JSON.stringify(attempt.body) })); acceptDispute(value, attempt.dispute);
        if (value.status !== attempt.body.outcome) throw new Unconfirmed(); remember(knownDisputes.current, [value]); savePending(null); setNotice(value.status);
      } else {
        const reconcile = attempt.kind === 'reconcile' || reconcileConfirmation, key = attempt.kind === 'reconcile' ? attempt.key : attempt.reconcileKey;
        const value = refundView(await api(`/v1/billing/refunds/${attempt.refund.id}/${reconcile ? 'reconcile' : 'simulate'}`, scope, { method: 'POST', ...(reconcile ? { headers: { 'Idempotency-Key': key! } } : {}), body: JSON.stringify(reconcile ? {} : attempt.body) })); acceptRefund(value, attempt.refund);
        if (attempt.kind === 'confirm' && !outcomeConfirmed(value, attempt)) {
          if (!reconcile) throw new Unconfirmed();
        } else savePending(null);
        remember(knownRefunds.current, [value]); setNotice(value.state);
      }
    } catch (cause) {
      if (!current(scope) || cause instanceof Replaced || ['context_changed', 'request_replaced', 'access_changed'].includes((cause as Error).message)) return;
      const failure = cause as { status?: number; code?: string; message: string };
      if (failure.status && failure.status < 500 && failure.code !== 'response_unconfirmed' && !(attempt.kind === 'confirm' && reconcileConfirmation)) savePending(null);
      setError(failure.status === 409 ? t('Финансовое состояние изменилось. Проверьте обновлённые данные перед новым действием.', 'Financial state changed. Check the refreshed data before acting again.') + ` (${failure.code})` : failure.message.slice(0, 256));
    } finally { if (current(scope)) { workingRef.current = false; setWorking(false); setVerified(false); finish(); void refresh(true); } }
  }
  function confirmDraft() {
    if (!confirmation || disabled || !owner) return;
    if ((confirmation.kind === 'refund' || confirmation.kind === 'open') && (confirmation.body.expected_version !== services.current.subscription.control_version
        || confirmation.payment.id !== services.current.checkout?.id || !selected || (confirmation.kind === 'refund' && (selected.refund_blocked || confirmation.body.amount_minor > selected.balance.available_minor)))) {
      setConfirmation(null); setError(t('Данные изменились. Проверьте сумму и подготовьте действие заново.', 'Data changed. Check the amount and prepare the action again.')); return;
    }
    void mutate(confirmation);
  }
  function requestRefund() {
    if (!disabled && owner && checkout && selected && validAmount && minor !== null && Number.isSafeInteger(subscription.control_version + 1)) setConfirmation({ kind: 'refund', payment: checkout, key: crypto.randomUUID(), body: { expected_version: subscription.control_version, payment_attempt_id: checkout.id, amount_minor: minor } });
  }
  function requestDispute() {
    if (!disabled && owner && checkout && selected && selected.balance.paid_minor > 0 && !selected.dispute && Number.isSafeInteger(subscription.control_version + 1)) setConfirmation({ kind: 'open', payment: checkout, key: crypto.randomUUID(), body: { expected_version: subscription.control_version } });
  }
  function reconcilePrevious() {
    const attempt = pendingRef.current; if (attempt?.kind !== 'confirm') return;
    const next = { ...attempt, reconcileKey: attempt.reconcileKey ?? crypto.randomUUID() }; void mutate(next, true);
  }
  function periodFor(invoiceId: string) { return invoices.find(item => item.id === invoiceId) ?? (checkout?.invoice_id === invoiceId ? checkout.invoice : null); }
  function hold(item: Block) {
    const invoice = periodFor(item.invoice_id), currentPeriod = invoice?.target_period_id === subscription.current_period.id;
    return <article className="billing-hold" key={item.id}><strong>{item.kind === 'full_refund' ? t('Полный возврат', 'Full refund') : t('Финансовый спор', 'Payment dispute')}</strong><p>{invoice ? currentPeriod ? t('Новые отправки текущего периода приостановлены. История остаётся доступной.', 'New sends in the current period are suspended. History remains available.') : t('Ограничение относится к исходному периоду этого счёта. Независимо оплаченный новый период не изменяется.', 'This hold applies to the original invoice period. An independently paid new period is unchanged.') : t('Ограничение относится к оплаченному периоду этого счёта.', 'The hold applies to the funded period of this invoice.')}</p><dl className="billing-period"><dt>{t('Счёт', 'Invoice')}</dt><dd><code>{item.invoice_id}</code></dd>{invoice && <><dt>{t('Исходный период', 'Original period')}</dt><dd>{date(invoice.target_begins_at)} — {date(invoice.target_ends_at)}<br /><code>{invoice.target_period_id}</code></dd></>}<dt>{t('Подтверждено', 'Confirmed')}</dt><dd>{date(item.occurred_at)}</dd></dl></article>;
  }
  const confirmationAmount = confirmation?.kind === 'refund' ? money(confirmation.payment.invoice, confirmation.body.amount_minor) : confirmation?.kind === 'confirm' ? money(confirmation.refund, confirmation.refund.amount_minor) : confirmation?.kind === 'open' ? money(confirmation.payment.invoice, confirmation.payment.invoice.amount_minor) : confirmation?.kind === 'resolve' ? money(confirmation.dispute, confirmation.dispute.amount_minor) : '';
  return <section className="billing-refunds" aria-label={t('Возвраты и споры', 'Refunds and disputes')}>
    <div className="billing-payments-title"><div><h2>{t('Возвраты и споры', 'Refunds and disputes')}</h2><p className="billing-note">{t('Локальный fake-провайдер, синтетические данные. Реальные деньги не возвращаются; реальные споры не открываются.', 'Local fake provider, synthetic data. No real money is refunded and no real dispute is opened.')}</p></div><button className="secondary" disabled={busy || working || loading} onClick={() => void refresh(true, true)}>{t('Обновить финансовые данные', 'Refresh financial data')}</button></div>
    {checkout ? <section className="panel billing-payment-detail" aria-label={t('Остаток оплаты', 'Payment balance')}><h3>{t('Остаток оплаты', 'Payment balance')}</h3><p className="billing-evidence">Checkout · <code>{checkout.id}</code></p>{selected ? <><div className="billing-balance">{[['paid_minor', t('Оплачено', 'Paid')], ['refunded_minor', t('Возвращено', 'Refunded')], ['reserved_minor', t('Зарезервировано для возврата', 'Reserved for refund')], ['available_minor', t('Доступно для возврата', 'Available for refund')]].map(([key, label]) => <div key={key}><span>{label}</span><strong>{money(selected, selected.balance[key as keyof Financial['balance']])}</strong></div>)}</div><p className="billing-note">{t('Неизвестный исход сохраняет резерв. Частичный возврат сохраняет доступ; подтверждённый полный возврат ограничивает оплаченный период.', 'An unknown outcome keeps the reservation. A partial refund preserves access; a confirmed full refund holds the funded period.')}</p>{selected.refund_blocked && <p className="billing-note">{t('Новый возврат недоступен: спор открыт или проигран. Уже созданные возвраты можно сверить.', 'A new refund is unavailable while the dispute is open or lost. Existing refunds can be reconciled.')}</p>}{selected.blocks.map(hold)}{owner && selected.balance.paid_minor > 0 && <><form className="billing-refund-form" onSubmit={event => { event.preventDefault(); requestRefund(); }}><div className="billing-refund-field"><label htmlFor={amountId}>{t('Сумма возврата', 'Refund amount')}</label><input id={amountId} aria-describedby={amountHelpId} type="text" inputMode="decimal" autoComplete="off" value={amount} disabled={disabled || selected.refund_blocked || selected.balance.available_minor === 0} onChange={event => setAmount(event.target.value)} placeholder="0.00" /><small id={amountHelpId}>{selected.currency} · {t('Не более двух знаков после точки или запятой.', 'At most two digits after a decimal point or comma.')}</small></div><button className="secondary danger" type="submit" disabled={disabled || !validAmount}>{t('Подготовить тестовый возврат', 'Prepare test refund')}</button></form>{!selected.dispute && <button className="secondary danger" disabled={disabled} onClick={requestDispute}>{t('Подготовить тестовый спор', 'Prepare test dispute')}</button>}</>}</> : <p className="billing-note">{loading ? t('Загрузка остатка…', 'Loading balance…') : t('Остаток не подтверждён. Финансовые действия недоступны.', 'Balance is unconfirmed. Financial actions are unavailable.')}</p>}</section> : <p className="billing-note">{t('Откройте checkout, чтобы увидеть остаток оплаты и исходный период.', 'Open a checkout to see its payment balance and original period.')}</p>}
    <div className="billing-payment-lists"><section className="panel billing-financial-list" aria-label={t('Возвраты', 'Refunds')}><h3>{t('Возвраты', 'Refunds')}</h3><p className="billing-note">{t('Последние 50 возвратов рабочего пространства.', 'Latest 50 workspace refunds.')}</p>{shownRefunds.map(item => <article key={item.id}><div><strong>{money(item, item.amount_minor)}</strong><small>{refundName(item.state)}</small><code>{item.id}</code>{item.error_code && <small>{item.error_code}</small>}<button className="quiet" disabled={busy || working} onClick={() => props.onSelectCheckout(item.payment_attempt_id)}>{t('Открыть исходную оплату', 'Open original payment')}</button></div>{owner && <div className="billing-refund-actions">{['created', 'pending', 'unknown'].includes(item.state) && <><button className="secondary" disabled={disabled} onClick={() => setConfirmation({ kind: 'confirm', refund: item, body: { outcome: 'succeeded' } })}>{t('Подтвердить тестовый возврат', 'Confirm test refund')}</button><button className="secondary" disabled={disabled} onClick={() => setConfirmation({ kind: 'confirm', refund: item, body: { outcome: 'failed' } })}>{t('Симулировать отказ возврата', 'Simulate refund failure')}</button></>}<button className="quiet" disabled={disabled} onClick={() => void mutate({ kind: 'reconcile', refund: item, key: crypto.randomUUID(), body: {} })}>{t('Сверить возврат', 'Reconcile refund')}</button></div>}</article>)}{!shownRefunds.length && <p className="billing-note">{loading ? t('Загрузка…', 'Loading…') : t('Возвраты не найдены.', 'No refunds found.')}</p>}</section>
      <section className="panel billing-financial-list" aria-label={t('Споры', 'Disputes')}><h3>{t('Споры', 'Disputes')}</h3><p className="billing-note">{t('Последние 50 споров. Выигранный спор сохраняет ограничение исходного периода.', 'Latest 50 disputes. Winning a dispute keeps the original period hold.')}</p>{shownDisputes.map(item => <article key={item.id}><div><strong>{money(item, item.amount_minor)}</strong><small>{disputeName(item.status)}</small><code>{item.id}</code><small>{t('Версия', 'Revision')} {item.revision}</small><button className="quiet" disabled={busy || working} onClick={() => props.onSelectCheckout(item.payment_attempt_id)}>{t('Открыть исходную оплату', 'Open original payment')}</button></div>{owner && item.status === 'opened' && <div className="billing-refund-actions"><button className="secondary" disabled={disabled} onClick={() => setConfirmation({ kind: 'resolve', dispute: item, body: { outcome: 'won' } })}>{t('Симулировать выигранный спор', 'Simulate dispute won')}</button><button className="secondary" disabled={disabled} onClick={() => setConfirmation({ kind: 'resolve', dispute: item, body: { outcome: 'lost' } })}>{t('Симулировать проигранный спор', 'Simulate dispute lost')}</button></div>}</article>)}{!shownDisputes.length && <p className="billing-note">{loading ? t('Загрузка…', 'Loading…') : t('Споры не найдены.', 'No disputes found.')}</p>}</section></div>
    {shownBlocks.length > 0 && <section className="panel billing-payment-detail" aria-label={t('Ограничения оплаченных периодов', 'Funded period holds')}><h3>{t('Ограничения оплаченных периодов', 'Funded period holds')}</h3><p className="billing-note">{t('Полный возврат и любой подтверждённый спор ограничивают свой период. Новый независимо оплаченный период может получить доступ. История сохраняется.', 'Full refunds and verified disputes hold their own periods. A new independently paid period may receive access. History is retained.')}</p>{shownBlocks.map(hold)}</section>}
    {pending && props.effectsEnabled && <div className="retry billing-retry"><p>{t('Ответ не подтверждён. Прежние данные и ключ сохранены. Новый возврат, спор и противоположный исход недоступны до проверки.', 'Response unconfirmed. The original data and key are preserved. New refunds, disputes and opposite outcomes are unavailable until checked.')}</p><button className="secondary" disabled={busy || working || mutationsBlocked} onClick={() => void mutate(pending, pending.kind === 'confirm' && Boolean(pending.reconcileKey))}>{t('Повторить прежнее финансовое действие', 'Retry previous financial action')}</button>{pending.kind === 'confirm' && <button className="secondary" disabled={busy || working || mutationsBlocked} onClick={reconcilePrevious}>{t('Сверить прежний возврат', 'Reconcile previous refund')}</button>}</div>}
    {confirmation && owner && <dialog ref={dialog} className="billing-confirmation" aria-label={t('Подтверждение финансового действия', 'Confirm financial action')} onCancel={() => setConfirmation(null)}><h3>{confirmation.kind === 'refund' ? t('Создать тестовый возврат?', 'Create a test refund?') : confirmation.kind === 'open' ? t('Открыть тестовый спор?', 'Open a test dispute?') : confirmation.kind === 'resolve' ? t('Подтвердить исход тестового спора?', 'Confirm the test dispute outcome?') : t('Подтвердить исход тестового возврата?', 'Confirm the test refund outcome?')}</h3><strong>{confirmationAmount}</strong><p>{confirmation.kind === 'refund' ? t('Сумма будет зарезервирована до подтверждённого успеха или отказа. Неизвестный исход не освобождает её.', 'The amount is reserved until success or failure is confirmed. An unknown outcome does not release it.') : confirmation.kind === 'open' || confirmation.kind === 'resolve' ? t('Спор ограничивает исходный оплаченный период. Выигранный спор не снимает ограничение автоматически.', 'The dispute holds the original funded period. Winning does not automatically release the hold.') : confirmation.kind === 'confirm' && confirmation.body.outcome === 'succeeded' ? t('Подтверждённая сумма станет возвратом. Полный возврат приостанавливает новые отправки оплаченного периода.', 'The confirmed amount becomes a refund. A full refund suspends new sends in the funded period.') : t('Подтверждённый отказ освобождает резерв этой суммы.', 'A confirmed failure releases the reservation for this amount.')}</p>{(confirmation.kind === 'confirm' || confirmation.kind === 'resolve') && <p>{t('Выбранный исход', 'Selected outcome')}: <strong>{confirmation.kind === 'confirm' ? confirmation.body.outcome === 'succeeded' ? t('Успех', 'Success') : t('Отказ', 'Failure') : confirmation.body.outcome === 'won' ? t('Выигран', 'Won') : t('Проигран', 'Lost')}</strong></p>}<p className="billing-note">{t('Только локальная симуляция. Реальных денежных операций нет.', 'Local simulation only. There are no real financial transactions.')}</p><div className="billing-payment-actions"><button className="secondary" autoFocus onClick={() => setConfirmation(null)}>{t('Назад', 'Back')}</button><button className="primary" disabled={disabled} onClick={confirmDraft}>{t('Подтвердить тестовое действие', 'Confirm test action')}</button></div></dialog>}
    {error && <div role="alert" className="feedback error">{error}</div>}{notice && <div role="status" className="feedback success">{notice === 'issued' ? t('Тестовый возврат создан. Сумма зарезервирована; денежный исход подтверждается отдельно.', 'Test refund created. The amount is reserved; the financial outcome is confirmed separately.') : ['opened', 'won', 'lost'].includes(notice) ? disputeName(notice) : refundName(notice)}</div>}
  </section>;
}
