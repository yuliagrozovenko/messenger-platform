import { useRef, useState } from 'react';
import { useInboxRefresh } from './inboxRefresh';
import { date, record, text, Unconfirmed, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';

type Entry = { id: string; destination_kind: 'chat' | 'user'; destination_id: string;
  status: 'open' | 'resolved'; activity_at: string };

function isEntry(value: unknown): value is Entry {
  return record(value) && uuid(value.id) && (value.destination_kind === 'chat' || value.destination_kind === 'user')
    && text(value.destination_id, 512) && value.destination_id.length > 0
    && (value.status === 'open' || value.status === 'resolved') && date(value.activity_at);
}

export default function InboxContactHistory({ lang, account, contact, current, request, formatDate, onOpen, disabled }: {
  lang: 'ru' | 'en'; account: string; contact: string; current: string; request: PrivateRequest;
  formatDate: (value: string) => string; onOpen: (id: string) => void; disabled: boolean;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const [open, setOpen] = useState(false);
  const [entries, setEntries] = useState<Entry[] | null>(null);
  const [next, setNext] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [paged, setPaged] = useState(false);
  const pending = useRef(false);

  async function load(cursor: string | null, background = false) {
    if (pending.current) return false;
    pending.current = true;
    setBusy(true);
    if (!background) panel.clearError();
    try {
      const path = `/v1/accounts/${account}/inbox-contact-history/${contact}`;
      const data = await panel.api(cursor ? `${path}?cursor=${encodeURIComponent(cursor)}` : path,
        background ? { headers: { 'X-MP-Background': '1' } } : undefined);
      if (!record(data) || data.contact_id !== contact || !Array.isArray(data.items)
        || data.items.length > 30 || !data.items.every(isEntry)
        || (data.next_cursor !== null && (!text(data.next_cursor, 256) || !data.next_cursor))) throw new Unconfirmed();
      const items = data.items;
      setEntries(prior => cursor ? [...new Map([...(prior ?? []), ...items].map(item => [item.id, item])).values()] : items);
      setNext(data.next_cursor);
      setPaged(Boolean(cursor));
      panel.clearError();
    } catch (failure) {
      panel.fail(failure);
    } finally {
      pending.current = false;
      if (panel.alive.current) setBusy(false);
    }
  }

  // Keep the older pages in view until the operator explicitly reloads history.
  useInboxRefresh(['list'], () => load(null, true), open && !paged, !busy);
  const title = t('История обращений', 'Conversation history');
  return <div className="inbox-contact-history">
    <button className="secondary" type="button" aria-expanded={open} onClick={() => {
      if (!open) void load(null);
      setOpen(value => !value);
    }}>{title}</button>
    {open && <section aria-label={title} aria-busy={busy}>
      {busy && !entries && <p>{t('Загрузка…', 'Loading…')}</p>}
      {entries?.length === 0 && <p>{t('У контакта пока нет диалогов.', 'This contact has no conversations yet.')}</p>}
      {Boolean(entries?.length) && <ul>
        {entries?.map(item => <li key={item.id}>
          <div>
            <strong>{item.destination_kind === 'chat' ? t('Чат', 'Chat') : t('Пользователь', 'User')} · {item.destination_id}</strong>
            <small>{item.status === 'open' ? t('Открыт', 'Open') : t('Решён', 'Resolved')} · {formatDate(item.activity_at)}</small>
          </div>
          {item.id === current ? <span>{t('Текущий диалог', 'Current conversation')}</span> :
            <button type="button" className="quiet" disabled={disabled}
              onClick={() => onOpen(item.id)}>{t('Открыть диалог', 'Open conversation')}</button>}
        </li>)}
      </ul>}
      {panel.error && <p role="alert" className="feedback error">
        {t('Не удалось загрузить историю.', 'Could not load conversation history.')}
      </p>}
      <div className="inbox-contact-history-actions">
        <button type="button" className="quiet" disabled={busy} onClick={() => void load(null)}>
          {t('Обновить историю', 'Refresh history')}
        </button>
        {next && <button type="button" className="secondary" disabled={busy} onClick={() => void load(next)}>
          {t('Ранние диалоги', 'Earlier conversations')}
        </button>}
      </div>
    </section>}
  </div>;
}
