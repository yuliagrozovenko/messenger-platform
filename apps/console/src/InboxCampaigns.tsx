import { useRef, useState } from 'react';
import InboxConfirm from './InboxConfirm';
import { date, integer, nullableDate, plain, record, text, Unconfirmed, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';
import { useInboxRefresh } from './inboxRefresh';
import './InboxCampaigns.css';

type Campaign = { id: string; segment_id: string; name: string; body: string; version: number;
  updated_at: string; launched_at: string | null; queued: number; accepted: number; failed: number };
type Segment = { id: string; name: string; archived_at: string | null };
type Recipient = { id: string; name: string; provider_user_id: string };
type Preview = { ready: number; total: number; with_consent: number; recipient_limit: number;
  items: Recipient[]; preview_token: string | null };
type Draft = { name: string; body: string; segment_id: string };

function isCampaign(value: unknown): value is Campaign {
  return record(value) && uuid(value.id) && uuid(value.segment_id) && text(value.name, 80) && text(value.body, 4000)
    && integer(value.version, 1) && date(value.updated_at) && nullableDate(value.launched_at)
    && integer(value.queued) && integer(value.accepted) && integer(value.failed);
}

function isSegment(value: unknown): value is Segment {
  return record(value) && uuid(value.id) && text(value.name, 80) && nullableDate(value.archived_at);
}

function isRecipient(value: unknown): value is Recipient {
  return record(value) && uuid(value.id) && text(value.name, 120) && text(value.provider_user_id, 512);
}

function readPreview(value: unknown, campaign: Campaign): Preview {
  if (!record(value) || value.campaign_id !== campaign.id || value.version !== campaign.version
    || !integer(value.segment_version, 1) || !integer(value.total) || !integer(value.with_consent)
    || !integer(value.ready) || !integer(value.recipient_limit, 1) || value.recipient_limit > 20
    || value.ready > value.with_consent || value.with_consent > value.total || !Array.isArray(value.items)
    || value.items.length !== Math.min(value.ready, value.recipient_limit) || !value.items.every(isRecipient)
    || (value.preview_token !== null && (typeof value.preview_token !== 'string'
      || !/^[0-9a-f]{64}$/.test(value.preview_token) || !value.ready || value.ready > value.recipient_limit))) throw new Unconfirmed();
  return { ready: value.ready, total: value.total, with_consent: value.with_consent, items: value.items,
    recipient_limit: value.recipient_limit, preview_token: value.preview_token };
}

export default function InboxCampaigns({ account, lang, request, formatDate }: {
  account: string; lang: 'ru' | 'en'; request: PrivateRequest; formatDate: (value: string) => string;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const heading = t('Кампании', 'Campaigns');
  const panel = usePrivatePanel(request);
  const [items, setItems] = useState<Campaign[] | null>(null);
  const [segments, setSegments] = useState<Segment[]>([]);
  const [simulatorReady, setSimulatorReady] = useState(false);
  const [selected, setSelected] = useState<Campaign | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const pending = useRef(false);
  const root = `/v1/accounts/${account}`;
  const path = `${root}/inbox-campaigns`;
  const activeSegments = segments.filter(segment => !segment.archived_at);
  const current = items?.find(item => item.id === selected?.id);
  const result = current?.launched_at ? current : null;
  const dirty = draft && selected && (draft.name !== selected.name || draft.body !== selected.body || draft.segment_id !== selected.segment_id);
  const valid = draft && plain(draft.name, 80, 320) && plain(draft.body, 4000, 16000)
    && activeSegments.some(segment => segment.id === draft.segment_id);
  const editable = Boolean(selected && !result && !busy && selected.version < Number.MAX_SAFE_INTEGER);
  const canPreview = editable && Boolean(selected?.version) && !dirty && valid;
  const canLaunch = canPreview && simulatorReady && Boolean(preview?.preview_token);

  async function perform(task: () => Promise<void>, background = false) {
    if (pending.current) return false;
    pending.current = true;
    setBusy(true);
    if (!background) { panel.clearError(); setNotice(''); }
    try { await task(); }
    catch (failure) { panel.fail(failure); }
    finally {
      pending.current = false;
      if (panel.alive.current) setBusy(false);
    }
  }

  function load(background = false) {
    return perform(async () => {
      const init = background ? { headers: { 'X-MP-Background': '1' } } : undefined;
      const [list, directory] = await Promise.all([panel.api(path, init), panel.api(`${root}/inbox-contact-segments`, init)]);
      if (!record(list) || !Array.isArray(list.items) || list.items.length > 50 || !list.items.every(isCampaign)
        || typeof list.simulator_ready !== 'boolean' || !record(directory) || !Array.isArray(directory.items)
        || directory.items.length > 100 || !directory.items.every(isSegment)) throw new Unconfirmed();
      setItems(list.items); setSimulatorReady(list.simulator_ready); setSegments(directory.items);
    }, background);
  }
  useInboxRefresh(['catalog', 'list', 'thread'], () => load(true), true, !busy && !confirm);

  function choose(item: Campaign) {
    setSelected(item); setDraft({ name: item.name, body: item.body, segment_id: item.segment_id });
    setPreview(null); setConfirm(false);
  }

  function edit<Key extends keyof Draft>(key: Key, value: Draft[Key]) {
    setDraft(previous => previous && { ...previous, [key]: value });
    setPreview(null); setNotice('');
  }

  function updateList(item: Campaign) {
    setItems(previous => [item, ...(previous ?? []).filter(entry => entry.id !== item.id)]);
  }

  function save() {
    if (!editable || !valid || !draft || !selected || !dirty) return;
    void perform(async () => {
      const saved = await panel.api(`${path}/${selected.id}`, { method: 'PUT',
        body: JSON.stringify({ ...draft, expected_version: selected.version }) });
      if (!isCampaign(saved) || saved.id !== selected.id || saved.version !== selected.version + 1
        || saved.launched_at !== null || saved.segment_id !== draft.segment_id) throw new Unconfirmed();
      choose(saved); updateList(saved);
      setNotice(t('Черновик сохранён.', 'Draft saved.'));
    });
  }

  function review() {
    if (!canPreview || !selected) return;
    void perform(async () => {
      setPreview(null);
      setPreview(readPreview(await panel.api(`${path}/${selected.id}/preview`), selected));
    });
  }

  function launch() {
    setConfirm(false);
    if (!canLaunch || !selected || !preview?.preview_token) return;
    void perform(async () => {
      setPreview(null);
      const started = await panel.api(`${path}/${selected.id}/launch`, { method: 'POST',
        body: JSON.stringify({ expected_version: selected.version, preview_token: preview.preview_token }) });
      if (!isCampaign(started) || started.id !== selected.id || started.version !== selected.version + 1
        || !started.launched_at || started.queued + started.accepted + started.failed !== preview.ready) throw new Unconfirmed();
      choose(started); updateList(started);
      setNotice(t('Тестовый запуск поставлен в очередь.', 'Test run queued.'));
    });
  }

  return <section className="panel inbox-campaigns" aria-label={heading}>
    <div className="inbox-private-heading"><h3>{heading}</h3>
      <button className="quiet" type="button" disabled={busy} onClick={() => void load()}>{t('Обновить список', 'Refresh list')}</button>
    </div>
    {!items && !panel.error && <p role="status">{t('Загрузка…', 'Loading…')}</p>}
    {items && <div className="inbox-campaign-layout">
      <div className="inbox-campaign-directory">
        <button className="secondary" type="button" disabled={busy || items.length >= 50} onClick={() => {
          panel.clearError(); setNotice('');
          choose({ id: crypto.randomUUID(), segment_id: '', name: '', body: '', version: 0, updated_at: '',
            launched_at: null, queued: 0, accepted: 0, failed: 0 });
        }}>{t('Новая кампания', 'New campaign')}</button>
        {items.length >= 50 && <p className="muted small">{t('Достигнут лимит в 50 кампаний.', 'The 50-campaign limit has been reached.')}</p>}
        {!items.length && <p className="muted">{t('Кампаний пока нет.', 'No campaigns yet.')}</p>}
        <ul aria-label={t('Сохранённые кампании', 'Saved campaigns')}>
          {items.map(item => <li key={item.id}>
            <button type="button" className="quiet" aria-pressed={selected?.id === item.id} disabled={busy}
              onClick={() => { panel.clearError(); setNotice(''); choose(item); }}>
              <strong>{item.name}</strong><small>{item.launched_at ? t('Тестовый запуск', 'Test run') : t('Черновик', 'Draft')}</small>
            </button>
          </li>)}
        </ul>
      </div>
      {selected && draft && <div className="inbox-campaign-editor">
        <form onSubmit={event => { event.preventDefault(); save(); }}>
          <label>{t('Название кампании', 'Campaign name')}
            <input maxLength={80} required value={draft.name} disabled={!editable} onChange={event => edit('name', event.target.value)} />
          </label>
          <label>{t('Сегмент получателей', 'Recipient segment')}
            <select value={draft.segment_id} required disabled={!editable} onChange={event => edit('segment_id', event.target.value)}>
              <option value="">{t('Выберите сегмент', 'Select a segment')}</option>
              {activeSegments.map(segment => <option key={segment.id} value={segment.id}>{segment.name}</option>)}
              {draft.segment_id && !activeSegments.some(segment => segment.id === draft.segment_id) &&
                <option value={draft.segment_id}>{segments.find(segment => segment.id === draft.segment_id)?.name ?? draft.segment_id}
                  {' · '}{t('архив', 'archived')}</option>}
            </select>
          </label>
          {!activeSegments.length && !result && <p className="muted small">{t('Создайте активный сегмент в Inbox.', 'Create an active segment in Inbox.')}</p>}
          <label>{t('Текст кампании', 'Campaign message')}
            <textarea maxLength={4000} required rows={5} value={draft.body} disabled={!editable} onChange={event => edit('body', event.target.value)} />
          </label>
          {!result && <div className="inbox-private-actions">
            <button className="primary" type="submit" disabled={!editable || !valid || !dirty}>{t('Сохранить черновик', 'Save draft')}</button>
            <button className="secondary" type="button" disabled={!canPreview} onClick={review}>{t('Проверить получателей', 'Preview recipients')}</button>
          </div>}
        </form>
        {preview && <section className="inbox-campaign-preview" aria-label={t('Предпросмотр получателей', 'Recipient preview')}>
          <h4>{t('Предпросмотр получателей', 'Recipient preview')}</h4>
          <dl className="inbox-campaign-stats">
            <div><dt>{t('В сегменте', 'In segment')}</dt><dd>{preview.total}</dd></div>
            <div><dt>{t('С согласием', 'With consent')}</dt><dd>{preview.with_consent}</dd></div>
            <div><dt>{t('Готовы к тесту', 'Ready for test')}</dt><dd>{preview.ready}</dd></div>
          </dl>
          {preview.items.length > 0 && <ul>{preview.items.map(item => <li key={item.id}>{item.name || item.provider_user_id}</li>)}</ul>}
          {preview.ready > preview.recipient_limit && <p>{t(`Лимит одного теста — ${preview.recipient_limit} контактов. Уточните сегмент.`,
            `A test run supports up to ${preview.recipient_limit} contacts. Narrow the segment.`)}</p>}
          {preview.ready === 0 && <p className="muted small">{t('Для теста нужны действующее согласие и открытый связанный чат симулятора в общем режиме.',
            'A test needs current consent and an open, linked simulator chat in shared mode.')}</p>}
          <button type="button" className="secondary" disabled={!canLaunch} onClick={() => setConfirm(true)}>
            {t('Запустить тест', 'Start test run')}</button>
        </section>}
        {!result && !simulatorReady && <p className="muted small">{t('Тестовый запуск доступен для подключённого симулятора.',
          'A connected simulator is required to start a test run.')}</p>}
        {result && <section className="inbox-campaign-preview" aria-label={t('Результат теста', 'Test result')}>
          <h4>{t('Результат теста', 'Test result')}</h4>
          {result.launched_at && <p className="muted small">{formatDate(result.launched_at)}</p>}
          <dl className="inbox-campaign-stats">
            <div><dt>{t('В очереди', 'Queued')}</dt><dd>{result.queued}</dd></div>
            <div><dt>{t('Принято симулятором', 'Accepted by simulator')}</dt><dd>{result.accepted}</dd></div>
            <div><dt>{t('Остановлено или с ошибкой', 'Stopped or failed')}</dt><dd>{result.failed}</dd></div>
          </dl>
        </section>}
      </div>}
    </div>}
    {confirm && preview && <InboxConfirm lang={lang} title={t('Запустить тест кампании?', 'Start a campaign test?')}
      onCancel={() => setConfirm(false)} onConfirm={launch}>
      <p>{t('Тестовые сообщения будут поставлены в очередь симулятора.', 'Test messages will be queued for the simulator.')}</p>
      <p>{t('Получателей', 'Recipients')} · {preview.ready}</p>
    </InboxConfirm>}
    {notice && <p role="status">{notice}</p>}
    {panel.error && <p role="alert" className="feedback error">{panel.error.includes('campaign_preview_changed')
      ? t('Состав изменился. Проверьте получателей снова.', 'The audience changed. Preview recipients again.')
      : panel.error.includes('campaign_segment_unavailable') ? t('Сегмент недоступен. Выберите активный сегмент.', 'Select an active segment.')
        : panel.error.startsWith('409') ? t('Кампания изменилась. Обновите список.', 'The campaign changed. Refresh the list.')
          : t('Не удалось подтвердить действие. Обновите список и повторите запрос.', 'Could not confirm the action. Refresh and retry.')}</p>}
  </section>;
}
