import { useEffect, useRef, useState } from 'react';
import { date, integer, plain, record, text, uuid } from './inboxPrivate';
import { supportPath, supportRequestPath, webChatApiPath, type SupportLocation } from './publicSupport';
import './VisitorChat.css';

type Message = { id: string; direction: 'inbound' | 'outbound'; text: string; created_at: string };
type Feedback = { resolution_id: string; score: number | null };
type Thread = { title: string; visitor: boolean; items: Message[]; feedback?: Feedback;
  status?: 'open' | 'resolved'; next_before_sequence?: number | null };
type Send = { message_id: string; text: string };

function isMessage(value: unknown): value is Message {
  return record(value) && uuid(value.id) && (value.direction === 'inbound' || value.direction === 'outbound')
    && typeof value.text === 'string' && value.text.length <= 8000 && date(value.created_at);
}

function parseFeedback(value: unknown): Feedback {
  if (!record(value) || !uuid(value.resolution_id)
    || (value.score !== null && (!integer(value.score, 1) || value.score > 5))) throw new Error('invalid_feedback');
  return { resolution_id: value.resolution_id, score: value.score };
}

function parseThread(value: unknown): Thread {
  if (!record(value) || !text(value.title, 100)
    || typeof value.visitor !== 'boolean' || !Array.isArray(value.items) || value.items.length > 100
    || !value.items.every(isMessage)
    || (value.status !== undefined && value.status !== 'open' && value.status !== 'resolved')
    || (value.next_before_sequence != null && !integer(value.next_before_sequence, 1))) throw new Error('invalid_chat');
  return { title: value.title, visitor: value.visitor, items: value.items,
    feedback: value.feedback == null ? undefined : parseFeedback(value.feedback),
    status: value.status, next_before_sequence: value.next_before_sequence };
}

function refreshPage(previous: Thread | null, latest: Thread) {
  const first = latest.items[0]?.id;
  const overlap = first && previous ? previous.items.findIndex(item => item.id === first) : -1;
  if (!previous || overlap <= 0) return latest;
  return { ...latest, items: [...previous.items.slice(0, overlap), ...latest.items],
    next_before_sequence: previous.next_before_sequence };
}

class ChatError extends Error {
  constructor(readonly status: number) { super('chat_request_failed'); }
}

