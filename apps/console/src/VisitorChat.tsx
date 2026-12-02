import { useEffect, useRef, useState } from 'react';
import { date, plain, record, text, uuid } from './inboxPrivate';
import './VisitorChat.css';

type ChatLocation = { workspace: string; account: string; publication: string };
type Message = { id: string; direction: 'inbound' | 'outbound'; text: string; created_at: string };
type Thread = { title: string; visitor: boolean; items: Message[] };
type Send = { message_id: string; text: string };

export function readChatLocation(path: string): ChatLocation | null {
  const fields = path.split('/');
  const [, view, workspace, account, publication] = fields;
  return fields.length === 5 && view === 'chat' && uuid(workspace) && uuid(account) && uuid(publication)
    ? { workspace: workspace.toLowerCase(), account: account.toLowerCase(), publication: publication.toLowerCase() } : null;
}

function isMessage(value: unknown): value is Message {
  return record(value) && uuid(value.id) && (value.direction === 'inbound' || value.direction === 'outbound')
    && typeof value.text === 'string' && value.text.length <= 8000 && date(value.created_at);
}

function parseThread(value: unknown): Thread {
  if (!record(value) || !text(value.title, 100)
    || typeof value.visitor !== 'boolean' || !Array.isArray(value.items) || value.items.length > 100
    || !value.items.every(isMessage)) throw new Error('invalid_chat');
  return { title: value.title, visitor: value.visitor, items: value.items };
}

class ChatError extends Error {
  constructor(readonly status: number) { super('chat_request_failed'); }
}

