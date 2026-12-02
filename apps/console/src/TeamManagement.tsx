import { useEffect, useRef, useState } from 'react';
import { Icon } from './ConsoleShell';
import './TeamManagement.css';

const roles = {
  owner: ['Владелец', 'Owner'],
  admin: ['Администратор', 'Administrator'],
  supervisor: ['Руководитель', 'Supervisor'],
  operator: ['Оператор', 'Operator'],
  developer: ['Разработчик', 'Developer'],
  billing_viewer: ['Наблюдатель биллинга', 'Billing viewer'],
} as const;

type Role = keyof typeof roles;
type Member = { id: string; user_id: string; email?: string | null; role: Role; revoked_at: string | null; all_accounts: boolean; account_ids: string[] };
type Team = { items: Member[]; viewer: { membership_id: string; role: Role; can_manage: boolean } };
type Edit = { id: string; role: Role; revoked: boolean; all_accounts: boolean; account_ids: string[] };
type Props = {
  lang: 'ru' | 'en'; workspace: string; csrf: string; accounts: { id: string; name: string }[];
  onOwnAccessChanged: () => Promise<void>;
};

function hasExplicitScope(role: Role) {
  return role === 'operator' || role === 'supervisor';
}

export default function TeamManagement({ lang, workspace, csrf, accounts, onOwnAccessChanged }: Props) {
  const ru = lang === 'ru';
  const t = (russian: string, english: string) => ru ? russian : english;
  const [team, setTeam] = useState<Team | null>(null);
  const [edit, setEdit] = useState<Edit | null>(null);
  const [filter, setFilter] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [mustRefresh, setMustRefresh] = useState(false);
  const scope = useRef<AbortController | null>(null);
  const pending = useRef(false);
  const editForm = useRef<HTMLFormElement>(null);

  function roleName(role: Role) { return roles[role]?.[ru ? 0 : 1] ?? role; }
  function displayName(member: Member) { return member.email || member.user_id; }
  const editingMember = team?.items.find(member => member.id === edit?.id);

  async function load(signal: AbortSignal) {
    const response = await fetch('/v1/memberships', {
      credentials: 'same-origin', cache: 'no-store', signal, headers: { 'X-Workspace-ID': workspace },
    });
    if (!response.ok) throw new Error(t('Не удалось загрузить участников.', 'Could not load team members.'));
    const data: Team = await response.json();
    if (!Array.isArray(data?.items) || typeof data.viewer?.can_manage !== 'boolean'
      || typeof data.viewer.membership_id !== 'string' || !Object.hasOwn(roles, data.viewer.role)
      || data.items.some(member => !member || typeof member.id !== 'string' || typeof member.user_id !== 'string'
        || !Object.hasOwn(roles, member.role) || typeof member.all_accounts !== 'boolean'
        || !Array.isArray(member.account_ids) || typeof member.email !== 'string' && member.email != null
        || typeof member.revoked_at !== 'string' && member.revoked_at !== null)) {
      throw new Error(t('Сервер вернул неполный список участников.', 'The server returned an incomplete team list.'));
    }
    if (!signal.aborted) {
      setTeam(data);
      setMustRefresh(false);
    }
  }

  async function perform(task: (signal: AbortSignal) => Promise<void>) {
    const signal = scope.current?.signal;
    if (!signal || signal.aborted || pending.current) return;
    pending.current = true;
    setBusy(true);setError('');setNotice('');
    try {
      await task(signal);
    } catch (failure) {
      if (!signal.aborted) setError((failure as Error).message);
    } finally {
      if (!signal.aborted) {
        pending.current = false;
        setBusy(false);
      }
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    scope.current = controller;
    pending.current = false;
    setTeam(null);setEdit(null);setFilter('');setMustRefresh(false);
    void perform(load);
    return () => controller.abort();
  }, [workspace, csrf]);

  useEffect(() => {
    if (edit?.id) editForm.current?.focus();
  }, [edit?.id]);

  function beginEdit(member: Member) {
    setError('');setNotice('');
    setEdit({ id: member.id, role: member.role, revoked: Boolean(member.revoked_at),
      all_accounts: member.all_accounts, account_ids: member.account_ids });
  }

  async function save(change: Edit, signal: AbortSignal) {
    const { id, ...body } = change;
    const uncertain = () => {
      if (!signal.aborted) {
        setEdit(null);
        setMustRefresh(true);
      }
      return new Error(t('Сервер не подтвердил результат. Обновите список перед следующим изменением.', 'The server did not confirm the outcome. Refresh the list before making another change.'));
    };
    let response: Response;
    try {
      response = await fetch(`/v1/memberships/${encodeURIComponent(id)}`, {
        method: 'PATCH', credentials: 'same-origin', cache: 'no-store', signal,
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf, 'X-Workspace-ID': workspace },
        body: JSON.stringify({ ...body, account_ids: body.all_accounts ? [] : body.account_ids }),
      });
    } catch {
      throw uncertain();
    }
    if (!response.ok) {
      if (response.status >= 500) throw uncertain();
      const data = await response.json().catch(() => null);
      const code: string | undefined = data?.error?.code;
      if (code === 'last_owner_required') throw new Error(t('В пространстве должен остаться хотя бы один владелец.', 'At least one owner must remain in the workspace.'));
      if (response.status === 401 || response.status === 403 || response.status === 404) {
        setEdit(null);
        setMustRefresh(true);
        throw new Error(t('Доступ изменился. Обновите список участников.', 'Access has changed. Refresh the team list.'));
      }
      throw new Error(`${t('Изменение не сохранено', 'Change was not saved')} · ${code ?? response.status}`);
    }
    const result = await response.json().catch(() => null);
    if (signal.aborted) return;
    if (!result || result.id !== id || result.role !== body.role || result.revoked !== body.revoked) throw uncertain();
    setEdit(null);
    setMustRefresh(true);
    if (team?.viewer.membership_id === id) await onOwnAccessChanged();
    if (signal.aborted) return;
    await load(signal);
    if (!signal.aborted) setNotice(t('Права участника обновлены.', 'Team member access updated.'));
  }

  const query = filter.trim().toLocaleLowerCase(lang);
  const visible = team?.items.filter(member =>
    [displayName(member), roleName(member.role), member.user_id].some(value => value.toLocaleLowerCase(lang).includes(query)),
  ) ?? [];

  return <section className="team-management" aria-label={t('Участники команды', 'Team members')}>
    <div className="team-toolbar">
      <label>{t('Поиск по имени, роли или ID', 'Search by name, role or ID')}
        <input type="search" value={filter} onChange={event => setFilter(event.target.value)} />
      </label>
      <button className="secondary" type="button" disabled={busy} onClick={() => void perform(load)}>
        {t('Обновить участников', 'Refresh team members')}
      </button>
    </div>
    {busy && !team && <p role="status">{t('Загружаем участников…', 'Loading team members…')}</p>}
    {error && <div role="alert" className="feedback error">{error}</div>}
    {notice && <div role="status" className="feedback success">{notice}</div>}
    {team && <>
      {!visible.length && <p className="team-empty">{query ? t('Участники не найдены.', 'No matching members.') : t('Участников пока нет.', 'No team members yet.')}</p>}
      <ul className="team-list">
        {visible.map(member => {
          const canEdit = team.viewer.can_manage && (team.viewer.role === 'owner' || member.role !== 'owner');
          return <li key={member.id}>
            <div className="team-list-identity">
              <span className="team-initial">{member.email?.[0]?.toUpperCase() ?? <Icon name="team"/>}</span>
              <div><strong>{displayName(member)}</strong>
                <span>{roleName(member.role)}{member.id === team.viewer.membership_id && ` · ${t('Вы', 'You')}`}</span>
              </div>
            </div>
            <span className={member.revoked_at ? 'team-status revoked' : 'team-status'}>
              {member.revoked_at ? t('Доступ отозван', 'Access revoked') : t('Активен', 'Active')}
            </span>
            <span className="team-scope">
              {member.all_accounts ? t('Все аккаунты', 'All accounts') : `${t('Аккаунты', 'Accounts')} · ${member.account_ids.length}`}
            </span>
            {canEdit && <button className="secondary" type="button" aria-label={`${t('Изменить доступ', 'Edit access')}: ${displayName(member)}`}
              disabled={busy || mustRefresh} onClick={() => beginEdit(member)}>{t('Изменить доступ', 'Edit access')}</button>}
          </li>;
        })}
      </ul>
    </>}
    {edit && editingMember && <form className="team-editor" ref={editForm} tabIndex={-1}
      aria-label={t('Права участника', 'Member access')}
      onSubmit={event => { event.preventDefault(); void perform(signal => save(edit, signal)); }}>
      <h3>{displayName(editingMember)}</h3>
      <label>{t('Роль участника', 'Member role')}
        <select value={edit.role} disabled={busy} onChange={event => {
          const role = event.target.value as Role;
          setEdit({ ...edit, role, all_accounts: !hasExplicitScope(role) && edit.all_accounts });
        }}>
          {(Object.keys(roles) as Role[]).filter(role => role !== 'owner' || team?.viewer.role === 'owner')
            .map(role => <option key={role} value={role}>{roleName(role)}</option>)}
        </select>
      </label>
      <fieldset className="account-scopes" disabled={busy}>
        <legend>{t('Доступ к аккаунтам', 'Account access')}</legend>
        {!hasExplicitScope(edit.role) && <label>
          <input type="checkbox" checked={edit.all_accounts}
            onChange={event => setEdit({ ...edit, all_accounts: event.target.checked })} />
          {t('Все аккаунты', 'All accounts')}
        </label>}
        {!edit.all_accounts && accounts.map(account => <label key={account.id}>
          <input type="checkbox" checked={edit.account_ids.includes(account.id)} onChange={event => {
            const account_ids = event.target.checked ? [...edit.account_ids, account.id] : edit.account_ids.filter(id => id !== account.id);
            setEdit({ ...edit, account_ids });
          }} />
          {account.name}
        </label>)}
        {!edit.all_accounts && !accounts.length && <p>{t('В рабочем пространстве пока нет аккаунтов.', 'This workspace has no accounts yet.')}</p>}
      </fieldset>
      <label>{t('Состояние доступа', 'Access status')}
        <select value={edit.revoked ? 'revoked' : 'active'} disabled={busy}
          onChange={event => setEdit({ ...edit, revoked: event.target.value === 'revoked' })}>
          <option value="active">{t('Активен', 'Active')}</option>
          <option value="revoked">{t('Доступ отозван', 'Access revoked')}</option>
        </select>
      </label>
      <div className="team-editor-actions">
        <button className="primary" type="submit" disabled={busy || mustRefresh}>{t('Сохранить права', 'Save access')}</button>
        <button className="secondary" type="button" disabled={busy} onClick={() => setEdit(null)}>{t('Отмена', 'Cancel')}</button>
      </div>
    </form>}
  </section>;
}
