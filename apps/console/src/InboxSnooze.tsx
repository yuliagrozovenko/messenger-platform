import { useState } from 'react';
import { date, integer, record, Unconfirmed } from './inboxPrivate';

export type Snooze = { until: string | null; version: number; can_edit: boolean };

export function parseSnooze(value: unknown): Snooze {
  if (!record(value) || !integer(value.version) || typeof value.can_edit !== 'boolean'
    || (value.until !== null && (!date(value.until) || value.version === 0))) throw new Unconfirmed();
  return { until: value.until, version: value.version, can_edit: value.can_edit };
}

export default function InboxSnooze({ snooze, lang, disabled, formatDate, onSave }: {
  snooze: Snooze; lang: 'ru' | 'en'; disabled: boolean; formatDate: (value: string) => string;
  onSave: (until: string | null) => Promise<void>;
}) {
  const [wakeAt, setWakeAt] = useState('');
  const [working, setWorking] = useState(false);
  const [error, setError] = useState('');
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const locked = working || disabled || snooze.version >= Number.MAX_SAFE_INTEGER;

  async function save(until: string | null) {
    if (locked) return;
    if (until !== null && (!date(until) || Date.parse(until) <= Date.now())) {
      setError(t('Выберите будущее время.', 'Choose a future time.'));
      return;
    }
    setWorking(true);
    setError('');
    try {
      await onSave(until);
      setWakeAt('');
    } catch (failure) {
      const problem = failure as { status?: number; message?: string; code?: string };
      if (problem.status === 409) {
        setWakeAt('');
        setError(t('Диалог изменился. Проверьте его и повторите действие.', 'The conversation changed. Review it and try again.'));
      } else if (problem.code === 'snooze_in_past') {
        setError(t('Выберите будущее время.', 'Choose a future time.'));
      } else if (!['context_changed', 'access_changed'].includes(problem.message ?? '')) {
        setError(t('Не удалось подтвердить действие.', 'Could not confirm the action.'));
      }
    } finally {
      setWorking(false);
    }
  }

  if (!snooze.can_edit && !snooze.until) return null;

  return <section className="inbox-snooze" aria-label={t('Отложенный диалог', 'Snoozed conversation')}>
    {snooze.until && <p className="inbox-snooze-until">{t('Отложен до', 'Snoozed until')} {formatDate(snooze.until)}</p>}
    {snooze.can_edit && <form onSubmit={event => {
      event.preventDefault();
      if (wakeAt) void save(`${wakeAt}:00Z`);
    }}>
      <label>{t('Отложить до (UTC)', 'Snooze until (UTC)')}
        <input type="datetime-local" value={wakeAt} disabled={locked} onChange={event => setWakeAt(event.target.value)} />
      </label>
      <button className="secondary" disabled={locked || !wakeAt}>{t('Отложить диалог', 'Snooze conversation')}</button>
      {snooze.until && <button className="quiet" type="button" disabled={locked} onClick={() => void save(null)}>
        {t('Вернуть сейчас', 'Resume now')}
      </button>}
    </form>}
    {error && <p className="feedback error" role="alert">{error}</p>}
  </section>;
}
