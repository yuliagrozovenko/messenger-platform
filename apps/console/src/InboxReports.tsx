import { useEffect, useRef, useState, type ReactNode } from 'react';
import { date, formatter, integer, record, text, timezone, uuid } from './inboxPrivate';
import './InboxReports.css';

type Account = { id: string; name: string };
type Load = { open: number; unassigned: number; assigned: number; snoozed: number; needs_reply: number; overdue: number };
type Activity = { inbound: number; replies: number; resolutions: number };
type Queue = Load & { account_id: string; team_id: string | null; team_name: string | null };
type Agent = { membership_id: string; role: string; revoked: boolean; open: number; replies: number; resolutions: number };
type Channel = Activity & { open: number; connector: string };
type ReplyOutcomes = { due: number; on_time: number };
type Satisfaction = { responses: number; positive: number; average: number | null };
type Report = {
  since: string; as_of: string; accounts: Account[]; current: Load; activity: Activity; first_reply: ReplyOutcomes;
  csat: Satisfaction;
  queues: Queue[]; queue_count: number; agents: Agent[]; agent_count: number; channels: Channel[];
};

function isLoad(value: unknown): value is Load {
  return record(value) && ['open', 'unassigned', 'assigned', 'snoozed', 'needs_reply', 'overdue'].every(key => integer(value[key]));
}

function isActivity(value: unknown): value is Activity {
  return record(value) && integer(value.inbound) && integer(value.replies) && integer(value.resolutions);
}

function isSatisfaction(value: unknown): value is Satisfaction {
  return record(value) && integer(value.responses) && integer(value.positive)
    && value.positive <= value.responses
    && (value.responses === 0 ? value.average === null
      : typeof value.average === 'number' && value.average >= 1 && value.average <= 5);
}

function readReport(value: unknown): Report {
  if (!record(value) || !date(value.since) || !date(value.as_of) || !isLoad(value.current) || !isActivity(value.activity)
    || !record(value.first_reply) || !integer(value.first_reply.due) || !integer(value.first_reply.on_time)
    || value.first_reply.on_time > value.first_reply.due
    || !isSatisfaction(value.csat)
    || !Array.isArray(value.accounts) || value.accounts.length > 1000
    || !value.accounts.every(row => record(row) && uuid(row.id) && text(row.name, 100))
    || !integer(value.queue_count) || !integer(value.agent_count)
    || !Array.isArray(value.queues) || value.queues.length > 50 || value.queues.length > value.queue_count
    || !value.queues.every(row => record(row) && uuid(row.account_id)
      && (row.team_id === null ? row.team_name === null : uuid(row.team_id) && text(row.team_name, 80)) && isLoad(row))
    || !Array.isArray(value.agents) || value.agents.length > 50 || value.agents.length > value.agent_count
    || !value.agents.every(row => record(row) && uuid(row.membership_id) && text(row.role, 32)
      && typeof row.revoked === 'boolean' && integer(row.open) && integer(row.replies) && integer(row.resolutions))
    || !Array.isArray(value.channels) || value.channels.length > 100
    || !value.channels.every(row => record(row) && text(row.connector, 80) && integer(row.open) && isActivity(row))) {
    throw new Error('invalid_report');
  }
  return value as unknown as Report;
}

function ReportTable({ heading, columns, rows, empty, note }: {
  heading: string; columns: string[]; rows: { id: string; name: ReactNode; values: string[] }[]; empty: string; note?: string;
}) {
  return <section className="panel report-table" aria-label={heading}>
    <h2>{heading}</h2>
    {rows.length ? <div className="table-wrap">
      <table role="table">
        <thead role="rowgroup"><tr role="row">{columns.map(column => <th key={column} role="columnheader" scope="col">{column}</th>)}</tr></thead>
        <tbody role="rowgroup">{rows.map(row => <tr key={row.id} role="row"><th scope="row" role="rowheader">{row.name}</th>
          {row.values.map((value, index) => <td key={columns[index + 1]} role="cell">
            <span className="report-cell-label" aria-hidden="true">{columns[index + 1]}</span>{value}
          </td>)}
        </tr>)}</tbody>
      </table>
    </div> : <p className="muted">{empty}</p>}
    {note && <p className="muted small">{note}</p>}
  </section>;
}

