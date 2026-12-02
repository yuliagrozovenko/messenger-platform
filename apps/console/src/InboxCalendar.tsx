import { useId, useRef, useState } from 'react';
import InboxEscalation from './InboxEscalation';
import { type TeamOption } from './InboxTeams';
import InboxFirstReply from './InboxFirstReply';
import { useInboxRefresh } from './inboxRefresh';
import { date, formatter, integer, record, timezone, Unconfirmed, usePrivatePanel, type PrivateRequest } from './inboxPrivate';

type Translate = (ru: string, en: string) => string;
type Interval = { start_minute: number; end_minute: number };
type WorkingException = { date: string; intervals: Interval[] };
type Calendar = { timezone: string; week: Interval[][]; exceptions: WorkingException[] };
type State = { calendar: Calendar; version: number; can_manage: boolean };
type Preview = { is_open: boolean; available_at: string; due_at: string };
const weekdays = [['Пн', 'Mon'], ['Вт', 'Tue'], ['Ср', 'Wed'], ['Чт', 'Thu'],
  ['Пт', 'Fri'], ['Сб', 'Sat'], ['Вс', 'Sun']] as const;
const defaultInterval = { start_minute: 540, end_minute: 1080 };

function clock(minute: number) {
  const hours = String(Math.floor(minute / 60)).padStart(2, '0');
  const minutes = String(minute % 60).padStart(2, '0');
  return `${hours}:${minutes}`;
}

function inputMinute(value: string, end = false) {
  if (!value) return -1;
  if (end && value === '00:00') return 1440;
  const [hours, minutes] = value.split(':').map(Number);
  return hours * 60 + minutes;
}

function validIntervals(value: unknown): value is Interval[] {
  if (!Array.isArray(value) || value.length > 8 || !value.every(interval => record(interval)
    && integer(interval.start_minute) && integer(interval.end_minute, interval.start_minute + 1)
    && interval.end_minute <= 1440)) return false;
  const ordered = [...value].sort((a, b) => a.start_minute - b.start_minute);
  return ordered.every((interval, index) => !index || ordered[index - 1].end_minute <= interval.start_minute);
}

function validCalendar(value: unknown): value is Calendar {
  return record(value) && typeof value.timezone === 'string' && value.timezone.length > 0 && value.timezone.length <= 128
    && Array.isArray(value.week) && value.week.length === 7 && value.week.every(validIntervals)
    && value.week.some(intervals => intervals.length > 0) && Array.isArray(value.exceptions) && value.exceptions.length <= 100
    && value.exceptions.every(item => record(item) && typeof item.date === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(item.date)
      && date(`${item.date}T00:00:00Z`) && validIntervals(item.intervals))
    && new Set(value.exceptions.map(item => item.date)).size === value.exceptions.length;
}

function parseState(value: unknown): State {
  if (!record(value) || !validCalendar(value.calendar) || !integer(value.version) || typeof value.can_manage !== 'boolean') {
    throw new Unconfirmed();
  }
  return { calendar: value.calendar, version: value.version, can_manage: value.can_manage };
}

function parsePreview(value: unknown): Preview {
  if (!record(value) || typeof value.is_open !== 'boolean' || !date(value.available_at) || !date(value.due_at)
    || Date.parse(value.available_at) >= Date.parse(value.due_at)) throw new Unconfirmed();
  return { is_open: value.is_open, available_at: value.available_at, due_at: value.due_at };
}

function Hours({ label, intervals, update, remove, t }: {
  label: string; intervals: Interval[]; update?: (intervals: Interval[]) => void; remove?: () => void; t: Translate;
}) {
  return <div className="inbox-calendar-hours" role="group" aria-label={label}>
    <strong>{label}</strong>
    <div className="inbox-calendar-intervals">
      {intervals.map((interval, index) => update ? <div className="inbox-calendar-interval" key={index}>
        <input aria-label={t('Начало интервала', 'Interval start')} type="time" required
          value={interval.start_minute < 0 ? '' : clock(interval.start_minute)}
          onChange={event => update(intervals.map((item, position) => position === index
            ? { ...item, start_minute: inputMinute(event.target.value) } : item))} />
        <span aria-hidden="true">–</span>
        <input aria-label={t('Конец интервала', 'Interval end')} type="time" required
          value={interval.end_minute < 0 ? '' : clock(interval.end_minute % 1440)}
          onChange={event => update(intervals.map((item, position) => position === index
            ? { ...item, end_minute: inputMinute(event.target.value, true) } : item))} />
        <button className="quiet" type="button" onClick={() => update(intervals.filter((_, position) => position !== index))}>
          {t('Удалить интервал', 'Remove hours')}
        </button>
      </div> : <span key={index}>{clock(interval.start_minute)}–{clock(interval.end_minute)}</span>)}
      {!intervals.length && <span className="muted">{t('Выходной', 'Closed')}</span>}
    </div>
    {update && <button className="quiet" type="button" disabled={intervals.length >= 8}
      onClick={() => update([...intervals, defaultInterval])}>{t('Добавить интервал', 'Add hours')}</button>}
    {remove && <button className="quiet" type="button" onClick={remove}>{t('Удалить исключение', 'Remove exception')}</button>}
  </div>;
}

