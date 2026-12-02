import { useRef, useState } from 'react';
import { integer, nullableDate, record, Unconfirmed, usePrivatePanel, type PrivateRequest } from './inboxPrivate';
import { useInboxRefresh } from './inboxRefresh';

type State = { enabled: boolean; version: number; last_delivered_at: string | null };

function parseState(value: unknown): State {
  if (!record(value) || typeof value.enabled !== 'boolean' || !integer(value.version)
    || !nullableDate(value.last_delivered_at) || (value.enabled && value.version === 0)) throw new Unconfirmed();
  return { enabled: value.enabled, version: value.version, last_delivered_at: value.last_delivered_at };
}

export default function InboxFollowMail({ account, lang, request, formatDate }: {
  account: string; lang: 'ru' | 'en'; request: PrivateRequest; formatDate: (value: string) => string;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const heading = t('Уведомления по почте', 'Email notifications');
  const panel = usePrivatePanel(request);
  const [state, setState] = useState<State | null>(null);
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const path = `/v1/accounts/${account}/inbox-follow-mail`;

  async function load(background = false, change?: State) {
    if (pending.current) return false;
    pending.current = true;
    setBusy(true);
    try {
      const init = change ? { method: 'PUT', body: JSON.stringify({ enabled: !change.enabled, expected_version: change.version }) }
        : background ? { headers: { 'X-MP-Background': '1' } } : {};
      const saved = parseState(await panel.api(path, init));
      if (change && (saved.enabled === change.enabled || saved.version !== change.version + 1)) throw new Unconfirmed();
      setState(saved);
      panel.clearError();
    } catch (failure) {
      if (panel.alive.current) { setState(null); panel.fail(failure); }
    } finally {
      pending.current = false;
      if (panel.alive.current) setBusy(false);
    }
  }

  useInboxRefresh(['attention'], () => load(true), true, !busy);

  return <section className="inbox-follow-mail" aria-label={heading}>
    <div className="inbox-private-heading"><h4>{heading}</h4>
      <button className="quiet" type="button" disabled={busy} onClick={() => void load()}>
        {t('Обновить статус писем', 'Refresh email status')}</button>
    </div>
    <p>{t('Сводка новых входящих по вашим подпискам приходит на подтверждённый адрес профиля до одного раза в час.',
      'A summary of new messages in followed conversations goes to your verified profile email up to once an hour.')}</p>
    {state && <div className="inbox-follow-mail-actions">
      <span className={state.enabled ? 'enabled' : undefined} role="status">{state.enabled ? t('Включены', 'On') : t('Выключены', 'Off')}</span>
      <button className="secondary" type="button" disabled={busy || state.version >= Number.MAX_SAFE_INTEGER}
        onClick={() => void load(false, state)}>
        {state.enabled ? t('Выключить письма', 'Turn off emails') : t('Включить письма', 'Turn on emails')}</button>
    </div>}
    {state?.last_delivered_at && <small>{t('Последняя сводка', 'Last summary')} {formatDate(state.last_delivered_at)}</small>}
    {busy && !state && <p role="status">{t('Загрузка…', 'Loading…')}</p>}
    {panel.error && <p className="feedback error" role="alert">
      {t('Не удалось подтвердить настройки. Обновите статус.', 'Could not confirm settings. Refresh the status.')}
    </p>}
  </section>;
}
