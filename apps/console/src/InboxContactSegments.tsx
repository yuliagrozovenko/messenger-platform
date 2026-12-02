import { useRef, useState } from 'react';
import { date, integer, nullableDate, plain, record, text, Unconfirmed, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';
import { useInboxRefresh } from './inboxRefresh';
import './InboxContactSegments.css';

type Identity = 'requested_destination' | 'authenticated_incoming';
type Sample = 'all' | 'live' | 'synthetic';
type Filters = { query: string; organization: string; attribute: { label: string; value: string } | null;
  identity: Identity | null; sample: Sample };
type Segment = { id: string; name: string; filters: Filters; version: number; archived_at: string | null; updated_at: string };
type Contact = { id: string; provider_user_id: string; name: string; organization: string; identity: Identity; synthetic: boolean; created_at: string };
type Members = { total: number; items: Contact[]; next_cursor: string | null };
type Preview = Members & { segment: Segment | null };
type Editor = { name: string; query: string; organization: string; attributeLabel: string; attributeValue: string;
  identity: Identity | ''; sample: Sample };
const emptyFilters: Filters = { query: '', organization: '', attribute: null, identity: null, sample: 'all' };

function isIdentity(value: unknown): value is Identity { return value === 'requested_destination' || value === 'authenticated_incoming'; }

function isFilters(value: unknown): value is Filters {
  return record(value) && text(value.query, 120) && text(value.organization, 120)
    && (value.identity === null || isIdentity(value.identity))
    && (value.sample === 'all' || value.sample === 'live' || value.sample === 'synthetic')
    && (value.attribute === null || (record(value.attribute) && text(value.attribute.label, 60) && text(value.attribute.value, 160)));
}

function isSegment(value: unknown): value is Segment {
  return record(value) && uuid(value.id) && text(value.name, 80) && integer(value.version, 1)
    && nullableDate(value.archived_at) && date(value.updated_at) && isFilters(value.filters);
}

function isContact(value: unknown): value is Contact {
  return record(value) && uuid(value.id) && text(value.provider_user_id, 512) && text(value.name, 120)
    && text(value.organization, 120) && isIdentity(value.identity) && typeof value.synthetic === 'boolean' && date(value.created_at);
}

function readMembers(value: unknown, account: string, segment: Segment | null): Members {
  if (!record(value) || value.account_id !== account || value.segment_id !== (segment?.id ?? null)
    || value.version !== (segment?.version ?? null) || !integer(value.total) || !Array.isArray(value.items)
    || value.items.length > 30 || value.items.length > value.total || !value.items.every(isContact)
    || (value.next_cursor !== null && (!text(value.next_cursor, 512) || !value.next_cursor))) throw new Unconfirmed();
  return { total: value.total, items: value.items, next_cursor: value.next_cursor };
}

export default function InboxContactSegments({ account, lang, request }: {
  account: string; lang: 'ru' | 'en'; request: PrivateRequest;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const pending = useRef(false);
  const [busy, setBusy] = useState(false);
  const [items, setItems] = useState<Segment[] | null>(null);
  const [selected, setSelected] = useState<Segment | null>(null);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [archive, setArchive] = useState(false);
  const [notice, setNotice] = useState('');
  const path = `/v1/accounts/${account}/inbox-contact-segments`;
  const heading = t('Сегменты клиентов', 'Contact segments');
  const number = new Intl.NumberFormat(lang);

  async function perform(task: () => Promise<void>, background = false) {
    if (pending.current) return false;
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
      const data = await panel.api(path, background ? { headers: { 'X-MP-Background': '1' } } : undefined);
      if (!record(data) || !Array.isArray(data.items) || data.items.length > 100 || !data.items.every(isSegment)) throw new Unconfirmed();
      setItems(data.items);
    }, background);
  }
  useInboxRefresh(['catalog'], () => load(true), true, !busy);

  function select(item: Segment) {
    setSelected(item);
    setEditor({ name: item.name, query: item.filters.query, organization: item.filters.organization,
      attributeLabel: item.filters.attribute?.label ?? '', attributeValue: item.filters.attribute?.value ?? '',
      identity: item.filters.identity ?? '', sample: item.filters.sample });
    setPreview(null);
  }

  function edit<Key extends keyof Editor>(key: Key, value: Editor[Key]) {
    setEditor(previous => previous && { ...previous, [key]: value });
    if (key !== 'name') setPreview(null);
    setNotice('');
  }

  const attributeLabel = editor?.attributeLabel.trim() ?? '';
  const attributeValue = editor?.attributeValue.trim() ?? '';
  const completeAttribute = Boolean(attributeLabel) === Boolean(attributeValue);
  const filters: Filters = editor ? { query: editor.query.trim(), organization: editor.organization.trim(),
    identity: editor.identity || null, sample: editor.sample,
    attribute: attributeLabel && attributeValue ? { label: attributeLabel, value: attributeValue } : null } : emptyFilters;
  const canEdit = !busy && selected !== null && selected.version < Number.MAX_SAFE_INTEGER;

  async function loadMembers(segment: Segment | null, cursor?: string) {
    const query = cursor ? `?${new URLSearchParams({ cursor })}` : '';
    const raw = segment ? await panel.api(`${path}/${segment.id}/members${query}`)
      : await panel.api(path + '/preview', { method: 'POST', body: JSON.stringify({ filters, cursor }) });
    const page = readMembers(raw, account, segment);
    setPreview(previous => ({ ...page, segment, items: cursor
      ? [...new Map([...(previous?.items ?? []), ...page.items].map(item => [item.id, item])).values()] : page.items }));
  }

  function save(archiveChange?: boolean) {
    if (!selected || !editor || !canEdit) return;
    const archived = archiveChange ?? Boolean(selected.archived_at);
    const name = archiveChange === undefined ? editor.name.trim() : selected.name;
    if (!plain(name, 80, 320) || (archiveChange === undefined && !completeAttribute)) return;
    void perform(async () => {
      const saved = await panel.api(`${path}/${selected.id}`, { method: 'PUT', body: JSON.stringify({
        name, filters: archiveChange === undefined ? filters : selected.filters, archived, expected_version: selected.version,
      }) });
      if (!isSegment(saved) || saved.id !== selected.id || saved.version !== selected.version + 1
        || Boolean(saved.archived_at) !== archived) throw new Unconfirmed();
      select(saved);
      setItems(previous => [saved, ...(previous ?? []).filter(item => item.id !== saved.id)]
        .sort((a, b) => a.name.localeCompare(b.name, lang)));
      setArchive(archived);
      setNotice(archiveChange === true ? t('Сегмент перенесён в архив.', 'Segment archived.')
        : archiveChange === false ? t('Сегмент восстановлен.', 'Segment restored.')
          : t('Сегмент сохранён.', 'Segment saved.'));
      await loadMembers(saved);
    });
  }

  const visible = items?.filter(item => Boolean(item.archived_at) === archive);
  return <section className="panel inbox-contact-segments" aria-label={heading}>
    <div className="inbox-private-heading"><h3>{heading}</h3>
      <button className="quiet" type="button" disabled={busy} onClick={() => void load()}>{t('Обновить список', 'Refresh list')}</button>
    </div>
    {!items && !panel.error && <p role="status">{t('Загрузка…', 'Loading…')}</p>}
    {items && <div className="inbox-segment-layout">
      <div className="inbox-segment-directory">
        <button className="secondary" type="button" disabled={busy || items.length >= 100} onClick={() => {
          panel.clearError(); setNotice(''); setArchive(false);
          select({ id: crypto.randomUUID(), filters: emptyFilters, name: '', version: 0, archived_at: null, updated_at: '' });
        }}>{t('Новый сегмент', 'New segment')}</button>
        {items.length >= 100 && <p className="muted small">{t('Достигнут лимит в 100 сегментов.', 'The 100-segment limit has been reached.')}</p>}
        <label className="inbox-check"><input type="checkbox" checked={archive} disabled={busy}
          onChange={event => setArchive(event.target.checked)} />{t('Архив', 'Archive')}</label>
        {!visible?.length && <p className="muted">{archive ? t('Архив пуст.', 'The archive is empty.')
          : t('Активных сегментов пока нет.', 'No active segments yet.')}</p>}
        <ul aria-label={t('Сохранённые сегменты', 'Saved segments')}>
          {visible?.map(item => <li key={item.id}>
            <button type="button" className="quiet" aria-pressed={selected?.id === item.id} disabled={busy}
              onClick={() => void perform(async () => { select(item); await loadMembers(item); })}>{item.name}</button>
          </li>)}
        </ul>
      </div>
      {selected && editor && <div>
        <form className="inbox-segment-form" onSubmit={event => { event.preventDefault(); save(); }}>
          <label className="inbox-segment-wide">{t('Название сегмента', 'Segment name')}
            <input maxLength={80} required value={editor.name} disabled={!canEdit}
              onChange={event => edit('name', event.target.value)} />
          </label>
          <label>{t('Имя или ID контакта', 'Contact name or ID')}
            <input maxLength={120} value={editor.query} disabled={!canEdit} onChange={event => edit('query', event.target.value)} />
          </label>
          <label>{t('Организация', 'Organization')}
            <input maxLength={120} value={editor.organization} disabled={!canEdit} onChange={event => edit('organization', event.target.value)} />
          </label>
          <label>{t('Источник контакта', 'Contact source')}
            <select value={editor.identity} disabled={!canEdit} onChange={event => edit('identity', event.target.value as Editor['identity'])}>
              <option value="">{t('Любой источник', 'Any source')}</option>
              <option value="authenticated_incoming">{t('Подтверждён входящим', 'Verified by incoming message')}</option>
              <option value="requested_destination">{t('Создан по адресу получателя', 'Created from a destination')}</option>
            </select>
          </label>
          <label>{t('Данные', 'Data')}
            <select value={editor.sample} disabled={!canEdit} onChange={event => edit('sample', event.target.value as Sample)}>
              <option value="all">{t('Все контакты', 'All contacts')}</option>
              <option value="live">{t('Рабочие контакты', 'Live contacts')}</option>
              <option value="synthetic">{t('Демо-контакты', 'Demo contacts')}</option>
            </select>
          </label>
          <label>{t('Поле профиля', 'Profile field')}
            <input maxLength={60} value={editor.attributeLabel} disabled={!canEdit} onChange={event => edit('attributeLabel', event.target.value)} />
          </label>
          <label>{t('Значение поля', 'Field value')}
            <input maxLength={160} value={editor.attributeValue} disabled={!canEdit} onChange={event => edit('attributeValue', event.target.value)} />
          </label>
          {!completeAttribute && <p className="muted small inbox-segment-wide">{t('Укажите поле профиля и его значение.',
            'Enter a profile field and its value.')}</p>}
          <div className="inbox-private-actions inbox-segment-wide">
            <button className="secondary" type="button" disabled={busy || !completeAttribute}
              onClick={() => void perform(() => loadMembers(null))}>{t('Проверить фильтры', 'Preview filters')}</button>
            <button className="primary" type="submit" disabled={!canEdit || !completeAttribute || !plain(editor.name, 80, 320)}>
              {t('Сохранить сегмент', 'Save segment')}</button>
            {selected.version > 0 && <button className="quiet" type="button" disabled={!canEdit}
              onClick={() => save(!selected.archived_at)}>{selected.archived_at
                ? t('Восстановить сегмент', 'Restore segment') : t('В архив', 'Archive segment')}</button>}
          </div>
        </form>
        {preview && <section className="inbox-segment-members" aria-label={t('Состав сегмента', 'Segment members')}>
          <h4>{t('Состав сегмента', 'Segment members')} <span>{number.format(preview.total)}</span></h4>
          {!preview.items.length ? <p className="muted">{t('Контакты по этим фильтрам не найдены.', 'No contacts match these filters.')}</p>
            : <ul>
              {preview.items.map(item => <li key={item.id}>
                <div><strong>{item.name || item.provider_user_id}</strong>{item.name && <small>{item.provider_user_id}</small>}</div>
                <div>{item.organization || '—'}{item.synthetic && <small>{t('Демо-контакт', 'Demo contact')}</small>}</div>
              </li>)}
            </ul>}
          {preview.next_cursor && <button className="secondary" type="button" disabled={busy}
            onClick={() => void perform(() => loadMembers(preview.segment, preview.next_cursor ?? undefined))}>
            {t('Ещё контакты', 'More contacts')}</button>}
        </section>}
      </div>}
    </div>}
    {notice && <p role="status">{notice}</p>}
    {panel.error && <p className="feedback error" role="alert">{panel.error.includes('contact_segment_name_conflict')
      ? t('Активный сегмент с таким названием уже есть.', 'An active segment already has this name.')
      : panel.error.startsWith('409') ? t('Сегмент изменился. Обновите список и откройте его снова.', 'The segment changed. Refresh the list and reopen it.')
        : t('Не удалось выполнить действие. Повторите запрос.', 'Could not complete the action. Try again.')}</p>}
  </section>;
}
