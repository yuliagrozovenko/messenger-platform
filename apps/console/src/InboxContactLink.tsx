import { useState } from 'react';
import { integer, record, text, Unconfirmed, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';

export type ContactLink = { contact_id: string | null; version: number; can_edit: boolean };
type Choice = { id: string; name: string; provider_user_id: string };

export function parseContactLink(value: unknown): ContactLink {
  if (!record(value) || !integer(value.version) || typeof value.can_edit !== 'boolean'
    || (value.contact_id !== null && (!uuid(value.contact_id) || value.version === 0))) throw new Unconfirmed();
  return { contact_id: value.contact_id, version: value.version, can_edit: value.can_edit };
}

function isChoice(value: unknown): value is Choice {
  return record(value) && uuid(value.id) && text(value.name, 120)
    && text(value.provider_user_id, 512) && value.provider_user_id.length > 0;
}

export default function InboxContactLink({ lang, account, link, request, onSave, disabled }: {
  lang: 'ru' | 'en'; account: string; link: ContactLink; request: PrivateRequest;
  onSave: (contact: string | null, version: number) => Promise<void>; disabled: boolean;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const [editing, setEditing] = useState<number | null>(null);
  const [query, setQuery] = useState('');
  const [items, setItems] = useState<Choice[] | null>(null);
  const [more, setMore] = useState(false);
  const [choice, setChoice] = useState('');
  const [busy, setBusy] = useState(false);
  const stale = editing !== null && editing !== link.version;
  const locked = busy || disabled || link.version >= Number.MAX_SAFE_INTEGER;

  async function search() {
    if (locked || !query.trim() || stale) return;
    setBusy(true);
    panel.clearError();
    setItems(null);
    setChoice('');
    try {
      const data = await panel.api(`/v1/accounts/${account}/inbox-contact-directory?q=${encodeURIComponent(query.trim())}`);
      if (!record(data) || !Array.isArray(data.items) || data.items.length > 20 || !data.items.every(isChoice)
        || typeof data.has_more !== 'boolean') throw new Unconfirmed();
      setItems(data.items);
      setMore(data.has_more);
    } catch (failure) {
      panel.fail(failure);
    } finally {
      if (panel.alive.current) setBusy(false);
    }
  }

  async function update(contact: string | null) {
    if (locked || stale || editing === null || contact === link.contact_id) return;
    setBusy(true);
    panel.clearError();
    try {
      await onSave(contact, editing);
      setEditing(null);
    } catch (failure) {
      panel.fail(failure);
    } finally {
      if (panel.alive.current) setBusy(false);
    }
  }

  if (!link.can_edit) return null;

  return <div className="inbox-contact-link">
    <button className="secondary" type="button" disabled={locked} aria-expanded={editing !== null} onClick={() => {
      setEditing(editing === null ? link.version : null);
      setQuery('');
      setItems(null);
      setChoice('');
      panel.clearError();
    }}>{link.contact_id ? t('Изменить связь с контактом', 'Change contact link') : t('Связать с контактом', 'Link a contact')}</button>
    {editing !== null && <section aria-label={t('Связь с контактом', 'Contact link')} aria-busy={busy}>
      {stale ? <p role="alert" className="feedback error">
        {t('Связь изменилась. Откройте редактор заново.', 'The link changed. Reopen the editor.')}
      </p> : <>
        <form onSubmit={event => {event.preventDefault();void search();}}>
          <label>{t('Имя или ID пользователя', 'Name or provider user ID')}
            <input maxLength={512} value={query} disabled={locked} onChange={event => {
              setQuery(event.target.value);setItems(null);setChoice('');
            }}/>
          </label>
          <button className="secondary" disabled={locked || !query.trim()}>{t('Найти контакт', 'Find contact')}</button>
        </form>
        {items?.length === 0 && <p>{t('Контакты не найдены.', 'No contacts found.')}</p>}
        {Boolean(items?.length) && <div className="inbox-contact-link-choices">
          <label>{t('Контакт', 'Contact')}
            <select aria-label={t('Контакт', 'Contact')} value={choice} disabled={locked}
              onChange={event => setChoice(event.target.value)}>
              <option value="">{t('Выберите контакт', 'Select a contact')}</option>
              {items?.map(item => <option value={item.id} key={item.id}>
                {item.name ? `${item.name} · ${item.provider_user_id}` : item.provider_user_id}
              </option>)}
            </select>
          </label>
          <button type="button" className="primary" disabled={locked || !choice || choice === link.contact_id}
            onClick={() => void update(choice)}>{t('Сохранить связь', 'Save contact link')}</button>
        </div>}
        {items && more && <p>{t('Уточните запрос, чтобы найти остальные контакты.', 'Refine your search to find other contacts.')}</p>}
        {link.contact_id && <button type="button" className="quiet" disabled={locked} onClick={() => void update(null)}>
          {t('Отвязать контакт', 'Unlink contact')}
        </button>}
        {panel.error && <p role="alert" className="feedback error">
          {t('Не удалось подтвердить действие.', 'Could not confirm the action.')}
        </p>}
      </>}
    </section>}
  </div>;
}
