import { useRef, useState } from 'react';
import { useInboxRefresh } from './inboxRefresh';
import { date, integer, nullableDate, plain, record, Unconfirmed, usePrivatePanel, type PrivateRequest } from './inboxPrivate';

const states = ['pending', 'overdue', 'met', 'missed'] as const;
export type FirstReply = {
  state: typeof states[number];
  working_minutes: number;
  received_at: string;
  starts_at: string;
  due_at: string;
  answered_at: string | null;
  checked_at: string;
  checkedReceivedAt: number;
  escalation?: { at: string; team_name: string };
};
type Language = 'ru' | 'en';

export function parseFirstReply(value: unknown): FirstReply {
  if (!record(value) || !states.includes(value.state as FirstReply['state']) || !integer(value.working_minutes, 1)
    || value.working_minutes > 10080 || !date(value.received_at) || !date(value.starts_at) || !date(value.due_at)
    || !date(value.checked_at) || !nullableDate(value.answered_at)
    || ((value.state === 'met' || value.state === 'missed') !== Boolean(value.answered_at))) {
    throw new Unconfirmed();
  }
  if (value.escalation !== undefined && (!record(value.escalation) || !date(value.escalation.at)
    || typeof value.escalation.team_name !== 'string' || !plain(value.escalation.team_name, 80, 320))) throw new Unconfirmed();
  return { ...value, checkedReceivedAt: performance.now() } as FirstReply;
}

export function firstReplyRefreshDelay(value?: FirstReply) {
  return value?.state === 'pending'
    ? Date.parse(value.due_at) - Date.parse(value.checked_at) - (performance.now() - value.checkedReceivedAt)
    : Infinity;
}

export function FirstReplyBadge({ value, lang, formatDate, detailed = false }: {
  value: FirstReply; lang: Language; formatDate: (value: string) => string; detailed?: boolean;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const deadline = formatDate(value.due_at);
  const labels = {
    pending: `${t('Первый ответ до', 'First reply due')} ${deadline}`,
    overdue: t('Первый ответ просрочен', 'First reply overdue'),
    met: t('Первый ответ вовремя', 'First reply on time'),
    missed: t('Первый ответ с опозданием', 'First reply late'),
  };
  const badge = <span className={`inbox-first-reply ${value.state}`}>{labels[value.state]}</span>;
  if (!detailed) return <>{badge}{value.escalation && <span className="inbox-first-reply escalated">
    {t('Эскалировано по SLA', 'Escalated by SLA')}</span>}</>;
  return <section className="inbox-first-reply-detail" aria-label={t('Срок первого ответа', 'First reply deadline')}>
    {badge}
    <dl>
      <dt>{t('Начало отсчёта', 'Clock starts')}</dt><dd>{formatDate(value.starts_at)}</dd>
      {value.state !== 'pending' && <><dt>{t('Срок', 'Deadline')}</dt><dd>{deadline}</dd></>}
      {value.answered_at && <><dt>{t('Ответ подтверждён', 'Reply confirmed')}</dt><dd>{formatDate(value.answered_at)}</dd></>}
    </dl>
    {value.escalation && <p className="inbox-escalation-event">
      <strong>{t('Эскалировано по SLA', 'Escalated by SLA')}</strong>
      <span>{value.escalation.team_name} · {formatDate(value.escalation.at)}</span>
    </p>}
  </section>;
}

type Policy = { working_minutes: number | null; version: number; can_manage: boolean };

function parsePolicy(value: unknown): Policy {
  if (!record(value) || !integer(value.version) || typeof value.can_manage !== 'boolean'
    || (value.working_minutes !== null && (!integer(value.working_minutes, 1) || value.working_minutes > 10080))) {
    throw new Unconfirmed();
  }
  return { working_minutes: value.working_minutes, version: value.version, can_manage: value.can_manage };
}

export default function InboxFirstReply({ lang, account, request }: { lang: Language; account: string; request: PrivateRequest }) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const [policy, setPolicy] = useState<Policy | null>(null);
  const [draft, setDraft] = useState<{ enabled: boolean; minutes: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const pending = useRef(false);
  const path = `/v1/accounts/${account}/inbox-first-reply`;
  const settings = draft ?? { enabled: policy?.working_minutes != null, minutes: String(policy?.working_minutes ?? 30) };
  const minutes = Number(settings.minutes);
  const valid = !settings.enabled || integer(minutes, 1) && minutes <= 10080;
  const heading = t('SLA первого ответа', 'First reply SLA');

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
      if (!background) {
        setDraft(null);
        setSaved(false);
      }
    }, background);
  }

  useInboxRefresh(['catalog'], () => load(true), true, !busy && !draft);

  return <section className="inbox-first-reply-policy" aria-label={heading}>
    <div className="inbox-private-heading">
      <h4>{heading}</h4>
      <button className="quiet" type="button" disabled={busy} onClick={() => void load()}>
        {draft ? t('Сбросить', 'Discard') : t('Обновить SLA', 'Refresh SLA')}
      </button>
    </div>
    {!policy && !panel.error && <p>{t('Загрузка…', 'Loading…')}</p>}
    {policy && (!policy.can_manage || draft) && <p>{policy.working_minutes === null ? t('SLA выключен', 'SLA is off')
      : `${t('Действующий срок', 'Current target')} · ${policy.working_minutes} ${t('раб. мин.', 'working min.')}`}</p>}
    {policy?.can_manage && <form onSubmit={event => {
      event.preventDefault();
      if (!draft || busy || !valid || policy.version >= Number.MAX_SAFE_INTEGER) return;
      const working_minutes = settings.enabled ? minutes : null;
      void perform(async () => {
        const result = parsePolicy(await panel.api(path, { method: 'PUT', body: JSON.stringify({
          working_minutes, expected_version: policy.version,
        }) }));
        if (result.version !== policy.version + 1 || result.working_minutes !== working_minutes || !result.can_manage) {
          throw new Unconfirmed();
        }
        setPolicy(result);
        setDraft(null);
        setSaved(true);
      });
    }}>
      <fieldset disabled={busy}>
        <label className="inbox-check"><input type="checkbox" checked={settings.enabled}
          onChange={event => { setDraft({ ...settings, enabled: event.target.checked }); setSaved(false); }} />
          {t('Рассчитывать срок для новых диалогов', 'Track the deadline for new conversations')}
        </label>
        {settings.enabled && <label>{t('Рабочих минут на первый ответ', 'Working minutes for the first reply')}
          <input type="number" min="1" max="10080" required value={settings.minutes}
            onChange={event => { setDraft({ ...settings, minutes: event.target.value }); setSaved(false); }} />
        </label>}
        <button className="secondary" type="submit" disabled={!draft || !valid || policy.version >= Number.MAX_SAFE_INTEGER}>
          {t('Сохранить SLA', 'Save SLA')}
        </button>
      </fieldset>
    </form>}
    {saved && <p role="status">{t('SLA сохранён.', 'SLA saved.')}</p>}
    {panel.error && <p className="feedback error" role="alert">{panel.error.startsWith('409')
      ? t('Правило изменилось. Загрузите текущую версию.', 'The policy changed. Reload the current version.')
      : t('Не удалось подтвердить правило SLA.', 'Could not confirm the SLA policy.')}</p>}
  </section>;
}
