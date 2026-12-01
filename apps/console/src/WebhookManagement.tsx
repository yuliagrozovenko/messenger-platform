import { useEffect, useRef, useState } from 'react';

type Endpoint = { id: string; account_id: string; url: string; enabled: boolean; secret_version: number; previous_secret_version: number | null; previous_secret_expires_at: string | null; created_at: string; transport_mode: string; verification_state: string; verified_at: string | null; schema_version: string };
type Delivery = { id: string; account_id: string; endpoint_id: string; event_id: string; state: string; attempts: number; replay_count: number; cycle_started_at: string; last_http_status: number | null; last_error: string | null };
type Verification = { id: string; endpoint_id: string; state: string; secret_version: number; expires_at: string; last_http_status: number | null; last_error: string | null; finished_at: string | null };
type Secret = { id: string; secret: string; secret_version: number };
type Props = { lang: 'ru' | 'en'; csrf: string; workspace: string; account: string; role?: string };
const receiverProof = [
  'import hashlib, hmac, json, time',
  'from datetime import datetime',
  '',
  'def verification_proof(raw_body, timestamp, received_signature, secret):',
  '    if abs(time.time() - int(timestamp)) > 300:',
  '        raise ValueError("stale webhook timestamp")',
  '    signed = b"v1." + timestamp.encode("ascii") + b"." + raw_body',
  '    expected = "v1=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()',
  '    if not hmac.compare_digest(received_signature, expected):',
  '        raise ValueError("invalid webhook signature")',
  '    event = json.loads(raw_body)',
  '    if event["schema_version"] != "v1" or event["event_type"] != "webhook.verification":',
  '        raise ValueError("unexpected event")',
  '    expires = datetime.fromisoformat(event["expires_at"].replace("Z", "+00:00"))',
  '    if expires.tzinfo is None or expires.timestamp() <= time.time():',
  '        raise ValueError("expired challenge")',
  '    data = ("mp-webhook-verification-v1\\n" + event["endpoint_id"] + "\\n"',
  '            + event["verification_id"] + "\\n" + event["challenge"]).encode("ascii")',
  '    return "v1=" + hmac.new(secret.encode(), data, hashlib.sha256).hexdigest()',
  '',
  '# Call with raw bytes and X-MP-Timestamp / X-MP-Signature headers.',
  '# On ValueError, KeyError or TypeError reject the request without a proof.',
  '# On success return 2xx with exactly one X-MP-Verification-Proof header.',
].join('\n');
class ContextChanged extends Error {}
class RequestFailure extends Error {
  constructor(message: string, readonly uncertain = false, readonly code = '') { super(message); }
}

