import { useRef, useState } from 'react';
import { plain, record, text, Unconfirmed, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';

type Source = 'saved_reply' | 'article';
type Suggestion = { source: Source; id: string; revision: string; title: string; preview: string; partial: boolean };

function isSuggestion(value: unknown): value is Suggestion {
  return record(value) && (value.source === 'saved_reply' || value.source === 'article') && uuid(value.id)
    && typeof value.revision === 'string' && /^\d{1,20}(?:\.\d{1,6})?$/.test(value.revision)
    && text(value.title, 120) && text(value.preview, 240) && typeof value.partial === 'boolean';
}

export default function InboxReplySuggestions({ lang, conversation, request, disabled, onInsert }: {
  lang: 'ru' | 'en'; conversation: string; request: PrivateRequest; disabled: boolean; onInsert: (body: string) => void;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<Suggestion[] | null>(null);
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const path = `/v1/conversations/${conversation}/reply-suggestions`;
  const heading = t('Подсказки для ответа', 'Reply suggestions');

  async function perform(task: () => Promise<void>) {
    if (pending.current || disabled) return;
    pending.current = true;
    setBusy(true);
    panel.clearError();
    try { await task(); }
    catch (failure) { panel.fail(failure); }
    finally {
      pending.current = false;
      if (panel.alive.current) setBusy(false);
    }
  }

  function search(keywords: string | null) {
    return perform(async () => {
      setResults(null);
      const result = await panel.api(path, { method: 'POST', body: JSON.stringify({ query: keywords }) });
      if (!record(result) || result.conversation_id !== conversation || !Array.isArray(result.items)
        || result.items.length > 6 || !result.items.every(isSuggestion)) throw new Unconfirmed();
      setResults(result.items);
    });
  }

  function choose({ source, id, revision, partial }: Suggestion) {
    return perform(async () => {
      const value = await panel.api(path + '/resolve', { method: 'POST', body: JSON.stringify({ source, id, revision }) });
      if (!record(value) || value.source !== source || value.id !== id || value.revision !== revision
        || value.partial !== partial || typeof value.body !== 'string' || !plain(value.body, 4000, 16000)) throw new Unconfirmed();
      onInsert(value.body);
    });
  }

  return <section className="inbox-reply-suggestions" aria-label={heading}>
    <button className="secondary" type="button" aria-expanded={open} disabled={disabled || busy} onClick={() => {
      setOpen(!open);
      if (!open) void search(query.trim() || null);
    }}>{heading}</button>
    {open && <div className="inbox-suggestion-panel">
      <form className="inbox-suggestion-search" onSubmit={event => {
        event.preventDefault();
        if (query.trim()) void search(query.trim());
      }}>
        <label>{t('Ключевые слова', 'Keywords')}
          <input type="search" value={query} maxLength={160} disabled={busy || disabled} onChange={event => setQuery(event.target.value)} />
        </label>
        <button className="secondary" type="submit" disabled={busy || disabled || !query.trim()}>{t('Найти', 'Search')}</button>
        <button className="quiet" type="button" disabled={busy || disabled} onClick={() => {
          setQuery(''); void search(null);
        }}>{t('По сообщению клиента', 'Use customer message')}</button>
      </form>
      {busy && !results && <p role="status">{t('Ищем подсказки…', 'Looking for suggestions…')}</p>}
      {results?.length === 0 && <p role="status">{t('Подходящих подсказок нет. Попробуйте другие слова.',
        'No matching suggestions. Try different keywords.')}</p>}
      {panel.error && <p className="feedback error" role="alert">{panel.error.startsWith('409')
        ? t('Подсказка или диалог изменились. Обновите результаты поиска.', 'The suggestion or conversation changed. Refresh the results.')
        : t('Не удалось получить подсказку. Повторите поиск.', 'Could not load a suggestion. Try searching again.')}</p>}
      {Boolean(results?.length) && <ul className="inbox-suggestion-results">
        {results?.map(item => <li key={`${item.source}:${item.id}`}>
          <div>
            <small>{item.source === 'saved_reply' ? t('Шаблон ответа', 'Saved reply')
              : item.partial ? t('Фрагмент статьи', 'Article excerpt') : t('База знаний', 'Knowledge base')}</small>
            <h4>{item.title}</h4>
            <p>{item.preview}</p>
          </div>
          <button type="button" className="secondary" disabled={busy || disabled} onClick={() => void choose(item)}
            aria-label={t('Использовать', 'Use suggestion') + ' ' + item.title}>
            {t('Использовать', 'Use suggestion')}
          </button>
        </li>)}
      </ul>}
    </div>}
  </section>;
}
