import { useState } from 'react';
import InboxConfirm from './InboxConfirm';
import { useInboxRefresh } from './inboxRefresh';
import { date, integer, record, text, Unconfirmed, usePrivateCommand, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';

export type MergeSummary = { merged_into: string | null; has_sources: boolean; can_merge: boolean };
type Reference = { id: string; destination_kind: 'chat' | 'user'; destination_id: string };
type Source = Reference & { merged_at: string };
type Target = Reference & { control_version: number };
type Language = 'ru' | 'en';

export function parseMerge(value: unknown): MergeSummary {
  if (!record(value) || (value.merged_into !== null && !uuid(value.merged_into))
    || typeof value.has_sources !== 'boolean' || typeof value.can_merge !== 'boolean'
    || (value.can_merge && (value.merged_into !== null || value.has_sources))) throw new Unconfirmed();
  return { merged_into: value.merged_into, has_sources: value.has_sources, can_merge: value.can_merge };
}

function isReference(value: unknown): value is Reference & Record<string, unknown> {
  return record(value) && uuid(value.id) && (value.destination_kind === 'chat' || value.destination_kind === 'user')
    && text(value.destination_id, 512) && value.destination_id.length > 0;
}

function referenceLabel(entry: Reference, lang: Language) {
  const kind = entry.destination_kind === 'chat' ? (lang === 'ru' ? 'Чат' : 'Chat')
    : (lang === 'ru' ? 'Пользователь' : 'User');
  return `${kind} · ${entry.destination_id}`;
}

function MergedSources({ lang, path, request, formatDate, onOpen, disabled }: {
  lang: Language; path: string; request: PrivateRequest; formatDate: (value: string) => string;
  onOpen: (id: string) => void; disabled: boolean;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const [items, setItems] = useState<Source[] | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function load(next: string | null, background = false) {
    setLoading(true);
    try {
      const url = next ? `${path}?cursor=${encodeURIComponent(next)}` : path;
      const data = await panel.api(url, background ? { headers: { 'X-MP-Background': '1' } } : undefined);
      if (!record(data) || !Array.isArray(data.items) || data.items.length > 30
        || !data.items.every((item): item is Source => isReference(item) && date(item.merged_at))
        || (data.next_cursor !== null && (!text(data.next_cursor, 256) || !data.next_cursor))) throw new Unconfirmed();
      const page = data.items;
      setItems(prior => next ? [...new Map([...(prior ?? []), ...page].map(item => [item.id, item])).values()] : page);
      setCursor(data.next_cursor);
      panel.clearError();
    } catch (failure) {
      panel.fail(failure);
    } finally {
      if (panel.alive.current) setLoading(false);
    }
  }

  useInboxRefresh(['list', 'thread'], () => load(null, true), true, !loading);
  const title = t('Присоединённые диалоги', 'Merged conversations');
  return <section className="inbox-merge-sources" aria-label={title} aria-busy={loading}>
    <h3>{title}</h3>
    {!items && !panel.error && <p>{t('Загрузка…', 'Loading…')}</p>}
    {items?.length === 0 && <p>{t('Активных объединений нет.', 'There are no active merges.')}</p>}
    {items && items.length > 0 && <ul>
      {items.map(item => <li key={item.id}>
        <div><strong>{referenceLabel(item, lang)}</strong><small>{formatDate(item.merged_at)}</small></div>
        <button type="button" className="quiet" disabled={disabled} onClick={() => onOpen(item.id)}>
          {t('Открыть историю', 'Open history')}
        </button>
      </li>)}
    </ul>}
    {panel.error && <p role="alert" className="feedback error">
      {t('Не удалось загрузить присоединённые диалоги.', 'Could not load merged conversations.')}
      <button type="button" className="quiet" disabled={loading} onClick={() => void load(null)}>{t('Повторить', 'Retry')}</button>
    </p>}
    {cursor && <button type="button" className="secondary" disabled={loading} onClick={() => void load(cursor)}>
      {t('Ещё диалоги', 'More conversations')}
    </button>}
  </section>;
}

export default function InboxMerge({ lang, account, conversation, summary, version, inboundSequence, request,
  formatDate, onOpen, onRefresh, disabled }: {
  lang: Language; account: string; conversation: string; summary: MergeSummary; version: number; inboundSequence: number;
  request: PrivateRequest; formatDate: (value: string) => string; onOpen: (id: string) => void;
  onRefresh: () => void; disabled: boolean;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<{ items: Target[]; has_more: boolean } | null>(null);
  const [selection, setSelection] = useState('');
  const [searching, setSearching] = useState(false);
  const [confirmation, setConfirmation] = useState<{ target: Target; version: number; inbound: number } | null>(null);
  const [conflict, setConflict] = useState(false);
  const path = `/v1/accounts/${account}/inbox-merges/${conversation}`;
  const command = usePrivateCommand(panel.api, panel.fail, async (submission, data) => {
    if (!record(data) || data.id !== submission.key || data.source_id !== conversation
      || !uuid(data.target_id) || data.target_id !== submission.body.target_id || !date(data.merged_at)) throw new Unconfirmed();
    onRefresh();
    onOpen(data.target_id);
  }, () => {
    setConflict(true);
    setSelection('');
    onRefresh();
  });
  const locked = disabled || searching || command.pending;
  const selected = results?.items.find(item => item.id === selection);

  async function find(value: string) {
    setSearching(true);
    setSelection('');
    setResults(null);
    setConflict(false);
    panel.clearError();
    try {
      const data = await panel.api(`/v1/accounts/${account}/inbox-merge-targets/${conversation}?q=${encodeURIComponent(value.trim())}`);
      if (!record(data) || typeof data.has_more !== 'boolean' || !Array.isArray(data.items) || data.items.length > 20
        || !data.items.every((item): item is Target => isReference(item) && item.id !== conversation
          && integer(item.control_version, 1))) throw new Unconfirmed();
      setResults({ items: data.items, has_more: data.has_more });
    } catch (failure) {
      panel.fail(failure);
    } finally {
      if (panel.alive.current) setSearching(false);
    }
  }

  if (!summary.can_merge && !summary.merged_into && !summary.has_sources && !command.pending) return null;

  return <section className="inbox-merge" aria-label={t('Объединение диалогов', 'Conversation merge')}>
    {summary.merged_into && <div className="inbox-merge-actions">
      <span>{t('Диалог присоединён к основному.', 'This conversation was merged into a primary conversation.')}</span>
      <button className="secondary" type="button" disabled={disabled} onClick={() => {
        if (summary.merged_into) onOpen(summary.merged_into);
      }}>{t('Открыть основной диалог', 'Open primary conversation')}</button>
    </div>}
    {summary.has_sources && <MergedSources lang={lang} path={path + '/sources'} request={request}
      formatDate={formatDate} onOpen={onOpen} disabled={disabled} />}
    {summary.can_merge && <>
      <button className="secondary" type="button" disabled={locked} aria-expanded={open} onClick={() => {
        setOpen(value => !value);
        if (!open) void find(query);
      }}>{t('Объединить с диалогом', 'Merge into another conversation')}</button>
      {open && <div className="inbox-merge-editor">
        <form className="inbox-merge-actions" onSubmit={event => {event.preventDefault();if (!locked) void find(query);}}>
          <label>{t('ID чата или пользователя', 'Chat or user ID')}
            <input maxLength={512} value={query} disabled={locked} onChange={event => setQuery(event.target.value)} />
          </label>
          <button className="secondary" disabled={locked}>{t('Найти диалог', 'Find conversation')}</button>
        </form>
        {results?.items.length === 0 && <p>{t('Подходящих открытых диалогов нет.', 'No matching open conversations.')}</p>}
        {results && results.items.length > 0 && <div className="inbox-merge-actions">
          <label>{t('Основной диалог', 'Primary conversation')}
            <select aria-label={t('Основной диалог', 'Primary conversation')} value={selection} disabled={locked}
              onChange={event => setSelection(event.target.value)}>
              <option value="">{t('Выберите диалог', 'Select a conversation')}</option>
              {results.items.map(item => <option value={item.id} key={item.id}>{referenceLabel(item, lang)}</option>)}
            </select>
          </label>
          <button className="primary" type="button" disabled={locked || !selected} onClick={() => {
            if (selected) setConfirmation({ target: selected, version, inbound: inboundSequence });
          }}>{t('Объединить', 'Merge')}</button>
        </div>}
        {results?.has_more && <p>{t('Уточните запрос по ID, чтобы найти остальные диалоги.', 'Refine the ID search to find other conversations.')}</p>}
      </div>}
    </>}
    {confirmation && <InboxConfirm lang={lang} title={t('Подтвердить объединение', 'Confirm merge')}
      onCancel={() => setConfirmation(null)} onConfirm={() => {
        const intent = confirmation;
        setConfirmation(null);
        if (locked || !summary.can_merge) return;
        const id = crypto.randomUUID();
        void command.run({ path, method: 'POST', key: id, body: { id, target_id: intent.target.id,
          source_version: intent.version, source_inbound_sequence: intent.inbound,
          target_version: intent.target.control_version } });
      }}>
      <p>{referenceLabel(confirmation.target, lang)}</p>
      <p>{t('Исходный диалог закроется. Его переписку можно открыть из основного диалога.',
        'The source conversation will close. Its history will be available from the primary conversation.')}</p>
    </InboxConfirm>}
    {conflict && <p className="feedback error" role="alert">
      {t('Диалоги изменились. Обновите результаты поиска перед повторным выбором.',
        'The conversations changed. Refresh the search results before selecting again.')}
    </p>}
    {panel.error && !conflict && <p className="feedback error" role="alert">
      {t('Не удалось подтвердить объединение.', 'Could not confirm the merge.')}
    </p>}
    {command.pending && !command.working && <button className="secondary" type="button" disabled={disabled}
      onClick={command.retry}>{t('Повторить прежний запрос', 'Retry the previous request')}</button>}
  </section>;
}
