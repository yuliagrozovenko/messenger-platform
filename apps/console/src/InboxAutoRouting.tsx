import { useRef, useState } from 'react';
import { useInboxRefresh } from './inboxRefresh';
import { date, integer, record, Unconfirmed, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';

type Settings = { enabled: boolean; default_team_id: string | null; version: number };
type Availability = { available_until: string | null; capacity: number; occupied: number; version: number };
type State = { settings: Settings; availability: Availability; can_manage: boolean };
type TeamOption = { id: string; name: string; archived: boolean };

function isSettings(value: unknown): value is Settings {
  return record(value) && typeof value.enabled === 'boolean' && integer(value.version)
    && (value.default_team_id === null || uuid(value.default_team_id));
}

function isAvailability(value: unknown): value is Availability {
  return record(value) && (value.available_until === null || date(value.available_until))
    && integer(value.capacity, 1) && value.capacity <= 100 && integer(value.occupied) && integer(value.version);
}

function parseState(value: unknown): State {
  if (!record(value) || !isSettings(value.settings) || !isAvailability(value.availability)
    || typeof value.can_manage !== 'boolean') throw new Unconfirmed();
  return { settings: value.settings, availability: value.availability, can_manage: value.can_manage };
}

export default function InboxAutoRouting({ lang, account, teams, request, formatDate }: {
  lang: 'ru' | 'en'; account: string; teams: TeamOption[]; request: PrivateRequest; formatDate: (value: string) => string;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const [state, setState] = useState<State | null>(null);
  const [settingsDraft, setSettingsDraft] = useState<Settings | null>(null);
  const [availabilityDraft, setAvailabilityDraft] = useState<{ available: boolean; capacity: string; version: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState('');
  const pending = useRef(false);
  const path = `/v1/accounts/${account}/inbox-auto-routing`;

  async function perform(task: () => Promise<void>, background = false) {
    if (pending.current) return false;
    pending.current = true;
    setBusy(true);
    if (!background) panel.clearError();
    try { await task(); }
    catch (failure) {
      panel.fail(failure);
      if ((failure as { status?: number }).status === 409) {
        setSettingsDraft(null);setAvailabilityDraft(null);
        try { setState(parseState(await panel.api(path))); }
        catch (refreshFailure) { panel.fail(refreshFailure); }
      }
    } finally {
      pending.current = false;
      if (panel.alive.current) setBusy(false);
    }
  }

  function load(background = false) {
    return perform(async () => setState(parseState(await panel.api(path,
      background ? { headers: { 'X-MP-Background': '1' } } : undefined))), background);
  }

  useInboxRefresh(['catalog', 'list'], () => load(true), true, !busy);
  const settings = settingsDraft && settingsDraft.version === state?.settings.version ? settingsDraft : state?.settings;
  const availability = availabilityDraft && availabilityDraft.version === state?.availability.version ? availabilityDraft
    : state && { available: Boolean(state.availability.available_until), capacity: String(state.availability.capacity),
      version: state.availability.version };
  const activeTeams = teams.filter(team => !team.archived);
  const selectedTeam = settings?.default_team_id;
  const capacity = Number(availability?.capacity);
  const validCapacity = integer(capacity, 1) && capacity <= 100;
  const heading = t('Автоназначение', 'Automatic assignment');

  return <section className="panel inbox-routing-teams inbox-auto-routing" aria-label={heading}>
    <div className="inbox-private-heading">
      <h3>{heading}</h3>
      <button className="quiet" type="button" disabled={busy} onClick={() => void load()}>{t('Обновить', 'Refresh')}</button>
    </div>
    {!state && !panel.error && <p>{t('Загрузка…', 'Loading…')}</p>}
    {state && <div className="inbox-auto-routing-grid">
      <section aria-label={t('Доступность оператора', 'Operator availability')}>
        <h4>{t('Доступность оператора', 'Operator availability')}</h4>
        <p>{state.availability.available_until
          ? `${t('Доступен до', 'Available until')} ${formatDate(state.availability.available_until)}` : t('На паузе', 'Paused')}</p>
        <p>{t('Открытых диалогов', 'Open conversations')}: <strong>{state.availability.occupied} / {state.availability.capacity}</strong></p>
        {availability && <form onSubmit={event => {
          event.preventDefault();
          if (busy || !validCapacity || availability.version >= Number.MAX_SAFE_INTEGER) return;
          setStatus('');
          void perform(async () => {
            const result = await panel.api(path + '/availability', { method: 'PUT', body: JSON.stringify({
              available: availability.available, capacity, expected_version: availability.version,
            }) });
            if (!isAvailability(result) || result.capacity !== capacity || result.version !== availability.version + 1
              || Boolean(result.available_until) !== availability.available) throw new Unconfirmed();
            setState(prior => prior && { ...prior, availability: result });
            setAvailabilityDraft(null);
            setStatus(t('Доступность сохранена.', 'Availability saved.'));
          });
        }}>
          <label className="inbox-check"><input type="checkbox" checked={availability.available} disabled={busy}
            onChange={event => setAvailabilityDraft({ ...availability, available: event.target.checked })} />
            {t('Доступен на 8 часов', 'Available for 8 hours')}
          </label>
          <label>{t('Лимит открытых диалогов', 'Open conversation limit')}
            <input type="number" min={1} max={100} required value={availability.capacity} disabled={busy}
              onChange={event => setAvailabilityDraft({ ...availability, capacity: event.target.value })} />
          </label>
          <button type="submit" className="secondary" disabled={busy || !validCapacity
            || availability.version >= Number.MAX_SAFE_INTEGER}>{t('Сохранить доступность', 'Save availability')}</button>
        </form>}
      </section>
      {state.can_manage && settings && <section aria-label={t('Правило аккаунта', 'Account rule')}>
        <h4>{t('Правило аккаунта', 'Account rule')}</h4>
        <p>{state.settings.enabled ? t('Автоназначение включено', 'Automatic assignment is on')
          : t('Автоназначение выключено', 'Automatic assignment is off')}</p>
        <form onSubmit={event => {
          event.preventDefault();
          if (busy || settings.version >= Number.MAX_SAFE_INTEGER) return;
          setStatus('');
          void perform(async () => {
            const result = await panel.api(path + '/settings', { method: 'PUT', body: JSON.stringify({
              enabled: settings.enabled, default_team_id: settings.default_team_id, expected_version: settings.version,
            }) });
            if (!isSettings(result) || result.enabled !== settings.enabled || result.default_team_id !== settings.default_team_id
              || result.version !== settings.version + 1) throw new Unconfirmed();
            setState(prior => prior && { ...prior, settings: result });
            setSettingsDraft(null);
            setStatus(t('Правило сохранено.', 'Rule saved.'));
          });
        }}>
          <label className="inbox-check"><input type="checkbox" checked={settings.enabled} disabled={busy}
            onChange={event => setSettingsDraft({ ...settings, enabled: event.target.checked })} />
            {t('Автоназначать новые входящие', 'Assign incoming conversations automatically')}
          </label>
          <label>{t('Команда по умолчанию', 'Default team')}
            <select aria-label={t('Команда по умолчанию', 'Default team')} value={selectedTeam ?? ''} disabled={busy}
              onChange={event => setSettingsDraft({ ...settings, default_team_id: event.target.value || null })}>
              <option value="">{t('Только диалоги с командой', 'Only conversations with a team')}</option>
              {activeTeams.map(team => <option key={team.id} value={team.id}>{team.name}</option>)}
              {selectedTeam && !activeTeams.some(team => team.id === selectedTeam) && <option value={selectedTeam}>
                {teams.find(team => team.id === selectedTeam)?.name ?? selectedTeam}
              </option>}
            </select>
          </label>
          <button className="secondary" type="submit" disabled={busy || settings.version >= Number.MAX_SAFE_INTEGER}>
            {t('Сохранить правило', 'Save rule')}
          </button>
        </form>
      </section>}
    </div>}
    {status && <p role="status">{status}</p>}
    {panel.error && <p role="alert" className="feedback error">
      {t('Не удалось подтвердить настройки. Проверьте текущие значения.', 'Could not confirm settings. Review the current values.')}
    </p>}
  </section>;
}
