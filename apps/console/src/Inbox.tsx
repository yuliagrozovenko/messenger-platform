import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { InboxRefreshContext, InboxRefreshHub, useInboxRefresh } from './inboxRefresh';
import { useInboxRealtime } from './inboxRealtime';
import InboxPresence, { useInboxPresence } from './InboxPresence';
import InboxTools from './InboxTools';
import InboxNotes from './InboxNotes';
import InboxLabels from './InboxLabels';
import InboxFavorites from './InboxFavorites';
import InboxContactProfile from './InboxContactProfile';
import InboxContactHistory from './InboxContactHistory';
import InboxContactLink, { parseContactLink, type ContactLink } from './InboxContactLink';
import InboxNotifications, { InboxFollowButton } from './InboxNotifications';
import InboxPriority, { parsePriority, PriorityBadge, type Priority } from './InboxPriority';
import InboxSnooze, { parseSnooze, type Snooze } from './InboxSnooze';
import InboxMerge, { parseMerge, type MergeSummary } from './InboxMerge';
import InboxTransfer, { parseTransfer, type TransferSummary } from './InboxTransfer';
import { InboxTeamAssignment, InboxTeamsPanel, parseTeamAssignment, teamLabel, useRoutingTeams, type TeamAssignment } from './InboxTeams';
import InboxAutoRouting from './InboxAutoRouting';
import InboxAutoReply from './InboxAutoReply';
import InboxWebChat from './InboxWebChat';
import InboxHelpArticles from './InboxHelpArticles';
import InboxContactSegments from './InboxContactSegments';
import InboxContactConsent from './InboxContactConsent';
import InboxCampaigns from './InboxCampaigns';
import InboxMedia from './InboxMedia';
import InboxCalendar from './InboxCalendar';
import InboxRoutingRules, { parseRoutingRuleHit, RoutingRuleEvent, type RoutingRuleHit } from './InboxRoutingRules';
import { FirstReplyBadge, firstReplyRefreshDelay, parseFirstReply, type FirstReply } from './InboxFirstReply';
import InboxReplyInsert from './InboxReplyInsert';
import InboxReplySuggestions from './InboxReplySuggestions';
import InboxSavedViews, { type ViewFilters } from './InboxSavedViews';
import { type Label, formatter, timezone, uuid, integer, record, label, text as boundedText, date as utcDate, Unconfirmed, plain } from './inboxPrivate';
import './Inbox.css';

const quickQueues = [
  { id: 'mine', ru: 'Мои открытые', en: 'My open conversations', queue: 'mine', status: 'open', needsReply: false, snoozed: false },
  { id: 'unassigned', ru: 'Открытые без назначения', en: 'Open and unassigned', queue: 'unassigned', status: 'open', needsReply: false, snoozed: false },
  { id: 'reply', ru: 'Ожидают ответа', en: 'Awaiting reply', queue: 'all', status: 'open', needsReply: true, snoozed: false },
  { id: 'resolved', ru: 'Решённые', en: 'Resolved', queue: 'all', status: 'resolved', needsReply: false, snoozed: false },
  { id: 'snoozed', ru: 'Отложенные', en: 'Snoozed', queue: 'all', status: 'open', needsReply: false, snoozed: true },
  { id: 'overdue', ru: 'Просрочен первый ответ', en: 'First reply overdue', queue: 'all', status: 'open', needsReply: false, snoozed: false },
] as const;

type Destination = { kind: 'chat' | 'user'; id: string };
type Message = {
  message_id?: string; id?: string; conversation_sequence: number; status: string;
  destination: Destination; direction: string; actor_origin: string; source: string;
  synthetic: boolean; content?: { text?: string }; text?: string; created_at?: string;
  observed_provider_chat_id?: string | null; provider_timestamp?: string | null;
};
type Conversation = {
  id: string; account_id: string; destination: Destination; status: 'open' | 'resolved';
  control_mode: 'shared' | 'manual'; control_version: number;
  assignee_membership_id: string | null; last_activity_at: string | null;
  history_only: boolean; synthetic: boolean; allowed_actions: string[];
  last_message?: Message | null;
  email?: { sender: string; subject: string };
  attention?: { last_inbound_live_sequence: number; last_answered_inbound_sequence: number; seen_inbound_sequence: number; unread: boolean; needs_reply: boolean };
  labels?: { labels_version: number; items: Label[] };
  priority?: Priority;
  snooze?: Snooze;
  merge?: MergeSummary;
  transfer?: TransferSummary;
  transfer_received?: boolean;
  team_assignment?: TeamAssignment;
  first_reply_sla?: FirstReply;
  routing_rule?: RoutingRuleHit;
  contact?: { id: string; provider_user_id: string; identity_evidence: string; created_at?: string } | null;
  contact_link?: ContactLink;
  following?: boolean;
  media_uploads_available?: boolean;
};
type Account = { id: string; name?: string; display_name?: string; connector_type?: string };
type Assignee = { membership_id: string; user_id?: string; email?: string; role?: string };
type Scope = { context: number; thread: number | null };
type Submission = { id: string; path: string; method: string; body: unknown; kind: 'reply' | 'control' };
type Props = {
  lang: 'ru' | 'en'; workspace: string; account: string; csrf: string; sessionId: string;
  role?: string; locale?: string; userTimezone?: string;
  accounts: Account[]; initialConversation?: string;
  onAccountChange: (id: string, conversation?: string) => void; onSessionInvalid: () => void;
};
class ContextChanged extends Error {}
class RequestFailure extends Error {
  constructor(readonly status: number, readonly code: string, readonly data?: unknown) { super(`${status || '—'} · ${code}`); }
}
function attention(value: unknown) {
  if (!record(value) || !integer(value.last_inbound_live_sequence) || !integer(value.last_answered_inbound_sequence) || !integer(value.seen_inbound_sequence) || value.last_answered_inbound_sequence > value.last_inbound_live_sequence || value.seen_inbound_sequence > value.last_inbound_live_sequence || typeof value.unread !== 'boolean' || typeof value.needs_reply !== 'boolean' || value.unread !== (value.last_inbound_live_sequence > value.seen_inbound_sequence) || value.needs_reply !== (value.last_inbound_live_sequence > value.last_answered_inbound_sequence)) throw new Unconfirmed();
  return value as unknown as NonNullable<Conversation['attention']>;
}
function conversationView(value: unknown, account: string): Conversation {
  if (!record(value) || !uuid(value.id) || value.account_id !== account || !record(value.destination) || !['chat', 'user'].includes(String(value.destination.kind)) || typeof value.destination.id !== 'string' || !['open', 'resolved'].includes(String(value.status)) || !['shared', 'manual'].includes(String(value.control_mode)) || !integer(value.control_version, 1) || !Array.isArray(value.allowed_actions) || value.allowed_actions.length > 20 || !value.allowed_actions.every(item => typeof item === 'string') || (value.assignee_membership_id !== null && !uuid(value.assignee_membership_id))) throw new Unconfirmed();
  if (value.attention !== undefined) value.attention = attention(value.attention);
  if (value.priority !== undefined) value.priority = parsePriority(value.priority);
  if (value.first_reply_sla !== undefined) value.first_reply_sla = parseFirstReply(value.first_reply_sla);
  if (value.routing_rule !== undefined) value.routing_rule = parseRoutingRuleHit(value.routing_rule);
  if (value.snooze !== undefined) value.snooze = parseSnooze(value.snooze);
  if (value.merge !== undefined) {
    const merge = parseMerge(value.merge);
    if (merge.merged_into === value.id) throw new Unconfirmed();
    value.merge = merge;
  }
  if (value.transfer !== undefined) {
    const transfer = parseTransfer(value.transfer);
    if (transfer.target?.account_id === account || transfer.target?.id === value.id) throw new Unconfirmed();
    value.transfer = transfer;
  }
  if (value.transfer_received !== undefined && typeof value.transfer_received !== 'boolean') throw new Unconfirmed();
  if (value.following !== undefined && typeof value.following !== 'boolean') throw new Unconfirmed();
  if (value.email !== undefined && (!record(value.email) || !boundedText(value.email.sender, 254)
    || !value.email.sender.length || !boundedText(value.email.subject, 200))) throw new Unconfirmed();
  if (value.media_uploads_available !== undefined && typeof value.media_uploads_available !== 'boolean') throw new Unconfirmed();
  if (value.team_assignment !== undefined) value.team_assignment = parseTeamAssignment(value.team_assignment);
  if (typeof value.synthetic !== 'boolean' || typeof value.history_only !== 'boolean' || (value.last_activity_at !== null && !utcDate(value.last_activity_at))) throw new Unconfirmed();
  if (value.last_message !== undefined && value.last_message !== null) value.last_message = messageView(value.last_message);
  if (value.contact !== undefined && value.contact !== null) {
    const contact = value.contact;
    if (!record(contact) || !uuid(contact.id) || !boundedText(contact.provider_user_id, 512)
      || !boundedText(contact.identity_evidence, 256)
      || (contact.account_id !== undefined && contact.account_id !== account)
      || (contact.created_at !== undefined && !utcDate(contact.created_at))) throw new Unconfirmed();
  }
  if (value.contact_link !== undefined) {
    const link = parseContactLink(value.contact_link);
    if (value.destination.kind !== 'chat'
      || link.contact_id !== (record(value.contact) ? value.contact.id : null)) throw new Unconfirmed();
    value.contact_link = link;
  }
  if (value.labels !== undefined) { if (!record(value.labels) || !integer(value.labels.labels_version, 1) || !Array.isArray(value.labels.items) || value.labels.items.length > 20) throw new Unconfirmed(); value.labels.items = value.labels.items.map(item => label(item, account)); }
  return value as unknown as Conversation;
}
function messageDestination(value: unknown): Destination {
  if (!record(value)) throw new Unconfirmed();
  if ('chat_id' in value) {
    if (Object.keys(value).length !== 1 || !boundedText(value.chat_id, 512) || !value.chat_id.length) throw new Unconfirmed();
    return { kind: 'chat', id: value.chat_id };
  }
  if (!['user', 'chat'].includes(String(value.kind)) || !boundedText(value.id, 512) || !value.id.length) throw new Unconfirmed();
  return { kind: value.kind as Destination['kind'], id: value.id };
}
function messageView(value: unknown): Message {
  if (!record(value)) throw new Unconfirmed(); const destination = messageDestination(value.destination);
  if (!uuid(value.message_id ?? value.id) || !integer(value.conversation_sequence, 1) || !boundedText(value.status, 48) || !['inbound', 'outbound'].includes(String(value.direction)) || !boundedText(value.actor_origin, 64) || !boundedText(value.source, 64) || typeof value.synthetic !== 'boolean' || (value.created_at !== undefined && value.created_at !== null && !utcDate(value.created_at)) || (value.provider_timestamp !== undefined && value.provider_timestamp !== null && !utcDate(value.provider_timestamp)) || (value.observed_provider_chat_id !== undefined && value.observed_provider_chat_id !== null && !boundedText(value.observed_provider_chat_id, 512))) throw new Unconfirmed();
  if (value.content !== undefined && (!record(value.content) || (value.content.text !== null && value.content.text !== undefined && !boundedText(value.content.text, 4000)))) throw new Unconfirmed();
  if (value.text !== undefined && value.text !== null && !boundedText(value.text, 4000)) throw new Unconfirmed(); return { ...value, destination } as unknown as Message;
}

