import { useRef, useState } from 'react';
import { type TeamOption } from './InboxTeams';
import { isPriorityValue, priorityLabels, type Priority } from './InboxPriority';
import { useInboxRefresh } from './inboxRefresh';
import { date, integer, plain, record, Unconfirmed, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';

type Language = 'ru' | 'en';
type Schedule = 'any' | 'working' | 'outside';
type Rule = {
  id: string; name: string; enabled: boolean; contains: string | null; schedule: Schedule;
  team_id: string | null; priority: Priority['value'] | null;
};
type RuleSet = { rules: Rule[]; version: number };
type Preview = {
  working_time: boolean; rule_id: string | null; rule_name: string | null;
  team_name: string | null; priority: Priority['value'] | null;
};
export type RoutingRuleHit = { at: string; name: string; team_name: string | null; priority: Priority['value'] | null };
const schedules = ['any', 'working', 'outside'] as const;

function isRule(value: unknown): value is Rule {
  return record(value) && uuid(value.id) && typeof value.name === 'string' && plain(value.name, 80, 320)
    && typeof value.enabled === 'boolean' && schedules.includes(value.schedule as Schedule)
    && (value.contains === null || typeof value.contains === 'string' && plain(value.contains, 160, 640))
    && (value.team_id === null || uuid(value.team_id)) && (value.priority === null || isPriorityValue(value.priority))
    && Boolean(value.team_id || value.priority);
}

function parseRules(value: unknown): RuleSet {
  if (!record(value) || !integer(value.version) || !Array.isArray(value.rules) || value.rules.length > 30
    || !value.rules.every(isRule) || new Set(value.rules.map(rule => rule.id)).size !== value.rules.length) {
    throw new Unconfirmed();
  }
  return { rules: value.rules, version: value.version };
}

function parsePreview(value: unknown): Preview {
  if (!record(value) || typeof value.working_time !== 'boolean' || (value.rule_id !== null && !uuid(value.rule_id))
    || (value.rule_name !== null && (typeof value.rule_name !== 'string' || !plain(value.rule_name, 80, 320)))
    || (value.team_name !== null && (typeof value.team_name !== 'string' || !plain(value.team_name, 80, 320)))
    || (value.priority !== null && !isPriorityValue(value.priority)) || Boolean(value.rule_id) !== Boolean(value.rule_name)
    || Boolean(value.rule_id) !== Boolean(value.team_name || value.priority)) throw new Unconfirmed();
  return value as Preview;
}

export function parseRoutingRuleHit(value: unknown): RoutingRuleHit {
  if (!record(value) || !date(value.at) || typeof value.name !== 'string' || !plain(value.name, 80, 320)
    || (value.team_name !== null && (typeof value.team_name !== 'string' || !plain(value.team_name, 80, 320)))
    || (value.priority !== null && !isPriorityValue(value.priority)) || !(value.team_name || value.priority)) {
    throw new Unconfirmed();
  }
  return value as RoutingRuleHit;
}

export function RoutingRuleEvent({ value, lang, formatDate }: {
  value: RoutingRuleHit; lang: Language; formatDate: (value: string) => string;
}) {
  const actions = [value.team_name, value.priority && priorityLabels[value.priority][lang]].filter(Boolean).join(' · ');
  return <section className="inbox-routing-event" aria-label={lang === 'ru' ? 'Применённое правило' : 'Applied rule'}>
    <strong>{lang === 'ru' ? 'Сработало правило' : 'Routing rule applied'} · {value.name}</strong>
    <span>{actions} · {formatDate(value.at)}</span>
  </section>;
}

export default function InboxRoutingRules({ account, lang, request, teams }: {
  account: string; lang: Language; request: PrivateRequest; teams: TeamOption[];
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const [state, setState] = useState<RuleSet | null>(null);
  const [draft, setDraft] = useState<Rule[] | null>(null);
  const [selection, setSelection] = useState('');
  const [message, setMessage] = useState('');
  const [received, setReceived] = useState(() => new Date().toISOString().slice(0, 16));
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const pending = useRef(false);
  const path = `/v1/accounts/${account}/inbox-routing-rules`;
  const title = t('Правила маршрутизации', 'Routing rules');
  const rules = draft ?? state?.rules ?? [];
  const selected = Math.max(0, rules.findIndex(rule => rule.id === selection));
  const current = rules[selected];
  const activeTeams = teams.filter(team => !team.archived);
  const teamUnavailable = current?.team_id && !activeTeams.some(team => team.id === current.team_id);
  const payload = rules.map(rule => ({ ...rule, name: rule.name.trim(), contains: rule.contains?.trim() || null }));
  const valid = payload.every(isRule) && new Set(payload.map(rule => rule.name.normalize('NFKC').toLowerCase())).size === payload.length;
  const previewReady = valid && plain(message, 4096, 16384) && date(`${received}:00Z`);

  function edit(next: Rule[]) {
    setDraft(next);
    setPreview(null);
    setSaved(false);
  }

  function update(change: Partial<Rule>) {
    edit(rules.map(rule => rule.id === current.id ? { ...rule, ...change } : rule));
  }

  function move(offset: number) {
    const next = [...rules];
    next.splice(selected, 1);
    next.splice(selected + offset, 0, current);
    edit(next);
  }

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
      const next = parseRules(await panel.api(path, background ? { headers: { 'X-MP-Background': '1' } } : undefined));
      if (!background) { setDraft(null); setSaved(false); }
      if (!background || next.version !== state?.version) setPreview(null);
      setState(next);
    }, background);
  }

  useInboxRefresh(['catalog'], () => load(true), true, !busy && !draft);

  return <section className="panel inbox-rules" aria-label={title}>
    <div className="inbox-private-heading"><h3>{title}</h3>
      <button className="quiet" disabled={busy} type="button" onClick={() => void load()}>
        {draft ? t('Сбросить изменения', 'Discard changes') : t('Обновить', 'Refresh')}
      </button>
    </div>
    {!state && !panel.error && <p>{t('Загрузка…', 'Loading…')}</p>}
    {state && <div className="inbox-rules-grid">
      <div>
        <p className="muted">{t('Для первого входящего срабатывает верхнее подходящее правило.',
          'The first matching rule runs on the first incoming message.')}</p>
        <div className="inbox-private-actions inbox-rule-order" role="group" aria-label={t('Порядок правил', 'Rule order')}>
          {rules.map(rule => <button className="secondary" type="button" key={rule.id} disabled={busy}
            aria-pressed={current?.id === rule.id} onClick={() => setSelection(rule.id)}>
            {rule.name || t('Новое правило', 'New rule')}{!rule.enabled && ` · ${t('выключено', 'off')}`}
          </button>)}
          <button type="button" className="quiet" disabled={busy || rules.length >= 30} onClick={() => {
            const rule: Rule = { id: crypto.randomUUID(), name: '', enabled: true, contains: null, schedule: 'any',
              team_id: null, priority: null };
            edit([...rules, rule]);
            setSelection(rule.id);
          }}>{t('Добавить правило', 'Add rule')}</button>
        </div>
        {current && <fieldset className="inbox-rule-editor" disabled={busy}>
          <div className="inbox-private-actions">
            <button type="button" className="quiet" disabled={selected === 0} onClick={() => move(-1)}>{t('Выше', 'Move up')}</button>
            <button type="button" className="quiet" disabled={selected === rules.length - 1} onClick={() => move(1)}>{t('Ниже', 'Move down')}</button>
            <button type="button" className="quiet danger" onClick={() => edit(rules.filter(rule => rule.id !== current.id))}>
              {t('Удалить правило', 'Remove rule')}</button>
          </div>
          <label>{t('Название правила', 'Rule name')}
            <input maxLength={80} value={current.name} onChange={event => update({ name: event.target.value })} />
          </label>
          <label className="inbox-check"><input type="checkbox" checked={current.enabled}
            onChange={event => update({ enabled: event.target.checked })} />{t('Правило включено', 'Rule enabled')}</label>
          <label>{t('Текст содержит', 'Message contains')}
            <input maxLength={160} value={current.contains ?? ''} placeholder={t('Любой текст', 'Any text')}
              onChange={event => update({ contains: event.target.value || null })} />
          </label>
          <label>{t('Время обращения', 'Incoming time')}
            <select value={current.schedule} onChange={event => update({ schedule: event.target.value as Schedule })}>
              <option value="any">{t('В любое время', 'Any time')}</option>
              <option value="working">{t('В рабочие часы', 'During working hours')}</option>
              <option value="outside">{t('Вне рабочих часов', 'Outside working hours')}</option>
            </select>
          </label>
          <label>{t('Назначить команду', 'Assign a team')}
            <select value={current.team_id ?? ''} onChange={event => update({ team_id: event.target.value || null })}>
              <option value="">{t('Без назначения', 'Skip assignment')}</option>
              {activeTeams.map(team => <option key={team.id} value={team.id}>{team.name}</option>)}
              {teamUnavailable && <option value={current.team_id ?? ''}>
                {teams.find(team => team.id === current.team_id)?.name ?? current.team_id} · {t('недоступна', 'unavailable')}</option>}
            </select>
          </label>
          <label>{t('Задать приоритет', 'Set priority')}
            <select value={current.priority ?? ''} onChange={event => update({
              priority: isPriorityValue(event.target.value) ? event.target.value : null,
            })}>
              <option value="">{t('Без приоритета', 'Skip priority')}</option>
              {Object.entries(priorityLabels).map(([key, label]) => <option key={key} value={key}>{label[lang]}</option>)}
            </select>
          </label>
        </fieldset>}
        {!valid && <p className="feedback error" role="alert">{t('У каждого правила должно быть уникальное название и хотя бы одно действие.',
          'Each rule needs a unique name and at least one action.')}</p>}
        <button className="primary" type="button" disabled={!draft || !valid || busy || state.version >= Number.MAX_SAFE_INTEGER}
          onClick={() => void perform(async () => {
            const next = parseRules(await panel.api(path, { method: 'PUT', body: JSON.stringify({
              rules: payload, expected_version: state.version,
            }) }));
            if (next.version !== state.version + 1 || next.rules.length !== payload.length
              || !next.rules.every((rule, index) => rule.id === payload[index].id)) throw new Unconfirmed();
            setState(next);
            setDraft(null);
            setSaved(true);
          })}>{t('Сохранить правила', 'Save rules')}</button>
        {saved && <p role="status">{t('Правила сохранены.', 'Rules saved.')}</p>}
      </div>
      <form className="inbox-rule-preview" onSubmit={event => {
        event.preventDefault();
        if (busy || !previewReady) return;
        void perform(async () => setPreview(parsePreview(await panel.api(path + '/preview', {
          method: 'POST', body: JSON.stringify({ rules: payload, message, received_at: `${received}:00Z` }),
        }))));
      }}>
        <fieldset disabled={busy}>
          <h4>{t('Проверка правил', 'Test rules')}</h4>
          <label>{t('Тестовое сообщение', 'Sample message')}
            <textarea maxLength={4096} rows={3} required value={message}
              onChange={event => { setMessage(event.target.value); setPreview(null); }} />
          </label>
          <label>{t('Время поступления (UTC)', 'Received time (UTC)')}
            <input type="datetime-local" required value={received}
              onChange={event => { setReceived(event.target.value); setPreview(null); }} />
          </label>
          <button type="submit" className="secondary" disabled={!previewReady}>{t('Проверить правила', 'Test routing')}</button>
          {preview && <div className="inbox-calendar-result" role="status">
            <p>{preview.working_time ? t('В рабочие часы', 'During working hours') : t('Вне рабочих часов', 'Outside working hours')}</p>
            <strong>{preview.rule_name ?? t('Подходящего правила нет', 'No matching rule')}</strong>
            {preview.team_name && <p>{t('Команда', 'Team')} · {preview.team_name}</p>}
            {preview.priority && <p>{t('Приоритет', 'Priority')} · {priorityLabels[preview.priority][lang]}</p>}
          </div>}
        </fieldset>
      </form>
    </div>}
    {panel.error && <p role="alert" className="feedback error">{panel.error.startsWith('409')
      ? t('Правила изменились. Загрузите текущую версию.', 'The rules changed. Reload the current version.')
      : t('Не удалось подтвердить правила или результат проверки.', 'Could not confirm the rules or preview.')}</p>}
  </section>;
}
