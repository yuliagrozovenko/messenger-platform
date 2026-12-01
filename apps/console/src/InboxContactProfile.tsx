import { useRef, useState } from 'react';
import { integer, record, text, type PrivateRequest, Unconfirmed, usePrivatePanel } from './inboxPrivate';

type Profile = {contact_id: string; name: string; organization: string; can_edit: boolean; version: number};
function parseProfile(value: unknown, contact: string): Profile {
  if (!record(value) || value.contact_id !== contact || !text(value.name, 120)
    || !text(value.organization, 120) || typeof value.can_edit !== 'boolean' || !integer(value.version)) {
    throw new Unconfirmed();
  }
  return value as Profile;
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
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [saved, setSaved] = useState(false);
  const pending = useRef(false);
  const path = `/v1/accounts/${account}/inbox-contact-profiles/${contact}`;

  async function perform(update?: {version: number; name: string; organization: string}) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);setSaved(false);panel.clearError();
    try {
      const result = parseProfile(await panel.api(path, update ? {
        method: 'PUT',
        body: JSON.stringify({name:update.name, organization:update.organization, expected_version:update.version}),
      } : undefined), contact);
      if (update && (result.version !== update.version + 1
        || result.name !== update.name || result.organization !== update.organization)) throw new Unconfirmed();
      if (panel.alive.current) {
        setProfile(result);setName(result.name);setOrganization(result.organization);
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
        if (!conflict) void perform({version:profile.version, name:name.trim(), organization:organization.trim()});
      }}>
        <label>{t('Имя клиента', 'Customer name')}
          <input value={name} onChange={event => {setName(event.target.value);setSaved(false);}} maxLength={120} disabled={busy}/>
        </label>
        <label>{t('Организация', 'Organization')}
          <input value={organization} onChange={event => {setOrganization(event.target.value);setSaved(false);}} maxLength={120} disabled={busy}/>
        </label>
        <button className="primary" type="submit" disabled={busy || conflict || profile.version >= Number.MAX_SAFE_INTEGER
          || (profile.name === name.trim() && profile.organization === organization.trim())}>
          {t('Сохранить профиль', 'Save profile')}
        </button>
      </form> : <dl>
        <div><dt>{t('Имя клиента', 'Customer name')}</dt><dd>{profile.name || '—'}</dd></div>
        <div><dt>{t('Организация', 'Organization')}</dt><dd>{profile.organization || '—'}</dd></div>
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