export default function InboxCalendar({ lang, account, request, firstReplyAvailable, escalationTeams }: {
  lang: 'ru' | 'en'; account: string; request: PrivateRequest; firstReplyAvailable: boolean;
  escalationTeams?: TeamOption[];
}) {
  const t: Translate = (ru, en) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const timezoneList = useId();
  const [state, setState] = useState<State | null>(null);
  const [draft, setDraft] = useState<Calendar | null>(null);
  const [exceptionDate, setExceptionDate] = useState('');
  const [start, setStart] = useState(() => new Date().toISOString().slice(0, 16));
  const [minutes, setMinutes] = useState('30');
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const pending = useRef(false);
  const path = `/v1/accounts/${account}/inbox-calendar`;
  const heading = t('Рабочий календарь', 'Working calendar');
  const calendar = draft ?? state?.calendar;
  const editable = state?.can_manage && Boolean(calendar);
  const scheduleValid = validCalendar(calendar);
  const chosenZone = timezone(calendar?.timezone);
  const displayDate = formatter(lang, chosenZone);
  const workingMinutes = Number(minutes);
  const validStart = date(`${start}:00Z`);

  function edit(value: Calendar) {
    setDraft(value);
    setPreview(null);
    setNotice('');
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
      const next = parseState(await panel.api(path, background ? { headers: { 'X-MP-Background': '1' } } : undefined));
      if (!background || next.version !== state?.version) setPreview(null);
      if (!background) {
        setDraft(null);
        setNotice('');
      }
      setState(next);
    }, background);
  }

  useInboxRefresh(['catalog'], () => load(true), true, !busy && !draft);

  return <section className="panel inbox-calendar" aria-label={heading}>
    <div className="inbox-private-heading">
      <h3>{heading}</h3>
      <button className="quiet" type="button" onClick={() => void load()} disabled={busy}>
        {draft ? t('Сбросить изменения', 'Discard changes') : t('Обновить', 'Refresh')}
      </button>
    </div>
    {!state && !panel.error && <p>{t('Загрузка…', 'Loading…')}</p>}
    {calendar && <div className="inbox-calendar-grid">
      <form onSubmit={event => {
        event.preventDefault();
        if (!editable || !draft || !state || !scheduleValid || busy || state.version >= Number.MAX_SAFE_INTEGER) return;
        void perform(async () => {
          const next = parseState(await panel.api(path, { method: 'PUT', body: JSON.stringify({
            calendar: draft, expected_version: state.version,
          }) }));
          if (next.version !== state.version + 1 || !next.can_manage) throw new Unconfirmed();
          setState(next);
          setDraft(null);
          setNotice(t('Календарь сохранён.', 'Calendar saved.'));
        });
      }}>
        <fieldset disabled={busy}>
          {editable ? <label>{t('Часовой пояс календаря', 'Calendar timezone')}
            <input value={calendar.timezone} list={timezoneList} maxLength={128} required
              onChange={event => edit({ ...calendar, timezone: event.target.value })} />
            <datalist id={timezoneList}>
              <option value="UTC" />
              {Intl.supportedValuesOf('timeZone').map(zone => <option key={zone} value={zone} />)}
            </datalist>
          </label> : <p>{t('Часовой пояс календаря', 'Calendar timezone')} <strong>{calendar.timezone}</strong></p>}
          <div className="inbox-private-heading">
            <h4>{t('Часы по дням недели', 'Weekly hours')}</h4>
            {editable && <button className="quiet" type="button" onClick={() => edit({
              ...calendar, week: weekdays.map((_, index) => index < 5 ? [defaultInterval] : []),
            })}>{t('Будни 09:00–18:00', 'Weekdays 09:00–18:00')}</button>}
          </div>
          {weekdays.map(([ru, en], index) => <Hours key={en} label={t(ru, en)} t={t} intervals={calendar.week[index]}
            update={editable ? intervals => edit({ ...calendar, week: calendar.week.map((day, position) =>
              position === index ? intervals : day) }) : undefined} />)}
          {editable && <p className="muted">{t('Окончание в 00:00 означает полночь следующего дня.',
            'An end time of 00:00 means midnight at the end of the day.')}</p>}
          <h4>{t('Исключения по датам', 'Date exceptions')}</h4>
          {!calendar.exceptions.length && <p className="muted">{t('Исключений нет.', 'No date exceptions.')}</p>}
          {calendar.exceptions.map(item => <Hours key={item.date} label={item.date} t={t} intervals={item.intervals}
            update={editable ? intervals => edit({ ...calendar, exceptions: calendar.exceptions.map(prior =>
              prior.date === item.date ? { ...prior, intervals } : prior) }) : undefined}
            remove={editable ? () => edit({ ...calendar, exceptions: calendar.exceptions.filter(prior =>
              prior.date !== item.date) }) : undefined} />)}
          {editable && <>
            <div className="inbox-calendar-actions">
              <label>{t('Дата исключения', 'Exception date')}
                <input type="date" value={exceptionDate} onChange={event => setExceptionDate(event.target.value)} />
              </label>
              <button type="button" className="secondary" disabled={calendar.exceptions.length >= 100
                || !date(`${exceptionDate}T00:00:00Z`) || calendar.exceptions.some(item => item.date === exceptionDate)}
                onClick={() => {
                  edit({ ...calendar, exceptions: [...calendar.exceptions, { date: exceptionDate, intervals: [] }]
                    .sort((a, b) => a.date.localeCompare(b.date)) });
                  setExceptionDate('');
                }}>{t('Добавить дату', 'Add date')}</button>
            </div>
            {!scheduleValid && <p className="feedback error" role="alert">{t(
              'Укажите часовой пояс, хотя бы один рабочий интервал в неделю и часы без пересечений.',
              'Enter a timezone, at least one weekly working interval, and hours that do not overlap.')}</p>}
            <button type="submit" className="primary" disabled={!draft || !scheduleValid
              || (state?.version ?? 0) >= Number.MAX_SAFE_INTEGER}>{t('Сохранить календарь', 'Save calendar')}</button>
          </>}
        </fieldset>
      </form>
      <div className="inbox-calendar-preview">
        <form onSubmit={event => {
          event.preventDefault();
          if (!scheduleValid || !validStart || !integer(workingMinutes, 1) || workingMinutes > 10080 || busy) return;
          void perform(async () => setPreview(parsePreview(await panel.api(path + '/preview', {
            method: 'POST', body: JSON.stringify({ calendar, start_at: `${start}:00Z`, working_minutes: workingMinutes }),
          }))));
        }}>
          <fieldset disabled={busy}>
            <h4>{t('Проверка срока', 'Deadline preview')}</h4>
            <label>{t('Время обращения (UTC)', 'Request time (UTC)')}
              <input type="datetime-local" value={start} required onChange={event => { setStart(event.target.value); setPreview(null); }} />
            </label>
            <label>{t('Рабочих минут на ответ', 'Working minutes to reply')}
              <input type="number" min="1" max="10080" value={minutes} required
                onChange={event => { setMinutes(event.target.value); setPreview(null); }} />
            </label>
            <button type="submit" className="secondary" disabled={!scheduleValid || !validStart
              || !integer(workingMinutes, 1) || workingMinutes > 10080}>{t('Рассчитать', 'Calculate')}</button>
            {preview && <div className="inbox-calendar-result" role="status">
              <p>{preview.is_open ? t('Обращение в рабочее время', 'Request during working hours')
                : t('Обращение вне рабочих часов', 'Request outside working hours')}</p>
              <dl>
                <dt>{t('Начало отсчёта', 'Clock starts')}</dt><dd>{displayDate(preview.available_at)}</dd>
                <dt>{t('Срок ответа', 'Reply deadline')}</dt><dd><strong>{displayDate(preview.due_at)}</strong></dd>
              </dl>
              <small>{chosenZone}</small>
            </div>}
          </fieldset>
        </form>
        {firstReplyAvailable && <InboxFirstReply lang={lang} account={account} request={request} />}
        {escalationTeams && <InboxEscalation lang={lang} account={account} request={request} teams={escalationTeams} />}
      </div>
    </div>}
    {notice && <p role="status">{notice}</p>}
    {panel.error && <p role="alert" className="feedback error">{panel.error.startsWith('409')
      ? t('Календарь изменился. Загрузите текущую версию перед сохранением.', 'Calendar changed. Load the latest version before saving.')
      : t('Не удалось подтвердить календарь или расчёт. Проверьте часовой пояс и даты.',
        'Could not confirm the calendar or deadline. Review the timezone and dates.')}</p>}
  </section>;
}
