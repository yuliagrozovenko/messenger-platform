import { useEffect, useRef, useState } from 'react';
import BillingPayments from './BillingPayments';
import './Billing.css';

type Price = { price_version_id?: string; currency: string; precision: number; base_amount_minor: number; extra_slot_amount_minor: number; extra_seat_amount_minor: number; effective_from: string };
type Plan = { id: string; code: string; version: number; name: string; trial_days: number; period_days: number; included_account_slots: number; included_operator_seats: number; send_limit: number; storage_bytes_limit: number; prices: Price[]; synthetic: true };
type Catalog = { items: Plan[]; billing_mode: 'fake'; payment_available: boolean };
type Allocation = { reserved: number; allocated: number; available: number };
type Subscription = {
  id: string; state: string; plan_version_id: string; billing_mode: 'fake' | 'legacy_synthetic'; synthetic: true;
  control_version: number; cancel_at_period_end: boolean;
  current_period: { id: string; kind: string; begins_at: string; ends_at: string; send_limit: number; reserved: number; committed: number };
  entitlements: { account_slots: number; operator_seats: number; storage_bytes: number };
  allocations: { accounts: Allocation; seats: Allocation }; allowed_actions: string[];
};
type Props = { lang: 'ru' | 'en'; workspace: string; csrf: string; sessionId: string; onSessionInvalid: () => void };
type Scope = { epoch: number; context: string };
type Submission = { key: string; subscriptionId: string; body: { expected_version: number } };
class ContextChanged extends Error {}
class RequestFailure extends Error {
  constructor(readonly status: number, readonly code: string) { super(`${status || '—'} · ${code}`); }
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const states = new Set(['trialing', 'active', 'past_due', 'grace_period', 'suspended', 'canceled']);
const record = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === 'object' && !Array.isArray(value);
const integer = (value: unknown, min = 0, max = Number.MAX_SAFE_INTEGER): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value >= min && value <= max;
const identifier = (value: unknown): value is string => typeof value === 'string' && UUID.test(value);
const boundedText = (value: unknown, max: number): value is string => typeof value === 'string' && value.length > 0 && Array.from(value).length <= max && !value.includes('\0');
function utcDate(value: unknown): value is string {
  if (typeof value !== 'string') return false;
  const parts = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,6})?(?:Z|\+00:00)$/.exec(value);
  if (!parts) return false;
  const date = new Date(value);
  return Number.isFinite(date.getTime()) && [date.getUTCFullYear(), date.getUTCMonth() + 1, date.getUTCDate(), date.getUTCHours(), date.getUTCMinutes(), date.getUTCSeconds()]
    .every((part, index) => part === Number(parts[index + 1]));
}
function validPrice(value: unknown, requiredId = false): value is Price {
  return record(value) && typeof value.currency === 'string' && ['RUB', 'USD'].includes(value.currency) && value.precision === 2
    && (identifier(value.price_version_id) || (!requiredId && value.price_version_id === undefined))
    && integer(value.base_amount_minor, 0, 10**12) && integer(value.extra_slot_amount_minor, 0, 10**12)
    && integer(value.extra_seat_amount_minor, 0, 10**12) && utcDate(value.effective_from);
}
function validPlan(value: unknown, requiredPriceId = false): value is Plan {
  return record(value) && identifier(value.id) && boundedText(value.code, 64) && integer(value.version, 1, 2**31 - 1)
    && boundedText(value.name, 128) && value.synthetic === true && integer(value.trial_days, 0, 30) && integer(value.period_days, 1, 366)
    && integer(value.included_account_slots, 1, 1000) && integer(value.included_operator_seats, 1, 1000)
    && integer(value.send_limit, 0, requiredPriceId ? 2**31 - 1 : Number.MAX_SAFE_INTEGER) && integer(value.storage_bytes_limit) && Array.isArray(value.prices)
    && value.prices.length <= 128 && value.prices.every(price => validPrice(price, requiredPriceId))
    && (!requiredPriceId || new Set(value.prices.map(price => price.currency)).size === value.prices.length);
}
function confirmedCatalog(value: unknown): Catalog {
  if (!record(value) || value.billing_mode !== 'fake' || typeof value.payment_available !== 'boolean' || !Array.isArray(value.items)
      || value.items.length > 1000 || !value.items.every(item => validPlan(item, value.payment_available === true)) || new Set(value.items.map(item => item.id)).size !== value.items.length) {
    throw new RequestFailure(200, 'response_unconfirmed');
  }
  return value as unknown as Catalog;
}
function validAllocation(value: unknown, limit: number): value is Allocation {
  return record(value) && integer(value.reserved, 0, 1000) && integer(value.allocated, 0, 1000)
    && integer(value.available, 0, 1000) && value.available === Math.max(0, limit - value.reserved - value.allocated);
}
function confirmedSubscription(value: unknown): Subscription {
  if (!record(value) || !identifier(value.id) || !identifier(value.plan_version_id) || value.synthetic !== true
      || typeof value.billing_mode !== 'string' || !['fake', 'legacy_synthetic'].includes(value.billing_mode)
      || typeof value.state !== 'string' || !states.has(value.state)
      || !integer(value.control_version, 1) || typeof value.cancel_at_period_end !== 'boolean'
      || !record(value.current_period) || !record(value.entitlements) || !record(value.allocations)
      || !Array.isArray(value.allowed_actions) || value.allowed_actions.length > 2 || new Set(value.allowed_actions).size !== value.allowed_actions.length
      || !value.allowed_actions.every(action => action === 'cancel_at_period_end' || action === 'checkout')) throw new RequestFailure(200, 'response_unconfirmed');
  const period = value.current_period, caps = value.entitlements;
  if (!identifier(period.id) || typeof period.kind !== 'string' || !['trial', 'subscription', 'legacy_synthetic'].includes(period.kind)
      || !utcDate(period.begins_at) || !utcDate(period.ends_at) || Date.parse(period.ends_at) <= Date.parse(period.begins_at)
      || Date.parse(period.ends_at) - Date.parse(period.begins_at) > 366 * 86_400_000
      || !integer(period.send_limit) || !integer(period.reserved) || !integer(period.committed)
      || !Number.isSafeInteger(period.reserved + period.committed)
      || !integer(caps.account_slots, 1, 1000) || !integer(caps.operator_seats, 1, 1000) || !integer(caps.storage_bytes)
      || !validAllocation(value.allocations.accounts, caps.account_slots) || !validAllocation(value.allocations.seats, caps.operator_seats)
      || ((value.cancel_at_period_end || ['suspended', 'canceled'].includes(value.state)) && value.allowed_actions.includes('cancel_at_period_end'))) {
    throw new RequestFailure(200, 'response_unconfirmed');
  }
  return value as unknown as Subscription;
}

