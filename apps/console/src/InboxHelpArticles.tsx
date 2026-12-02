import { useRef, useState } from 'react';
import { integer, nullableDate, date, plain, record, text, Unconfirmed, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';
import { useInboxRefresh } from './inboxRefresh';
import { supportPath } from './publicSupport';

type Summary = { id: string; version: number; title: string; published_at: string | null; updated_at: string };
type Editor = Summary & { body: string };
type Action = 'draft' | 'publish' | 'unpublish';

function isSummary(value: unknown): value is Summary {
  return record(value) && uuid(value.id) && integer(value.version, 1) && text(value.title, 120)
    && nullableDate(value.published_at) && date(value.updated_at);
}

function readEditor(value: unknown, id: string): Editor {
  if (!record(value) || !text(value.body, 12000)) throw new Unconfirmed();
  const body = value.body;
  if (!isSummary(value) || value.id !== id) throw new Unconfirmed();
  return { ...value, body };
}

export default function InboxHelpArticles({ account, workspace, lang, request }: {
  account: string; workspace: string; lang: 'ru' | 'en'; request: PrivateRequest;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const pending = useRef(false);
  const [busy, setBusy] = useState(false);
  const [items, setItems] = useState<Summary[] | null>(null);
  const [publication, setPublication] = useState<string | null>(null);
  const [selected, setSelected] = useState<Editor | null>(null);
  const [title, setTitle] = useState('');
  const [body, setBody] = useState('');
  const [notice, setNotice] = useState('');
  const path = `/v1/accounts/${account}/help-articles`;
  const heading = t('База знаний', 'Help center');
  const link = publication && supportPath({ workspace, account, publication }, 'help');

  async function perform(task: () => Promise<void>, background = false) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    if (!background) { panel.clearError(); setNotice(''); }
    try { await task(); }
    catch (failure) { panel.fail(failure); }
    finally {
      pending.current = false;
      if (panel.alive.current) setBusy(false);
    }
  }

  function load(background = false) {
    return perform(async () => {
      const init = background ? { headers: { 'X-MP-Background': '1' } } : undefined;
      const [list, settings] = await Promise.all([
        panel.api(path, init), panel.api(`/v1/accounts/${account}/web-chat`, init),
      ]);
      if (!record(list) || !Array.isArray(list.items) || list.items.length > 100 || !list.items.every(isSummary)
        || !record(settings) || (settings.publication_id !== null && !uuid(settings.publication_id))) throw new Unconfirmed();
      setItems(list.items);
      setPublication(settings.publication_id);
    }, background);
  }

  useInboxRefresh(['catalog'], () => load(true), true, !busy);

  function select(editor: Editor) {
    setSelected(editor);
    setTitle(editor.title);
    setBody(editor.body);
  }

  function open(id: string) {
    return perform(async () => select(readEditor(await panel.api(`${path}/${id}`), id)));
  }

  function save(action: Action) {
    if (!selected || selected.version >= Number.MAX_SAFE_INTEGER) return;
    const changes = action === 'unpublish' ? {} : { title, body };
    void perform(async () => {
      const saved = readEditor(await panel.api(`${path}/${selected.id}`, { method: 'PUT', body: JSON.stringify({
        action, expected_version: selected.version, ...changes,
      }) }), selected.id);
      if (saved.version !== selected.version + 1
        || (action === 'publish' && !saved.published_at)
        || (action === 'unpublish' && saved.published_at)) throw new Unconfirmed();
      if (action === 'unpublish') setSelected(saved);
      else select(saved);
      setItems(previous => [saved, ...(previous ?? []).filter(item => item.id !== saved.id)]);
      setNotice(action === 'publish' ? t('Статья опубликована.', 'Article published.')
        : action === 'draft' ? t('Черновик сохранён.', 'Draft saved.')
          : t('Публикация снята.', 'Article unpublished.'));
    });
  }

  const valid = plain(title, 120, 480) && plain(body, 12000, 48000);
  const canEdit = !busy && selected !== null && selected.version < Number.MAX_SAFE_INTEGER;

  return <section className="panel inbox-routing-teams inbox-help" aria-label={heading}>
    <div className="inbox-private-heading">
      <h3>{heading}</h3>
      <button className="quiet" type="button" disabled={busy} onClick={() => void load()}>{t('Обновить список', 'Refresh list')}</button>
    </div>
    {items && (link ? <p><a href={link} target="_blank" rel="noopener noreferrer">{t('Открыть страницу помощи', 'Open help center')}</a></p>
      : <p>{t('Страница помощи станет доступна после публикации веб-чата.', 'Publish the web chat to make the help center available.')}</p>)}
    {!items && !panel.error && <p>{t('Загрузка…', 'Loading…')}</p>}
    {items && <div className="inbox-help-grid">
      <div className="inbox-help-directory">
        <button className="secondary" type="button" disabled={busy || items.length >= 100} onClick={() => {
          panel.clearError(); setNotice('');
          select({ id: crypto.randomUUID(), title: '', body: '', version: 0, published_at: null, updated_at: '' });
        }}>{t('Новая статья', 'New article')}</button>
        {!items.length && <p>{t('Статей пока нет.', 'No articles yet.')}</p>}
        <ul aria-label={t('Статьи', 'Articles')}>
          {items.map(item => <li key={item.id}>
            <button type="button" className="quiet" aria-pressed={selected?.id === item.id} disabled={busy}
              onClick={() => void open(item.id)}>
              <strong>{item.title}</strong>
              <small>{item.published_at ? t('Опубликована', 'Published') : t('Черновик', 'Draft')}</small>
            </button>
          </li>)}
        </ul>
      </div>
      {selected && <form className="inbox-help-editor" onSubmit={event => {
        event.preventDefault();
        if (canEdit && valid) save('draft');
      }}>
        <label>{t('Заголовок', 'Title')}
          <input value={title} onChange={event => setTitle(event.target.value)} required maxLength={120} disabled={!canEdit} />
        </label>
        <label>{t('Текст статьи', 'Article text')}
          <textarea value={body} onChange={event => setBody(event.target.value)} required maxLength={12000} rows={10} disabled={!canEdit} />
        </label>
        {selected.published_at && <p>{t('Сохранение черновика оставляет опубликованную версию доступной.',
          'Saving a draft keeps the published version available.')}</p>}
        <div className="inbox-private-actions">
          <button type="submit" className="secondary" disabled={!canEdit || !valid}>{t('Сохранить черновик', 'Save draft')}</button>
          <button type="button" className="primary" disabled={!canEdit || !valid}
            onClick={() => save('publish')}>{selected.published_at ? t('Обновить публикацию', 'Update publication') : t('Опубликовать', 'Publish')}</button>
          {selected.published_at && <button type="button" className="secondary" disabled={!canEdit}
            onClick={() => save('unpublish')}>{t('Снять с публикации', 'Unpublish')}</button>}
        </div>
        {link && selected.published_at && <a href={`${link}?article=${selected.id}`} target="_blank" rel="noopener noreferrer">
          {t('Открыть опубликованную статью', 'View published article')}</a>}
      </form>}
    </div>}
    {notice && <p role="status">{notice}</p>}
    {panel.error && <p className="feedback error" role="alert">{panel.error.startsWith('409')
      ? t('Статья изменилась. Откройте её снова из списка.', 'The article changed. Open it again from the list.')
      : t('Не удалось подтвердить действие. Обновите список.', 'Could not confirm the action. Refresh the list.')}</p>}
  </section>;
}