export default function WebhookManagement({ lang, csrf, workspace, account, role }: Props) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const allowed = Boolean(workspace && account && ['owner', 'admin'].includes(role ?? ''));
  const [endpoints, setEndpoints] = useState<Endpoint[]>([]);
  const [deliveries, setDeliveries] = useState<Delivery[]>([]);
  const [detail, setDetail] = useState<Delivery | null>(null);
  const [url, setUrl] = useState('');
  const [overlap, setOverlap] = useState('300');
  const [secret, setSecret] = useState<Secret | null>(null);
  const [retries, setRetries] = useState<Record<string, string>>({});
  const [verifications, setVerifications] = useState<Record<string, Verification>>({});
  const [verificationRetries, setVerificationRetries] = useState<Record<string, string>>({});
  const [receiverReady, setReceiverReady] = useState<Record<string, number>>({});
  const [issuedVersions, setIssuedVersions] = useState<Record<string, number>>({});
  const [copiedVersions, setCopiedVersions] = useState<Record<string, number>>({});
  const [verificationStale, setVerificationStale] = useState<Record<string, boolean>>({});
  const [verificationLoaded, setVerificationLoaded] = useState<Record<string, boolean>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const epoch = useRef(0);
  const mounted = useRef(false);
  const busyRef = useRef(false);
  const retriesRef = useRef<Record<string, string>>({});
  const verificationRetriesRef = useRef<Record<string, string>>({});
  const verificationVersionsRef = useRef<Record<string, number>>({});
  const verificationsRef = useRef<Record<string, Verification>>({});
  const current = (version: number) => mounted.current && version === epoch.current;
  function assertCurrent(version: number) { if (!current(version)) throw new ContextChanged(); }
  const date = (value: string | null) => value ? new Date(value).toLocaleString(lang === 'ru' ? 'ru-RU' : 'en-US') : '—';

  async function api<T>(path: string, method = 'GET', body?: unknown, idempotencyKey?: string): Promise<T> {
    const version = epoch.current;
    if (!allowed) throw new ContextChanged();
    let response: Response;
    try {
      response = await fetch(path, {
        method, credentials: 'same-origin', cache: 'no-store',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf, 'X-Workspace-ID': workspace, ...(idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {}) },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      });
    } catch {
      assertCurrent(version);
      throw new RequestFailure(t('Нет подтверждённого ответа сервера.', 'No confirmed server response.'), true);
    }
    assertCurrent(version);
    let data;
    try { data = await response.json(); }
    catch {
      assertCurrent(version);
      throw new RequestFailure(t('Не удалось прочитать ответ сервера.', 'Could not read the server response.'), true);
    }
    assertCurrent(version);
    if (!response.ok) {
      const code = data.error?.code ?? data.detail ?? 'request_failed';
      if (code === 'public_webhooks_disabled') throw new RequestFailure(t(
        'Публичные webhook отключены на сервере. Проверка недоступна; новое задание не создано.',
        'Public webhooks are disabled on the server. Verification is unavailable; no new job was created.',
      ), false, code);
      throw new RequestFailure(`${response.status} · ${code}`, response.status >= 500, code);
    }
    return data as T;
  }

  async function perform(task: () => Promise<void>) {
    if (busyRef.current) return;
    const version = epoch.current;
    busyRef.current = true; setBusy(true); setError(''); setNotice('');
    try { await task(); }
    catch (cause) { if (current(version) && !(cause instanceof ContextChanged)) setError((cause as Error).message); }
    finally { if (current(version)) { busyRef.current = false; setBusy(false); } }
  }
  function rememberVerification(job: Verification) {
    verificationsRef.current = { ...verificationsRef.current, [job.endpoint_id]: job };
    setVerifications(verificationsRef.current);
    setVerificationStale(values => ({ ...values, [job.endpoint_id]: false }));
  }
  async function readLatestVerification(endpointId: string) {
    // A read restores a job after reload, including a POST whose response was lost.
    // It never proves which idempotency key created that job, so keep uncertain keys.
    setVerificationLoaded(values => ({ ...values, [endpointId]: false }));
    const { items } = await api<{ items: Verification[] }>('/v1/webhook-endpoints/' + endpointId + '/verifications?limit=1');
    if (items[0]) rememberVerification(items[0]);
    else {
      const remaining = { ...verificationsRef.current }; delete remaining[endpointId];
      verificationsRef.current = remaining; setVerifications(remaining);
    }
    setVerificationLoaded(values => ({ ...values, [endpointId]: true }));
  }
  function invalidateReceiver(endpointId: string) {
    setReceiverReady(values => ({ ...values, [endpointId]: 0 }));
    const retries = { ...verificationRetriesRef.current }; delete retries[endpointId];
    verificationRetriesRef.current = retries; setVerificationRetries(retries);
    delete verificationVersionsRef.current[endpointId];
    if (verificationsRef.current[endpointId]) setVerificationStale(values => ({ ...values, [endpointId]: true }));
  }
  async function loadEndpoints() {
    const data = await api<{ items: Endpoint[] }>(`/v1/webhook-endpoints?account_id=${encodeURIComponent(account)}`);
    setEndpoints(data.items);
  }
  async function loadAll() {
    const [endpointData, deliveryData] = await Promise.all([
      api<{ items: Endpoint[] }>(`/v1/webhook-endpoints?account_id=${encodeURIComponent(account)}`),
      api<{ items: Delivery[] }>(`/v1/webhook-deliveries?account_id=${encodeURIComponent(account)}`),
    ]);
    setEndpoints(endpointData.items); setDeliveries(deliveryData.items); setDetail(null);
    await Promise.all(endpointData.items.filter(item => item.transport_mode === 'public_https')
      .map(item => readLatestVerification(item.id)));
  }
  useEffect(() => {
    mounted.current = true; epoch.current += 1; busyRef.current = false; retriesRef.current = {};
    verificationRetriesRef.current = {}; verificationVersionsRef.current = {}; verificationsRef.current = {};
    setVerifications({}); setVerificationRetries({}); setReceiverReady({}); setIssuedVersions({}); setCopiedVersions({}); setVerificationStale({}); setVerificationLoaded({});
    setBusy(false); setEndpoints([]); setDeliveries([]); setDetail(null); setSecret(null); setRetries({}); setUrl(''); setError(''); setNotice('');
    if (allowed) void perform(loadAll);
    return () => { mounted.current = false; epoch.current += 1; busyRef.current = false; };
  }, [workspace, account, csrf, allowed]);
  useEffect(() => { setError(''); setNotice(''); }, [lang]);

  async function revealSecret(path: string, body: unknown, creating: boolean) {
    setSecret(null);
    let result: Secret;
    try {
      result = await api<Secret>(path, 'POST', body);
      if (typeof result.secret !== 'string' || !result.secret) throw new RequestFailure('invalid_secret_response', true);
    } catch (cause) {
      if (cause instanceof RequestFailure && cause.uncertain) throw new RequestFailure(t(
        'Результат изменения неизвестен. Обновите список, проверьте адрес и версию секрета перед новым изменением. Полученный сервером секрет нельзя прочитать повторно.',
        'The change outcome is unknown. Refresh and check the URL and secret version before another change. A secret issued by the server cannot be read again.',
      ));
      throw cause;
    }
    setSecret(result); if (creating) setUrl('');
    setIssuedVersions(values => ({ ...values, [result.id]: result.secret_version }));
    setCopiedVersions(values => ({ ...values, [result.id]: 0 }));
    invalidateReceiver(result.id);
    setNotice(t('Сохраните секрет: повторно он не показывается.', 'Save the secret: it cannot be shown again.'));
    await loadEndpoints();
    await readLatestVerification(result.id);
  }
  async function toggleEndpoint(item: Endpoint) {
    try {
      const updated = await api<Endpoint>(`/v1/webhook-endpoints/${item.id}`, 'PATCH', { enabled: !item.enabled });
      setEndpoints(rows => rows.map(row => row.id === item.id ? updated : row));
      setNotice(updated.enabled ? t('Адрес включён.', 'Endpoint enabled.') : t('Адрес отключён.', 'Endpoint disabled.'));
      if (!updated.enabled) {
        invalidateReceiver(item.id);
        if (updated.transport_mode === 'public_https') await readLatestVerification(item.id);
      }
    } catch (cause) {
      if (cause instanceof RequestFailure && cause.uncertain) throw new RequestFailure(t('Результат изменения неизвестен. Обновите список, чтобы проверить состояние адреса.', 'The change outcome is unknown. Refresh to check the endpoint state.'));
      throw cause;
    }
  }
  async function copySecret() {
    const version = epoch.current;
    if (!secret) return;
    await navigator.clipboard.writeText(secret.secret); assertCurrent(version);
    setCopiedVersions(values => ({ ...values, [secret.id]: secret.secret_version }));
    setNotice(t('Секрет скопирован.', 'Secret copied.'));
  }
  function sameVerificationAttempt(item: Endpoint) {
    return Boolean(verificationRetries[item.id]) && verificationVersionsRef.current[item.id] === item.secret_version;
  }
  function canVerify(item: Endpoint) {
    if (sameVerificationAttempt(item)) return true;
    return item.transport_mode === 'public_https' && item.verification_state === 'pending' && item.enabled
      && verificationLoaded[item.id]
      && !['pending', 'verifying'].includes(verifications[item.id]?.state ?? '')
      && receiverReady[item.id] === item.secret_version
      && (issuedVersions[item.id] !== item.secret_version || copiedVersions[item.id] === item.secret_version);
  }
  async function verifyEndpoint(item: Endpoint) {
    if (!canVerify(item)) return;
    const previousKey = sameVerificationAttempt(item) ? verificationRetriesRef.current[item.id] : undefined;
    const key = previousKey ?? crypto.randomUUID();
    verificationVersionsRef.current[item.id] = item.secret_version;
    verificationRetriesRef.current = { ...verificationRetriesRef.current, [item.id]: key };
    setVerificationRetries(verificationRetriesRef.current);
    let job: Verification & { duplicate: boolean };
    try { job = await api('/v1/webhook-endpoints/' + item.id + '/verify', 'POST', undefined, key); }
    catch (cause) {
      if (cause instanceof RequestFailure && cause.uncertain) throw new RequestFailure(t(
        'Ответ на проверку не получен. Задание могло быть принято. «Повторить тот же запрос проверки» сохраняет прежний ключ; новый тест автоматически не отправляется.',
        'No verification response was received. The job may have been accepted. “Retry same verification request” keeps the original key; no new test is sent automatically.',
      ));
      if (cause instanceof RequestFailure && (!previousKey || ['public_webhooks_disabled', 'endpoint_disabled', 'endpoint_already_verified', 'verification_rate_limited'].includes(cause.code))) {
        const remaining = { ...verificationRetriesRef.current }; delete remaining[item.id];
        verificationRetriesRef.current = remaining; setVerificationRetries(remaining);
      }
      throw cause;
    }
    rememberVerification(job);
    const remaining = { ...verificationRetriesRef.current }; delete remaining[item.id];
    verificationRetriesRef.current = remaining; setVerificationRetries(remaining);
    setNotice(job.state === 'succeeded'
      ? t('Сервер подтвердил проверку получателя.', 'The server confirmed receiver verification.')
      : ['pending', 'verifying'].includes(job.state)
        ? t('Задание проверки сохранено. Владение ещё не подтверждено. Обновите статус проверки.', 'The verification job was stored. Ownership is not yet confirmed. Refresh the verification status.')
        : t('Прежнее задание завершено. Проверьте его состояние и ошибку ниже.', 'The previous job finished. Check its state and error below.'));
    await loadEndpoints();
  }
  async function refreshVerification(item: Endpoint) {
    await readLatestVerification(item.id);
    await loadEndpoints();
  }
  async function replay(item: Delivery) {
    // Keep the original request identity after an uncertain result. Never auto-retry a POST.
    const idempotencyKey = retriesRef.current[item.id] ?? crypto.randomUUID();
    retriesRef.current = { ...retriesRef.current, [item.id]: idempotencyKey }; setRetries(retriesRef.current);
    let result: Delivery & { duplicate: boolean; replay_number: number };
    try { result = await api(`/v1/webhook-deliveries/${item.id}/replay`, 'POST', undefined, idempotencyKey); }
    catch (cause) {
      if (cause instanceof RequestFailure && cause.uncertain) throw new RequestFailure(t(
        'Ответ на replay не получен. Запрос мог быть принят. Кнопка «Повторить тот же запрос» использует прежний ключ идемпотентности.',
        'No replay response was received. The request may have been accepted. “Retry same request” reuses the original idempotency key.',
      ));
      throw cause;
    }
    const remaining = { ...retriesRef.current }; delete remaining[item.id]; retriesRef.current = remaining; setRetries(remaining);
    setDeliveries(rows => rows.map(row => row.id === result.id ? result : row));
    setDetail(previous => previous?.id === result.id ? result : previous);
    const deliveryNotice = result.state === 'delivered'
      ? t('Сервер подтвердил доставку.', 'The server confirmed delivery.')
      : result.state === 'dead_letter'
        ? t('Цикл завершён без подтверждённой доставки.', 'The cycle ended without confirmed delivery.')
        : t('Доставка ещё не подтверждена.', 'Delivery is not yet confirmed.');
    setNotice(`${result.duplicate ? t('Прежний запрос подтверждён.', 'Previous request confirmed.') : t('Replay принят сервером.', 'Replay accepted by the server.')} ${deliveryNotice} ${t('Номер replay', 'Replay number')}: ${result.replay_number}`);
  }
  const overlapValid = /^\d+$/.test(overlap) && Number(overlap) <= 3600;
  function replayAllowed(item: Delivery) {
    return Boolean(retries[item.id]) || (['delivered', 'dead_letter'].includes(item.state) && item.replay_count < 10 && endpoints.some(endpoint => endpoint.id === item.endpoint_id && endpoint.enabled && ((endpoint.transport_mode === 'public_https' && endpoint.verification_state === 'verified') || (endpoint.transport_mode === 'development_loopback' && endpoint.verification_state === 'development_exempt'))));
  }

  if (!allowed) return null;
  return <section className="access-list webhook-management" aria-label={t('Управление webhook', 'Webhook management')}>
    <div className="access-heading"><h3>{t('Управление webhook', 'Webhook management')}</h3><button className="quiet" disabled={busy} onClick={() => void perform(loadAll)}>{t('Обновить webhook', 'Refresh webhooks')}</button></div>
    <p className="muted small">{t('Публичный HTTPS-адрес создаётся в ожидании проверки. Сохранение URL не отправляет запрос получателю. Для локальной разработки разрешены HTTP, буквальный loopback IP (127.0.0.1 или [::1]) и явный порт 1024–65535. Адреса и доставки относятся к выбранному аккаунту.', 'A public HTTPS endpoint starts pending verification. Saving the URL sends no request to the receiver. Local development allows HTTP, a literal loopback IP (127.0.0.1 or [::1]) and explicit port 1024–65535. Endpoints and deliveries belong to the selected account.')}</p>
    <form onSubmit={event => { event.preventDefault(); void perform(() => revealSecret('/v1/webhook-endpoints', { account_id: account, url }, true)); }}>
      <label>{t('URL webhook', 'Webhook URL')}<input type="url" value={url} onChange={event => setUrl(event.target.value)} maxLength={2048} required placeholder="https://receiver.example/webhook" /></label>
      <button className="secondary" disabled={busy}>{t('Создать адрес webhook', 'Create webhook endpoint')}</button>
    </form>
    {secret && <div className="key-reveal"><p>{t('Адрес', 'Endpoint')}: <code>{secret.id}</code> · {t('Версия', 'Version')} {secret.secret_version}</p><label>{t('Секрет webhook: сохраните сейчас', 'Webhook secret: save now')}<input readOnly type="password" autoComplete="off" value={secret.secret} /></label><button className="quiet" disabled={busy} onClick={() => void perform(copySecret)}>{t('Скопировать секрет webhook', 'Copy webhook secret')}</button><button className="quiet" onClick={() => { setSecret(null); setNotice(''); }}>{t('Скрыть секрет webhook', 'Dismiss webhook secret')}</button></div>}
    <details className="webhook-receiver"><summary>{t('Как настроить получатель проверки', 'How to configure the verification receiver')}</summary>
      <p>{t('Скопируйте выданный секрет и установите его на получателе. Обработчик принимает подписанный POST с schema_version=v1 и event_type=webhook.verification. Проверьте X-MP-Signature по исходным байтам тела, допустимый возраст X-MP-Timestamp (например, 5 минут) и expires_at события. Затем верните 2xx и ровно один X-MP-Verification-Proof, вычисленный ниже.', 'Copy the issued secret and install it on the receiver. The handler accepts a signed POST with schema_version=v1 and event_type=webhook.verification. Validate X-MP-Signature over the original body bytes, the age of X-MP-Timestamp (for example, 5 minutes), and the event expires_at. Then return 2xx and exactly one X-MP-Verification-Proof computed below.')}</p>
      <pre>{receiverProof}</pre>
      <p>{t('Обычный ответ 2xx без корректного proof не подтверждает адрес. Проверка не содержит переписки или контактов. После явного запуска сервер выполняет не более одного запроса на задание; автоматического повторного запуска нет. Статус обновляется кнопкой. Успешная проверка разрешает будущие события; пропущенная история сама не отправляется.', 'A plain 2xx without a valid proof does not verify the endpoint. Verification contains no conversations or contacts. After an explicit start, the server makes at most one request per job; it does not start another job automatically. Use the button to refresh status. Successful verification allows future events; missed history is not sent automatically.')}</p>
    </details>
    <label className="webhook-overlap">{t('Срок действия прежнего секрета после замены, секунды', 'Previous secret validity after rotation, seconds')}<input type="number" min={0} max={3600} step={1} value={overlap} onChange={event => setOverlap(event.target.value)} /><small>{t('0 — отозвать сразу; максимум 3600 секунд.', '0 revokes immediately; maximum 3600 seconds.')}</small></label>
    {!endpoints.length && <p className="muted">{t('Нет доступных адресов webhook.', 'No accessible webhook endpoints.')}</p>}
    {endpoints.map(item => <article className="access-row" key={item.id} aria-label={`${t('Адрес webhook', 'Webhook endpoint')} ${item.id}`}>
      <div><strong>{item.url}</strong><code>{item.id}</code><p>{item.enabled ? t('Включён', 'Enabled') : t('Отключён', 'Disabled')} · {t('Версия секрета', 'Secret version')}: {item.secret_version}</p><p>{t('Прежняя версия', 'Previous version')}: {item.previous_secret_version ?? '—'} · {t('действует до', 'valid until')} {date(item.previous_secret_expires_at)}</p>
        <p>{t('Транспорт', 'Transport')}: {item.transport_mode} · {t('Схема', 'Schema')}: {item.schema_version}</p>
        <p>{t('Проверка адреса', 'Endpoint verification')}: <span className={'state ' + item.verification_state}>{item.verification_state}</span> · {date(item.verified_at)}</p>
        {item.transport_mode === 'development_loopback' && <p>{t('Локальное исключение для разработки; публичное владение не проверялось.', 'Local development exemption; public ownership has not been verified.')}</p>}
        {item.transport_mode === 'public_https' && item.verification_state === 'pending' && <div className="webhook-verify-actions">
          {!busy && !verificationLoaded[item.id] && <p>{t('Не удалось прочитать задания проверки. Нажмите «Обновить webhook» перед запуском нового теста.', 'Verification jobs could not be read. Refresh webhooks before starting a new test.')}</p>}
          {issuedVersions[item.id] === item.secret_version && copiedVersions[item.id] !== item.secret_version && <p>{t('Сначала скопируйте выданный секрет. Если он уже скрыт без сохранения, замените секрет.', 'First copy the issued secret. If it was dismissed without saving, rotate the secret.')}</p>}
          <label><input type="checkbox" checked={receiverReady[item.id] === item.secret_version}
            disabled={busy || (issuedVersions[item.id] === item.secret_version && copiedVersions[item.id] !== item.secret_version)}
            onChange={event => setReceiverReady(values => ({ ...values, [item.id]: event.target.checked ? item.secret_version : 0 }))} />
            {t('Секрет сохранён и установлен на получателе; подпись и proof настроены. Версия', 'The secret is saved and installed on the receiver; signature and proof handling are configured. Version')} {item.secret_version}
          </label>
          <button className="secondary" disabled={busy || !canVerify(item)} onClick={() => void perform(() => verifyEndpoint(item))}>{sameVerificationAttempt(item) ? t('Повторить тот же запрос проверки', 'Retry same verification request') : t('Отправить подписанное тестовое событие', 'Send signed test event')}</button>
        </div>}
        {verifications[item.id] && <div className="webhook-verification" aria-label={t('Задание проверки', 'Verification job') + ' ' + item.id}>
          <p>{t('Задание', 'Job')}: <code>{verifications[item.id].id}</code> · {t('Версия секрета', 'Secret version')}: {verifications[item.id].secret_version}</p>
          <p>{t('Состояние задания', 'Job state')}: <span className={'state ' + verifications[item.id].state}>{verifications[item.id].state}</span>{verificationStale[item.id] && <span> · {t('после изменения требуется обновление', 'refresh required after the change')}</span>}</p>
          <p>{t('Истекает', 'Expires')}: {date(verifications[item.id].expires_at)} · HTTP: {verifications[item.id].last_http_status ?? '—'} · {t('Ошибка', 'Error')}: {verifications[item.id].last_error ?? '—'}</p>
          <button className="quiet" disabled={busy} onClick={() => void perform(() => refreshVerification(item))}>{t('Обновить статус проверки', 'Refresh verification status')}</button>
        </div>}
      </div>
      <div className="access-actions"><button className="secondary" disabled={busy} onClick={() => void perform(() => toggleEndpoint(item))}>{item.enabled ? t('Отключить адрес', 'Disable endpoint') : t('Включить адрес', 'Enable endpoint')}</button><button className="quiet" disabled={busy || !overlapValid} onClick={() => void perform(() => revealSecret(`/v1/webhook-endpoints/${item.id}/rotate-secret`, { overlap_seconds: Number(overlap) }, false))}>{t('Заменить секрет webhook', 'Rotate webhook secret')}</button></div>
    </article>)}
    <h3>{t('Последние доставки webhook', 'Recent webhook deliveries')}</h3>
    <p className="muted small">{t('Replay запускает новую попытку доставки того же события. Новый replay доступен только для delivered/dead_letter, до 10 раз, при включённом адресе. Неопределённый запрос можно повторить с прежним ключом. Ключ сохраняется только в этой открытой панели.', 'Replay starts another delivery cycle for the same event. A new replay is available only for delivered/dead_letter, up to 10 times, with the endpoint enabled. An uncertain request can be retried with the same key. The key stays only in this open panel.')}</p>
    {!deliveries.length && <p className="muted">{t('Нет доступных доставок.', 'No accessible deliveries.')}</p>}
    {deliveries.map(item => <article className="access-row" key={item.id} aria-label={`${t('Доставка', 'Delivery')} ${item.id}`}>
      <div><strong>{t('Доставка', 'Delivery')}: {item.id}</strong><code>{t('Событие', 'Event')}: {item.event_id}</code><p><span className={`state ${item.state}`}>{item.state}</span> · {t('Попыток', 'Attempts')}: {item.attempts} · Replay: {item.replay_count}/10</p><p>HTTP: {item.last_http_status ?? '—'} · {t('Ошибка', 'Error')}: {item.last_error ?? '—'}</p></div>
      <div className="access-actions"><button className="quiet" disabled={busy} onClick={() => void perform(async () => setDetail(await api<Delivery>(`/v1/webhook-deliveries/${item.id}`)))}>{t('Подробности доставки', 'Delivery details')}</button><button className="secondary" disabled={busy || !replayAllowed(item)} onClick={() => void perform(() => replay(item))}>{retries[item.id] ? t('Повторить тот же запрос', 'Retry same request') : t('Запросить replay', 'Request replay')}</button></div>
    </article>)}
    {detail && <div className="webhook-detail" aria-label={t('Подробности webhook', 'Webhook details')}><h4>{t('Подробности доставки', 'Delivery details')}</h4><dl><dt>{t('Доставка', 'Delivery')}</dt><dd>{detail.id}</dd><dt>{t('Событие', 'Event')}</dt><dd>{detail.event_id}</dd><dt>{t('Адрес', 'Endpoint')}</dt><dd>{detail.endpoint_id}</dd><dt>{t('Состояние', 'State')}</dt><dd>{detail.state}</dd><dt>{t('Начало цикла', 'Cycle started')}</dt><dd>{date(detail.cycle_started_at)}</dd><dt>{t('Попыток / replay', 'Attempts / replay')}</dt><dd>{detail.attempts} / {detail.replay_count}</dd><dt>{t('HTTP / ошибка', 'HTTP / error')}</dt><dd>{detail.last_http_status ?? '—'} / {detail.last_error ?? '—'}</dd></dl><button className="quiet" onClick={() => setDetail(null)}>{t('Закрыть подробности', 'Close details')}</button></div>}
    {error && <div className="feedback error" role="alert">{error}</div>}{notice && <div className="feedback success" role="status">{notice}</div>}
  </section>;
}
