import { useEffect, useRef, useState } from 'react';
import { type PrivateRequest, record, uuid } from './inboxPrivate';

export type ViewFilters = {
  queue: string; status: string; sort: 'newest' | 'oldest'; unread: boolean; needsReply: boolean; labelId: string;
  snoozed: boolean; teamId: string; slaOverdue: boolean;
};

type View = {
  id: string; name: string; scope: 'personal' | 'team'; can_delete: boolean;
  queue: 'unassigned' | 'mine' | 'all'; status: 'open' | 'resolved' | null;
  sort: 'newest' | 'oldest'; unread: boolean; needs_reply: boolean; label_id: string | null;
  snoozed?: boolean;
  team_id?: string | null;
  sla_overdue?: boolean;
};

function isView(value: unknown): value is View {
  return record(value) && uuid(value.id) && typeof value.name === 'string'
    && (value.scope === 'personal' || value.scope === 'team') && typeof value.can_delete === 'boolean'
    && ['unassigned', 'mine', 'all'].includes(String(value.queue))
    && (value.status === null || value.status === 'open' || value.status === 'resolved')
    && (value.sort === 'newest' || value.sort === 'oldest') && typeof value.unread === 'boolean'
    && typeof value.needs_reply === 'boolean' && (value.label_id === null || uuid(value.label_id))
    && (value.snoozed === undefined || typeof value.snoozed === 'boolean')
    && (value.sla_overdue === undefined || typeof value.sla_overdue === 'boolean')
    && (value.team_id === undefined || value.team_id === null || uuid(value.team_id));
}

export default function InboxSavedViews({lang, account, filters, request, onApply, applyDisabled}: {
  lang: 'ru' | 'en'; account: string; filters: ViewFilters; request: PrivateRequest;
  onApply: (filters: ViewFilters) => void; applyDisabled: boolean;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const [views, setViews] = useState<View[]>([]);
  const [canShare, setCanShare] = useState(false);
  const [name, setName] = useState('');
  const [scope, setScope] = useState<'personal' | 'team'>('personal');
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState('');
  const lifetime = useRef(0);
  const running = useRef(false);
  const retry = useRef<{ id: string; value: string } | null>(null);
  const path = `/v1/accounts/${account}/inbox-views`;

  async function load(version: number) {
    const data = await request(path);
    if (!record(data) || !Array.isArray(data.items) || data.items.length > 100 || !data.items.every(isView)
      || typeof data.can_share !== 'boolean') throw new Error('invalid_saved_views');
    if (version !== lifetime.current) return;
    setViews(data.items);setCanShare(data.can_share);setLoaded(true);
    if (!data.can_share) setScope('personal');
  }

  async function perform(task: (version: number) => Promise<void>) {
    if (running.current) return;
    const version = lifetime.current;
    running.current = true;
    setBusy(true);setError('');
    try { await task(version); }
    catch {
      if (version === lifetime.current) setError(t('Не удалось подтвердить действие. Обновите список или повторите запрос.',
        'Could not confirm the action. Refresh the list or retry the request.'));
    } finally {
      if (version === lifetime.current) { running.current = false;setBusy(false); }
    }
  }

  useEffect(() => {
    void perform(load);
    return () => { lifetime.current++;running.current = false; };
  }, []);

  async function save(version: number) {
    const value = {name: name.trim(), scope, queue: filters.queue, status: filters.status || null,
      sort: filters.sort, unread: filters.unread, needs_reply: filters.needsReply,
      label_id: filters.labelId || null, snoozed: filters.snoozed, team_id: filters.teamId || null,
      ...(filters.slaOverdue ? {sla_overdue: true} : {})};
    const payload = JSON.stringify(value);
    const attempt = retry.current?.value === payload ? retry.current : {id: crypto.randomUUID(), value: payload};
    retry.current = attempt;
    const result = await request(path, {method: 'POST', body: JSON.stringify({...value, id: attempt.id})});
    if (version !== lifetime.current) return;
    if (!isView(result) || result.id !== attempt.id) throw new Error('invalid_saved_view');
    retry.current = null;
    setName('');
    await load(version);
  }

  return <section className="panel inbox-saved-views" aria-label={t('Сохранённые представления', 'Saved views')}>
    <div className="inbox-private-heading">
      <h3>{t('Сохранённые представления', 'Saved views')}</h3>
      <button className="secondary" type="button" disabled={busy} onClick={() => void perform(load)}>
        {t('Обновить список', 'Refresh list')}
      </button>
    </div>
    {loaded && <>
      {views.length === 0 && <p className="muted">{t('Сохранённых представлений пока нет.', 'No saved views yet.')}</p>}
      <ul>{views.map(view => <li key={view.id}>
        <button className="secondary" type="button" disabled={applyDisabled || busy}
          onClick={() => onApply({queue:view.queue, status:view.status ?? '', sort:view.sort,
            unread:view.unread, needsReply:view.needs_reply, labelId:view.label_id ?? '',
            snoozed:view.snoozed ?? false, teamId:view.team_id ?? '', slaOverdue:view.sla_overdue ?? false})}>{view.name}</button>
        <span>{view.scope === 'team' ? t('Командное', 'Team') : t('Личное', 'Personal')}</span>
        {view.can_delete && <button className="quiet danger" type="button" disabled={busy}
          aria-label={`${t('Удалить представление', 'Delete view')}: ${view.name}`} onClick={() => void perform(async version => {
            await request(`${path}/${view.id}`, {method: 'DELETE'});
            if (version === lifetime.current) await load(version);
          })}>{t('Удалить', 'Delete')}</button>}
      </li>)}</ul>
      <form onSubmit={event => {event.preventDefault();if (name.trim()) void perform(save);}}>
        <label>{t('Название представления', 'View name')}
          <input required maxLength={80} value={name} onChange={event => setName(event.target.value)} />
        </label>
        {canShare && <label>{t('Доступ', 'Visibility')}
          <select aria-label={t('Доступ', 'Visibility')} value={scope}
            onChange={event => setScope(event.target.value === 'team' ? 'team' : 'personal')}>
            <option value="personal">{t('Только мне', 'Only me')}</option>
            <option value="team">{t('Команде аккаунта', 'Account team')}</option>
          </select>
        </label>}
        <button className="secondary" disabled={busy || !name.trim()} type="submit">
          {t('Сохранить текущие фильтры', 'Save current filters')}
        </button>
      </form>
    </>}
    {error && <p role="alert" className="feedback error">{error}</p>}
  </section>;
}
