import { useRef, useState } from 'react';
import { useInboxRefresh } from './inboxRefresh';
import { integer, plain, record, Unconfirmed, usePrivatePanel, type PrivateRequest } from './inboxPrivate';

type AutoReply = { enabled: boolean; schedule: 'always' | 'outside'; reply_text: string | null };
type Policy = AutoReply & { version: number; supported: boolean };

function parsePolicy(value: unknown): Policy {
  if (!record(value) || typeof value.enabled !== 'boolean' || typeof value.supported !== 'boolean'
    || !integer(value.version) || (value.schedule !== 'always' && value.schedule !== 'outside')
    || (value.reply_text !== null && (typeof value.reply_text !== 'string' || !plain(value.reply_text, 4000, 16000)))
    || (value.enabled && value.reply_text === null)) throw new Unconfirmed();
  return value as Policy;
}

export default function InboxAutoReply({ lang, account, request }: {
  lang: 'ru' | 'en'; account: string; request: PrivateRequest;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const [policy, setPolicy] = useState<Policy | null>(null);
  const [draft, setDraft] = useState<AutoReply | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const pending = useRef(false);
  const path = `/v1/accounts/${account}/inbox-auto-reply`;
  const heading = t('Автоответ', 'Automatic reply');
  const value = draft ?? policy;
  const message = value?.reply_text?.trim() || null;
  const valid = value && (message === null ? !value.enabled : plain(message, 4000, 16000));

  function edit(next: AutoReply) { setDraft(next); setSaved(false); }

  async function perform(task: () => Promise<void>, background = false) {
    if (pending.current) return false;
    pending.current = true;
    setBusy(true);
    if (!background) panel.clearError();
    try { await task(); }
    catch (failure) { panel.fail(failure); }
    finally {
      pending.current = false;
      if (panel.alive.current) setBusy(false);
    }
  }

  function load(background = false) {
    return perform(async () => {
      setPolicy(parsePolicy(await panel.api(path, background ? { headers: { 'X-MP-Background': '1' } } : undefined)));
      if (!background) { setDraft(null); setSaved(false); }
    }, background);
  }

  useInboxRefresh(['catalog'], () => load(true), true, !busy && !draft);

  return <section className="panel inbox-routing-teams inbox-auto-reply" aria-label={heading}>
    <div className="inbox-private-heading"><h3>{heading}</h3>
      <button className="quiet" disabled={busy} type="button" onClick={() => void load()}>
        {draft ? t('Сбросить изменения', 'Discard changes') : t('Обновить', 'Refresh')}
      </button>
    </div>
    {!policy && !panel.error && <p>{t('Загрузка…', 'Loading…')}</p>}
    {policy && !policy.supported && <p>{t('Автоответы доступны в аккаунтах симулятора.',
      'Automatic replies are available for simulator accounts.')}</p>}
    {policy?.supported && value && <form onSubmit={event => {
      event.preventDefault();
      if (!draft || busy || !valid || policy.version >= Number.MAX_SAFE_INTEGER) return;
      void perform(async () => {
        const next = parsePolicy(await panel.api(path, { method: 'PUT', body: JSON.stringify({
          enabled: value.enabled, schedule: value.schedule, reply_text: message, expected_version: policy.version,
        }) }));
        if (next.version !== policy.version + 1 || next.enabled !== value.enabled || next.schedule !== value.schedule
          || next.reply_text !== message || !next.supported) throw new Unconfirmed();
        setPolicy(next);
        setDraft(null);
        setSaved(true);
      });
    }}>
      <fieldset disabled={busy}>
        <p className="muted">{t('Автоответ подтверждает получение. Срок ответа оператора продолжает отсчитываться.',
          'The automatic reply acknowledges receipt. The operator’s reply deadline keeps running.')}</p>
        <label className="inbox-check"><input type="checkbox" checked={value.enabled}
          onChange={event => edit({ ...value, enabled: event.target.checked })} />
          {t('Отправлять на первое входящее', 'Send on the first incoming message')}
        </label>
        <label>{t('Когда отправлять', 'When to send')}
          <select value={value.schedule} onChange={event => edit({ ...value,
            schedule: event.target.value === 'outside' ? 'outside' : 'always',
          })}>
            <option value="outside">{t('Вне рабочих часов', 'Outside working hours')}</option>
            <option value="always">{t('В любое время', 'Any time')}</option>
          </select>
        </label>
        <label>{t('Текст автоответа', 'Automatic reply text')}
          <textarea rows={4} maxLength={4000} required={value.enabled} value={value.reply_text ?? ''}
            onChange={event => edit({ ...value, reply_text: event.target.value })} />
        </label>
        <button className="primary" type="submit" disabled={!draft || !valid || policy.version >= Number.MAX_SAFE_INTEGER}>
          {t('Сохранить автоответ', 'Save automatic reply')}
        </button>
      </fieldset>
    </form>}
    {saved && <p role="status">{t('Автоответ сохранён.', 'Automatic reply saved.')}</p>}
    {panel.error && <p role="alert" className="feedback error">{panel.error.startsWith('409')
      ? t('Настройка изменилась. Загрузите текущую версию.', 'The policy changed. Reload the current version.')
      : t('Не удалось подтвердить автоответ.', 'Could not confirm the automatic reply.')}</p>}
  </section>;
}
