import { useState } from 'react';
import { integer, record, Unconfirmed } from './inboxPrivate';

const labels = {
  low: { ru: 'Низкий', en: 'Low' },
  normal: { ru: 'Обычный', en: 'Normal' },
  high: { ru: 'Высокий', en: 'High' },
  urgent: { ru: 'Срочный', en: 'Urgent' },
};

type Value = keyof typeof labels;
type Language = 'ru' | 'en';
export type Priority = { value: Value; version: number; can_edit: boolean };

function isValue(value: unknown): value is Value {
  return typeof value === 'string' && Object.hasOwn(labels, value);
}

export { labels as priorityLabels, isValue as isPriorityValue };

export function parsePriority(value: unknown): Priority {
  if (!record(value) || !isValue(value.value) || !integer(value.version) || typeof value.can_edit !== 'boolean'
    || (value.version === 0 && value.value !== 'normal')) throw new Unconfirmed();
  return { value: value.value, version: value.version, can_edit: value.can_edit };
}

export function PriorityBadge({ value, lang }: { value: Value; lang: Language }) {
  return <span className={`inbox-priority-badge priority-${value}`}>{lang === 'ru' ? 'Приоритет' : 'Priority'}: {labels[value][lang]}</span>;
}

export default function InboxPriority({ priority, lang, disabled, onSave }: {
  priority: Priority; lang: Language; disabled: boolean; onSave: (value: Value, version: number) => Promise<void>;
}) {
  const [draft, setDraft] = useState<{ value: Value; version: number } | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState('');
  const stale = draft !== null && draft.version !== priority.version;
  const value = draft && !stale ? draft.value : priority.value;
  const locked = working || disabled || priority.version >= Number.MAX_SAFE_INTEGER;
  const conflict = lang === 'ru' ? 'Приоритет изменился. Выберите значение заново.' : 'The priority changed. Select a value again.';

  if (!priority.can_edit) return <div className="inbox-priority"><PriorityBadge lang={lang} value={priority.value} /></div>;

  return <form className="inbox-priority" onSubmit={async event => {
    event.preventDefault();
    if (locked || stale || value === priority.value) return;
    setWorking(true);
    setError('');
    try {
      await onSave(value, priority.version);
      setDraft(null);
    } catch (failure) {
      const problem = failure as { code?: string; message?: string };
      if (problem.code === 'priority_version_conflict') setError(conflict);
      else if (!['context_changed', 'access_changed'].includes(problem.message ?? '')) {
        setError(lang === 'ru' ? 'Не удалось подтвердить приоритет.' : 'Could not confirm the priority.');
      }
    } finally {
      setWorking(false);
    }
  }}>
    <label>{lang === 'ru' ? 'Приоритет диалога' : 'Conversation priority'}
      <select value={value} disabled={locked} onChange={event => {
        const next = event.target.value;
        if (isValue(next)) { setDraft({ value: next, version: priority.version }); setError(''); }
      }}>
        {Object.entries(labels).map(([key, label]) => <option key={key} value={key}>{label[lang]}</option>)}
      </select>
    </label>
    <button className="secondary" disabled={locked || stale || value === priority.value}>
      {lang === 'ru' ? 'Сохранить приоритет' : 'Save priority'}
    </button>
    {(error || stale) && <p className="feedback error" role="alert">{error || conflict}</p>}
  </form>;
}
