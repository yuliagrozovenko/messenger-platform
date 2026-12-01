import { useRef, useState } from 'react';
import { integer, record, text, type PrivateRequest, Unconfirmed, usePrivatePanel } from './inboxPrivate';

type Attribute = {label: string; value: string};
type Profile = {
  contact_id: string; name: string; organization: string; can_edit: boolean; version: number; attributes: Attribute[];
};
type DraftAttribute = Attribute & {id: number};
const LIMIT = 8;
function isAttribute(item: unknown): item is Attribute {
  return record(item) && text(item.label, 60) && Boolean(item.label.trim())
    && text(item.value, 160) && Boolean(item.value.trim());
}
function sameAttributes(a: Attribute[], b: Attribute[]) {
  return a.length === b.length && a.every((attribute, index) =>
    attribute.label === b[index].label && attribute.value === b[index].value);
}
function parseProfile(value: unknown, contact: string): Profile {
  if (!record(value) || value.contact_id !== contact || !text(value.name, 120)
    || !text(value.organization, 120) || typeof value.can_edit !== 'boolean' || !integer(value.version)) {
    throw new Unconfirmed();
  }
  const attributes = value.attributes ?? [];
  if (!Array.isArray(attributes) || attributes.length > LIMIT || !attributes.every(isAttribute)) throw new Unconfirmed();
  return {contact_id: contact, name: value.name, organization: value.organization,
    can_edit: value.can_edit, version: value.version, attributes};
}

export default function InboxContactProfile({ lang, account, contact, request }: {
  lang: 'ru' | 'en'; account: string; contact: string; request: PrivateRequest;
}) {
  const panel = usePrivatePanel(request);
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const [open, setOpen] = useState(false);
  const [profile, setProfile] = useState<Profile | null>(null);
  const [name, setName] = useState('');
  const [organization, setOrganization] = useState('');
  const [attributes, setAttributes] = useState<DraftAttribute[]>([]);
  const nextId = useRef(0);
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [saved, setSaved] = useState(false);
  const pending = useRef(false);
  const path = `/v1/accounts/${account}/inbox-contact-profiles/${contact}`;

  const normalized = attributes.map(({label, value}) => ({label: label.trim(), value: value.trim()}));
  const distinct = new Set(normalized.map(attribute => attribute.label.toLocaleLowerCase())).size === normalized.length;
  const valid = distinct && normalized.every(isAttribute);
  const changed = Boolean(profile && (profile.name !== name.trim() || profile.organization !== organization.trim()
    || !sameAttributes(profile.attributes, normalized)));
  function editAttribute(id: number, field: keyof Attribute, value: string) {
    setAttributes(items => items.map(item => item.id === id ? {...item, [field]:value} : item));
    setSaved(false);
  }

  async function perform(update?: {version: number; name: string; organization: string; attributes: Attribute[]}) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);setSaved(false);panel.clearError();
    try {
      const result = parseProfile(await panel.api(path, update ? {
        method: 'PUT',
        body: JSON.stringify({name:update.name, organization:update.organization, attributes:update.attributes,
          expected_version:update.version}),
      } : undefined), contact);
      if (update && (result.version !== update.version + 1
        || result.name !== update.name || result.organization !== update.organization
        || !sameAttributes(result.attributes, update.attributes))) throw new Unconfirmed();
      if (panel.alive.current) {
        setProfile(result);setName(result.name);setOrganization(result.organization);
        setAttributes(result.attributes.map(item => ({...item, id:nextId.current++})));
        setConflict(false);setSaved(Boolean(update));
      }
    } catch (failure) {
      panel.fail(failure);
      if (panel.alive.current && (failure as {status?: number}).status === 409) setConflict(true);
    } finally {
      pending.current = false;
      if (panel.alive.current) setBusy(false);
    }
  }

  return <div className="inbox-contact-profile">
    <button className="secondary" type="button" aria-expanded={open} onClick={() => {
      if (!open && !profile) void perform();
      setOpen(value => !value);
    }}>{t('Профиль клиента', 'Customer profile')}</button>
    {open && <section aria-label={t('Профиль клиента', 'Customer profile')}>
      {busy && !profile && <p>{t('Загрузка…', 'Loading…')}</p>}
      {profile && (profile.can_edit ? <form onSubmit={event => {
        event.preventDefault();
        if (!conflict && valid && changed) void perform({version:profile.version, name:name.trim(),
          organization:organization.trim(), attributes:normalized});
      }}>
        <label>{t('Имя клиента', 'Customer name')}
          <input value={name} onChange={event => {setName(event.target.value);setSaved(false);}} maxLength={120} disabled={busy}/>
        </label>
        <label>{t('Организация', 'Organization')}
          <input value={organization} onChange={event => {setOrganization(event.target.value);setSaved(false);}} maxLength={120} disabled={busy}/>
        </label>
        <fieldset className="inbox-profile-attributes" disabled={busy}>
          <legend>{t('Дополнительные поля', 'Custom fields')}</legend>
          {attributes.map((item, index) => <div className="inbox-profile-attribute" key={item.id}>
            <label>{t('Название поля', 'Field name')} {index + 1}
              <input value={item.label} onChange={event => editAttribute(item.id, 'label', event.target.value)}
                maxLength={60} required/>
            </label>
            <label>{t('Значение поля', 'Field value')} {index + 1}
              <input value={item.value} onChange={event => editAttribute(item.id, 'value', event.target.value)}
                maxLength={160} required/>
            </label>
            <button type="button" className="quiet" aria-label={`${t('Удалить поле', 'Remove field')} ${index + 1}`}
              onClick={() => {setAttributes(items => items.filter(value => value.id !== item.id));setSaved(false);}}>
              {t('Удалить', 'Remove')}
            </button>
          </div>)}
          {!distinct && <p>{t('Названия полей должны быть разными.', 'Field names must be distinct.')}</p>}
          <button type="button" className="secondary" disabled={attributes.length >= LIMIT} onClick={() => {
            const id = nextId.current++;
            setAttributes(items => [...items, {id, label:'', value:''}]);setSaved(false);
          }}>{t('Добавить поле', 'Add field')}</button>
        </fieldset>
        <button className="primary" type="submit" disabled={busy || conflict || !valid || !changed
          || profile.version >= Number.MAX_SAFE_INTEGER}>
          {t('Сохранить профиль', 'Save profile')}
        </button>
      </form> : <dl>
        <div><dt>{t('Имя клиента', 'Customer name')}</dt><dd>{profile.name || '—'}</dd></div>
        <div><dt>{t('Организация', 'Organization')}</dt><dd>{profile.organization || '—'}</dd></div>
        {profile.attributes.map(attribute => <div key={attribute.label}>
          <dt>{attribute.label}</dt><dd>{attribute.value}</dd>
        </div>)}
      </dl>)}
      {saved && <p role="status">{t('Профиль сохранён.', 'Profile saved.')}</p>}
      {panel.error && <p role="alert" className="feedback error">
        {conflict ? t('Профиль уже изменился. Загрузите актуальную версию перед сохранением.',
          'The profile changed. Load the latest version before saving.')
          : t('Не удалось подтвердить состояние профиля.', 'Could not confirm the profile state.')}
      </p>}
      <button className="quiet" type="button" disabled={busy} onClick={() => void perform()}>
        {t('Загрузить актуальный профиль', 'Load latest profile')}
      </button>
    </section>}
  </div>;
}