export default function Billing({ lang, workspace, csrf, sessionId, onSessionInvalid }: Props) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const [rawCatalog, setCatalog] = useState<Catalog | null>(null);
  const [rawSubscription, setSubscription] = useState<Subscription | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [blocked, setBlocked] = useState(false);
  const [retry, setRetry] = useState<Submission | null>(null);
  const [paymentPending, setPaymentPending] = useState(false);
  const [fresh, setFresh] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const context = JSON.stringify([workspace, csrf, sessionId]);
  const activeContext = useRef(context); activeContext.current = context;
  const dataContext = useRef('');
  const paymentData = useRef<{ context: string; catalog: Catalog; subscription: Subscription } | null>(null);
  const catalog = dataContext.current === context ? rawCatalog : null;
  const subscription = dataContext.current === context ? rawSubscription : null;
  const savedPayment = paymentData.current?.context === context ? paymentData.current : null;
  const paymentCatalog = catalog ?? savedPayment?.catalog;
  const paymentSubscription = subscription ?? savedPayment?.subscription;
  const epoch = useRef(0);
  const readVersion = useRef(0);
  const reading = useRef<{ scope: Scope; version: number; promise: Promise<void> } | null>(null);
  const mounted = useRef(true);
  const controllers = useRef(new Set<AbortController>());
  const busyRef = useRef(false);
  const blockedRef = useRef(false);
  const retryRef = useRef<Submission | null>(null);
  const paymentPendingRef = useRef(false);
  const freshRef = useRef(false);
  const capture = (): Scope => ({ epoch: epoch.current, context });
  const current = (scope: Scope) => mounted.current && scope.epoch === epoch.current && scope.context === activeContext.current;
  function assertCurrent(scope: Scope) { if (!current(scope)) throw new ContextChanged('context_changed'); }
  function saveRetry(value: Submission | null) { retryRef.current = value; setRetry(value); }
  function abortAll() { for (const controller of controllers.current) controller.abort('request_replaced'); controllers.current.clear(); }
  function purge(status: number) {
    paymentData.current = null;
    epoch.current += 1; readVersion.current += 1; reading.current = null; abortAll();
    blockedRef.current = true; busyRef.current = false;
    setBlocked(true); setBusy(false); setLoading(false); setCatalog(null); setSubscription(null); saveRetry(null); paymentPendingRef.current = false; setPaymentPending(false); freshRef.current = false; setFresh(false); setNotice('');
    setError(t('Доступ изменился. Данные подписки очищены.', 'Access changed. Subscription data was cleared.'));
    if (status === 401) onSessionInvalid();
  }
  async function api(path: string, scope: Scope, init: RequestInit = {}) {
    assertCurrent(scope);
    const controller = new AbortController(); controllers.current.add(controller);
    const deadline = window.setTimeout(() => controller.abort(), 15_000);
    try {
      let response: Response;
      try {
        response = await fetch(path, { ...init, credentials: 'same-origin', cache: 'no-store', signal: init.signal ? AbortSignal.any([controller.signal, init.signal]) : controller.signal,
          headers: { 'Content-Type': 'application/json', 'X-Workspace-ID': workspace, 'X-CSRF-Token': csrf, ...init.headers } });
      } catch { assertCurrent(scope); if (controller.signal.reason === 'request_replaced' || init.signal?.reason === 'request_replaced') throw new ContextChanged('request_replaced'); throw new RequestFailure(0, 'response_unconfirmed'); }
      assertCurrent(scope);
      // Clear sensitive data before consuming a denied response body.
      if ([401, 403, 404].includes(response.status)) { purge(response.status); throw new ContextChanged('access_changed'); }
      let data: unknown;
      try { data = await response.json(); }
      catch { assertCurrent(scope); if (controller.signal.reason === 'request_replaced' || init.signal?.reason === 'request_replaced') throw new ContextChanged('request_replaced'); throw new RequestFailure(response.status, 'response_unconfirmed'); }
      assertCurrent(scope);
      if (!response.ok) throw new RequestFailure(response.status, record(data) && record(data.error) && typeof data.error.code === 'string' ? data.error.code : 'request_failed');
      return data;
    } finally { clearTimeout(deadline); controllers.current.delete(controller); }
  }
  async function refresh(showLoading = false, clearError = true) {
    if (busyRef.current || blockedRef.current || !workspace) return;
    if (reading.current && current(reading.current.scope) && reading.current.version === readVersion.current) {
      const flight = reading.current;
      if (showLoading) setLoading(true);
      await flight.promise;
      if (current(flight.scope) && flight.version === readVersion.current && showLoading) setLoading(false);
      return;
    }
    const scope = capture(), version = ++readVersion.current;
    if (showLoading) setLoading(true);
    const flight = { scope, version, promise: Promise.resolve() }; reading.current = flight;
    flight.promise = (async () => {
      try {
        const result = await Promise.all([api('/v1/billing/catalog', scope), api('/v1/billing/subscription', scope)]);
        assertCurrent(scope); if (version !== readVersion.current) return;
        const nextCatalog = confirmedCatalog(result[0]), nextSubscription = confirmedSubscription(result[1]);
        paymentData.current = { context, catalog: nextCatalog, subscription: nextSubscription };
        dataContext.current = context; setCatalog(nextCatalog); setSubscription(nextSubscription); freshRef.current = true; setFresh(true);
        if (clearError) setError('');
      } catch (cause) {
        if (current(scope) && version === readVersion.current && !(cause instanceof ContextChanged)) {
          freshRef.current = false; setFresh(false);
          if (cause instanceof RequestFailure && cause.status === 200 && cause.code === 'response_unconfirmed') { setCatalog(null); setSubscription(null); }
          setError((cause as Error).message);
        }
      } finally {
        if (reading.current === flight) {
          reading.current = null;
          if (current(scope)) setLoading(false);
        }
      }
    })();
    await flight.promise;
  }
  useEffect(() => {
    mounted.current = true; epoch.current += 1; readVersion.current += 1; reading.current = null; abortAll();
    blockedRef.current = false; busyRef.current = false; setBlocked(false); setBusy(false); setLoading(false);
    dataContext.current = ''; paymentData.current = null; setCatalog(null); setSubscription(null); saveRetry(null); paymentPendingRef.current = false; setPaymentPending(false); freshRef.current = false; setFresh(false); setError(''); setNotice('');
    const initial = capture();
    queueMicrotask(() => { if (current(initial)) void refresh(true); });
    return () => { mounted.current = false; epoch.current += 1; readVersion.current += 1; reading.current = null; abortAll(); retryRef.current = null; };
  }, [workspace, csrf, sessionId]);
  useEffect(() => {
    let stopped = false; let timer: number;
    const tick = async () => { if (stopped) return; await refresh(); if (!stopped) timer = window.setTimeout(tick, 5000); };
    timer = window.setTimeout(tick, 5000);
    return () => { stopped = true; clearTimeout(timer); };
  }, [workspace, csrf, sessionId]);
  async function cancel(submission: Submission) {
    if (busyRef.current || blockedRef.current) return;
    const scope = capture(); readVersion.current += 1; reading.current = null; abortAll(); setLoading(false); let conflict = false;
    busyRef.current = true; setBusy(true); saveRetry(submission); setError(''); setNotice('');
    try {
      const result = confirmedSubscription(await api('/v1/billing/subscription/cancel', scope, {
        method: 'POST', headers: { 'Idempotency-Key': submission.key }, body: JSON.stringify(submission.body),
      }));
      if (result.id !== submission.subscriptionId || !result.cancel_at_period_end || result.control_version !== submission.body.expected_version + 1) {
        throw new RequestFailure(200, 'response_unconfirmed');
      }
      assertCurrent(scope); dataContext.current = context;
      if (paymentData.current?.context === context && paymentData.current.subscription.control_version <= result.control_version) paymentData.current.subscription = result;
      setSubscription(previous => previous?.id === result.id && previous.control_version > result.control_version ? previous : result);
      saveRetry(null);
      setNotice('cancellation_saved');
    } catch (cause) {
      if (!current(scope) || cause instanceof ContextChanged) return;
      if (cause instanceof RequestFailure && cause.status === 409) {
        conflict = true; saveRetry(null); setSubscription(null);
        setError(t('Подписка изменилась. Проверьте обновлённое состояние перед новым действием.', 'The subscription changed. Check its refreshed state before acting again.') + ` (${cause.code})`);
      } else {
        if (cause instanceof RequestFailure && cause.status > 0 && cause.status < 500 && cause.code !== 'response_unconfirmed') saveRetry(null);
        setError((cause as Error).message);
      }
    } finally {
      if (current(scope)) {
        busyRef.current = false; setBusy(false);
        if (conflict) await refresh(true, false);
      }
    }
  }
  function startCancel() {
    if (!subscription || !freshRef.current || retryRef.current || paymentPendingRef.current || subscription.cancel_at_period_end || !subscription.allowed_actions.includes('cancel_at_period_end') || !Number.isSafeInteger(subscription.control_version + 1)) return;
    void cancel({ key: crypto.randomUUID(), subscriptionId: subscription.id, body: { expected_version: subscription.control_version } });
  }
  function beginPayment() {
    if (busyRef.current || blockedRef.current || retryRef.current) return null;
    const scope = capture(); readVersion.current += 1; reading.current = null; abortAll(); setLoading(false); freshRef.current = false; setFresh(false); busyRef.current = true; setBusy(true);
    return () => { if (current(scope)) { busyRef.current = false; setBusy(false); void refresh(true); } };
  }
  async function retryAccess() { blockedRef.current = false; setBlocked(false); setError(''); await refresh(true); }
  const number = (value: number) => new Intl.NumberFormat(lang === 'ru' ? 'ru-RU' : 'en-US').format(value);
  const date = (value: string) => new Date(value).toLocaleString(lang === 'ru' ? 'ru-RU' : 'en-US');
  const money = (price: Price, value: number) => new Intl.NumberFormat(lang === 'ru' ? 'ru-RU' : 'en-US', {
    style: 'currency', currency: price.currency, minimumFractionDigits: price.precision, maximumFractionDigits: price.precision,
  }).format(value / 10 ** price.precision);
  const stateName = (value: string) => ({ trialing: t('Пробный период', 'Trial'), active: t('Активна', 'Active'), past_due: t('Оплата просрочена', 'Payment overdue'), grace_period: t('Льготный период', 'Grace period'), suspended: t('Приостановлена', 'Suspended'), canceled: t('Отменена', 'Canceled'), legacy_synthetic: t('Прежний тестовый учёт', 'Legacy test accounting') }[value] ?? value);
  const plan = catalog?.items.find(item => item.id === subscription?.plan_version_id);
  const period = subscription?.current_period;
  const sendAvailable = period ? Math.max(0, period.send_limit - period.reserved - period.committed) : 0;
  function allocation(title: string, item: Allocation, cap: number) {
    return <article className="billing-allocation"><h3>{title}</h3><strong>{number(item.allocated)} / {number(cap)}</strong><dl><dt>{t('Занято', 'Allocated')}</dt><dd>{number(item.allocated)}</dd><dt>{t('Зарезервировано', 'Reserved')}</dt><dd>{number(item.reserved)}</dd><dt>{t('Доступно', 'Available')}</dt><dd>{number(item.available)}</dd></dl></article>;
  }
  return <section className="billing" aria-label={t('Подписка и лимиты', 'Subscription and limits')}>
    <div className="intro billing-intro"><div><div className="eyebrow">BILLING · SYNTHETIC</div><h1>{t('Подписка и лимиты', 'Subscription and limits')}</h1><p>{t('Периоды и ограничения рабочего пространства сохраняются на сервере.', 'Workspace periods and limits are saved on the server.')}</p></div><button className="secondary" disabled={busy || loading} onClick={() => void (blocked ? retryAccess() : refresh(true))}>{t('Обновить подписку', 'Refresh subscription')}</button></div>
    <div className="banner billing-banner"><span className="banner-icon">◇</span><p>{paymentCatalog?.payment_available ? t('Локальный fake-провайдер. Реальные деньги не списываются. Тестовые счета не являются фискальными документами; цены не являются коммерческим предложением.', 'Local fake provider. No real money is charged. Test invoices are not fiscal documents; prices are not a commercial offer.') : t('Локальный тестовый режим. Новые счета и денежные действия отключены; сохранённая история доступна. Демонстрационные цены не являются коммерческим предложением.', 'Local test mode. New invoices and financial actions are disabled; retained history remains available. Demo prices are not a commercial offer.')}</p><span className="pill">SYNTHETIC</span></div>
    {subscription && period ? <><section className="panel billing-summary" aria-label={t('Состояние подписки', 'Subscription state')}><div className="billing-summary-heading"><div><h2>{plan?.name ?? t('Тестовая подписка', 'Test subscription')}</h2><span className={`state ${subscription.state}`}>{stateName(subscription.state)}</span></div><span className="billing-evidence">{subscription.billing_mode} · synthetic</span></div><dl className="billing-period"><dt>{t('Период', 'Period')}</dt><dd>{date(period.begins_at)} — {date(period.ends_at)}</dd><dt>{t('Часовой пояс', 'Time zone')}</dt><dd>{Intl.DateTimeFormat().resolvedOptions().timeZone}</dd><dt>{t('Вид периода', 'Period kind')}</dt><dd>{period.kind}</dd><dt>{t('Версия состояния', 'State version')}</dt><dd>{number(subscription.control_version)}</dd><dt>{t('Подписка', 'Subscription')}</dt><dd><code>{subscription.id}</code></dd></dl>{subscription.billing_mode === 'legacy_synthetic' && <p className="billing-note">{t('Это сохранённый тестовый учёт прежних операций. Он не подтверждает оплату или коммерческую подписку.', 'This preserves test accounting for earlier operations. It does not confirm payment or a commercial subscription.')}</p>}<div className="billing-cancellation">{subscription.cancel_at_period_end ? <p>{t('Отмена запланирована на конец текущего периода.', 'Cancellation is scheduled for the end of the current period.')}</p> : <p>{t('Отмена на конец периода не запланирована.', 'Cancellation at period end is not scheduled.')}</p>}{!subscription.cancel_at_period_end && subscription.allowed_actions.includes('cancel_at_period_end') && <button className="secondary danger" disabled={busy || loading || !fresh || Boolean(retry) || paymentPending || !Number.isSafeInteger(subscription.control_version + 1)} onClick={startCancel}>{t('Отменить на конец периода', 'Cancel at period end')}</button>}<p className="muted">{t('Отмена не удаляет историю. Новые операции ограничиваются состоянием и сроком подписки на сервере.', 'Cancellation does not delete history. The server applies subscription state and expiry to new operations.')}</p></div></section>
    <div className="billing-resources">{allocation(t('Аккаунты', 'Accounts'), subscription.allocations.accounts, subscription.entitlements.account_slots)}{allocation(t('Места команды', 'Team seats'), subscription.allocations.seats, subscription.entitlements.operator_seats)}<article className="billing-allocation"><h3>{t('Отправки в текущем периоде', 'Sends in the current period')}</h3><strong>{number(period.committed)} / {number(period.send_limit)}</strong><dl><dt>{t('Учтено', 'Committed')}</dt><dd>{number(period.committed)}</dd><dt>{t('В очереди и процессе', 'Reserved or processing')}</dt><dd>{number(period.reserved)}</dd><dt>{t('Доступно', 'Available')}</dt><dd>{number(sendAvailable)}</dd></dl></article></div><p className="billing-note">{t('Место команды занимают owner, admin, supervisor и operator. Developer и billing_viewer место не занимают. Приглашение на роль с местом временно резервирует его.', 'Owner, admin, supervisor and operator occupy a team seat. Developer and billing_viewer do not. Invitations to a seat role temporarily reserve a seat.')}</p><p className="billing-note">{t('Лимит хранения', 'Storage limit')}: {number(subscription.entitlements.storage_bytes)} {t('байт. Объём хранения пока не измеряется.', 'bytes. Storage usage is not currently measured.')}</p></> : <section className="panel billing-empty"><p>{loading ? t('Загрузка подписки…', 'Loading subscription…') : t('Состояние подписки недоступно.', 'Subscription state is unavailable.')}</p></section>}
    {paymentCatalog && paymentSubscription && <BillingPayments key={context} lang={lang} workspace={workspace} csrf={csrf} sessionId={sessionId} fakeEnabled={paymentCatalog.payment_available} plans={paymentCatalog.items} subscription={paymentSubscription} busy={busy} mutationsBlocked={blocked || Boolean(retry)} newActionsBlocked={loading || !fresh} request={(path, init) => api(path, capture(), init)} beginMutation={beginPayment} onPendingChange={value => { paymentPendingRef.current = value; setPaymentPending(value); }} />}
    {catalog && <section className="billing-catalog" aria-label={t('Демонстрационные тарифы', 'Demo plans')}><h2>{t('Демонстрационные тарифы', 'Demo plans')}</h2><p className="billing-note">{catalog.payment_available ? t('Тарифы показаны для проверки расчётов через fake-провайдер. Реальных списаний нет.', 'Plans verify calculations through the fake provider. There are no real charges.') : t('Тарифы показаны для проверки расчётов. Выбор тарифа, оплата и выставление счёта пока недоступны.', 'Plans are shown to verify calculations. Plan selection, payment and invoice creation are currently unavailable.')}</p>{catalog.items.map(item => <article className="panel billing-plan" key={item.id}><div className="billing-plan-title"><h3>{item.name}</h3><span className="billing-evidence">{item.code} · v{item.version} · synthetic</span></div><p>{t('Пробный период', 'Trial')}: {number(item.trial_days)} {t('дн.', 'days')} · {t('Период', 'Period')}: {number(item.period_days)} {t('дн.', 'days')}</p><p>{number(item.included_account_slots)} {t('аккаунтов', 'accounts')} · {number(item.included_operator_seats)} {t('мест команды', 'team seats')} · {number(item.send_limit)} {t('отправок за период', 'sends per period')}</p><div className="billing-prices">{item.prices.map(price => <div key={`${price.currency}:${price.effective_from}`} className="billing-price"><h4>{price.currency} · {t('тестовая цена', 'demo price')}</h4><dl><dt>{t('Базовая стоимость', 'Base price')}</dt><dd>{money(price, price.base_amount_minor)}</dd><dt>{t('Дополнительный аккаунт', 'Extra account')}</dt><dd>{money(price, price.extra_slot_amount_minor)}</dd><dt>{t('Дополнительное место', 'Extra seat')}</dt><dd>{money(price, price.extra_seat_amount_minor)}</dd><dt>{t('Версия цены с', 'Price effective from')}</dt><dd>{date(price.effective_from)}</dd></dl></div>)}</div></article>)}</section>}
    {retry && <div className="retry billing-retry"><button className="secondary" disabled={busy || blocked} onClick={() => void cancel(retry)}>{t('Повторить прежний запрос', 'Retry previous request')}</button><p>{t('Ответ не подтверждён. Повтор сохраняет прежнюю версию и ключ запроса.', 'Response unconfirmed. Retry keeps the original version and request key.')}</p></div>}
    <p className="muted billing-poll-note">{t('Обновление каждые 5 секунд.', 'Refreshes every 5 seconds.')}</p>
    {error && <div role="alert" className="feedback error">{error}</div>}{notice && <div role="status" className="feedback success">{t('Отмена на конец периода сохранена.', 'Cancellation at period end was saved.')}</div>}
  </section>;
}
