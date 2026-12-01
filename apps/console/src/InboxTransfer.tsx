import { useState } from 'react';
import InboxConfirm from './InboxConfirm';
import { date, integer, record, text, Unconfirmed, usePrivateCommand, usePrivatePanel, uuid, type PrivateRequest } from './inboxPrivate';

type Link = { account_id: string; id: string };
export type TransferSummary = { sent: boolean; received: boolean; has_visible_sources: boolean;
  target: Link | null; can_transfer: boolean };
type Target = { id: string; destination_kind: 'chat' | 'user'; destination_id: string; control_version: number };
type Account = { id: string; name?: string; display_name?: string };

function isLink(value: unknown): value is Link {
  return record(value) && uuid(value.account_id) && uuid(value.id);
}

export function parseTransfer(value: unknown): TransferSummary {
  if (!record(value) || typeof value.sent !== 'boolean' || typeof value.received !== 'boolean'
    || typeof value.has_visible_sources !== 'boolean' || typeof value.can_transfer !== 'boolean'
    || (value.target !== null && (!value.sent || !isLink(value.target)))
    || (value.has_visible_sources && !value.received) || (value.sent && value.can_transfer)) throw new Unconfirmed();
  return { sent: value.sent, received: value.received, has_visible_sources: value.has_visible_sources,
    target: value.target, can_transfer: value.can_transfer };
}

function isTarget(value: unknown): value is Target {
  return record(value) && uuid(value.id) && (value.destination_kind === 'chat' || value.destination_kind === 'user')
    && text(value.destination_id, 512) && value.destination_id.length > 0 && integer(value.control_version, 1);
}

