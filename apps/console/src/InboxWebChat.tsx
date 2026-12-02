import { useRef, useState } from 'react';
import { integer, record, Unconfirmed, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';
import { useInboxRefresh } from './inboxRefresh';
import { supportPath } from './publicSupport';

type Publication = { publication_id: string | null; version: number; ready: boolean };
type Feedback = { available: boolean; enabled: boolean; version: number };

function parsePublication(value: unknown): Publication {
  if (!record(value) || (value.publication_id !== null && !uuid(value.publication_id)) || !integer(value.version)
    || typeof value.ready !== 'boolean') throw new Unconfirmed();
  return { publication_id: value.publication_id, version: value.version, ready: value.ready };
}

function parseFeedback(value: unknown): Feedback {
  if (!record(value) || typeof value.available !== 'boolean' || typeof value.enabled !== 'boolean'
    || !integer(value.version)) throw new Unconfirmed();
  return { available: value.available, enabled: value.enabled, version: value.version };
}

export default function InboxWebChat({ account, workspace, lang, request }: {
  account: string; workspace: string; lang: 'ru' | 'en'; request: PrivateRequest;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const [settings, setSettings] = useState<Publication | null>(null);
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const pending = useRef(false);
  const path = `/v1/accounts/${account}/web-chat`;
  const feedbackPath = `${path}-feedback`;
  const heading = t('Публикация веб-чата', 'Web chat publication');
  const location = settings?.publication_id ? { workspace, account, publication: settings.publication_id } : null;
  const link = location ? `${window.location.origin}${supportPath(location, 'chat')}` : '';
  const portal = location ? `${window.location.origin}${supportPath(location, 'portal')}` : '';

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
    return perform(async () => {
      const init = background ? { headers: { 'X-MP-Background': '1' } } : undefined;
      const [publication, policy] = await Promise.all([panel.api(path, init), panel.api(feedbackPath, init)]);
      setSettings(parsePublication(publication));
      setFeedback(parseFeedback(policy));
    }, background);
  }

  function toggleFeedback() {
    if (!feedback?.available || feedback.version >= Number.MAX_SAFE_INTEGER) return;
    const enabled = !feedback.enabled;
    setNotice('');
    void perform(async () => {
      const saved = parseFeedback(await panel.api(feedbackPath, { method: 'PUT', body: JSON.stringify({
        enabled, expected_version: feedback.version,
      }) }));
      if (!saved.available || saved.enabled !== enabled || saved.version !== feedback.version + 1) throw new Unconfirmed();
      setFeedback(saved);
      setNotice(enabled ? t('Сбор оценок включён.', 'Feedback is enabled.') : t('Сбор оценок выключен.', 'Feedback is disabled.'));
    });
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
      {portal && <label>{t('Ссылка на портал поддержки', 'Support portal link')}<input readOnly value={portal} /></label>}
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
        {portal && <a className="secondary" href={portal} target="_blank" rel="noopener noreferrer">
          {t('Портал поддержки', 'Support portal')}</a>}
      </div>
    </>}
    {feedback?.available && <section className="inbox-web-chat-feedback" aria-label={t('Оценки поддержки', 'Support feedback')}>
      <h4>{t('Оценки поддержки', 'Support feedback')}</h4>
      <p className="muted small">{t('После закрытия обращения посетитель сможет поставить оценку от 1 до 5.',
        'Visitors can rate their support experience from 1 to 5 after resolution.')}</p>
      <button className="secondary" type="button" disabled={busy || feedback.version >= Number.MAX_SAFE_INTEGER}
        onClick={toggleFeedback}>{feedback.enabled ? t('Выключить сбор оценок', 'Turn off feedback')
          : t('Включить сбор оценок', 'Turn on feedback')}</button>
    </section>}
    {notice && <p role="status">{notice}</p>}
    {panel.error && <p className="feedback error" role="alert">{panel.error.startsWith('409')
      ? t('Состояние изменилось. Обновите настройки.', 'The state changed. Refresh the settings.')
      : t('Не удалось подтвердить настройки веб-чата.', 'Could not confirm the web chat settings.')}</p>}
  </section>;
}
