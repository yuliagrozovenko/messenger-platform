import { useRef, useState } from 'react';
import { date, integer, plain, record, text, Unconfirmed, usePrivatePanel, type PrivateRequest } from './inboxPrivate';
import { useInboxRefresh } from './inboxRefresh';
import './InboxContactConsent.css';

export type ConsentStatus = 'unknown' | 'granted' | 'withdrawn';
type Source = 'conversation' | 'form' | 'written';
type ConsentEvent = { version: number; status: ConsentStatus; source: Source | null; reference: string | null; recorded_at: string | null };
type Consent = { current: ConsentEvent; history: ConsentEvent[] };

export function isConsentStatus(value: unknown): value is ConsentStatus {
  return value === 'unknown' || value === 'granted' || value === 'withdrawn';
}

export function consentLabel(value: ConsentStatus, lang: 'ru' | 'en') {
  if (value === 'granted') return lang === 'ru' ? 'Согласие получено' : 'Consent granted';
  if (value === 'withdrawn') return lang === 'ru' ? 'Согласие отозвано' : 'Consent withdrawn';
  return lang === 'ru' ? 'Согласие отсутствует' : 'No consent recorded';
}

function isSource(value: unknown): value is Source {
  return value === 'conversation' || value === 'form' || value === 'written';
}

function isEvent(value: unknown): value is ConsentEvent {
  if (!record(value) || !integer(value.version) || !isConsentStatus(value.status)) return false;
  if (value.status === 'unknown') return value.version === 0 && value.source === null
    && value.reference === null && value.recorded_at === null;
  return integer(value.version, 1) && (value.source === null || isSource(value.source))
    && (value.reference === null || text(value.reference, 200)) && date(value.recorded_at)
    && (value.status !== 'granted' || Boolean(value.source && value.reference));
}

function readConsent(value: unknown, contact: string): Consent {
  if (!record(value) || value.contact_id !== contact || !isEvent(value.current)
    || !Array.isArray(value.history) || value.history.length > 10 || !value.history.every(isEvent)
    || (value.history[0]?.version ?? 0) !== value.current.version) throw new Unconfirmed();
  return { current: value.current, history: value.history };
}