export default function InboxReports({ lang, workspace, locale, timezone: zone, onSessionInvalid }: {
  lang: 'ru' | 'en'; workspace: string; locale?: string; timezone?: string; onSessionInvalid: () => void;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const fmt = formatter(lang, timezone(zone), locale);
  const number = new Intl.NumberFormat(lang);
  const percent = new Intl.NumberFormat(lang, { style: 'percent' });
  const average = new Intl.NumberFormat(lang, { maximumFractionDigits: 2 });
  const count = (value: number) => number.format(value);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [account, setAccount] = useState('');
  const [days, setDays] = useState('7');
  const [sample, setSample] = useState('live');
  const [reload, setReload] = useState(0);
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState<number | null>(null);
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState(false);
  const downloadRequest = useRef<AbortController | null>(null);
  const invalidSession = useRef(onSessionInvalid);
  invalidSession.current = onSessionInvalid;
  const accountNames = new Map(accounts.map(item => [item.id, item.name]));
  const connectors: Record<string, string> = { simulator: t('Симулятор', 'Simulator'), web_chat: t('Веб-чат', 'Web chat'),
    whatsapp: 'WhatsApp', max: 'MAX', telegram: 'Telegram', telegram_bot_api: t('Тестовый Telegram', 'Test Telegram'), email: 'Email' };
  const agentRoles: Record<string, string> = { owner: t('Владелец', 'Owner'), admin: t('Администратор', 'Admin'),
    supervisor: t('Руководитель', 'Supervisor'), operator: t('Оператор', 'Operator') };
  const empty = t('Нет данных для выбранных фильтров.', 'No data matches these filters.');
  const filters = new URLSearchParams({ days, sample });
  if (account) filters.set('account_id', account);
  const query = filters.toString();

  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]);
        const response = await fetch(`/v1/inbox-report?${query}`, { credentials: 'same-origin', cache: 'no-store', signal,
          headers: { 'X-Workspace-ID': workspace } });
        if (controller.signal.aborted) return;
        if (response.status === 401) { invalidSession.current(); return; }
        if (!response.ok) {
          if (response.status === 403 || response.status === 404) setAccounts([]);
          if (response.status === 404) setAccount('');
          setError(response.status);
          return;
        }
        const next = readReport(await response.json());
        if (!controller.signal.aborted) {
          setAccounts(next.accounts);
          setReport(next);
          setError(null);
        }
      } catch {
        if (!controller.signal.aborted) setError(0);
      }
    }
    void load();
    return () => {
      controller.abort();
      downloadRequest.current?.abort();
      downloadRequest.current = null;
    };
  }, [workspace, query, reload]);

  function update(set: (value: string) => void, value: string) {
    downloadRequest.current?.abort();
    downloadRequest.current = null;
    setDownloading(false);
    setDownloadError(false);
    setReport(null);
    setError(null);
    set(value);
  }

  async function download() {
    if (!report || downloadRequest.current) return;
    const controller = new AbortController();
    downloadRequest.current = controller;
    setDownloading(true);
    setDownloadError(false);
    try {
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]);
      const response = await fetch(`/v1/inbox-report.csv?${query}`, { credentials: 'same-origin', cache: 'no-store', signal,
        headers: { 'X-Workspace-ID': workspace } });
      if (controller.signal.aborted) return;
      if (response.status === 401) { invalidSession.current(); return; }
      if (response.status === 403 || response.status === 404) {
        setReport(null); setAccounts([]); setError(response.status);
        if (response.status === 404) setAccount('');
        return;
      }
      if (!response.ok || !response.headers.get('Content-Type')?.startsWith('text/csv')) throw new Error('invalid_export');
      const blob = await response.blob();
      if (controller.signal.aborted) return;
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'inbox-report.csv';
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      if (!controller.signal.aborted) setDownloadError(true);
    } finally {
      if (downloadRequest.current === controller) {
        downloadRequest.current = null;
        setDownloading(false);
      }
    }
  }
  const rowsNote = (shown: number, total: number) => shown < total
    ? t(`Показано ${count(shown)} из ${count(total)}. Выберите аккаунт, чтобы уточнить отчёт.`,
      `Showing ${count(shown)} of ${count(total)}. Select an account to narrow the report.`) : undefined;
  const through = report?.as_of ?? '';

  return <div className="inbox-reports">
    <div className="intro report-intro"><div><h1>{t('Отчёты Inbox', 'Inbox reports')}</h1>
      {through && <p>{t('Снимок на', 'Snapshot at')} {fmt(through)}</p>}
    </div>
      <div className="report-actions">
        <button className="secondary" type="button" disabled={downloading || (!report && error === null)} onClick={() => {
          setReport(null); setError(null); setDownloadError(false); setReload(value => value + 1);
        }}>{t('Обновить', 'Refresh')}</button>
        <button className="secondary" type="button" disabled={!report || downloading} onClick={() => void download()}>
          {downloading ? t('Готовим CSV…', 'Preparing CSV…') : t('Скачать CSV', 'Download CSV')}
        </button>
      </div>
    </div>
    <section className="panel report-filters" aria-label={t('Фильтры отчёта', 'Report filters')}>
      <label>{t('Аккаунт', 'Account')}<select value={account} onChange={event => update(setAccount, event.target.value)}>
        <option value="">{t('Все аккаунты', 'All accounts')}</option>
        {accounts.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      <label>{t('Период', 'Period')}<select value={days} onChange={event => update(setDays, event.target.value)}>
        <option value="7">{t('Последние 7 дней', 'Last 7 days')}</option>
        <option value="30">{t('Последние 30 дней', 'Last 30 days')}</option>
      </select></label>
      <label>{t('Источник данных', 'Data source')}<select value={sample} onChange={event => update(setSample, event.target.value)}>
        <option value="live">{t('Рабочие данные', 'Live data')}</option>
        <option value="synthetic">{t('Демо-данные', 'Demo data')}</option>
      </select></label>
    </section>
    {downloadError && <p className="feedback error" role="alert">{t('Не удалось скачать CSV. Повторите выгрузку.', 'Could not download CSV. Try again.')}</p>}
    {!report && (error === null ? <p role="status">{t('Считаем показатели…', 'Calculating metrics…')}</p>
      : <p className="feedback error" role="alert">{error === 403 ? t('Отчёт недоступен для этой роли.', 'Your role cannot view this report.')
        : t('Не удалось загрузить отчёт. Обновите страницу или измените фильтры.', 'Could not load the report. Refresh or adjust the filters.')}</p>)}
    {report && <>
      <div className="report-metrics">
        <div className="panel report-metric"><span>{t('Открыто сейчас', 'Open now')}</span><strong>{count(report.current.open)}</strong>
          <small>{t('Ждут ответа', 'Awaiting reply')} · {count(report.current.needs_reply)}</small></div>
        <div className="panel report-metric"><span>{t('Входящие', 'Incoming messages')}</span><strong>{count(report.activity.inbound)}</strong>
          <small>{t('За выбранный период', 'During the selected period')}</small></div>
        <div className="panel report-metric"><span>{t('Ответы операторов', 'Agent replies')}</span><strong>{count(report.activity.replies)}</strong>
          <small>{t('Подтверждены каналом', 'Confirmed by the channel')}</small></div>
        <div className="panel report-metric"><span>{t('Первый ответ в срок', 'First reply on time')}</span>
          <strong>{report.first_reply.due ? percent.format(report.first_reply.on_time / report.first_reply.due) : '—'}</strong>
          <small>{report.first_reply.due ? t(`${count(report.first_reply.on_time)} из ${count(report.first_reply.due)} сроков за период`,
            `${count(report.first_reply.on_time)} of ${count(report.first_reply.due)} deadlines in the period`)
            : t('За период сроки не наступали', 'No deadlines elapsed in this period')}</small>
        </div>
        <div className="panel report-metric" aria-label={t('Оценки поддержки', 'Support ratings')}>
          <span>{t('Довольны поддержкой', 'Satisfied with support')}</span>
          <strong>{report.csat.responses ? percent.format(report.csat.positive / report.csat.responses) : '—'}</strong>
          <small>{report.csat.average === null ? t('За период оценок нет', 'No ratings in this period')
            : t(`Средняя ${average.format(report.csat.average)} из 5 · всего ${count(report.csat.responses)}`,
              `Average ${average.format(report.csat.average)} out of 5 · ${count(report.csat.responses)} ratings`)}</small>
        </div>
      </div>
      <ReportTable heading={t('Очереди сейчас', 'Current queues')} empty={empty}
        columns={[t('Команда', 'Team'), t('Открыто', 'Open'), t('Без агента', 'Unassigned'), t('Назначено', 'Assigned'),
          t('Отложено', 'Snoozed'), t('Ждут ответа', 'Awaiting reply'), t('Просрочено', 'Overdue')]}
        note={rowsNote(report.queues.length, report.queue_count)}
        rows={report.queues.map(row => ({ id: `${row.account_id}:${row.team_id??''}`,
          name: <>{row.team_name ?? t('Без команды', 'No team')}<small>{accountNames.get(row.account_id)}</small></>,
          values: [row.open, row.unassigned, row.assigned, row.snoozed, row.needs_reply, row.overdue].map(count) }))} />
      <div className="report-breakdown">
        <ReportTable heading={t('Агенты', 'Agents')} empty={empty}
          columns={[t('Участник', 'Member'), t('В работе', 'Assigned now'), t('Ответы', 'Replies'), t('Решения', 'Resolutions')]}
          note={rowsNote(report.agents.length, report.agent_count)}
          rows={report.agents.map(row => ({ id: row.membership_id,
            name: <span title={row.membership_id}>{t('Агент', 'Agent')} {row.membership_id.slice(0, 8)}
              <small>{row.revoked ? t('Доступ отозван', 'Access revoked') : agentRoles[row.role] ?? row.role}</small></span>,
            values: [row.open, row.replies, row.resolutions].map(count) }))} />
        <ReportTable heading={t('Каналы', 'Channels')} empty={empty}
          columns={[t('Канал', 'Channel'), t('Открыто', 'Open now'), t('Входящие', 'Incoming'), t('Ответы', 'Replies'), t('Решения', 'Resolutions')]}
          rows={report.channels.map(row => ({ id: row.connector, name: connectors[row.connector] ?? row.connector,
            values: [row.open, row.inbound, row.replies, row.resolutions].map(count) }))} />
      </div>
      <p className="muted small">{t('Период активности', 'Activity period')} {fmt(report.since)} – {fmt(report.as_of)}</p>
    </>}
  </div>;
}
