import { useEffect, useRef, useState } from 'react';

type Invitation = { id: string; email: string; role: string; account_ids: string[]; all_accounts: boolean; expires_at: string; used_at: string | null; revoked_at: string | null; mail_state?: string };
type Props = { lang: 'ru' | 'en'; csrf: string; workspace: string; role?: string; accounts: { id: string; name: string }[]; onAccepted: (workspaceId: string) => Promise<void> };

export default function InvitationManagement({ lang, csrf, workspace, role, accounts, onAccepted }: Props) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const [invitations, setInvitations] = useState<Invitation[]>([]);
  const [email, setEmail] = useState('');
  const [inviteRole, setInviteRole] = useState('operator');
  const [accountIds, setAccountIds] = useState<string[]>([]);
  const [token, setToken] = useState('');
  const [canManage, setCanManage] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const epoch = useRef(0);
  useEffect(() => { setError(''); setNotice(''); }, [lang]);
  const managerRole = role === 'owner' || role === 'admin';
  function mailStatus(state?: string) {
    switch (state) {
      case 'pending': return t('Письмо ждёт отправки', 'Mail is awaiting dispatch');
      case 'dispatching': return t('Письмо отправляется', 'Mail is being sent');
      case 'delivered': return t('Письмо передано для доставки', 'Mail was handed over for delivery');
      case 'dead_letter': return t('Не удалось отправить письмо', 'Mail could not be sent');
      case 'canceled': return t('Отправка письма отменена', 'Mail dispatch was canceled');
      case 'expired': return t('Срок отправки письма истёк', 'Mail dispatch expired');
      default: return t('Доставка письма не подтверждена', 'Mail delivery is unconfirmed');
    }
  }
  async function api(path: string, method = 'GET', body?: unknown) {
    const version = epoch.current;
    const response = await fetch(path, { method, credentials: 'same-origin', cache: 'no-store', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf, ...(workspace ? { 'X-Workspace-ID': workspace } : {}) }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
    const data = response.status === 204 ? {} : await response.json();
    if (version !== epoch.current) throw new Error('context_changed');
    if (!response.ok) throw new Error(`${response.status} · ${data.error?.code ?? data.detail ?? 'request_failed'}`);
    return data;
  }
  async function perform(task: () => Promise<void>) {
    const version = epoch.current;
    setBusy(true); setError(''); setNotice('');
    try { await task(); } catch (cause) { if (version === epoch.current) setError((cause as Error).message); }
    finally { if (version === epoch.current) setBusy(false); }
  }
  async function load() { setInvitations((await api('/v1/invitations')).items); setCanManage(true); }
  useEffect(() => {
    epoch.current += 1;
    setInvitations([]); setToken(''); setAccountIds([]); setCanManage(false);
    if (workspace && managerRole) void perform(load);
    return () => { epoch.current += 1; };
  }, [workspace, csrf, managerRole]);
  async function importFile(file: File) {
    const version = epoch.current;
    if (file.size > 16_384) throw new Error(t('Файл письма слишком большой.', 'Mail file is too large.'));
    let data; try { data = JSON.parse(await file.text()); } catch { throw new Error(t('Не удалось прочитать письмо.', 'Could not read the mail file.')); }
    if (version !== epoch.current) throw new Error('context_changed');
    if (data?.purpose !== 'workspace_invitation' || typeof data.token !== 'string' || data.token.length < 100 || data.token.length > 200) throw new Error(t('Файл не содержит приглашения.', 'The file does not contain an invitation.'));
    setToken(data.token);
  }
  return <section className="access-list" aria-label={t('Приглашения', 'Invitations')}>
    <div className="access-heading"><h3>{t('Приглашения в команду', 'Team invitations')}</h3>{workspace && managerRole && <button className="quiet" disabled={busy} onClick={() => void perform(load)}>{t('Обновить приглашения', 'Refresh invitations')}</button>}</div>
    <div className="identity-grid">
      <section><h3>{t('Принять приглашение', 'Accept invitation')}</h3><p className="muted small">{t('Войдите с email, указанным в приглашении. Код используется один раз.', 'Sign in with the email addressed by the invitation. The token can be used once.')}</p><form onSubmit={event => { event.preventDefault(); void perform(async () => { const result = await api('/v1/invitations/accept', 'POST', { token }); setToken(''); await onAccepted(result.workspace_id); setNotice(t('Приглашение принято.', 'Invitation accepted.')); }); }}><label>{t('Код приглашения', 'Invitation token')}<input type="password" autoComplete="off" minLength={100} maxLength={200} value={token} onChange={event => setToken(event.target.value)} required /></label><label>{t('Файл письма с приглашением', 'Invitation mail file')}<input type="file" accept="application/json,.json" disabled={busy} onChange={event => { const file = event.target.files?.[0]; event.target.value = ''; if (file) void perform(() => importFile(file)); }} /></label><button className="secondary" disabled={busy}>{t('Принять приглашение', 'Accept invitation')}</button></form></section>
      {workspace && canManage && <section><h3>{t('Пригласить коллегу', 'Invite a teammate')}</h3><p className="muted small">{t('Доступ ограничен отмеченными аккаунтами. Письмо сохранится локально, внешней отправки нет.', 'Access is restricted to selected accounts. Mail is saved locally; no external mail is sent.')}</p><form onSubmit={event => { event.preventDefault(); void perform(async () => { await api('/v1/invitations', 'POST', { email, role: inviteRole, all_accounts: false, account_ids: accountIds }); setEmail(''); await load(); setNotice(t('Приглашение создано. Статус отправки письма показан в списке.', 'Invitation created. Mail dispatch status is shown in the list.')); }); }}><label>{t('Email коллеги', 'Teammate email')}<input type="email" autoComplete="off" required value={email} onChange={event => setEmail(event.target.value)} /></label><label>{t('Роль в команде', 'Team role')}<select value={inviteRole} onChange={event => setInviteRole(event.target.value)}>{['operator', 'supervisor', 'developer', 'billing_viewer', 'admin'].map(value => <option key={value} value={value}>{value}</option>)}</select></label><fieldset className="account-scopes"><legend>{t('Доступные аккаунты', 'Allowed accounts')}</legend>{accounts.map(account => <label key={account.id}><input type="checkbox" checked={accountIds.includes(account.id)} onChange={event => setAccountIds(values => event.target.checked ? [...values, account.id] : values.filter(id => id !== account.id))} />{account.name}</label>)}{!accounts.length && <p className="muted small">{t('Сначала добавьте аккаунт.', 'Add an account first.')}</p>}</fieldset><button className="secondary" disabled={busy || (!accountIds.length && inviteRole !== 'billing_viewer')}>{t('Создать приглашение', 'Create invitation')}</button></form></section>}
    </div>
    {canManage && invitations.map(item => <article className="access-row" key={item.id} aria-label={`${t('Приглашение', 'Invitation')} ${item.email}`}><div><strong>{item.email}</strong><p>{item.role} · {item.used_at ? t('Принято', 'Accepted') : item.revoked_at ? t('Отозвано', 'Revoked') : Date.parse(item.expires_at) <= Date.now() ? t('Истекло', 'Expired') : t('Ожидает ответа', 'Pending')}</p><p>{mailStatus(item.mail_state)}</p><p>{t('До', 'Until')} {new Date(item.expires_at).toLocaleString(lang === 'ru' ? 'ru-RU' : 'en-US')}</p><p>{item.account_ids.map(id => accounts.find(account => account.id === id)?.name ?? id).join(', ')}</p></div><button className="quiet danger" disabled={busy || Boolean(item.used_at || item.revoked_at)} onClick={() => void perform(async () => { await api(`/v1/invitations/${item.id}`, 'DELETE'); await load(); setNotice(t('Приглашение отозвано.', 'Invitation revoked.')); })}>{t('Отозвать приглашение', 'Revoke invitation')}</button></article>)}
    {error && <div className="feedback error" role="alert">{error}</div>}{notice && <div className="feedback success" role="status">{notice}</div>}
  </section>;
}
