import { useRef, useState } from 'react';
import { type Mention, type PrivateRequest, mention, nullableDate, page, record, text, Unconfirmed,
  usePrivatePanel, uuid } from './inboxPrivate';
import { useInboxRefresh } from './inboxRefresh';
import InboxFollowMail from './InboxFollowMail';

const LIMIT = 10;
const followsPath = (account: string) => `/v1/accounts/${account}/inbox-follows`;
type Follow = { id: string; destination: { kind: 'chat' | 'user'; id: string }; unseen: boolean;
  last_inbound_at: string | null; last_inbound_message_id: string | null };

function parseFollows(value: unknown): Follow[] {
  if (!record(value) || !Array.isArray(value.items) || value.items.length > 100) throw new Unconfirmed();
  return value.items.map(item => {
    if (!record(item) || !uuid(item.id) || !record(item.destination) || !text(item.destination.id, 512)
      || (item.destination.kind !== 'chat' && item.destination.kind !== 'user') || typeof item.unseen !== 'boolean'
      || !nullableDate(item.last_inbound_at)
      || (item.last_inbound_message_id !== null && !uuid(item.last_inbound_message_id))) throw new Unconfirmed();
    return item as unknown as Follow;
  });
}

export function InboxFollowButton({ lang, account, conversation, following, request, onChanged }: {
  lang: 'ru' | 'en'; account: string; conversation: string; following: boolean; request: PrivateRequest;
  onChanged: (conversation: string, following: boolean) => void;
}) {
  const ru = lang === 'ru';
  const panel = usePrivatePanel(request);
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);

  async function change() {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    panel.clearError();
    try {
      await panel.api(`${followsPath(account)}/${conversation}`, { method: following ? 'DELETE' : 'PUT' });
      onChanged(conversation, !following);
    } catch (failure) { panel.fail(failure); }
    finally {
      pending.current = false;
      if (panel.alive.current) setBusy(false);
    }
  }

  return <div>
    <button className="secondary" type="button" disabled={busy} onClick={() => void change()}>
      {following ? (ru ? 'Отписаться от диалога' : 'Unfollow conversation')
        : (ru ? 'Следить за диалогом' : 'Follow conversation')}
    </button>
    {panel.error && <p className="feedback error" role="alert">{panel.error.includes('inbox_follows_limit')
      ? (ru ? 'Достигнут лимит в 100 подписок на этот аккаунт.' : 'This account has reached the 100-subscription limit.')
      : (ru ? 'Не удалось подтвердить подписку. Повторите действие.' : 'Could not confirm the subscription. Try again.')}</p>}
  </div>;
}

export default function InboxNotifications({ lang, account, request, formatDate, onOpen, navigationDisabled, followsAvailable, followMailAvailable }: {
  lang: 'ru' | 'en'; account: string; request: PrivateRequest;
  formatDate: (value: string) => string;
  onOpen: (conversationId: string, noteId?: string, mentionId?: string, messageId?: string) => void;
  navigationDisabled: boolean; followsAvailable: boolean; followMailAvailable: boolean;
}) {
  const ru = lang === 'ru';
  const panel = usePrivatePanel(request);
  const [enabled, setEnabled] = useState(false);
  const [open, setOpen] = useState(false);
  const [latest, setLatest] = useState<{ items: Mention[]; more: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const followsPanel = usePrivatePanel(request);
  const [follows, setFollows] = useState<Follow[] | null>(null);
  const [loadingFollows, setLoadingFollows] = useState(false);
  const followsPending = useRef(false);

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

  async function loadFollows(background = false) {
    if (followsPending.current) return false;
    followsPending.current = true;
    setLoadingFollows(true);
    try {
      const items = parseFollows(await followsPanel.api(followsPath(account),
        background ? { headers: { 'X-MP-Background': '1' } } : {}));
      setFollows(items);
      followsPanel.clearError();
    } catch (failure) { followsPanel.fail(failure); }
    finally {
      followsPending.current = false;
      if (followsPanel.alive.current) setLoadingFollows(false);
    }
  }

  useInboxRefresh(['mentions'], async () => { await load(true); }, enabled, !busy);
  useInboxRefresh(['attention'], async () => await loadFollows(true), followsAvailable, !loadingFollows);

  const title = ru ? 'Уведомления' : 'Notifications';
  const count = latest?.items.length ?? 0;
  const unreadFollows = followsAvailable ? follows?.filter(item => item.unseen).length ?? 0 : 0;
  const badge = count + unreadFollows > 0 ? `${count + unreadFollows}${latest?.more ? '+' : ''}` : '';
  return <div className="inbox-notifications">
    <button className="secondary inbox-notification-toggle" type="button" aria-label={title} aria-expanded={open}
      aria-controls={open ? 'inbox-notification-panel' : undefined}
      onClick={() => {
        if (!open) {
          setEnabled(true);
          void load();
          if (followsAvailable) void loadFollows();
        }
        setOpen(value => !value);
      }}>
      {title}{badge && <span className="inbox-notification-badge" aria-hidden="true">{badge}</span>}
    </button>
    <span className="inbox-notification-announcement" aria-live="polite">
      {count > 0 && (ru ? `Непросмотренные упоминания: ${count}${latest?.more ? '+' : ''}`
        : `Unseen mentions: ${count}${latest?.more ? '+' : ''}`)}
      {unreadFollows > 0 && (ru ? ` Входящие в диалогах по подписке: ${unreadFollows}`
        : ` Followed conversations with new messages: ${unreadFollows}`)}
    </span>
    {open && <section id="inbox-notification-panel" className="panel inbox-notification-panel" aria-label={title}>
      <div className="inbox-private-heading">
        <h3>{ru ? 'Новые упоминания' : 'New mentions'}</h3>
        <button className="quiet" type="button" disabled={busy || loadingFollows} onClick={() => {
          void load();
          if (followsAvailable) void loadFollows();
        }}>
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
      {followsAvailable && <section className="inbox-notification-follows"
        aria-label={ru ? 'Подписки на диалоги' : 'Followed conversations'}>
        <h3>{ru ? 'Подписки на диалоги' : 'Followed conversations'}</h3>
        {loadingFollows && !follows && <p>{ru ? 'Загрузка…' : 'Loading…'}</p>}
        {follows?.length ? <ul>{follows.map(item => <li key={item.id}>
          <div>
            <p><strong>{item.destination.kind}:{item.destination.id}</strong></p>
            {item.unseen && <span className="inbox-notification-badge">{ru ? 'Новое входящее' : 'New incoming message'}</span>}{' '}
            {item.last_inbound_at && <time dateTime={item.last_inbound_at}>{formatDate(item.last_inbound_at)}</time>}
          </div>
          <button className="secondary" type="button" disabled={navigationDisabled} onClick={() => {
            setOpen(false);
            onOpen(item.id, undefined, undefined, item.unseen ? item.last_inbound_message_id ?? undefined : undefined);
          }}>{ru ? 'Открыть диалог' : 'Open conversation'}</button>
        </li>)}</ul> : follows && <p>{ru ? 'Вы пока не следите за диалогами.' : 'You are not following any conversations yet.'}</p>}
        {followsPanel.error && <p role="alert" className="feedback error">
          {ru ? 'Не удалось загрузить подписки.' : 'Could not load subscriptions.'}
        </p>}
        {followMailAvailable && <InboxFollowMail account={account} lang={lang} request={request} formatDate={formatDate} />}
      </section>}
    </section>}
  </div>;
}
