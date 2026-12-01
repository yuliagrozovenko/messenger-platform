import { useEffect, useRef, useState } from 'react';

type Key = { id: string; prefix: string; label: string; account_ids: string[]; actions: string[]; expires_at: string; revoked_at: string | null; last_used_at: string | null };
type Session = { id: string; created_at: string; expires_at: string; last_seen_at: string };
type Props = {
  lang: 'ru' | 'en'; csrf: string; workspace: string; keysEnabled: boolean; keyRevision: number;
  accounts: { id: string; name: string }[]; onSignOut: () => void;
};

export default function AccessManagement({ lang, csrf, workspace, keysEnabled, keyRevision, accounts, onSignOut }: Props) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const [keys, setKeys] = useState<Key[]>([]);
  const [sessions, setSessions] = useState<Session[]>([]);
  const [currentSession, setCurrentSession] = useState('');
  const [secret, setSecret] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const epoch = useRef(0);
  useEffect(() => { setError(''); setNotice(''); }, [lang]);
  const date = (value: string | null) => value ? new Date(value).toLocaleString(lang === 'ru' ? 'ru-RU' : 'en-US') : '—';

  async function api(path: string, method = 'GET') {
    const version = epoch.current;
    const response = await fetch(path, {
      method, credentials: 'same-origin', cache: 'no-store',
      headers: { 'X-CSRF-Token': csrf, ...(workspace ? { 'X-Workspace-ID': workspace } : {}) },
    });
    const data = response.status === 204 ? {} : await response.json();
    if (version !== epoch.current) throw new Error('context_changed');
    if (!response.ok) throw new Error(`${response.status} · ${data.error?.code ?? data.detail ?? 'request_failed'}`);
    return data;
  }
  async function perform(task: () => Promise<void>) {
    const version = epoch.current;
    setBusy(true); setError(''); setNotice('');
    try { await task(); }
    catch (cause) { if (version === epoch.current) setError((cause as Error).message); }
    finally { if (version === epoch.current) setBusy(false); }
  }
  async function loadKeys() { setKeys((await api('/v1/api-keys')).items); }
  async function loadSessions() {
    const [me, result] = await Promise.all([api('/v1/auth/me'), api('/v1/auth/sessions')]);
    setCurrentSession(me.session_id); setSessions(result.items);
  }
  useEffect(() => {
    epoch.current += 1;
    setSecret(''); setKeys([]); setError(''); setNotice('');
    void perform(async () => {
      await loadSessions();
      if (workspace && keysEnabled) await loadKeys();
    });
    return () => { epoch.current += 1; };
  }, [workspace, csrf, keysEnabled, keyRevision]);

  async function rotate(id: string) {
    setSecret('');
    const result = await api(`/v1/api-keys/${id}/rotate`, 'POST');
    setSecret(result.secret); await loadKeys();
    setNotice(t('Старый ключ отозван. Сохраните новый ключ.', 'The old key was revoked. Save the new key.'));
  }
  async function revokeKey(id: string) {
    await api(`/v1/api-keys/${id}`, 'DELETE'); setSecret(''); await loadKeys();
    setNotice(t('Ключ отозван.', 'API key revoked.'));
  }
  async function revokeSession(id: string) {
    await api(`/v1/auth/sessions/${id}`, 'DELETE');
    if (id === currentSession) { epoch.current += 1; setSecret(''); onSignOut(); }
    else { await loadSessions(); setNotice(t('Сессия завершена.', 'Session revoked.')); }
  }

  return <div className="access-management">
    {workspace && keysEnabled && <section className="access-list" aria-label={t('Ключи API', 'API keys')}>
      <div className="access-heading"><h3>{t('Ключи API', 'API keys')}</h3><button className="quiet" disabled={busy} onClick={() => void perform(loadKeys)}>{t('Обновить ключи', 'Refresh keys')}</button></div>
      <p className="muted small">{t('Замена сразу отзывает старый ключ и выдаёт новый с теми же правами. Отозванные ключи больше не принимаются.', 'Rotation immediately revokes the old key and issues a new key with the same permissions. Revoked keys are no longer accepted.')}</p>
      {secret && <div className="key-reveal"><label>{t('Сохраните новый ключ: он показывается один раз', 'Save the new key: shown once')}<input type="password" readOnly autoComplete="off" value={secret} /></label><button className="quiet" onClick={() => void perform(async () => { await navigator.clipboard.writeText(secret); setNotice(t('Ключ скопирован.', 'Key copied.')); })}>{t('Скопировать новый ключ', 'Copy new key')}</button><button className="quiet" onClick={() => setSecret('')}>{t('Скрыть новый ключ', 'Dismiss new key')}</button></div>}
      {!keys.length && <p className="muted">{t('Нет доступных ключей.', 'No accessible keys.')}</p>}
      {keys.map(item => {
        const active = !item.revoked_at && Date.parse(item.expires_at) > Date.now();
        return <article className="access-row" key={item.id} aria-label={`${t('Ключ', 'Key')} ${item.label}`}>
          <div><strong>{item.label}</strong><code>{item.prefix}</code><p>{item.revoked_at ? t('Отозван', 'Revoked') : active ? t('Активен', 'Active') : t('Истёк', 'Expired')} · {t('до', 'until')} {date(item.expires_at)}</p><p>{t('Последнее использование', 'Last used')}: {date(item.last_used_at)}</p><details><summary>{t('Область доступа', 'Access scope')}</summary><p>{item.actions.join(', ')}</p><p>{item.account_ids.map(id => accounts.find(account => account.id === id)?.name ?? id).join(', ')}</p></details></div>
          <div className="access-actions"><button className="secondary" disabled={busy || !active} onClick={() => void perform(() => rotate(item.id))}>{t('Заменить ключ', 'Rotate key')}</button><button className="quiet danger" disabled={busy || Boolean(item.revoked_at)} onClick={() => void perform(() => revokeKey(item.id))}>{t('Отозвать ключ', 'Revoke key')}</button></div>
        </article>;
      })}
    </section>}
    <section className="access-list" aria-label={t('Активные сессии', 'Active sessions')}>
      <div className="access-heading"><h3>{t('Активные сессии', 'Active sessions')}</h3><button className="quiet" disabled={busy} onClick={() => void perform(loadSessions)}>{t('Обновить сессии', 'Refresh sessions')}</button></div>
      {!sessions.length && <p className="muted">{t('Активных сессий нет.', 'No active sessions.')}</p>}
      {sessions.map(item => <article className="access-row" key={item.id} aria-label={`${t('Сессия', 'Session')} ${item.id}`}><div><strong>{item.id === currentSession ? t('Эта сессия', 'This session') : t('Другая сессия', 'Other session')}</strong><code>{item.id.slice(0, 12)}</code><p>{t('Последняя активность', 'Last active')}: {date(item.last_seen_at)}</p><p>{t('Истекает', 'Expires')}: {date(item.expires_at)}</p></div><button className="quiet danger" disabled={busy} onClick={() => void perform(() => revokeSession(item.id))}>{item.id === currentSession ? t('Завершить эту сессию', 'Revoke this session') : t('Завершить сессию', 'Revoke session')}</button></article>)}
    </section>
    {error && <div role="alert" className="feedback error">{error}</div>}{notice && <div role="status" className="feedback success">{notice}</div>}
  </div>;
}