export default function InboxTransfer({ lang, account, accounts, conversation, summary, version, inboundSequence, request,
  onOpen, onRefresh, disabled }: {
  lang: 'ru' | 'en'; account: string; accounts: Account[]; conversation: string; summary: TransferSummary;
  version: number; inboundSequence: number; request: PrivateRequest; onOpen: (link: Link) => void; onRefresh: () => void;
  disabled: boolean;
}) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const [editing, setEditing] = useState(false);
  const [targetAccount, setTargetAccount] = useState('');
  const [query, setQuery] = useState('');
  const [targets, setTargets] = useState<Target[] | null>(null);
  const [more, setMore] = useState(false);
  const [selection, setSelection] = useState('');
  const [loading, setLoading] = useState(false);
  const [sources, setSources] = useState<Link[] | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [confirmation, setConfirmation] = useState<{ account: string; target: Target; version: number; inbound: number } | null>(null);
  const [conflict, setConflict] = useState(false);
  const path = `/v1/accounts/${account}/inbox-transfers/${conversation}`;
  const accountName = (id: string) => {
    const item = accounts.find(row => row.id === id);
    return item?.name ?? item?.display_name ?? id;
  };
  const command = usePrivateCommand(panel.api, panel.fail, async (submission, data) => {
    if (!record(data) || data.id !== submission.key || data.source_id !== conversation
      || !uuid(data.target_account_id) || data.target_account_id !== submission.body.target_account_id
      || !uuid(data.target_id) || data.target_id !== submission.body.target_id || !date(data.transferred_at)) {
      throw new Unconfirmed();
    }
    onRefresh();
    onOpen({ account_id: data.target_account_id, id: data.target_id });
  }, () => {
    setConflict(true);
    setSelection('');
    setTargets(null);
    onRefresh();
  });
  const locked = disabled || loading || command.pending;
  const selected = targets?.find(item => item.id === selection);
  const otherAccounts = accounts.filter(item => item.id !== account);

  async function find(identifier: string) {
    const params = new URLSearchParams({ target_account_id: identifier, q: query.trim() });
    setLoading(true);
    setTargets(null);
    setSelection('');
    setConflict(false);
    panel.clearError();
    try {
      const data = await panel.api(`/v1/accounts/${account}/inbox-transfer-targets/${conversation}?${params}`);
      if (!record(data) || !Array.isArray(data.items) || data.items.length > 20 || !data.items.every(isTarget)
        || typeof data.has_more !== 'boolean') throw new Unconfirmed();
      setTargets(data.items);
      setMore(data.has_more);
    } catch (failure) {
      panel.fail(failure);
    } finally {
      if (panel.alive.current) setLoading(false);
    }
  }

  async function loadSources(next: string | null) {
    setLoading(true);
    panel.clearError();
    try {
      const data = await panel.api(path + '/sources' + (next ? `?cursor=${encodeURIComponent(next)}` : ''));
      if (!record(data) || !Array.isArray(data.items) || data.items.length > 30
        || !data.items.every((item): item is Link => isLink(item) && item.account_id !== account)
        || (data.next_cursor !== null && (!text(data.next_cursor, 256) || !data.next_cursor))) throw new Unconfirmed();
      const items = data.items;
      setSources(prior => next ? [...new Map([...(prior ?? []), ...items].map(item => [item.id, item])).values()] : items);
      setCursor(data.next_cursor);
    } catch (failure) {
      panel.fail(failure);
    } finally {
      if (panel.alive.current) setLoading(false);
    }
  }

  if (!summary.sent && !summary.received && !(summary.can_transfer && otherAccounts.length) && !command.pending) return null;

  return <section className="inbox-merge inbox-transfer" aria-label={t('Передача между аккаунтами', 'Account transfer')}>
    {summary.sent && <div className="inbox-merge-actions">
      <span>{t('Работа передана в другой аккаунт.', 'Work was transferred to another account.')}</span>
      {summary.target && <button className="secondary" type="button" disabled={locked} onClick={() => {
        if (summary.target) onOpen(summary.target);
      }}>{t('Открыть целевой диалог', 'Open destination conversation')}</button>}
    </div>}
    {summary.received && <p>{t('Передано из другого аккаунта.', 'Transferred from another account.')}</p>}
    {summary.has_visible_sources && <>
      <button className="secondary" type="button" disabled={locked} onClick={() => void loadSources(null)}>
        {t('Показать исходные диалоги', 'Show original conversations')}
      </button>
      {sources && <ul className="inbox-transfer-sources">
        {sources.map(item => <li key={item.id}>
          <button type="button" className="quiet" disabled={locked} onClick={() => onOpen(item)}>
            {t('Открыть исходный диалог', 'Open original conversation')} · {accountName(item.account_id)}
          </button>
        </li>)}
      </ul>}
      {cursor && <button type="button" className="quiet" disabled={locked} onClick={() => void loadSources(cursor)}>
        {t('Ещё исходные диалоги', 'More original conversations')}
      </button>}
    </>}
    {summary.can_transfer && otherAccounts.length > 0 && <>
      <button className="secondary" type="button" disabled={locked} aria-expanded={editing}
        onClick={() => setEditing(value => !value)}>{t('Передать в другой аккаунт', 'Transfer to another account')}</button>
      {editing && <div className="inbox-merge-editor">
        <form className="inbox-merge-actions" onSubmit={event => {
          event.preventDefault();
          if (!locked && targetAccount) void find(targetAccount);
        }}>
          <label>{t('Целевой аккаунт', 'Destination account')}
            <select aria-label={t('Целевой аккаунт', 'Destination account')} value={targetAccount} disabled={locked}
              onChange={event => {
                const next = event.target.value;
                setTargetAccount(next);setTargets(null);setSelection('');
                if (next) void find(next);
              }}>
              <option value="">{t('Выберите аккаунт', 'Select an account')}</option>
              {otherAccounts.map(item => <option value={item.id} key={item.id}>{accountName(item.id)}</option>)}
            </select>
          </label>
          <label>{t('ID чата или пользователя', 'Chat or user ID')}
            <input maxLength={512} value={query} disabled={locked} onChange={event => setQuery(event.target.value)} />
          </label>
          <button className="secondary" disabled={locked || !targetAccount}>{t('Найти диалог', 'Find conversation')}</button>
        </form>
        {targets?.length === 0 && <p>{t('Подходящих открытых диалогов нет.', 'No matching open conversations.')}</p>}
        {targets && targets.length > 0 && <div className="inbox-merge-actions">
          <label>{t('Целевой диалог', 'Destination conversation')}
            <select aria-label={t('Целевой диалог', 'Destination conversation')} value={selection} disabled={locked}
              onChange={event => setSelection(event.target.value)}>
              <option value="">{t('Выберите диалог', 'Select a conversation')}</option>
              {targets.map(item => <option value={item.id} key={item.id}>{item.destination_kind}:{item.destination_id}</option>)}
            </select>
          </label>
          <button className="primary" type="button" disabled={locked || !selected} onClick={() => {
            if (selected) setConfirmation({ account: targetAccount, target: selected, version, inbound: inboundSequence });
          }}>{t('Передать диалог', 'Transfer conversation')}</button>
        </div>}
        {targets && more && <p>{t('Уточните запрос по ID, чтобы найти остальные диалоги.', 'Refine the ID search to find other conversations.')}</p>}
      </div>}
    </>}
    {confirmation && <InboxConfirm lang={lang} title={t('Подтвердить передачу', 'Confirm transfer')}
      onCancel={() => setConfirmation(null)} onConfirm={() => {
        const intent = confirmation;
        setConfirmation(null);
        if (locked || !summary.can_transfer) return;
        const id = crypto.randomUUID();
        void command.run({ path, method: 'POST', key: id, body: { id, target_account_id: intent.account,
          target_id: intent.target.id, source_version: intent.version, source_inbound_sequence: intent.inbound,
          target_version: intent.target.control_version } });
      }}>
      <p>{accountName(confirmation.account)} · {confirmation.target.destination_kind}:{confirmation.target.destination_id}</p>
      <p>{t('Исходный диалог закроется. Его переписка останется в исходном аккаунте.',
        'The original conversation will close. Its history will remain in the original account.')}</p>
    </InboxConfirm>}
    {conflict && <p role="alert" className="feedback error">
      {t('Диалоги изменились. Обновите результаты поиска.', 'The conversations changed. Refresh the search results.')}
    </p>}
    {panel.error && !conflict && <p role="alert" className="feedback error">
      {t('Не удалось подтвердить действие.', 'Could not confirm the action.')}
    </p>}
    {command.pending && !command.working && <button className="secondary" type="button" disabled={disabled}
      onClick={command.retry}>{t('Повторить прежний запрос', 'Retry the previous request')}</button>}
  </section>;
}
