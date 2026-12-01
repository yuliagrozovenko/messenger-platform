import { useRef, useState } from 'react';
import { useInboxRefresh } from './inboxRefresh';
import { integer, record, Unconfirmed, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';

export type EscalationTeam = { id: string; name: string; archived: boolean };
type Policy = { team_id: string | null; delay_minutes: number; version: number; can_manage: boolean };

function parsePolicy(value: unknown): Policy {
  if (!record(value) || (value.team_id !== null && !uuid(value.team_id)) || !integer(value.delay_minutes)
    || value.delay_minutes > 1440 || !integer(value.version) || typeof value.can_manage !== 'boolean') throw new Unconfirmed();
  return { team_id: value.team_id, delay_minutes: value.delay_minutes, version: value.version, can_manage: value.can_manage };
}

export default function InboxEscalation({ lang, account, request, teams }: {
  lang: 'ru' | 'en'; account: string; request: PrivateRequest; teams: EscalationTeam[];
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const [policy, setPolicy] = useState<Policy | null>(null);
  const [draft, setDraft] = useState<{ team: string; delay: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const pending = useRef(false);
  const path = `/v1/accounts/${account}/inbox-first-reply/escalation`;
  const heading = t('Эскалация по SLA', 'SLA escalation');
  const settings = draft ?? { team: policy?.team_id ?? '', delay: String(policy?.delay_minutes ?? 0) };
  const selected = teams.find(team => team.id === settings.team);
  const activeTeams = teams.filter(team => !team.archived);
  const delay = settings.team ? Number(settings.delay) : policy?.delay_minutes ?? 0;
  const valid = !settings.team || (selected && !selected.archived && integer(delay) && delay <= 1440 && settings.delay !== '');

  function edit(value: typeof settings) { setDraft(value); setSaved(false); }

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
      setPolicy(parsePolicy(await panel.api(path, background ? { headers: { 'X-MP-Background': '1' } } : undefined)));
      if (!background) { setDraft(null); setSaved(false); }
    }, background);
  }

  useInboxRefresh(['catalog'], () => load(true), true, !busy && !draft);

  return <section className="inbox-first-reply-policy" aria-label={heading}>
    <div className="inbox-private-heading"><h4>{heading}</h4>
      <button className="quiet" type="button" disabled={busy} onClick={() => void load()}>
        {draft ? t('Сбросить', 'Discard') : t('Обновить правило', 'Refresh policy')}
      </button>
    </div>
    {!policy && !panel.error && <p>{t('Загрузка…', 'Loading…')}</p>}
    {policy && !policy.can_manage && <p>{policy.team_id
      ? `${selected?.name ?? policy.team_id} · ${policy.delay_minutes} ${t('мин. после срока', 'min. after deadline')}`
      : t('Эскалация выключена', 'Escalation is off')}</p>}
    {policy?.can_manage && <form onSubmit={event => {
      event.preventDefault();
      if (!draft || busy || !valid || policy.version >= Number.MAX_SAFE_INTEGER) return;
      const team_id = settings.team || null;
      void perform(async () => {
        const result = parsePolicy(await panel.api(path, { method: 'PUT', body: JSON.stringify({
          team_id, delay_minutes: delay, expected_version: policy.version,
        }) }));
        if (result.version !== policy.version + 1 || result.team_id !== team_id || result.delay_minutes !== delay
          || !result.can_manage) throw new Unconfirmed();
        setPolicy(result);
        setDraft(null);
        setSaved(true);
      });
    }}>
      <fieldset disabled={busy}>
        <label>{t('Команда эскалации', 'Escalation team')}
          <select value={settings.team} onChange={event => edit({ ...settings, team: event.target.value })}>
            <option value="">{t('Эскалация выключена', 'Escalation is off')}</option>
            {activeTeams.map(team => <option value={team.id} key={team.id}>{team.name}</option>)}
            {settings.team && !activeTeams.some(team => team.id === settings.team) && <option value={settings.team}>
              {selected?.name ?? settings.team} · {t('недоступна', 'unavailable')}</option>}
          </select>
        </label>
        {settings.team && <label>{t('Минут после срока', 'Minutes after deadline')}
          <input required type="number" min="0" max="1440" value={settings.delay}
            onChange={event => edit({ ...settings, delay: event.target.value })} />
        </label>}
        <button type="submit" className="secondary" disabled={!draft || !valid || policy.version >= Number.MAX_SAFE_INTEGER}>
          {t('Сохранить эскалацию', 'Save escalation')}
        </button>
      </fieldset>
    </form>}
    {saved && <p role="status">{t('Правило эскалации сохранено.', 'Escalation policy saved.')}</p>}
    {panel.error && <p role="alert" className="feedback error">{panel.error.startsWith('409')
      ? t('Правило изменилось. Загрузите текущую версию.', 'The policy changed. Reload the current version.')
      : t('Не удалось подтвердить правило эскалации.', 'Could not confirm the escalation policy.')}</p>}
  </section>;
}
