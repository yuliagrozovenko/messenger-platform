import { useEffect, useState } from 'react';
import { date, record, text, uuid } from './inboxPrivate';
import { supportPath, supportRequestPath, webChatApiPath, type SupportLocation } from './publicSupport';
import './VisitorChat.css';

type Summary = { id: string; status: 'open' | 'resolved'; subject: string; updated_at: string };
type Directory = { title: string; items: Summary[]; can_create: boolean };

function parseDirectory(value: unknown): Directory {
  if (!record(value) || !text(value.title, 100) || typeof value.can_create !== 'boolean'
    || !Array.isArray(value.items) || value.items.length > 21) throw new Error('invalid_requests');
  const items = value.items.map<Summary>(item => {
    if (!record(item) || !uuid(item.id) || !date(item.updated_at) || !text(item.subject, 100)
      || (item.status !== 'open' && item.status !== 'resolved')) throw new Error('invalid_request');
    return { id: item.id, updated_at: item.updated_at, status: item.status, subject: item.subject };
  });
  return { title: value.title, items, can_create: value.can_create };
}

export default function VisitorPortal({ location }: { location: SupportLocation | null }) {
  const lang = navigator.language.toLowerCase().startsWith('en') ? 'en' : 'ru';
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const heading = t('Мои обращения', 'My requests');
  const uri = location && `${webChatApiPath(location)}/requests`;
  const [directory, setDirectory] = useState<Directory | null>(null);
  const [error, setError] = useState<number | null>(null);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    document.documentElement.lang = lang;
    document.title = heading;
  }, [lang, heading]);

  useEffect(() => {
    if (!uri) return;
    let active: AbortController | null = null;
    let revoked = false;
    const load = async () => {
      if (active || revoked || document.visibilityState !== 'visible') return;
      const controller = new AbortController();
      active = controller;
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]);
        const response = await fetch(uri, { signal, credentials: 'same-origin', cache: 'no-store' });
        if (!response.ok) {
          if (!controller.signal.aborted) {
            setDirectory(null);
            setError(response.status);
            revoked = response.status === 404;
          }
          return;
        }
        const next = parseDirectory(await response.json());
        if (!controller.signal.aborted) { setDirectory(next); setError(null); }
      } catch {
        if (!controller.signal.aborted) { setDirectory(null); setError(0); }
      } finally { if (active === controller) active = null; }
    };
    void load();
    const timer = window.setInterval(() => void load(), 5000);
    document.addEventListener('visibilitychange', load);
    return () => {
      active?.abort();
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', load);
    };
  }, [uri, reload]);

  const time = new Intl.DateTimeFormat(lang, { dateStyle: 'medium', timeStyle: 'short' });
  return <main className="visitor-chat visitor-help">
    <header className="visitor-chat-header">
      {directory && <span>{directory.title}</span>}
      <h1>{heading}</h1>
      {directory && location && <nav className="visitor-support-nav" aria-label={t('Поддержка', 'Support')}>
        <a className="visitor-support-link" href={supportPath(location, 'help')}>{t('База знаний', 'Help center')}</a>
      </nav>}
    </header>
    <div className="visitor-help-content">
      {!uri || error === 404 ? <p role="status">{t('Портал поддержки недоступен.', 'This support portal is unavailable.')}</p>
        : error !== null ? <div role="alert">
          <p>{t('Не удалось загрузить обращения.', 'Could not load your requests.')}</p>
          <button type="button" className="secondary" onClick={() => { setError(null); setReload(value => value + 1); }}>
            {t('Повторить', 'Retry')}
          </button>
        </div> : !directory && <p role="status">{t('Загрузка…', 'Loading…')}</p>}
      {directory && location && <>
        <div className="visitor-portal-toolbar">
          <p className="muted">{t('История доступна в этом браузере семь дней с начала сессии.',
            'Your history is available in this browser for seven days from the start of your session.')}</p>
          {directory.can_create && <a className="visitor-portal-create" href={supportRequestPath(location, 'new')}>
            {t('Новое обращение', 'New request')}</a>}
        </div>
        {!directory.can_create && <p role="status">{t('Достигнут лимит новых обращений для этой сессии.',
          'This session has reached its limit for new requests.')}</p>}
        {directory.items.length ? <ul className="visitor-help-list visitor-portal-list">
          {directory.items.map(item => <li key={item.id}>
            <a href={supportRequestPath(location, item.id)}>
              <strong>{item.subject.trim() || t('Обращение', 'Request')}</strong>
              <span className="visitor-portal-meta">
                <span className={`visitor-request-status ${item.status}`}>{item.status === 'resolved' ? t('Решено', 'Resolved') : t('Открыто', 'Open')}</span>
                <time dateTime={item.updated_at}>{time.format(new Date(item.updated_at))}</time>
              </span>
            </a>
          </li>)}
        </ul> : <p className="visitor-portal-empty">{t('У вас пока нет обращений.', 'You have no requests yet.')}</p>}
      </>}
    </div>
  </main>;
}
