import { useEffect, useRef, useState } from 'react';
import { useInboxRefresh } from './inboxRefresh';
import { integer, record, text, Unconfirmed, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';

type Language = 'ru' | 'en';
export type TeamOption = { id: string; name: string; archived: boolean };
type Team = TeamOption & { version: number; mine: boolean; member_ids: string[] | null };
export type TeamAssignment = { team: TeamOption | null; version: number; can_assign: boolean };
type Directory = { items: Team[]; next_cursor: string | null; can_manage: boolean };
type Candidate = { membership_id: string; role: string; email?: string };
type TeamDraft = { id: string; name: string; archived: boolean; version: number; members: string[] };

function isBadge(value: unknown): value is TeamOption & Record<string, unknown> {
  return record(value) && uuid(value.id) && text(value.name, 80) && Boolean(value.name.trim())
    && typeof value.archived === 'boolean';
}

function isTeam(value: unknown): value is Team {
  return isBadge(value) && integer(value.version, 1) && typeof value.mine === 'boolean'
    && (value.member_ids === null || (Array.isArray(value.member_ids) && value.member_ids.length <= 200
      && value.member_ids.every(uuid)));
}

export function parseTeamAssignment(value: unknown): TeamAssignment {
  if (!record(value) || !integer(value.version) || typeof value.can_assign !== 'boolean'
    || (value.team !== null && (!isBadge(value.team) || value.version === 0))) throw new Unconfirmed();
  return { team: value.team, version: value.version, can_assign: value.can_assign };
}

export function teamLabel(team: TeamOption, lang: Language) {
  return team.archived ? `${team.name} · ${lang === 'ru' ? 'архив' : 'archived'}` : team.name;
}

export function useRoutingTeams(account: string, request: PrivateRequest, enabled: boolean) {
  const panel = usePrivatePanel(request);
  const [directory, setDirectory] = useState<Directory | null>(null);
  const [loading, setLoading] = useState(false);
  const busy = useRef(false);
  const path = `/v1/accounts/${account}/inbox-teams`;

  async function load(cursor: string | null, background = false) {
    if (busy.current) return false;
    busy.current = true;
    setLoading(true);
    if (!background) panel.clearError();
    try {
      const url = cursor ? `${path}?cursor=${encodeURIComponent(cursor)}` : path;
      const data = await panel.api(url, background ? { headers: { 'X-MP-Background': '1' } } : undefined);
      if (!record(data) || typeof data.can_manage !== 'boolean' || !Array.isArray(data.items)
        || data.items.length > 50 || !data.items.every(isTeam)
        || (data.next_cursor !== null && (!text(data.next_cursor, 512) || !data.next_cursor))) throw new Unconfirmed();
      const entries = data.items;
      const canManage = data.can_manage;
      const next = data.next_cursor;
      setDirectory(prior => ({ items: cursor
        ? [...new Map([...(prior?.items ?? []), ...entries].map(team => [team.id, team])).values()] : entries,
        can_manage: canManage, next_cursor: next }));
      panel.clearError();
    } catch (failure) {
      panel.fail(failure);
    } finally {
      busy.current = false;
      if (panel.alive.current) setLoading(false);
    }
  }

  useInboxRefresh(['catalog'], () => load(null, true), enabled, !loading);
  useEffect(() => { if (!enabled) setDirectory(null); }, [enabled]);
  return { directory, path, loading, load, error: panel.error };
}

export function InboxTeamsPanel({ lang, account, request, teams }: {
  lang: Language; account: string; request: PrivateRequest; teams: ReturnType<typeof useRoutingTeams>;
}) {
  const panel = usePrivatePanel(request);
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const [draft, setDraft] = useState<TeamDraft | null>(null);
  const [candidates, setCandidates] = useState<Candidate[] | null>(null);
  const [nextCandidate, setNextCandidate] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const directory = teams.directory;

  async function loadCandidates(after: string | null) {
    setBusy(true);
    panel.clearError();
    try {
      const path = `/v1/accounts/${account}/inbox-assignees`;
      const data = await panel.api(after ? `${path}?after=${encodeURIComponent(after)}` : path);
      if (!record(data) || !Array.isArray(data.items) || data.items.length > 200 || !data.items.every((item): item is Candidate =>
        record(item) && uuid(item.membership_id) && text(item.role, 30)
        && (item.email === undefined || text(item.email, 254)))
        || (data.next_after !== undefined && !uuid(data.next_after))) throw new Unconfirmed();
      const items = data.items;
      setCandidates(prior => after
        ? [...new Map([...(prior ?? []), ...items].map(member => [member.membership_id, member])).values()] : items);
      setNextCandidate(data.next_after ?? null);
    } catch (failure) {
      panel.fail(failure);
    } finally {
      if (panel.alive.current) setBusy(false);
    }
  }

  function edit(team?: Team) {
    setDraft(team ? { id: team.id, name: team.name, archived: team.archived, version: team.version,
      members: team.member_ids ?? [] } : { id: crypto.randomUUID(), name: '', archived: false, version: 0, members: [] });
    panel.clearError();
    setMessage('');
    if (!candidates) void loadCandidates(null);
  }

  async function save(value: TeamDraft) {
    setBusy(true);
    panel.clearError();
    setMessage('');
    try {
      const data = await panel.api(`${teams.path}/${value.id}`, { method: 'PUT', body: JSON.stringify({
        name: value.name.trim(), archived: value.archived, expected_version: value.version, member_ids: value.members,
      }) });
      if (!isTeam(data) || data.id !== value.id || data.version !== value.version + 1
        || data.name !== value.name.trim() || data.archived !== value.archived
        || !data.member_ids || [...data.member_ids].sort().join() !== [...value.members].sort().join()) throw new Unconfirmed();
      setDraft(null);
      setMessage(t('Команда сохранена.', 'Team saved.'));
      await teams.load(null);
    } catch (failure) {
      panel.fail(failure);
      if ((failure as { status?: number }).status === 409) void teams.load(null);
    } finally {
      if (panel.alive.current) setBusy(false);
    }
  }

  const stale = draft && draft.version !== 0
    && directory?.items.some(team => team.id === draft.id && team.version !== draft.version);
  return <section className="panel inbox-routing-teams" aria-label={t('Команды маршрутизации', 'Routing teams')}>
    <div className="inbox-private-heading">
      <h3>{t('Команды маршрутизации', 'Routing teams')}</h3>
      <button className="quiet" type="button" disabled={busy || teams.loading} onClick={() => void teams.load(null)}>
        {t('Обновить команды', 'Refresh teams')}
      </button>
    </div>
    {directory?.items.length === 0 && <p>{t('Команд пока нет.', 'There are no teams yet.')}</p>}
    {directory && directory.items.length > 0 && <ul>
      {directory.items.map(team => <li key={team.id}>
        <strong>{teamLabel(team, lang)}</strong>
        {team.mine && <span>{t('Моя команда', 'My team')}</span>}
        {directory.can_manage && <button className="quiet" type="button" disabled={busy} onClick={() => void edit(team)}>
          {t('Изменить команду', 'Edit team')}
        </button>}
      </li>)}
    </ul>}
    {directory?.next_cursor && <button className="quiet" type="button" disabled={teams.loading}
      onClick={() => void teams.load(directory.next_cursor)}>{t('Ещё команды', 'More teams')}</button>}
    {directory?.can_manage && <>
      <button className="secondary" type="button" disabled={busy} onClick={() => void edit()}>
        {t('Создать команду', 'Create team')}
      </button>
      {draft && <form onSubmit={event => {
        event.preventDefault();
        if (!busy && !stale && candidates && draft.name.trim()) void save(draft);
      }}>
        <label>{t('Название команды', 'Team name')}
          <input value={draft.name} required maxLength={80} disabled={busy}
            onChange={event => setDraft({ ...draft, name: event.target.value })} />
        </label>
        {candidates && <fieldset className="inbox-routing-roster" disabled={busy}>
          <legend>{t('Участники команды', 'Team members')}</legend>
          {candidates.map(member => <label className="inbox-check" key={member.membership_id}>
            <input type="checkbox" checked={draft.members.includes(member.membership_id)}
              disabled={draft.members.length >= 200 && !draft.members.includes(member.membership_id)} onChange={event =>
              setDraft({ ...draft, members: event.target.checked ? [...draft.members, member.membership_id]
                : draft.members.filter(id => id !== member.membership_id) })} />
            {member.email ?? member.membership_id} · {member.role}
          </label>)}
          {nextCandidate && <button className="quiet" type="button" onClick={() => void loadCandidates(nextCandidate)}>
            {t('Ещё участники', 'More members')}
          </button>}
        </fieldset>}
        <label className="inbox-check"><input type="checkbox" checked={draft.archived} disabled={busy}
          onChange={event => setDraft({ ...draft, archived: event.target.checked })} />
          {t('В архиве', 'Archived')}
        </label>
        {stale && <p role="alert">{t('Команда изменилась. Откройте её заново.', 'The team changed. Open it again.')}</p>}
        <button className="primary" type="submit"
          disabled={busy || Boolean(stale) || !candidates || !draft.name.trim() || draft.version >= Number.MAX_SAFE_INTEGER}>
          {t('Сохранить команду', 'Save team')}
        </button>
        <button className="quiet" type="button" disabled={busy} onClick={() => setDraft(null)}>{t('Отмена', 'Cancel')}</button>
      </form>}
    </>}
    {message && <p role="status">{message}</p>}
    {(panel.error || teams.error) && <p role="alert" className="feedback error">
      {t('Не удалось подтвердить действие. Обновите команды.', 'Could not confirm the action. Refresh teams.')}
    </p>}
  </section>;
}

export function InboxTeamAssignment({ lang, assignment, teams, onSave, disabled }: {
  lang: Language; assignment: TeamAssignment; teams: Team[]; onSave: (id: string | null, version: number) => Promise<void>;
  disabled: boolean;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const [choice, setChoice] = useState<{ id: string; version: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const assigned = assignment.team?.id ?? '';
  const value = choice?.version === assignment.version ? choice.id : assigned;
  const options = teams.filter(team => !team.archived && team.id !== assignment.team?.id);
  const locked = busy || disabled || assignment.version >= Number.MAX_SAFE_INTEGER;
  if (!assignment.team && (!assignment.can_assign || !options.length)) return null;
  return <section className="inbox-team-assignment" aria-label={t('Команда диалога', 'Conversation team')}>
    {!assignment.can_assign && assignment.team && <span>{teamLabel(assignment.team, lang)}</span>}
    {assignment.can_assign && <form onSubmit={async event => {
      event.preventDefault();
      if (locked || value === assigned) return;
      setBusy(true);setError(false);
      try { await onSave(value || null, assignment.version);setChoice(null); }
      catch { setError(true); }
      finally { setBusy(false); }
    }}>
      <label>{t('Команда диалога', 'Conversation team')}
        <select aria-label={t('Команда диалога', 'Conversation team')} disabled={locked} value={value}
          onChange={event => {setChoice({ id: event.target.value, version: assignment.version });setError(false);}}>
          <option value="">{t('Без команды', 'No team')}</option>
          {assignment.team && <option value={assignment.team.id}>{teamLabel(assignment.team, lang)}</option>}
          {options.map(team => <option key={team.id} value={team.id}>{team.name}</option>)}
        </select>
      </label>
      <button className="secondary" disabled={locked || value === assigned}>{t('Назначить команду', 'Assign team')}</button>
    </form>}
    {error && <p role="alert" className="feedback error">
      {t('Не удалось подтвердить назначение. Проверьте текущую команду.', 'Could not confirm the assignment. Check the current team.')}
    </p>}
  </section>;
}
