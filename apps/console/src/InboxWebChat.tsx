import { useRef, useState } from 'react';
import { integer, record, Unconfirmed, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';
import { useInboxRefresh } from './inboxRefresh';

type Publication = { publication_id: string | null; version: number; ready: boolean };

function parsePublication(value: unknown): Publication {
  if (!record(value) || (value.publication_id !== null && !uuid(value.publication_id)) || !integer(value.version)
    || typeof value.ready !== 'boolean') throw new Unconfirmed();
  return { publication_id: value.publication_id, version: value.version, ready: value.ready };
}

export default function InboxWebChat({ account, workspace, lang, request }: {
  account: string; workspace: string; lang: 'ru' | 'en'; request: PrivateRequest;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const [settings, setSettings] = useState<Publication | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const pending = useRef(false);
  const path = `/v1/accounts/${account}/web-chat`;
  const heading = t('Публикация веб-чата', 'Web chat publication');
  const link = settings?.publication_id ? `${window.location.origin}/chat/${workspace}/${account}/${settings.publication_id}` : '';

  async function perform(task: () => Promise<void>, background = false) {
    if (pending.current) return false;
    pending.current = true;
    setBusy(true);
    if (!background) panel.clearError();
    try { await task(); }
    catch (failure) { panel.fail(failure); }
    finally {
      pending.current = false;
      if (panel.alive.current) setBusy(false);
    }
  }

  function load(background = false) {
    return perform(async () => setSettings(parsePublication(await panel.api(path,
      background ? { headers: { 'X-MP-Background': '1' } } : undefined))), background);
  }

  useInboxRefresh(['catalog', 'thread'], () => load(true), true, !busy);

  return <section className="panel inbox-routing-teams" aria-label={heading}>
    <div className="inbox-private-heading"><h3>{heading}</h3>
      <button className="quiet" disabled={busy} type="button" onClick={() => void load()}>{t('Обновить', 'Refresh')}</button>
    </div>
    {!settings && !panel.error && <p>{t('Загрузка…', 'Loading…')}</p>}
    {settings && !settings.ready && <p>{t('Для публикации запустите аккаунт веб-чата.', 'Start the web chat account to publish it.')}</p>}
    {settings?.ready && <>
      {link && <label>{t('Ссылка для посетителей', 'Visitor link')}<input readOnly value={link} /></label>}
      <div className="inbox-private-actions">
        <button className="secondary" type="button" disabled={busy || settings.version >= Number.MAX_SAFE_INTEGER}
          onClick={() => {
            setNotice('');
            void perform(async () => {
              const enabled = !settings.publication_id;
              const result = parsePublication(await panel.api(path, { method: 'PUT', body: JSON.stringify({
                enabled, expected_version: settings.version,
              }) }));
              if (result.version !== settings.version + 1 || Boolean(result.publication_id) !== enabled) throw new Unconfirmed();
              setSettings(result);
              setNotice(enabled ? t('Веб-чат опубликован.', 'Web chat published.')
                : t('Публикация отозвана.', 'Publication revoked.'));
            });
          }}>{link ? t('Отозвать ссылку', 'Revoke link') : t('Опубликовать', 'Publish')}</button>
        {link && <a className="secondary" href={link} target="_blank" rel="noopener noreferrer">
          {t('Страница посетителя', 'Visitor page')}</a>}
      </div>
    </>}
    {notice && <p role="status">{notice}</p>}
    {panel.error && <p className="feedback error" role="alert">{panel.error.startsWith('409')
      ? t('Состояние изменилось. Обновите настройки.', 'The state changed. Refresh the settings.')
      : t('Не удалось подтвердить публикацию.', 'Could not confirm the publication.')}</p>}
  </section>;
}
