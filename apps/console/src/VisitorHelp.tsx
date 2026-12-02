import { useEffect, useState } from 'react';
import { date, record, text, uuid } from './inboxPrivate';
import { supportPath, type SupportLocation } from './publicSupport';
import './VisitorChat.css';

type Summary = { id: string; title: string; preview: string };
type Index = { title: string; items: Summary[] };
type Article = { id: string; title: string; body: string; published_at: string };
type Result = { index: Index } | { article: Article } | { status: number };

function isSummary(value: unknown): value is Summary {
  return record(value) && uuid(value.id) && text(value.title, 120) && text(value.preview, 220);
}

function readIndex(value: unknown): Index {
  if (!record(value) || !text(value.title, 100) || !Array.isArray(value.items)
    || value.items.length > 100 || !value.items.every(isSummary)) throw new Error('invalid_help_index');
  return { title: value.title, items: value.items };
}

function readArticle(value: unknown, id: string): Article {
  if (!record(value) || !uuid(value.id) || value.id !== id || !text(value.title, 120)
    || !text(value.body, 12000) || !date(value.published_at)) throw new Error('invalid_help_article');
  return { id, title: value.title, body: value.body, published_at: value.published_at };
}

export default function VisitorHelp({ location }: { location: SupportLocation | null }) {
  const lang = navigator.language.toLowerCase().startsWith('en') ? 'en' : 'ru';
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const articleId = new URLSearchParams(window.location.search).get('article');
  const base = location && supportPath(location, 'help');
  const uri = location && (articleId === null || uuid(articleId))
    ? `/v1/public-help/${location.workspace}/${location.account}/${location.publication}/articles` : null;
  const [query, setQuery] = useState('');
  const [search, setSearch] = useState('');
  const [reload, setReload] = useState(0);
  const [result, setResult] = useState<Result | null>(null);
  const index = result && 'index' in result ? result.index : null;
  const article = result && 'article' in result ? result.article : null;
  const status = !uri ? 404 : result && 'status' in result ? result.status : null;
  const heading = t('База знаний', 'Help center');

  useEffect(() => {
    document.documentElement.lang = lang;
    document.title = heading;
  }, [lang, heading]);

  useEffect(() => {
    if (!uri) return;
    let active: AbortController | null = null;
    const id = articleId?.toLowerCase();
    const endpoint = id ? `${uri}/${id}` : `${uri}?${new URLSearchParams({ q: search })}`;
    const load = async () => {
      active?.abort();
      const controller = new AbortController();
      active = controller;
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]);
        const response = await fetch(endpoint, { signal, credentials: 'omit', cache: 'no-store' });
        if (!response.ok) {
          if (!controller.signal.aborted) setResult({ status: response.status });
          return;
        }
        const body: unknown = await response.json();
        if (!controller.signal.aborted) setResult(id ? { article: readArticle(body, id) } : { index: readIndex(body) });
      } catch {
        if (!controller.signal.aborted) setResult({ status: 0 });
      }
    };
    void load();
    window.addEventListener('focus', load);
    return () => { active?.abort(); window.removeEventListener('focus', load); };
  }, [uri, articleId, search, reload]);

  return <main className="visitor-chat visitor-help">
    <header className="visitor-chat-header">
      {index?.title && <span>{index.title}</span>}
      <h1>{heading}</h1>
      {location && <nav className="visitor-support-nav" aria-label={t('Поддержка', 'Support')}>
        <a className="visitor-support-link" href={supportPath(location, 'chat')}>{t('Открыть чат', 'Open chat')}</a>
        <a className="visitor-support-link" href={supportPath(location, 'portal')}>{t('Мои обращения', 'My requests')}</a>
      </nav>}
    </header>
    <div className="visitor-help-content">
      {articleId !== null && base && <a className="visitor-help-back" href={base}>{t('Все статьи', 'All articles')}</a>}
      {status === 404 ? <p role="status">{t('Страница недоступна.', 'This page is unavailable.')}</p>
        : status !== null ? <div role="alert">
          <p>{t('Не удалось загрузить базу знаний.', 'Could not load the help center.')}</p>
          <button type="button" className="secondary" onClick={() => { setResult(null); setReload(value => value + 1); }}>
            {t('Повторить', 'Retry')}</button>
        </div> : null}
      {uri && !result && <p role="status">{t('Загрузка…', 'Loading…')}</p>}
      {base && articleId === null && status !== 404 && <>
        <form className="visitor-help-search" onSubmit={event => {
          event.preventDefault();
          const next = query.trim();
          if (next !== search) { setResult(null); setSearch(next); }
        }}>
          <label>{t('Поиск по статьям', 'Search articles')}
            <input type="search" maxLength={120} value={query} onChange={event => setQuery(event.target.value)} />
          </label>
          <button type="submit" className="primary">{t('Найти', 'Search')}</button>
        </form>
        {index?.items.length ? <ul className="visitor-help-list">
          {index.items.map(item => <li key={item.id}>
            <a href={`${base}?article=${item.id}`}><strong>{item.title}</strong><span>{item.preview}</span></a>
          </li>)}
        </ul> : index && <p role="status">{search ? t('Статьи не найдены.', 'No articles found.')
          : t('Статьи ещё не опубликованы.', 'No articles have been published yet.')}</p>}
      </>}
      {article && <article className="visitor-help-article">
        <h2>{article.title}</h2>
        <p>{article.body}</p>
      </article>}
    </div>
  </main>;
}