export default function InboxContactConsent({ account, contact, lang, request, formatDate, name, onChange, onClose, disabled }: {
  account: string; contact: string; lang: 'ru' | 'en'; request: PrivateRequest; formatDate: (value: string) => string;
  name?: string; onChange?: (status: ConsentStatus) => void; onClose?: () => void; disabled?: boolean;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const label = t('Согласие на рассылки', 'Campaign consent');
  const panel = usePrivatePanel(request);
  const [open, setOpen] = useState(Boolean(onClose));
  const [item, setItem] = useState<Consent | null>(null);
  const [status, setStatus] = useState<ConsentStatus>('unknown');
  const [source, setSource] = useState<Source | ''>('');
  const [reference, setReference] = useState('');
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const pending = useRef(false);
  const path = `/v1/accounts/${account}/inbox-contact-consent/${contact}`;
  const sources: Record<Source, string> = {
    conversation: t('Переписка', 'Conversation'), form: t('Форма подписки', 'Signup form'),
    written: t('Письменное согласие', 'Written record'),
  };
  const normalized = reference.trim();
  const valid = status === 'withdrawn' || (status === 'granted' && source && plain(normalized, 200, 800));
  const changed = Boolean(item && (status !== item.current.status || source !== (item.current.source ?? '')
    || normalized !== (item.current.reference ?? '')));

  async function load(update = false) {
    if (pending.current || disabled || (update && (!item || status === 'unknown' || !valid))) return false;
    pending.current = true;
    setBusy(true);
    panel.clearError();
    setSaved(false);
    try {
      const init = update && item ? { method: 'PUT', body: JSON.stringify({ status, source: source || null,
        reference: normalized || null, expected_version: item.current.version }) } : undefined;
      const result = readConsent(await panel.api(path, init), contact);
      if (update && item && (result.current.version !== item.current.version + 1 || result.current.status !== status
        || result.current.source !== (source || null) || result.current.reference !== (normalized || null))) throw new Unconfirmed();
      setItem(result);
      setStatus(result.current.status);
      setSource(result.current.source ?? '');
      setReference(result.current.reference ?? '');
      setSaved(update);
      if (update) onChange?.(result.current.status);
    } catch (failure) { panel.fail(failure); }
    finally {
      pending.current = false;
      if (panel.alive.current) setBusy(false);
    }
  }
  useInboxRefresh(['catalog'], () => load(), open && !item && !panel.error, !busy && !disabled);

  return <div className="inbox-contact-consent">
    {!onClose && <button className="secondary" type="button" aria-expanded={open} disabled={disabled}
      onClick={() => { if (!open) void load(); setOpen(value => !value); }}>{label}</button>}
    {open && <section aria-label={label} className="inbox-consent-panel">
      <div className="inbox-private-heading">
        <h4>{name ?? label}</h4>
        {onClose && <button className="quiet" type="button" onClick={onClose}>{t('Закрыть', 'Close')}</button>}
      </div>
      {busy && !item && <p role="status">{t('Загрузка…', 'Loading…')}</p>}
      {item && <>
        <p><span className={`inbox-consent-badge ${item.current.status}`}>{consentLabel(item.current.status, lang)}</span>
          {item.current.recorded_at && <small className="muted"> {formatDate(item.current.recorded_at)}</small>}</p>
        <form className="inbox-consent-form" onSubmit={event => {
          event.preventDefault();
          if (valid && changed) void load(true);
        }}>
          <label>{t('Статус согласия', 'Consent status')}
            <select value={status} disabled={busy || disabled} onChange={event => {
              const next = event.target.value;
              if (!isConsentStatus(next)) return;
              setStatus(next); setSource(''); setReference(''); setSaved(false);
            }}>
              {item.current.status === 'unknown' && <option value="unknown" disabled>{t('Выберите статус', 'Select status')}</option>}
              <option value="granted">{t('Получено', 'Granted')}</option>
              <option value="withdrawn">{t('Отозвано', 'Withdrawn')}</option>
            </select>
          </label>
          {status !== 'unknown' && <>
            <label>{t('Источник записи', 'Record source')}
              <select value={source} disabled={busy || disabled} required={status === 'granted'}
                onChange={event => { setSource(isSource(event.target.value) ? event.target.value : ''); setSaved(false); }}>
                <option value="">{t('Выберите источник', 'Select source')}</option>
                {(Object.keys(sources) as Source[]).map(option => <option key={option} value={option}>{sources[option]}</option>)}
              </select>
            </label>
            <label className="inbox-consent-wide">{t('Ссылка или номер записи', 'Record link or reference')}
              <input value={reference} maxLength={200} required={status === 'granted'} disabled={busy || disabled}
                onChange={event => { setReference(event.target.value); setSaved(false); }} />
            </label>
          </>}
          <div className="inbox-private-actions inbox-consent-wide">
            <button type="submit" className="primary" disabled={busy || disabled || !valid || !changed
              || item.current.version >= Number.MAX_SAFE_INTEGER}>{t('Сохранить согласие', 'Save consent')}</button>
            <button type="button" className="quiet" disabled={busy || disabled} onClick={() => void load()}>
              {t('Обновить', 'Refresh')}</button>
          </div>
        </form>
        {item.history.length > 0 && <details className="inbox-consent-history">
          <summary>{t('История изменений', 'Change history')}</summary>
          <ul>{item.history.map(entry => <li key={entry.version}>
            <strong>{consentLabel(entry.status, lang)}</strong>
            {entry.recorded_at && <small>{formatDate(entry.recorded_at)}</small>}
            {(entry.source || entry.reference) && <p>{entry.source && sources[entry.source]}
              {entry.source && entry.reference && ' · '}{entry.reference}</p>}
          </li>)}</ul>
        </details>}
      </>}
      {saved && <p role="status">{t('Согласие обновлено.', 'Consent updated.')}</p>}
      {panel.error && <p role="alert" className="feedback error">{panel.error.startsWith('409')
        ? t('Запись изменилась. Загрузите текущий статус.', 'The record changed. Load the current status.')
        : t('Не удалось подтвердить состояние согласия.', 'Could not confirm the consent state.')}</p>}
      {!item && panel.error && <button type="button" className="quiet" disabled={busy || disabled} onClick={() => void load()}>
        {t('Повторить запрос', 'Retry')}</button>}
    </section>}
  </div>;
}