function FeedbackForm({ offer, lang, disabled, busy, error, onSubmit }: {
  offer: Feedback; lang: 'ru' | 'en'; disabled: boolean; busy: boolean; error: boolean; onSubmit: (score: number) => void;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const [score, select] = useState<number | null>(null);
  return <section className="visitor-chat-feedback" aria-label={t('Оценка поддержки', 'Support feedback')}>
    {offer.score !== null ? <p role="status">{t('Спасибо за оценку!', 'Thanks for your feedback!')}{' '}
      <strong>{t(`${offer.score} из 5`, `${offer.score} out of 5`)}</strong></p>
      : <form onSubmit={event => {
        event.preventDefault();
        if (score !== null && !disabled) onSubmit(score);
      }}>
        <fieldset disabled={disabled}>
          <legend>{t('Как вы оцениваете поддержку?', 'How was your support experience?')}</legend>
          <div className="visitor-chat-rating-scale">
            {[1, 2, 3, 4, 5].map(value => <label key={value}>
              <input type="radio" name="support-score" value={value}
                aria-label={t(`${value} из 5`, `${value} out of 5`)}
                checked={score === value} onChange={() => select(value)} />
              <span aria-hidden="true">{value}</span>
            </label>)}
          </div>
          <div className="visitor-chat-rating-labels"><span>{t('Плохо', 'Poor')}</span><span>{t('Отлично', 'Excellent')}</span></div>
        </fieldset>
        <button type="submit" className="secondary" disabled={disabled || score === null}>
          {busy ? t('Сохраняем…', 'Saving…') : t('Отправить оценку', 'Submit rating')}
        </button>
        {error && <p role="alert">{t('Не удалось подтвердить оценку. Повторите отправку.', 'Could not confirm the rating. Try again.')}</p>}
      </form>}
  </section>;
}

export default function VisitorChat({ location }: { location: SupportLocation | null }) {
  const lang = navigator.language.toLowerCase().startsWith('en') ? 'en' : 'ru';
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const request = new URLSearchParams(window.location.search).get('request');
  const creating = request === 'new';
  const requestId = uuid(request) ? request.toLowerCase() : null;
  const uri = location && (request === null || creating || requestId) ? webChatApiPath(location) : null;
  const [thread, setThread] = useState<Thread | null>(null);
  const [draft, setDraft] = useState('');
  const [unavailable, setUnavailable] = useState(!uri);
  const [canCreate, setCanCreate] = useState(true);
  const [error, setError] = useState<number | null>(null);
  const [sending, setSending] = useState(false);
  const [rating, setRating] = useState(false);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const [ratingError, setRatingError] = useState<string | null>(null);
  const pending = useRef<Send | null>(null);
  const revoked = useRef(false);
  const activeMutation = useRef(false);
  const expandedHistory = useRef(false);
  const read = useRef<AbortController | null>(null);
  const lifetime = useRef<AbortController | null>(null);
  const scroll = useRef<HTMLDivElement>(null);
  const items = thread?.items;

  function endpoint(path: string, before?: number) {
    if (!requestId) return path;
    const query = new URLSearchParams({ request_id: requestId });
    if (before !== undefined) query.set('before_sequence', String(before));
    return `${path}?${query}`;
  }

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
    if (!uri || !lifetime.current || revoked.current || activeMutation.current || read.current
      || document.visibilityState !== 'visible') return;
    const controller = new AbortController();
    read.current = controller;
    try {
      if (creating) {
        const directory = await api('/requests', { signal: controller.signal });
        if (!record(directory) || !text(directory.title, 100) || typeof directory.can_create !== 'boolean'
          || typeof directory.visitor !== 'boolean') throw new Error('invalid_requests');
        if (!controller.signal.aborted) {
          setThread({ title: directory.title, visitor: directory.visitor, items: [] });
          setCanCreate(directory.can_create);
        }
      } else {
        const next = parseThread(await api(endpoint('/messages'), { signal: controller.signal }));
        if (!controller.signal.aborted) setThread(previous => expandedHistory.current ? refreshPage(previous, next) : next);
      }
      if (!controller.signal.aborted) setUnavailable(false);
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
  }, [uri, lang, requestId, creating]);

  const newest = items?.at(-1)?.id;
  useEffect(() => { if (scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight; }, [newest]);

  async function send() {
    if (!location || !thread || unavailable || activeMutation.current || !canCreate || !plain(draft, 4000, 16000) || !lifetime.current) return;
    const scope = lifetime.current;
    const payload = pending.current?.text === draft.trim() ? pending.current : { message_id: crypto.randomUUID(), text: draft.trim() };
    pending.current = payload;
    activeMutation.current = true;
    read.current?.abort();
    setSending(true);
    setError(null);
    try {
      // A retry uses the same session and message identifier. An expired
      // visitor is renewed before the first send of the new transcript.
      if (!requestId) await api('/session', { method: 'POST' });
      const init = { method: 'POST', body: JSON.stringify(payload) };
      if (creating) {
        const result = await api('/requests', init);
        if (!record(result) || !uuid(result.id)) throw new Error('invalid_request');
        if (!scope.signal.aborted) window.location.replace(supportRequestPath(location, result.id));
        return;
      }
      const accepted = await api(endpoint('/messages'), init);
      if (!isMessage(accepted) || accepted.direction !== 'inbound' || accepted.text !== payload.text) throw new Error('invalid_chat');
      if (scope.signal.aborted) return;
      pending.current = null;
      setDraft('');
      setThread(previous => {
        if (!previous) return previous;
        const next = previous.items.some(item => item.id === accepted.id) ? previous.items : [...previous.items, accepted];
        return { ...previous, visitor: true, feedback: undefined, items: expandedHistory.current ? next : next.slice(-100) };
      });
    } catch (cause) { if (!scope.signal.aborted) failure(cause); }
    finally {
      activeMutation.current = false;
      if (!scope.signal.aborted) {
        setSending(false);
        void refresh();
      }
    }
  }

  async function loadEarlier() {
    const before = thread?.next_before_sequence;
    const scope = lifetime.current;
    if (!scope || !requestId || !before || unavailable || activeMutation.current) return;
    activeMutation.current = true;
    read.current?.abort();
    setLoadingEarlier(true);
    setError(null);
    try {
      const page = parseThread(await api(endpoint('/messages', before)));
      if (!scope.signal.aborted) {
        expandedHistory.current = true;
        setThread(previous => previous && { ...previous,
          items: [...page.items, ...previous.items], next_before_sequence: page.next_before_sequence });
      }
    } catch (cause) { if (!scope.signal.aborted) failure(cause); }
    finally {
      activeMutation.current = false;
      if (!scope.signal.aborted) setLoadingEarlier(false);
    }
  }

  async function submitRating(score: number) {
    const offer = thread?.feedback;
    const scope = lifetime.current;
    if (!scope || !offer || offer.score !== null || unavailable || activeMutation.current) return;
    activeMutation.current = true;
    read.current?.abort();
    setRating(true);
    setRatingError(null);
    try {
      const accepted = parseFeedback(await api(endpoint('/feedback'), { method: 'POST',
        body: JSON.stringify({ resolution_id: offer.resolution_id, score }) }));
      if (accepted.resolution_id !== offer.resolution_id || accepted.score !== score) throw new Error('invalid_feedback');
      if (!scope.signal.aborted) setThread(previous => previous && { ...previous, feedback: accepted });
    } catch (cause) {
      if (!scope.signal.aborted) {
        if (cause instanceof ChatError && cause.status === 404) failure(cause);
        else setRatingError(offer.resolution_id);
      }
    } finally {
      activeMutation.current = false;
      if (!scope.signal.aborted) { setRating(false); void refresh(); }
    }
  }

  const busy = sending || rating || loadingEarlier;
  const title = thread?.title.trim();
  return <main className="visitor-chat">
    <header className="visitor-chat-header"><span>{(request && title) || t('Чат поддержки', 'Support chat')}</span>
      <h1>{creating ? t('Новое обращение', 'New request') : requestId ? t('Обращение в поддержку', 'Support request')
        : title || t('Связаться с поддержкой', 'Contact support')}</h1>
      {thread?.status && <span className={`visitor-request-status ${thread.status}`}>
        {thread.status === 'resolved' ? t('Решено', 'Resolved') : t('Открыто', 'Open')}</span>}
      {location && (thread || requestId) && <nav className="visitor-support-nav" aria-label={t('Поддержка', 'Support')}>
        <a className="visitor-support-link" href={supportPath(location, 'help')}>{t('База знаний', 'Help center')}</a>
        <a className="visitor-support-link" href={supportPath(location, 'portal')}>{t('Мои обращения', 'My requests')}</a>
      </nav>}
    </header>
    {unavailable ? <p role="status" className="visitor-chat-notice">{requestId
      ? t('Обращение недоступно в этой сессии.', 'This request is unavailable in this session.')
      : t('Ссылка на чат недоступна.', 'This chat link is unavailable.')}</p>
      : !thread ? <p role="status" className="visitor-chat-notice">{error === null ? t('Открываем чат…', 'Opening chat…')
        : t('Связь с чатом прервана. Повторяем подключение.', 'The connection was interrupted. Reconnecting.')}</p>
        : <>
          {requestId && thread.next_before_sequence != null && <div className="visitor-chat-earlier">
            <button className="secondary" type="button" disabled={busy} onClick={() => void loadEarlier()}>
              {t('Ранние сообщения', 'Earlier messages')}</button>
          </div>}
          {!creating && <div className="visitor-chat-thread" role="log" aria-label={t('Переписка', 'Conversation')} ref={scroll}>
            {!items?.length && <p className="visitor-chat-empty">{t('Чем можем помочь?', 'How can we help?')}</p>}
            {items?.map(item => <article key={item.id} className={`visitor-chat-message ${item.direction}`}>
              <div><strong>{item.direction === 'inbound' ? t('Вы', 'You') : t('Поддержка', 'Support')}</strong>
                <time dateTime={item.created_at}>{new Date(item.created_at).toLocaleTimeString(lang, {hour:'2-digit', minute:'2-digit'})}</time></div>
              <p>{item.text || t('Текст удалён по сроку хранения.', 'Text removed by the retention policy.')}</p>
            </article>)}
          </div>}
          {thread.feedback && <FeedbackForm key={thread.feedback.resolution_id} offer={thread.feedback} lang={lang}
            disabled={busy} busy={rating} error={ratingError === thread.feedback.resolution_id}
            onSubmit={score => void submitRating(score)} />}
          <form className="visitor-chat-compose" onSubmit={event => { event.preventDefault(); void send(); }}>
            <label>{t('Ваше сообщение', 'Your message')}
              <textarea rows={3} maxLength={4000} value={draft} disabled={busy || !canCreate} required
                onChange={event => { setDraft(event.target.value); setError(null); }} />
            </label>
            <button type="submit" className="primary" disabled={busy || !canCreate || !plain(draft, 4000, 16000)}>
              {sending ? t('Отправляем…', 'Sending…') : creating ? t('Отправить обращение', 'Submit request') : t('Отправить', 'Send')}
            </button>
            {!canCreate && <p role="status">{t('Достигнут лимит новых обращений для этой сессии.',
              'This session has reached its limit for new requests.')}</p>}
            {error !== null && <p role="alert">{error === 429 ? t('Слишком много сообщений. Повторите чуть позже.', 'Too many messages. Try again shortly.')
              : t('Сообщение или обновление чата не подтверждено. Повторите запрос.', 'The chat update was not confirmed. Try again.')}</p>}
          </form>
        </>}
  </main>;
}
