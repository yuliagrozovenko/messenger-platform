import { useRef, useState } from 'react';
import { type Mention, type PrivateRequest, mention, page, usePrivatePanel } from './inboxPrivate';
import { useInboxRefresh } from './inboxRefresh';

const LIMIT = 10;

export default function InboxNotifications({ lang, account, request, formatDate, onOpen, navigationDisabled }: {
  lang: 'ru' | 'en'; account: string; request: PrivateRequest;
  formatDate: (value: string) => string;
  onOpen: (conversationId: string, noteId: string, mentionId: string) => void;
  navigationDisabled: boolean;
}) {
  const ru = lang === 'ru';
  const panel = usePrivatePanel(request);
  const [enabled, setEnabled] = useState(false);
  const [open, setOpen] = useState(false);
  const [latest, setLatest] = useState<{ items: Mention[]; more: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);

  async function load(background = false) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    try {
      const query = new URLSearchParams({ account_id: account, unseen: 'true', limit: String(LIMIT) });
      const result = page(await panel.api(`/v1/inbox-mentions?${query}`,
        background ? { headers: { 'X-MP-Background': '1' } } : {}), item => mention(item, account), LIMIT);
      if (panel.alive.current) {
        setLatest({items: result.items, more: result.has_more});
        panel.clearError();
      }
    } catch (failure) {
      if (panel.alive.current && !['context_changed', 'request_replaced'].includes((failure as Error).message)) {
        setLatest(null);
        panel.fail(failure);
      }
    } finally {
      pending.current = false;
      if (panel.alive.current) setBusy(false);
    }
  }

  useInboxRefresh(['mentions'], async () => { await load(true); }, enabled, !busy);

  const title = ru ? 'Уведомления' : 'Notifications';
  const count = latest?.items.length ?? 0;
  const badge = count ? `${count}${latest?.more ? '+' : ''}` : '';
  return <div className="inbox-notifications">
    <button className="secondary inbox-notification-toggle" type="button" aria-label={title} aria-expanded={open}
      aria-controls={open ? 'inbox-notification-panel' : undefined}
      onClick={() => {
        if (!open) {setEnabled(true);void load();}
        setOpen(value => !value);
      }}>
      {title}{badge && <span className="inbox-notification-badge" aria-hidden="true">{badge}</span>}
    </button>
    <span className="inbox-notification-announcement" aria-live="polite">
      {badge && (ru ? `Непросмотренные упоминания: ${badge}` : `Unseen mentions: ${badge}`)}
    </span>
    {open && <section id="inbox-notification-panel" className="panel inbox-notification-panel" aria-label={title}>
      <div className="inbox-private-heading">
        <h3>{ru ? 'Новые упоминания' : 'New mentions'}</h3>
        <button className="quiet" type="button" disabled={busy} onClick={() => void load()}>
          {ru ? 'Обновить уведомления' : 'Refresh notifications'}
        </button>
      </div>
      {busy && !latest && <p>{ru ? 'Загрузка…' : 'Loading…'}</p>}
      {latest && (count ? <ul>
        {latest.items.map(item => <li key={item.id}>
          <div><p>{item.preview ?? (ru ? 'Упоминание во внутренней заметке' : 'Mention in an internal note')}</p>
            <time dateTime={item.created_at}>{formatDate(item.created_at)}</time></div>
          <button className="secondary" type="button" disabled={navigationDisabled} onClick={() => {
            setOpen(false);
            onOpen(item.conversation_id, item.note_id, item.id);
          }}>{ru ? 'Открыть заметку' : 'Open note'}</button>
        </li>)}
      </ul> : <p>{ru ? 'Новых упоминаний нет.' : 'No new mentions.'}</p>)}
      {latest?.more && <p>{ru ? 'Показаны 10 последних. Полный список доступен в разделе «Совместная работа».'
        : 'Showing the latest 10. The full list is in Collaboration.'}</p>}
      {panel.error && <p role="alert" className="feedback error">
        {ru ? 'Не удалось загрузить уведомления.' : 'Could not load notifications.'}
      </p>}
    </section>}
  </div>;
}