export default function Inbox(props: Props) {
  const hub = useMemo(() => new InboxRefreshHub(), [props.workspace, props.account, props.csrf, props.sessionId]);
  useLayoutEffect(() => { hub.start(); return () => hub.stop(); }, [hub]);
  return <InboxRefreshContext.Provider value={hub}><InboxContent {...props} hub={hub}/></InboxRefreshContext.Provider>;
}
function InboxContent({ lang, workspace, account, csrf, sessionId, role, locale, userTimezone, accounts, initialConversation,
  onAccountChange, onSessionInvalid, hub }: Props & { hub: InboxRefreshHub }) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const [queue, setQueue] = useState(initialConversation ? 'all' : 'unassigned');
  const [status, setStatus] = useState(initialConversation ? '' : 'open');
  const [sort, setSort] = useState<'newest' | 'oldest'>('newest');
  const [snoozed, setSnoozed] = useState(false);
  const [slaOverdue, setSlaOverdue] = useState(false);
  const [firstReplyAvailable, setFirstReplyAvailable] = useState(false);
  const [escalationAvailable, setEscalationAvailable] = useState(false);
  const [routingRulesAvailable, setRoutingRulesAvailable] = useState(false);
  const [routingRulesOpen, setRoutingRulesOpen] = useState(false);
  const [autoReplyAvailable, setAutoReplyAvailable] = useState(false);
  const [autoReplyOpen, setAutoReplyOpen] = useState(false);
  const [webChatOpen, setWebChatOpen] = useState(false);
  const [helpArticlesOpen, setHelpArticlesOpen] = useState(false);
  const [contactSegmentsOpen, setContactSegmentsOpen] = useState(false);
  const [campaignsOpen, setCampaignsOpen] = useState(false);
  const canManageAccount = ['owner', 'admin', 'supervisor'].includes(role ?? '');
  const telegramTestAccount = accounts.some(item => item.id === account && item.connector_type === 'telegram_bot_api');
  const canPublishWebChat = canManageAccount && accounts.some(item => item.id === account && item.connector_type === 'web_chat');
  const [teamId, setTeamId] = useState('');
  const [teamsAvailable, setTeamsAvailable] = useState(false);
  const [teamsOpen, setTeamsOpen] = useState(false);
  const [autoRoutingOpen, setAutoRoutingOpen] = useState(false);
  const [calendarOpen, setCalendarOpen] = useState(false);
  const [savedViewsOpen, setSavedViewsOpen] = useState(false);
  const [favoritesOpen, setFavoritesOpen] = useState(false);
  const [followsAvailable, setFollowsAvailable] = useState(false);
  const [followMailAvailable, setFollowMailAvailable] = useState(false);
  const [rows, setRows] = useState<Conversation[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [selected, setSelected] = useState('');
  const [detail, setDetail] = useState<Conversation | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [before, setBefore] = useState<number | null>(null);
  const [assignees, setAssignees] = useState<Assignee[]>([]);
  const [assignee, setAssignee] = useState('');
  const [draft, setDraft] = useState('');
  const [retry, setRetry] = useState<Submission | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [blocked, setBlocked] = useState(false);
  const [unread, setUnread] = useState(false), [needsReply, setNeedsReply] = useState(false), [labelId, setLabelId] = useState('');
  const [catalogFilterLabel, setCatalogFilterLabel] = useState<Label | null>(null);
  const [toolsOpen, setToolsOpen] = useState(false), [toolsTab, setToolsTab] = useState<'search' | 'labels' | 'replies'>('search');
  const [toolsActivated, setToolsActivated] = useState(false), [notesActivated, setNotesActivated] = useState(false), [labelsActivated, setLabelsActivated] = useState(false);
  const [notesOpen, setNotesOpen] = useState(false), [labelsOpen, setLabelsOpen] = useState(false), [focusNote, setFocusNote] = useState(''), [focusMention, setFocusMention] = useState('');
  const [snippet, setSnippet] = useState<{ text: string; conversation: string; source: 'saved_reply' | 'suggestion' } | null>(null);
  const [focusMessage, setFocusMessage] = useState('');
  const epoch = useRef(0);
  const threadEpoch = useRef(0);
  const listVersion = useRef(0);
  const detailVersion = useRef(0);
  const operationVersion = useRef(0);
  const controllers = useRef(new Set<AbortController>());
  const busyRef = useRef(false);
  const blockedRef = useRef(false);
  const mounted = useRef(true);
  const draftRef = useRef('');
  const retryRef = useRef<Submission | null>(null);
  const timelineRef = useRef<Message[]>([]);
  const beforeRef = useRef<number | null>(null);
  const timelineElement = useRef<HTMLDivElement>(null), seenFlight = useRef(false), seenBound = useRef(0);
  const mentionFlights = useRef(new Set<string>());
  const listFlight = useRef<{scope: Scope; promise: Promise<void>} | null>(null), threadFlight = useRef<{scope: Scope; promise: Promise<void>} | null>(null);
  const zone = timezone(userTimezone), date = formatter(lang, zone, locale);
  const capture = (thread = true): Scope => ({ context: epoch.current, thread: thread ? threadEpoch.current : null });
  const current = (scope: Scope) => mounted.current && scope.context === epoch.current && (scope.thread === null || scope.thread === threadEpoch.current);
  function assertCurrent(scope: Scope) { if (!current(scope)) throw new ContextChanged('context_changed'); }
  function setText(value: string) { draftRef.current = value; setDraft(value); }
  function saveRetry(value: Submission | null) { retryRef.current = value; setRetry(value); }
  function clearTimeline() { timelineRef.current = []; beforeRef.current = null; setMessages([]); setBefore(null); }
  function abortAll() { for (const controller of controllers.current) controller.abort(); controllers.current.clear(); }
  function purge(statusCode: number) {
    epoch.current += 1; threadEpoch.current += 1; operationVersion.current += 1;
    abortAll(); busyRef.current = false; blockedRef.current = true; setBlocked(true);
    setRows([]); setCursor(null); setSelected(''); setDetail(null); clearTimeline();
    setAssignees([]); setAssignee(''); setText(''); saveRetry(null); setBusy(false); setLoading(false); setNotice('');
    setToolsOpen(false); setNotesOpen(false); setLabelsOpen(false); setFocusNote(''); setFocusMention(''); setSnippet(null); seenBound.current = 0; seenFlight.current = false;
    setToolsActivated(false); setNotesActivated(false); setLabelsActivated(false);
    setCatalogFilterLabel(null);
    setFocusMessage('');
    mentionFlights.current.clear();
    setError(t('Доступ изменился. История и черновик очищены.', 'Access changed. History and draft were cleared.'));
    if (statusCode === 401) onSessionInvalid();
  }
  const feed = useInboxRealtime({ workspace, account, csrf, sessionId, blocked,
    onReady: () => hub.allowBootstrap(), onReload: flags => hub.request(flags), onMode: mode => hub.setMode(mode), onDenied: purge });
  async function api(path: string, scope: Scope, init: RequestInit = {}) {
    assertCurrent(scope);
    const controller = new AbortController(); controllers.current.add(controller);
    const deadline = window.setTimeout(() => controller.abort(), 15_000);
    try {
      let response: Response;
      try {
        response = await fetch(path, { ...init, credentials: 'same-origin', cache: 'no-store', signal: init.signal ? AbortSignal.any([controller.signal, init.signal]) : controller.signal,
          headers: { 'Content-Type': 'application/json', 'X-Workspace-ID': workspace, 'X-CSRF-Token': csrf, ...init.headers } });
      } catch { assertCurrent(scope); if (init.signal?.aborted && init.signal.reason === 'request_replaced') throw new ContextChanged('request_replaced'); throw new RequestFailure(0, 'response_unconfirmed'); }
      assertCurrent(scope);
      if ([401, 403, 404].includes(response.status)) { purge(response.status); throw new ContextChanged('access_changed'); }
      let data: Record<string, unknown>;
      try { data = response.status === 204 ? {} : await response.json(); }
      catch { assertCurrent(scope); if (init.signal?.aborted && init.signal.reason === 'request_replaced') throw new ContextChanged('request_replaced'); throw new RequestFailure(response.status, 'response_unconfirmed'); }
      assertCurrent(scope);
      if (!response.ok) {
        const code = (data.error as { code?: string } | undefined)?.code ?? 'request_failed';
        throw new RequestFailure(response.status, code, data);
      }
      return data;
    } finally { clearTimeout(deadline); controllers.current.delete(controller); }
  }
  const privateRequest = (path: string, init?: RequestInit) => { if (blockedRef.current || !mounted.current) throw new ContextChanged('access_changed'); return api(path, capture(), init); };
  const accountRequest = (path: string, init?: RequestInit) => api(path, capture(false), init);
  const teams = useRoutingTeams(account, accountRequest, teamsAvailable && Boolean(account) && !blocked);
  async function saveTeamAssignment(id: string, teamId: string | null, version: number) {
    if (id !== selected || blockedRef.current) throw new ContextChanged('context_changed');
    const scope = capture();
    try {
      const data = await api(`/v1/accounts/${account}/inbox-team-assignments/${id}`, scope, {
        method: 'PUT', body: JSON.stringify({ team_id: teamId, expected_version: version }),
      });
      const assignment = parseTeamAssignment(data);
      if (data.conversation_id !== id || !assignment.can_assign || assignment.version !== version + 1
        || (assignment.team?.id ?? null) !== teamId) throw new Unconfirmed();
      const update = (item: Conversation) => item.id === id && (item.team_assignment?.version ?? 0) <= assignment.version
        ? { ...item, team_assignment: assignment } : item;
      setDetail(old => old && update(old));
      setRows(old => old.map(update));
    } finally {
      if (current(scope)) hub.request(['list', 'thread'], 'metadata', 0);
    }
  }
  async function savePriority(id: string, value: Priority['value'], version: number) {
    if (id !== selected || blockedRef.current) throw new ContextChanged('context_changed');
    const scope = capture();
    try {
      const data = await api(`/v1/accounts/${account}/inbox-priorities/${id}`, scope, {
        method: 'PUT', body: JSON.stringify({ priority: value, expected_version: version }),
      });
      const priority = parsePriority(data);
      if (data.conversation_id !== id || priority.value !== value || priority.version !== version + 1
        || !priority.can_edit) throw new Unconfirmed();
      const update = (item: Conversation) => item.id === id && (item.priority?.version ?? 0) <= priority.version
        ? { ...item, priority } : item;
      setDetail(old => old && update(old));
      setRows(old => old.map(update));
    } finally {
      if (current(scope)) hub.request(['list', 'thread'], 'metadata', 0);
    }
  }
  async function saveSnooze(conversation: Conversation, until: string | null) {
    const { id, snooze, attention } = conversation;
    if (id !== selected || blockedRef.current || !snooze || !attention) throw new ContextChanged('context_changed');
    const scope = capture();
    try {
      const data = await api(`/v1/accounts/${account}/inbox-snoozes/${id}`, scope, {
        method: 'PUT', body: JSON.stringify({ until, expected_version: snooze.version,
          expected_inbound_sequence: attention.last_inbound_live_sequence }),
      });
      const next = parseSnooze(data);
      if (data.conversation_id !== id || next.version !== snooze.version + 1 || !next.can_edit
        || (next.until === null ? until !== null : until === null || Date.parse(next.until) !== Date.parse(until))) {
        throw new Unconfirmed();
      }
      setDetail(old => old?.id === id && (old.snooze?.version ?? 0) <= next.version ? { ...old, snooze: next } : old);
      if (snoozed !== Boolean(next.until)) setRows(old => old.filter(item => item.id !== id));
    } finally {
      if (current(scope)) hub.request(['list', 'thread'], 'metadata', 0);
    }
  }
  async function saveContactLink(conversation: string, contact: string | null, version: number) {
    if (conversation !== selected || blockedRef.current) throw new ContextChanged('context_changed');
    const scope = capture();
    try {
      const data = await api(`/v1/accounts/${account}/inbox-contact-links/${conversation}`, scope, {
        method: 'PUT', body: JSON.stringify({ contact_id: contact, expected_version: version }),
      });
      if (data.conversation_id !== conversation || data.contact_id !== contact
        || data.version !== version + 1) throw new Unconfirmed();
    } finally {
      if (current(scope)) hub.request(['list', 'thread'], 'metadata', 0);
    }
  }
  function openPrivateThread(id: string, noteId?: string, mentionId?: string, messageId?: string) { if (!uuid(id) || blockedRef.current) return; setSelected(id); setFocusNote(noteId ?? ''); setFocusMention(mentionId ?? ''); setFocusMessage(messageId ?? ''); setNotesOpen(Boolean(noteId)); setNotesActivated(Boolean(noteId)); setLabelsActivated(false); }
  function filterByCatalogLabel(value: Label) { if (blockedRef.current || !mounted.current || value.account_id !== account) return; setCatalogFilterLabel(value); setLabelId(value.id); setQueue('all'); setStatus(''); setUnread(false); setNeedsReply(false); setSnoozed(false); setTeamId(''); setSlaOverdue(false); }
  function insertReply(value: string, source: 'saved_reply' | 'suggestion' = 'saved_reply') {
    if (!detail || detail.id !== selected || !allowed('reply') || busyRef.current || retryRef.current?.kind === 'control') {
      setError(t('Откройте диалог с правом ответа.', 'Open a conversation with permission to reply.'));
      return;
    }
    if (plain(value, 4000, 16000)) setSnippet({ text: value, conversation: detail.id, source });
  }
  const allowed = (action: string) => Boolean(detail?.allowed_actions.includes(action) && (action === 'set_labels' || detail.control_version < Number.MAX_SAFE_INTEGER));
  async function loadList(scope: Scope, append = false, background = false, freshAfterJoin = false): Promise<void> {
    const pending = listFlight.current;
    if (pending && pending.scope.context === scope.context) { await pending.promise; assertCurrent(scope); if (!append && !freshAfterJoin) return; }
    const promise = readList(scope, append, background); const flight = { scope, promise }; listFlight.current = flight;
    try { await promise; } finally { if (listFlight.current === flight) listFlight.current = null; }
  }
  async function readList(scope: Scope, append = false, background = false) {
    if (!account) return;
    const version = ++listVersion.current;
    const query = new URLSearchParams({ account_id: account, queue, limit: '30' });
    if (status) query.set('status', status);
    if (sort === 'oldest') query.set('sort', sort);
    if (snoozed) query.set('snoozed', 'true');
    if (slaOverdue) query.set('sla_overdue', 'true');
    if (teamId) query.set('team_id', teamId);
    if (unread) query.set('unread', 'true'); if (needsReply) query.set('needs_reply', 'true'); if (labelId) query.set('label_id', labelId);
    if (append && cursor) query.set('cursor', cursor);
    const data = await api(`/v1/conversations?${query}`, scope, background ? { headers: { 'X-MP-Background': '1' } } : {});
    assertCurrent(scope); if (version !== listVersion.current) return;
    if (!Array.isArray(data.items) || data.items.length > 100) throw new Unconfirmed(); const items = data.items.map(item => conversationView(item, account));
    if (data.teams_available !== undefined && typeof data.teams_available !== 'boolean') throw new Unconfirmed();
    setTeamsAvailable(data.teams_available === true);
    setFirstReplyAvailable(data.first_reply_sla_available === true);
    setEscalationAvailable(data.first_reply_escalation_available === true);
    setRoutingRulesAvailable(data.routing_rules_available === true);
    setAutoReplyAvailable(data.auto_reply_available === true);
    setFollowsAvailable(data.follows_available === true);
    setFollowMailAvailable(data.follow_mail_available === true);
    setRows(old => append ? [...new Map([...old, ...items].map(item => [item.id, item])).values()] : items);
    setCursor(typeof data.next_cursor === 'string' ? data.next_cursor : null);
  }
  async function loadThread(scope: Scope, older = false, background = false, freshAfterJoin = false): Promise<void> {
    const pending = threadFlight.current;
    if (pending && pending.scope.context === scope.context && pending.scope.thread === scope.thread) { await pending.promise; assertCurrent(scope); if (!older && !freshAfterJoin) return; }
    const promise = readThread(scope, older, background); const flight = { scope, promise }; threadFlight.current = flight;
    try { await promise; } finally { if (threadFlight.current === flight) threadFlight.current = null; }
  }
  async function readThread(scope: Scope, older = false, background = false) {
    if (!selected) return;
    const version = ++detailVersion.current;
    const query = new URLSearchParams({ limit: '50' });
    if (older && beforeRef.current !== null) query.set('before_sequence', String(beforeRef.current));
    const result = await Promise.all([
      api(`/v1/conversations/${encodeURIComponent(selected)}`, scope, background ? { headers: { 'X-MP-Background': '1' } } : {}),
      api(`/v1/conversations/${encodeURIComponent(selected)}/messages?${query}`, scope, background ? { headers: { 'X-MP-Background': '1' } } : {}),
      focusMessage ? api(`/v1/messages/${focusMessage}`, scope, background ? { headers: { 'X-MP-Background': '1' } } : {}) : Promise.resolve(null),
    ]);
    assertCurrent(scope); if (version !== detailVersion.current) return;
    const next = conversationView(result[0], account);
    if (next.id !== selected || next.account_id !== account) throw new RequestFailure(0, 'invalid_thread_scope');
    setDetail(next);
    if (!Array.isArray(result[1].items) || result[1].items.length > 100 || (result[1].next_before_sequence !== null && !integer(result[1].next_before_sequence, 1))) throw new Unconfirmed(); const items = result[1].items.map(messageView);
    if (focusMessage) { const focused = result[2]; if (!record(focused) || focused.message_id !== focusMessage || focused.account_id !== account || focused.conversation_id !== selected) throw new Unconfirmed(); if (!items.some(item => (item.message_id ?? item.id) === focusMessage)) items.push(messageView(focused)); }
    const hadTimeline = timelineRef.current.length > 0;
    const merged = [...new Map([...timelineRef.current, ...items].map(item => [item.conversation_sequence, item])).values()].sort((a, b) => a.conversation_sequence - b.conversation_sequence);
    timelineRef.current = merged; setMessages(merged);
    // Polling upserts the current page without erasing explicitly loaded history.
    if (older || !hadTimeline) {
      beforeRef.current = typeof result[1].next_before_sequence === 'number' ? result[1].next_before_sequence : null;
      setBefore(beforeRef.current);
    }
    if (next.allowed_actions.includes('assign')) {
      const data = await api(`/v1/accounts/${encodeURIComponent(account)}/inbox-assignees`, scope, background ? { headers: { 'X-MP-Background': '1' } } : {});
      assertCurrent(scope); if (version !== detailVersion.current) return;
      const choices = data.items as Assignee[]; setAssignees(choices);
      setAssignee(old => choices.some(item => item.membership_id === old) ? old : '');
    } else { setAssignees([]); setAssignee(''); }
  }
  async function refresh(showLoading = false) {
    if (!account || blockedRef.current || busyRef.current) return;
    if (!hub.ready()) { feed.restart(); return; }
    const scope = capture(false), threadScope = capture();
    if (showLoading) setLoading(true);
    try { await Promise.all([loadList(scope), selected ? loadThread(threadScope) : Promise.resolve()]); }
    catch (cause) { if (current(scope) && !(cause instanceof ContextChanged)) setError((cause as Error).message); }
    finally { if (current(scope) && showLoading) setLoading(false); }
  }
  useEffect(() => {
    mounted.current = true; epoch.current += 1; threadEpoch.current += 1; abortAll();
    blockedRef.current = false; busyRef.current = false; setBlocked(false); setBusy(false); setError(''); setNotice('');
    setRows([]); setCursor(null); setSelected(''); setDetail(null); clearTimeline(); setAssignees([]); setAssignee(''); setText(''); saveRetry(null);
    setToolsOpen(false); setNotesOpen(false); setLabelsOpen(false); setFocusNote(''); setFocusMention(''); setSnippet(null); seenBound.current = 0; seenFlight.current = false;
    setToolsActivated(false); setNotesActivated(false); setLabelsActivated(false);
    setFocusMessage('');
    mentionFlights.current.clear();
    const scope = capture(false); setLoading(Boolean(account));
    if (account && hub.ready()) void loadList(scope).catch(cause => { if (current(scope) && !(cause instanceof ContextChanged)) setError((cause as Error).message); }).finally(() => { if (current(scope)) setLoading(false); });
    return () => {
      mounted.current = false; epoch.current += 1; threadEpoch.current += 1; abortAll();
      draftRef.current = ''; retryRef.current = null; timelineRef.current = []; beforeRef.current = null;
    };
  }, [workspace, account, csrf, sessionId, queue, status, unread, needsReply, labelId, sort, snoozed, teamId, slaOverdue]);
  useEffect(() => {
    threadEpoch.current += 1; detailVersion.current += 1; operationVersion.current += 1;
    busyRef.current = false; setBusy(false); setDetail(null); clearTimeline(); setAssignees([]); setAssignee(''); setText(''); saveRetry(null); if (!blockedRef.current) setError(''); setNotice('');
    setLabelsOpen(false); setSnippet(null); seenBound.current = 0; seenFlight.current = false;
    if (!selected || blockedRef.current) return;
    const scope = capture(); setLoading(true);
    void loadThread(scope).catch(cause => { if (current(scope) && !(cause instanceof ContextChanged)) setError((cause as Error).message); }).finally(() => { if (current(scope)) setLoading(false); });
    return () => { threadEpoch.current += 1; };
  }, [selected]);
  useEffect(() => { if (!selected || !focusMessage || blockedRef.current) return; const scope = capture(); void loadThread(scope).catch(cause => { if (current(scope) && !(cause instanceof ContextChanged)) setError((cause as Error).message); }); }, [focusMessage]);
  useEffect(() => {
    if (initialConversation) openPrivateThread(initialConversation);
  }, [initialConversation]);
  useEffect(() => { setCatalogFilterLabel(null); setLabelId(''); }, [workspace, account, csrf, sessionId]);
  useEffect(() => { if (focusMessage) timelineElement.current?.querySelector(`[data-message-id="${focusMessage}"]`)?.scrollIntoView({ block: 'nearest' }); }, [focusMessage, messages]);
  useInboxRefresh(['list','attention'], async cause => {
    if (blockedRef.current || busyRef.current) return false; const scope = capture(false);
    try { await loadList(scope, false, true, (cause === 'metadata' || cause === 'initial')); }
    catch (cause) { if (current(scope) && !(cause instanceof ContextChanged)) setError((cause as Error).message); }
    finally { if (current(scope)) setLoading(false); }
  }, Boolean(account) && !blocked, !busy);
  useInboxRefresh(['thread','attention'], async cause => {
    if (blockedRef.current || busyRef.current) return false; const scope = capture();
    try { await loadThread(scope, false, true, (cause === 'metadata' || cause === 'initial')); }
    catch (cause) { if (current(scope) && !(cause instanceof ContextChanged)) setError((cause as Error).message); }
  }, Boolean(selected) && !blocked, !busy);
  const activeReplyClock = detail?.first_reply_sla;
  useEffect(() => {
    if (blocked || !account) return;
    const remaining = Math.min(firstReplyRefreshDelay(activeReplyClock),
      ...rows.map(item => firstReplyRefreshDelay(item.first_reply_sla)));
    if (remaining > 2_147_483_000) return;
    // Let PostgreSQL decide whether the deadline has passed. Base the delay
    // on two server timestamps so workstation clock skew cannot change it.
    const timer = window.setTimeout(() => hub.request(['list', 'thread'], 'metadata', 0), Math.max(remaining, 0) + 250);
    return () => window.clearTimeout(timer);
  }, [account, activeReplyClock, blocked, hub, rows]);
  const presence = useInboxPresence({ lang, workspace, conversation: selected, account, csrf, mode: feed.mode, leaseRevision: feed.leaseRevision, connection: feed.connection,
    request: privateRequest, onRestart: feed.restart, onDenied: purge, blocked });
  useEffect(() => {
    if (!detail?.attention || blocked || !selected || !timelineElement.current) return;
    const scope = capture(), visible = new Set<number>(); let stopped = false, timer: number | undefined;
    async function mark() {
      if (stopped || !current(scope) || document.visibilityState !== 'visible' || document.querySelector('dialog[open]') || seenFlight.current || blockedRef.current || !visible.size) return;
      const bound = Math.max(...visible), known = Math.max(seenBound.current, detail?.attention?.seen_inbound_sequence ?? 0);
      if (!integer(bound, 1) || bound <= known) return;
      seenBound.current = bound; seenFlight.current = true;
      let succeeded = false;
      try {
        const value = await api(`/v1/conversations/${selected}/seen`, scope, { method: 'POST', headers: { 'X-MP-Background':'1' }, body: JSON.stringify({ incoming_sequence: bound }) });
        if (value.conversation_id !== selected) throw new Unconfirmed(); const next = attention(value.attention); if (next.seen_inbound_sequence < bound) throw new Unconfirmed();
        if (!current(scope)) return;
        setDetail(old => old?.id === selected && (!old.attention || old.attention.last_inbound_live_sequence <= next.last_inbound_live_sequence) ? { ...old, attention: next } : old);
        setRows(old => old.map(item => item.id === selected && (!item.attention || item.attention.last_inbound_live_sequence <= next.last_inbound_live_sequence) ? { ...item, attention: next } : item));
        succeeded = true;
      } catch (cause) { if (current(scope) && !(cause instanceof ContextChanged)) { if (seenBound.current === bound) seenBound.current = detail?.attention?.seen_inbound_sequence ?? 0; setError((cause as Error).message); } }
      finally { if (current(scope)) { seenFlight.current = false; if (!stopped && succeeded) timer = window.setTimeout(() => void mark(), 200); } }
    }
    const observer = new IntersectionObserver(entries => { for (const entry of entries) { const sequence = Number((entry.target as HTMLElement).dataset.incomingSequence); if (entry.isIntersecting && entry.intersectionRatio > 0) visible.add(sequence); else visible.delete(sequence); } void mark(); }, { threshold: [0, 0.1] });
    for (const node of timelineElement.current.querySelectorAll('[data-incoming-sequence]')) observer.observe(node);
    const visibility = () => { if (document.visibilityState === 'visible') void mark(); }; document.addEventListener('visibilitychange', visibility); document.addEventListener('close', visibility, true);
    return () => { stopped = true; if (timer !== undefined) clearTimeout(timer); observer.disconnect(); document.removeEventListener('visibilitychange', visibility); document.removeEventListener('close', visibility, true); };
  }, [selected, messages, Boolean(detail?.attention), blocked]);
  async function markMention(id: string, background=false) {
    if (!uuid(id) || mentionFlights.current.has(id) || blockedRef.current) return; mentionFlights.current.add(id);
    const scope = capture(); try { const value = await api(`/v1/inbox-mentions/${id}/seen`, scope, { method: 'POST', ...(background?{headers:{'X-MP-Background':'1'}}:{}), body: '{}' }); if (value.id !== id || !utcDate(value.seen_at)) throw new Unconfirmed(); if (current(scope)) { setFocusMention(''); hub.request(['mentions'], 'metadata', 0); } }
    catch (cause) { if (current(scope) && !(cause instanceof ContextChanged)) setError((cause as Error).message); }
    finally { if (current(scope)) mentionFlights.current.delete(id); }
  }
  async function submit(submission: Submission) {
    if (busyRef.current || !detail) return;
    const scope = capture(), operation = ++operationVersion.current;
    const active = () => current(scope) && operation === operationVersion.current;
    busyRef.current = true; setBusy(true); setError(''); setNotice(''); saveRetry(submission);
    try {
      const data = await api(submission.path, scope, { method: submission.method, headers: { 'Idempotency-Key': submission.id }, body: JSON.stringify(submission.body) });
      if (!active()) return;
      saveRetry(null);
      if (submission.kind === 'reply') {
        if (draftRef.current === (submission.body as { text: string }).text) setText('');
        setNotice(`reply:${String(data.message_id ?? '')}`);
      } else setNotice('control_saved');
      await Promise.all([loadThread(scope), loadList({ ...scope, thread: null })]);
    } catch (cause) {
      if (!active() || cause instanceof ContextChanged) return;
      if (cause instanceof RequestFailure && cause.status === 409) {
        saveRetry(null); setText(''); setError(t('Диалог изменился. Проверьте назначение и выполните действие заново.', 'The conversation changed. Check the assignment and act again.') + ` (${cause.code})`);
        try { await loadThread(scope); } catch (refreshCause) { if (active() && !(refreshCause instanceof ContextChanged)) setError((refreshCause as Error).message); }
      } else {
        if (!(cause instanceof RequestFailure) || (cause.status > 0 && cause.status < 500)) saveRetry(null);
        setError((cause as Error).message);
      }
    } finally { if (active()) { busyRef.current = false; setBusy(false); } }
  }
  function reply() {
    if (!detail || !allowed('reply') || !draft.trim() || retryRef.current?.kind === 'control') return;
    const body = { text: draft, expected_control_version: detail.control_version };
    const last = retryRef.current;
    const submission = last?.kind === 'reply' && last.path === `/v1/conversations/${detail.id}/messages` && (last.body as { text: string }).text === draft ? last : {
      id: crypto.randomUUID(), path: `/v1/conversations/${detail.id}/messages`, method: 'POST', body, kind: 'reply' as const,
    };
    void submit(submission);
  }
  function control(action: string, extra = {}) {
    if (!detail || !allowed(action) || retryRef.current) return;
    const statusAction = action === 'resolve' || action === 'reopen';
    const body = { expected_control_version: detail.control_version, ...(statusAction ? { status: action === 'resolve' ? 'resolved' : 'open' } : {}), ...extra };
    const path = `/v1/conversations/${detail.id}/${statusAction ? 'status' : action === 'resume_automation' ? 'resume-automation' : action}`;
    const submission = {
      id: crypto.randomUUID(), path, method: statusAction ? 'PATCH' : 'POST', body, kind: 'control' as const,
    };
    void submit(submission);
  }
  function retryAccess() { blockedRef.current = false; setBlocked(false); setError(''); setLoading(true); feed.restart(); }
  function applySavedView(filters: ViewFilters) {
    setCatalogFilterLabel(null);
    setQueue(filters.queue);
    setStatus(filters.status);
    setSort(filters.sort);
    setUnread(filters.unread);
    setNeedsReply(filters.needsReply);
    setLabelId(filters.labelId);
    setSnoozed(filters.snoozed);
    setTeamId(filters.teamId);
    setSlaOverdue(filters.slaOverdue);
  }
  const filterLabels = [...new Map([...rows.flatMap(item => item.labels?.items ?? []), ...(detail?.labels?.items ?? []), ...(catalogFilterLabel?.account_id === account ? [catalogFilterLabel] : [])].map(item => [item.id, item])).values()];
  return <section className="inbox" aria-label={t('Общий inbox', 'Shared inbox')}>
    <div className="intro inbox-intro"><h1>{t('Диалоги команды', 'Team conversations')}</h1><button className="secondary" disabled={busy || (loading && !blocked) || !account} onClick={() => void (blocked ? retryAccess() : refresh(true))}>{t('Обновить inbox', 'Refresh inbox')}</button></div>
    <div className="inbox-quick-queues" role="group" aria-label={t('Быстрые очереди', 'Quick queues')}>
      {quickQueues.filter(view => view.id !== 'overdue' || firstReplyAvailable).map(view => (
        <button key={view.id} type="button" className="secondary"
          aria-pressed={!unread && !labelId && !teamId && view.queue === queue && view.status === status
            && view.needsReply === needsReply && view.snoozed === snoozed && (view.id === 'overdue') === slaOverdue}
          disabled={!account || blocked || busy || Boolean(retry)}
          onClick={() => {
            setQueue(view.queue);
            setStatus(view.status);
            setNeedsReply(view.needsReply);
            setSnoozed(view.snoozed);
            setSlaOverdue(view.id === 'overdue');
            setUnread(false);
            setLabelId('');
            setTeamId('');
            setCatalogFilterLabel(null);
          }}>
          {t(view.ru, view.en)}
        </button>
      ))}
      <button className="secondary" type="button" disabled={!account || blocked} aria-expanded={savedViewsOpen}
        onClick={() => setSavedViewsOpen(value => !value)}>{t('Сохранённые представления', 'Saved views')}</button>
      <button className="secondary" type="button" disabled={!account || blocked} aria-expanded={favoritesOpen}
        onClick={() => setFavoritesOpen(value => !value)}>{t('Избранное', 'Favorites')}</button>
    </div>
    {account && !blocked && <InboxNotifications lang={lang} account={account} request={accountRequest}
      formatDate={date} onOpen={openPrivateThread} navigationDisabled={busy || Boolean(retry)} followsAvailable={followsAvailable}
      followMailAvailable={followMailAvailable} />}
    {favoritesOpen && account && !blocked && <InboxFavorites account={account} lang={lang}
      selected={detail?.id ?? ''} request={privateRequest} onOpen={openPrivateThread}
      navigationDisabled={busy || Boolean(retry)} />}
    {savedViewsOpen && account && !blocked && <InboxSavedViews account={account} lang={lang}
      filters={{queue, status, sort, unread, needsReply, labelId, snoozed, teamId, slaOverdue}} request={privateRequest}
      onApply={applySavedView} applyDisabled={busy || Boolean(retry)} />}
    <div className="inbox-scope"><label>{t('Аккаунт inbox', 'Inbox account')}<select aria-label={t("Аккаунт inbox", "Inbox account")} value={account} onChange={event => onAccountChange(event.target.value)}><option value="" disabled>{t('Выберите аккаунт', 'Select account')}</option>{accounts.map(item => <option key={item.id} value={item.id}>{item.name ?? item.display_name ?? item.id}</option>)}</select></label><label>{t('Очередь', 'Queue')}<select aria-label={t("Очередь", "Queue")} value={queue} onChange={event => setQueue(event.target.value)}><option value="unassigned">{t('Без назначения', 'Unassigned')}</option><option value="mine">{t('Мои', 'Mine')}</option><option value="all">{t('Все доступные', 'All accessible')}</option></select></label><label>{t('Статус диалога', 'Conversation status')}<select aria-label={t("Статус диалога", "Conversation status")} value={status} onChange={event => setStatus(event.target.value)}><option value="open">{t('Открытые', 'Open')}</option><option value="resolved">{t('Решённые', 'Resolved')}</option><option value="">{t('Все статусы', 'All statuses')}</option></select></label>
      {teamsAvailable && !blocked && (
        <label>{t('Фильтр по команде', 'Team filter')}
          <select aria-label={t('Фильтр по команде', 'Team filter')} value={teamId} disabled={busy || Boolean(retry)}
            onChange={event => {
              setTeamId(event.target.value);
              if (event.target.value) setQueue('all');
            }}>
            <option value="">{t('Все команды', 'All teams')}</option>
            {teams.directory?.items.map(team => <option value={team.id} key={team.id}>
              {teamLabel(team, lang)}{team.mine ? ` · ${t('моя', 'mine')}` : ''}
            </option>)}
            {teamId && !teams.directory?.items.some(team => team.id === teamId) && <option value={teamId}>{teamId}</option>}
          </select>
        </label>
      )}
    </div>
    {teamsAvailable && !blocked && <div className="inbox-management-actions">
      <button className="secondary" type="button" aria-expanded={teamsOpen}
        onClick={() => setTeamsOpen(value => !value)}>{t('Команды маршрутизации', 'Routing teams')}</button>
      <button className="secondary" type="button" aria-expanded={autoRoutingOpen}
        onClick={() => setAutoRoutingOpen(value => !value)}>{t('Автоназначение', 'Automatic assignment')}</button>
      {routingRulesAvailable && <button className="secondary" type="button" aria-expanded={routingRulesOpen}
        onClick={() => setRoutingRulesOpen(value => !value)}>{t('Правила маршрутизации', 'Routing rules')}</button>}
      {autoReplyAvailable && <button className="secondary" type="button" aria-expanded={autoReplyOpen}
        onClick={() => setAutoReplyOpen(value => !value)}>{t('Автоответ', 'Automatic reply')}</button>}
      {canPublishWebChat && <button className="secondary" type="button" aria-expanded={webChatOpen}
        onClick={() => setWebChatOpen(value => !value)}>{t('Публикация веб-чата', 'Web chat publication')}</button>}
      {canPublishWebChat && <button className="secondary" type="button" aria-expanded={helpArticlesOpen}
        onClick={() => setHelpArticlesOpen(value => !value)}>{t('База знаний', 'Help center')}</button>}
      {canManageAccount && <button className="secondary" type="button" aria-expanded={contactSegmentsOpen}
        onClick={() => setContactSegmentsOpen(value => !value)}>{t('Сегменты клиентов', 'Contact segments')}</button>}
      {canManageAccount && <button className="secondary" type="button" aria-expanded={campaignsOpen}
        onClick={() => setCampaignsOpen(value => !value)}>{t('Кампании', 'Campaigns')}</button>}
      <button className="secondary" type="button" aria-expanded={calendarOpen}
        onClick={() => setCalendarOpen(value => !value)}>{t('Рабочий календарь', 'Working calendar')}</button>
    </div>}
    {teamsAvailable && teamsOpen && !blocked && <InboxTeamsPanel lang={lang} account={account} request={accountRequest} teams={teams} />}
    {teamsAvailable && autoRoutingOpen && !blocked && <InboxAutoRouting lang={lang} account={account}
      request={accountRequest} teams={teams.directory?.items ?? []} formatDate={date} />}
    {routingRulesAvailable && routingRulesOpen && !blocked && <InboxRoutingRules lang={lang} account={account}
      request={accountRequest} teams={teams.directory?.items ?? []} />}
    {autoReplyAvailable && autoReplyOpen && !blocked && <InboxAutoReply lang={lang} account={account} request={accountRequest} />}
    {canPublishWebChat && webChatOpen && !blocked && <InboxWebChat lang={lang} workspace={workspace}
      account={account} request={accountRequest} />}
    {canPublishWebChat && helpArticlesOpen && !blocked && <InboxHelpArticles lang={lang} workspace={workspace}
      account={account} request={accountRequest} />}
    {canManageAccount && contactSegmentsOpen && account && !blocked && <InboxContactSegments lang={lang}
      account={account} request={accountRequest} formatDate={date} />}
    {canManageAccount && campaignsOpen && account && !blocked && <InboxCampaigns lang={lang}
      account={account} request={accountRequest} formatDate={date} />}
    {teamsAvailable && calendarOpen && !blocked && <InboxCalendar lang={lang} account={account}
      request={accountRequest} firstReplyAvailable={firstReplyAvailable}
      escalationTeams={escalationAvailable ? teams.directory?.items ?? [] : undefined} />}
    <div className="inbox-refine">
      <div className="inbox-sort">
        <label>{t('Сортировка диалогов', 'Sort conversations')}
          <select aria-label={t('Сортировка диалогов', 'Sort conversations')} value={sort} disabled={!account || blocked || busy || Boolean(retry)}
            onChange={event => setSort(event.target.value === 'oldest' ? 'oldest' : 'newest')}>
            <option value="newest">{t('Сначала недавняя активность', 'Recent activity first')}</option>
            <option value="oldest">{t('Сначала давняя активность', 'Oldest activity first')}</option>
          </select>
        </label>
      </div>
      <div className="inbox-collaboration-bar"><label className="inbox-check"><input type="checkbox" checked={unread} onChange={event => setUnread(event.target.checked)} />{t('Непрочитанные в панели', 'Unread in panel')}</label><label className="inbox-check"><input type="checkbox" checked={needsReply} onChange={event => setNeedsReply(event.target.checked)} />{t('Требуют ответа', 'Need a reply')}</label><label>{t('Фильтр по метке', 'Label filter')}<select aria-label={t('Фильтр по метке','Label filter')} value={labelId} onChange={event => setLabelId(event.target.value)}><option value="">{t('Все метки', 'All labels')}</option>{filterLabels.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}{labelId && !filterLabels.some(item => item.id === labelId) && <option value={labelId}>{labelId}</option>}</select></label><button className="secondary" disabled={blocked || !account} aria-expanded={toolsOpen} onClick={() => {setToolsActivated(true);setToolsOpen(value => !value)}}>{t('Совместная работа', 'Collaboration')}</button></div>
    </div>
    <div className="inbox-session-status">
      <div className={`inbox-feed ${feed.mode}`} role="status" aria-label={t('Обновление inbox','Inbox updates')}><strong>{feed.mode==='connected'?t('Обновления подключены','Updates connected'):feed.mode==='degraded'?t('Поток недоступен: резервное обновление','Stream unavailable: fallback refresh'):feed.mode==='paused'?t('Обновления приостановлены','Updates paused'):feed.mode==='blocked'?t('Доступ изменился','Access changed'):t('Подключение обновлений…','Connecting updates…')}</strong><span>{feed.mode==='connected'?t('Изменения обновляются по сигналу; сроки хранения проверяются каждые 30 секунд.','Changes refresh on a signal; retention is checked every 30 seconds.'):feed.mode==='degraded'?t('Проверка каждые 5 секунд при видимой странице.','Checks every 5 seconds while this page is visible.'):t('Фоновые обновления не продлевают неактивную сессию.','Background updates do not extend an idle session.')}</span></div><p className="muted inbox-poll-note">{t('Отметка панели касается только видимого входящего; прочтение у провайдера и потребность в ответе учитываются отдельно.','Panel read marks only visible incoming; provider read and need for a reply are separate.')}</p>
      <p className="muted inbox-timezone">{t('Часовой пояс отображения', 'Display timezone')}: <strong>{zone}</strong>{!userTimezone || zone !== userTimezone ? ` · ${t('сохранённый пояс не получен; показан UTC', 'saved timezone unavailable; UTC displayed')}` : ''}. {t('Изменение часового пояса в профиле пока недоступно.', 'Profile timezone editing is not yet available.')}</p>
    </div>
    {toolsActivated && !blocked && <div hidden={!toolsOpen}><InboxTools key={selected} lang={lang} account={account} role={role} request={privateRequest} formatDate={date} onOpen={openPrivateThread} onInsert={insertReply} onFilterLabel={filterByCatalogLabel} initialTab={toolsTab} active={toolsOpen} /></div>}
    <div className="inbox-columns"><section className="panel inbox-list" aria-label={t('Список диалогов', 'Conversation list')}><div className="panel-title"><h2>{t('Диалоги', 'Conversations')}</h2><span className="count">{rows.length}</span></div>{rows.map(item => <button type="button" className={`inbox-conversation ${selected === item.id ? 'chosen' : ''}`} key={item.id} onClick={() => {setSelected(item.id);setFocusNote('');setFocusMention('');setFocusMessage('');setNotesOpen(false);setNotesActivated(false);setLabelsActivated(false)}} aria-pressed={selected === item.id}><strong>{item.email ? item.email.subject || t('Без темы', 'No subject') : `${item.destination.kind}:${item.destination.id}`}</strong>{item.email && <small>{item.email.sender}</small>}<span className="inbox-conversation-preview">{item.last_message?.content?.text ?? item.last_message?.text ?? '—'}</span><small>{item.status} · {item.control_mode} · {item.synthetic ? 'synthetic' : t('Провайдер', 'Provider')}{item.history_only ? ' · history_import' : ''}</small><small>{item.assignee_membership_id ? t('Назначен', 'Assigned') : t('Без назначения', 'Unassigned')} · {date(item.last_activity_at)}</small><code>{item.id}</code>{item.team_assignment?.team && <span className="inbox-team-badge">{teamLabel(item.team_assignment.team, lang)}</span>}{item.transfer_received && <span className="inbox-transfer-badge">{t('Передано из другого аккаунта', 'Transferred from another account')}</span>}{item.snooze?.until && <span className="inbox-snooze-until">{t('Отложен до', 'Snoozed until')} {date(item.snooze.until)}</span>}{item.first_reply_sla && <FirstReplyBadge value={item.first_reply_sla} lang={lang} formatDate={date} />}{item.priority && item.priority.value !== 'normal' && <PriorityBadge value={item.priority.value} lang={lang} />}{item.attention&&<div className="inbox-attention">{item.attention.unread&&<span>{t('Не прочитано в панели','Unread in panel')}</span>}{item.attention.needs_reply&&<span>{t('Требует ответа','Needs reply')}</span>}</div>}{item.labels&&<div className="inbox-label-badges">{item.labels.items.map(label=><span className={`inbox-label color-${label.color}`} key={label.id}>{label.name}{label.archived_at?` · ${t('архив','archived')}`:''}</span>)}</div>}</button>)}{!rows.length && <p className="inbox-empty">{loading ? t('Загрузка…', 'Loading…') : t('В этой очереди нет диалогов.', 'No conversations in this queue.')}</p>}{cursor && <button className="quiet inbox-more" disabled={loading || busy} onClick={() => { const scope = capture(false); setLoading(true); void loadList(scope, true).catch(cause => { if (current(scope) && !(cause instanceof ContextChanged)) setError((cause as Error).message); }).finally(() => { if (current(scope)) setLoading(false); }); }}>{t('Ещё диалоги', 'More conversations')}</button>}</section>
      <section className="panel inbox-thread" aria-label={t('Переписка диалога', 'Conversation thread')}>{detail ? <><div className="inbox-thread-heading"><h2>{detail.email ? detail.email.subject || t('Без темы', 'No subject') : `${detail.destination.kind}:${detail.destination.id}`}</h2><div className="inbox-thread-meta">{detail.email && <p>{detail.email.sender}</p>}<code>{detail.id}</code><p>{telegramTestAccount && t('Тестовый Telegram · ', 'Test Telegram · ')}{detail.email && t('Тестовый Email · ', 'Test Email · ')}{detail.status} · {detail.control_mode} · {t('Версия', 'Version')} {detail.control_version} · {detail.synthetic ? 'synthetic' : t('Провайдер', 'Provider')}</p><p>{t('Назначение', 'Assignment')}: <code>{detail.assignee_membership_id ?? '—'}</code></p></div>{detail.attention&&<div className="inbox-attention"><span className={detail.attention.unread?'':'inbox-attention-neutral'}>{detail.attention.unread?t('Не прочитано в панели','Unread in panel'):t('Прочитано в панели','Read in panel')}</span><span className={detail.attention.needs_reply?'':'inbox-attention-positive'}>{detail.attention.needs_reply?t('Требует ответа','Needs reply'):t('Ответ покрывает текущие входящие','Current incoming covered by a reply')}</span>{detail.status==='resolved'&&detail.attention.needs_reply&&<p>{t('Есть входящее без подтверждённого ответа. Решённый диалог не открывается автоматически.','An incoming message has no confirmed reply. Resolved conversations do not reopen automatically.')}</p>}</div>}<div className="inbox-controls">
        {detail.following !== undefined && <InboxFollowButton key={`follow:${detail.id}`} lang={lang} account={account}
        conversation={detail.id} following={detail.following} request={privateRequest} onChanged={(id, following) => {
          setDetail(old => old?.id === id ? { ...old, following } : old);
          hub.request(['attention'], 'metadata', 0);
        }} />}
        {allowed('claim') && <button className="secondary" disabled={busy || Boolean(retry)} onClick={() => control('claim')}>{t('Взять диалог', 'Claim conversation')}</button>}{allowed('release') && <button className="secondary" disabled={busy || Boolean(retry)} onClick={() => control('release')}>{t('Освободить диалог', 'Release conversation')}</button>}{allowed('takeover') && <button className="secondary" disabled={busy || Boolean(retry)} onClick={() => control('takeover')}>{t('Перейти к ручному ответу', 'Take over manually')}</button>}{allowed('resume_automation') && <button className="secondary" disabled={busy || Boolean(retry)} onClick={() => control('resume_automation')}>{t('Возобновить автоматику', 'Resume automation')}</button>}{allowed('resolve') && <button className="secondary" disabled={busy || Boolean(retry)} onClick={() => control('resolve')}>{t('Решить диалог', 'Resolve conversation')}</button>}{allowed('reopen') && <button className="secondary" disabled={busy || Boolean(retry)} onClick={() => control('reopen')}>{t('Открыть снова', 'Reopen conversation')}</button>}</div>{allowed('assign') && <div className="inbox-assignment"><label>{t('Назначить оператора', 'Assign operator')}<select aria-label={t("Назначить оператора", "Assign operator")} value={assignee} onChange={event => setAssignee(event.target.value)}><option value="">{t('Выберите оператора', 'Select operator')}</option>{assignees.map(item => <option key={item.membership_id} value={item.membership_id}>{item.email ?? item.membership_id}{item.role ? ` · ${item.role}` : ''}</option>)}</select></label><button className="secondary" disabled={busy || Boolean(retry) || !assignee} onClick={() => control('assign', { assignee_membership_id: assignee })}>{t('Назначить', 'Assign')}</button>{detail.assignee_membership_id && <button className="quiet" disabled={busy || Boolean(retry)} onClick={() => control('assign', { assignee_membership_id: null })}>{t('Снять назначение', 'Clear assignment')}</button>}</div>}{detail.control_mode === 'manual' && <p className="inbox-mode-note">{t('Автоматика приостановлена только в этом диалоге. Уже начатая отправка может завершиться.', 'Automation is paused only in this conversation. A send already started may finish.')}</p>}</div>
      <div className="inbox-thread-layout">
      <div className="inbox-thread-work">
      <div className="inbox-timeline" ref={timelineElement}>{before !== null && <button className="quiet inbox-more" disabled={loading || busy} onClick={() => { const scope = capture(); setLoading(true); void loadThread(scope, true).catch(cause => { if (current(scope) && !(cause instanceof ContextChanged)) setError((cause as Error).message); }).finally(() => { if (current(scope)) setLoading(false); }); }}>{t('Ранние сообщения', 'Earlier messages')}</button>}{messages.map(item => <article data-message-id={item.message_id??item.id} data-incoming-sequence={item.direction==='inbound'&&item.source!=='history_import'&&integer(item.conversation_sequence,1)?item.conversation_sequence:undefined} className={`inbox-message ${item.direction}`} key={item.message_id ?? item.id ?? item.conversation_sequence}><div className="inbox-message-meta"><span>{item.actor_origin === 'automation' ? t('Автоответ', 'Automatic reply') : `${item.direction === 'inbound' ? t('Входящее', 'Incoming') : t('Исходящее', 'Outgoing')} · ${item.actor_origin}`} · {item.source}</span><span>{date(item.created_at)}</span></div><p>{item.content?.text ?? item.text ?? '—'}</p><div className="inbox-message-evidence"><span className={`state ${item.status}`}>{item.status}</span><span>{item.synthetic ? 'synthetic' : t('Провайдер', 'Provider')}</span><code>{detail.email?.sender ?? `${item.destination.kind}:${item.destination.id}`}</code><code>#{item.conversation_sequence} · {item.message_id ?? item.id}</code>{item.observed_provider_chat_id != null && <span>{t('Наблюдаемый chat ID', 'Observed chat ID')}: <code>{item.observed_provider_chat_id}</code></span>}{item.provider_timestamp && <span>{t('Время провайдера', 'Provider time')}: {date(item.provider_timestamp)}</span>}</div></article>)}{!messages.length && <p className="inbox-empty">{t('Сообщений пока нет.', 'No messages yet.')}</p>}</div>
      <InboxPresence lang={lang} view={presence}/>
      {detail.id === selected && allowed('reply') && !blocked && <InboxReplySuggestions key={detail.id} lang={lang}
        conversation={detail.id} request={privateRequest} disabled={busy || retry?.kind === 'control'}
        onInsert={value => insertReply(value, 'suggestion')} />}
      <form className="inbox-compose" onSubmit={event => { event.preventDefault(); reply(); }}><label>{t('Ответ оператора', 'Operator reply')}<textarea aria-label={t('Ответ оператора','Operator reply')} rows={4} maxLength={4000} value={draft} disabled={!allowed('reply')} onBlur={()=>presence.typing('reply',false)} onChange={event => { presence.typing('reply',true); setText(event.target.value); if (retryRef.current?.kind === 'reply' && (retryRef.current.body as { text: string }).text !== event.target.value) saveRetry(null); }}/></label><button className="primary" disabled={busy || retry?.kind === 'control' || !allowed('reply') || !draft.trim()}>{t('Отправить ответ', 'Send reply')}</button>{!allowed('reply') && <p className="muted">{t('Право ответа определяется текущим назначением на сервере.', 'Reply permission follows the current server assignment.')}</p>}<button type="button" className="quiet" disabled={busy||retry?.kind==='control'} onClick={()=>{setToolsTab('replies');setToolsActivated(true);setToolsOpen(true)}}>{t('Выбрать сохранённый ответ','Choose saved reply')}</button></form><div className="inbox-thread-tools"><div className="inbox-private-actions"><button className="secondary" aria-expanded={notesOpen} onClick={()=>{setNotesActivated(true);setNotesOpen(value=>!value)}}>{t('Внутренние заметки','Internal notes')}</button><button className="secondary" aria-expanded={labelsOpen} onClick={()=>{setLabelsActivated(true);setLabelsOpen(value=>!value)}}>{t('Метки диалога','Conversation labels')}</button></div>{notesActivated&&!blocked&&<div hidden={!notesOpen}><InboxNotes key={`${selected}:${focusNote}`} lang={lang} account={account} conversation={selected} request={privateRequest} formatDate={date} active={notesOpen} onTyping={active=>presence.typing('note',active)} focusNote={focusNote} focusMention={focusMention} onFocusVisible={focusMention?background=>void markMention(focusMention,background):undefined}/></div>}{labelsActivated&&!blocked&&<div hidden={!labelsOpen}><InboxLabels key={selected} lang={lang} account={account} conversation={selected} active={labelsOpen} canSet={allowed('set_labels')} request={privateRequest}/></div>}</div>
      </div>
      <div className="inbox-thread-settings">
      {detail.media_uploads_available && <InboxMedia key={`media:${detail.id}`} lang={lang} account={account}
        conversation={detail.id} request={privateRequest} formatDate={date} />}
      {detail.priority && <InboxPriority key={`priority:${detail.id}`} lang={lang} priority={detail.priority}
        disabled={busy || blocked} onSave={(value, version) => savePriority(detail.id, value, version)} />}
      {detail.team_assignment && <InboxTeamAssignment key={`team:${detail.id}`} lang={lang}
        assignment={detail.team_assignment} teams={teams.directory?.items ?? []} disabled={busy || blocked || Boolean(retry)}
        onSave={(team, version) => saveTeamAssignment(detail.id, team, version)} />}
      {detail.snooze && detail.attention && <InboxSnooze
        key={`${detail.id}:${detail.snooze.version}:${detail.attention.last_inbound_live_sequence}`}
        snooze={detail.snooze} lang={lang} disabled={busy || blocked}
        formatDate={date} onSave={until => saveSnooze(detail, until)} />}
      {detail.first_reply_sla && <FirstReplyBadge value={detail.first_reply_sla} lang={lang} formatDate={date} detailed />}
      {detail.routing_rule && <RoutingRuleEvent value={detail.routing_rule} lang={lang} formatDate={date} />}
      {detail.merge && detail.attention && <InboxMerge key={`merge:${detail.id}`} lang={lang} account={account}
        conversation={detail.id} summary={detail.merge} version={detail.control_version}
        inboundSequence={detail.attention.last_inbound_live_sequence} request={privateRequest}
        formatDate={date} onOpen={openPrivateThread} disabled={busy || blocked || Boolean(retry)}
        onRefresh={() => hub.request(['list', 'thread'], 'metadata', 0)} />}
      {detail.transfer && detail.attention && <InboxTransfer key={`transfer:${detail.id}`} lang={lang} account={account}
        accounts={accounts} conversation={detail.id} summary={detail.transfer} version={detail.control_version}
        inboundSequence={detail.attention.last_inbound_live_sequence} request={privateRequest}
        onOpen={link => {
          if (!blockedRef.current && accounts.some(item => item.id === link.account_id)) onAccountChange(link.account_id, link.id);
        }} disabled={busy || blocked || Boolean(retry)}
        onRefresh={() => hub.request(['list', 'thread'], 'metadata', 0)} />}
      {detail.contact_link?.can_edit && <InboxContactLink key={`link:${detail.id}`} lang={lang} account={account}
        link={detail.contact_link} request={privateRequest} disabled={busy || blocked}
        onSave={(contact, version) => saveContactLink(detail.id, contact, version)} />}
      {detail.contact && <section className="inbox-contact" aria-labelledby="inbox-contact-title">
        <h3 id="inbox-contact-title">{t('Карточка контакта', 'Contact card')}</h3>
        {detail.contact_link?.contact_id && <p className="muted">
          {t('Этот чат связан с контактом вручную.', 'This chat was manually linked to the contact.')}
        </p>}
        <dl>
          <div><dt>{t('ID пользователя у провайдера', 'Provider user ID')}</dt><dd><code>{detail.contact.provider_user_id}</code></dd></div>
          <div><dt>{t('Источник идентификации', 'Identity evidence')}</dt><dd>{detail.contact.identity_evidence}</dd></div>
          {detail.contact.created_at && <div>
            <dt>{t('Контакт добавлен', 'Contact added')}</dt><dd>{date(detail.contact.created_at)}</dd>
          </div>}
        </dl>
        <InboxContactProfile key={detail.contact.id} lang={lang} account={account}
          contact={detail.contact.id} request={privateRequest} />
        {canManageAccount && <InboxContactConsent key={`consent:${detail.contact.id}`} lang={lang} account={account}
          contact={detail.contact.id} request={privateRequest} formatDate={date} />}
        <InboxContactHistory key={`${detail.id}:${detail.contact.id}`} lang={lang} account={account} contact={detail.contact.id}
          current={detail.id} request={privateRequest} formatDate={date} onOpen={openPrivateThread}
          disabled={busy || blocked || Boolean(retry)} />
      </section>}
      </div>
      </div>
      </> : <p className="inbox-empty">{selected && loading ? t('Загрузка диалога…', 'Loading conversation…') : t('Выберите диалог из списка.', 'Select a conversation from the list.')}</p>}</section></div>
    {retry && <div className="retry inbox-retry"><button className="secondary" disabled={busy || !detail} onClick={() => void submit(retry)}>{t('Повторить прежний запрос', 'Retry previous request')}</button><p>{t('Ответ не подтверждён. Повтор сохраняет текст, версию и ключ прежнего запроса.', 'Response unconfirmed. Retry keeps the original text, version and request key.')}</p></div>}
    {snippet && detail?.id === selected && snippet.conversation === selected && !blocked
      && <InboxReplyInsert lang={lang} text={snippet.text} source={snippet.source} draft={draft} onCancel={() => setSnippet(null)}
        onChoose={value => { if (allowed('reply') && !busyRef.current && retryRef.current?.kind !== 'control') {
          setText(value); if (retryRef.current?.kind === 'reply') saveRetry(null);
        } setSnippet(null); }} />}
    {error && <div role="alert" className="feedback error">{error}</div>}{notice && <div role="status" className="feedback success">{notice.startsWith('reply:') ? t('Ответ сохранён и принят в очередь. ', 'Reply stored and queued. ') + notice.slice(6) : t('Состояние диалога сохранено.', 'Conversation state saved.')}</div>}
  </section>;
}