export default function VisitorChat({ location }: { location: ChatLocation | null }) {
  const lang = navigator.language.toLowerCase().startsWith('en') ? 'en' : 'ru';
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const [thread, setThread] = useState<Thread | null>(null);
  const [draft, setDraft] = useState('');
  const [unavailable, setUnavailable] = useState(!location);
  const [error, setError] = useState<number | null>(null);
  const [sending, setSending] = useState(false);
  const pending = useRef<Send | null>(null);
  const revoked = useRef(false);
  const activeSend = useRef(false);
  const read = useRef<AbortController | null>(null);
  const lifetime = useRef<AbortController | null>(null);
  const scroll = useRef<HTMLDivElement>(null);
  const uri = location && `/v1/web-chat/${location.workspace}/${location.account}/${location.publication}`;
  const items = thread?.items;

  async function api(endpoint: string, init?: RequestInit) {
    if (!uri || !lifetime.current) throw new ChatError(404);
    const signals = [lifetime.current.signal, AbortSignal.timeout(10000)];
    if (init?.signal) signals.push(init.signal);
    const signal = AbortSignal.any(signals);
    const response = await fetch(uri + endpoint, { ...init, signal, credentials: 'same-origin', cache: 'no-store',
      headers: { 'Content-Type': 'application/json' } });
    if (!response.ok) throw new ChatError(response.status);
    return response.status === 204 ? undefined : await response.json();
  }

  function failure(cause: unknown) {
    if (cause instanceof ChatError && cause.status === 404) {
      revoked.current = true;
      setUnavailable(true);
      setThread(null);
      return;
    }
    setError(cause instanceof ChatError ? cause.status : 0);
  }

  async function refresh() {
    if (!uri || !lifetime.current || revoked.current || activeSend.current || read.current
      || document.visibilityState !== 'visible') return;
    const controller = new AbortController();
    read.current = controller;
    try {
      const next = parseThread(await api('/messages', { signal: controller.signal }));
      if (!controller.signal.aborted) { setThread(next); setUnavailable(false); }
    } catch (cause) { if (!controller.signal.aborted) failure(cause); }
    finally { if (read.current === controller) read.current = null; }
  }

  useEffect(() => {
    document.documentElement.lang = lang;
    if (!uri) return;
    const controller = new AbortController();
    lifetime.current = controller;
    void refresh();
    const timer = window.setInterval(() => void refresh(), 2500);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
      read.current?.abort();
      read.current = null;
      controller.abort();
      lifetime.current = null;
    };
  }, [uri, lang]);

  const newest = items?.at(-1)?.id;
  useEffect(() => { if (scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight; }, [newest]);

  async function send() {
    if (!thread || unavailable || activeSend.current || !plain(draft, 4000, 16000) || !lifetime.current) return;
    const scope = lifetime.current;
    const payload = pending.current?.text === draft.trim() ? pending.current : { message_id: crypto.randomUUID(), text: draft.trim() };
    pending.current = payload;
    activeSend.current = true;
    read.current?.abort();
    setSending(true);
    setError(null);
    try {
      // A retry uses the same session and message identifier. An expired
      // visitor is renewed before the first send of the new transcript.
      await api('/session', { method: 'POST' });
      const accepted = await api('/messages', { method: 'POST', body: JSON.stringify(payload) });
      if (!isMessage(accepted) || accepted.direction !== 'inbound' || accepted.text !== payload.text) throw new Error('invalid_chat');
      if (scope.signal.aborted) return;
      pending.current = null;
      setDraft('');
      setThread(previous => previous && { ...previous, visitor: true,
        items: previous.items.some(item => item.id === accepted.id) ? previous.items : [...previous.items, accepted].slice(-100) });
    } catch (cause) { if (!scope.signal.aborted) failure(cause); }
    finally {
      activeSend.current = false;
      if (!scope.signal.aborted) {
        setSending(false);
        void refresh();
      }
    }
  }

  return <main className="visitor-chat">
    <header className="visitor-chat-header"><span>{t('Чат поддержки', 'Support chat')}</span>
      <h1>{thread?.title.trim() || t('Связаться с поддержкой', 'Contact support')}</h1></header>
    {unavailable ? <p role="status" className="visitor-chat-notice">{t('Ссылка на чат недоступна.', 'This chat link is unavailable.')}</p>
      : !thread ? <p role="status" className="visitor-chat-notice">{error === null ? t('Открываем чат…', 'Opening chat…')
        : t('Связь с чатом прервана. Повторяем подключение.', 'The connection was interrupted. Reconnecting.')}</p>
        : <>
          <div className="visitor-chat-thread" role="log" aria-label={t('Переписка', 'Conversation')} ref={scroll}>
            {!items?.length && <p className="visitor-chat-empty">{t('Чем можем помочь?', 'How can we help?')}</p>}
            {items?.map(item => <article key={item.id} className={`visitor-chat-message ${item.direction}`}>
              <div><strong>{item.direction === 'inbound' ? t('Вы', 'You') : t('Поддержка', 'Support')}</strong>
                <time dateTime={item.created_at}>{new Date(item.created_at).toLocaleTimeString(lang, {hour:'2-digit', minute:'2-digit'})}</time></div>
              <p>{item.text || t('Текст удалён по сроку хранения.', 'Text removed by the retention policy.')}</p>
            </article>)}
          </div>
          <form className="visitor-chat-compose" onSubmit={event => { event.preventDefault(); void send(); }}>
            <label>{t('Ваше сообщение', 'Your message')}
              <textarea rows={3} maxLength={4000} value={draft} disabled={sending} required
                onChange={event => { setDraft(event.target.value); setError(null); }} />
            </label>
            <button type="submit" className="primary" disabled={sending || !plain(draft, 4000, 16000)}>
              {sending ? t('Отправляем…', 'Sending…') : t('Отправить', 'Send')}
            </button>
            {error !== null && <p role="alert">{error === 429 ? t('Слишком много сообщений. Повторите чуть позже.', 'Too many messages. Try again shortly.')
              : t('Сообщение или обновление чата не подтверждено. Повторите запрос.', 'The chat update was not confirmed. Try again.')}</p>}
          </form>
        </>}
  </main>;
}
