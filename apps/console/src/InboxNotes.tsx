import { useEffect, useRef, useState } from 'react';
import InboxConfirm from './InboxConfirm';
import { useInboxRefresh } from './inboxRefresh';
import { type Command, type PrivateRequest, type Target, actions, date, integer, page, plain, record, target, text, uuid, Unconfirmed, usePrivatePanel, usePrivateCommand } from './inboxPrivate';

type Actor = { user_id: string; membership_id: string };
type Note = { id: string; account_id: string; conversation_id: string; note_sequence: number; version: number; text: string | null; redacted: boolean; content_expired: boolean; synthetic: boolean; created_at: string; updated_at: string; author: Actor; mentions: Actor[]; allowed_actions: string[] };
type Revision = { id: string; note_id: string; version: number; action: string; text: string | null; content_expired: boolean; redacted: boolean; occurred_at: string; actor: Actor; mentions: Actor[]; synthetic: boolean };
const actor = (value: unknown): value is Actor => record(value) && uuid(value.user_id) && uuid(value.membership_id);
function note(value: unknown, account: string, conversation: string): Note {
  if (!record(value) || !uuid(value.id) || value.account_id !== account || value.conversation_id !== conversation || !integer(value.note_sequence, 1) || !integer(value.version, 1) || typeof value.redacted !== 'boolean' || typeof value.content_expired !== 'boolean' || typeof value.synthetic !== 'boolean' || !date(value.created_at) || !date(value.updated_at) || !actor(value.author) || !Array.isArray(value.mentions) || value.mentions.length > 10 || !value.mentions.every(actor) || !actions(value.allowed_actions) || (value.text !== null && !text(value.text, 4000)) || ((value.redacted || value.content_expired) && value.text !== null) || (!value.redacted && !value.content_expired && !plain(String(value.text ?? ''), 4000, 16000))) throw new Unconfirmed();
  return value as unknown as Note;
}
function revision(value: unknown, id: string): Revision {
  if (!record(value) || !uuid(value.id) || value.note_id !== id || !integer(value.version, 1) || !['create', 'edit', 'redact'].includes(String(value.action)) || typeof value.content_expired !== 'boolean' || typeof value.redacted !== 'boolean' || typeof value.synthetic !== 'boolean' || !date(value.occurred_at) || !actor(value.actor) || !Array.isArray(value.mentions) || value.mentions.length > 10 || !value.mentions.every(actor) || (value.text !== null && !text(value.text, 4000)) || ((value.redacted || value.content_expired) && value.text !== null)) throw new Unconfirmed();
  return value as unknown as Revision;
}
function numericPage<T>(value: unknown, parse: (value: unknown) => T, cursorKey: string) {
  if (!record(value) || !Array.isArray(value.items) || value.items.length > 100 || (value[cursorKey] !== null && !integer(value[cursorKey], 1))) throw new Unconfirmed();
  return { items: value.items.map(parse), cursor: value[cursorKey] as number | null };
}
type Props = { lang: 'ru' | 'en'; account: string; conversation: string; request: PrivateRequest; formatDate: (value?: string | null) => string; focusNote?: string; focusMention?: string; onFocusVisible?: (background:boolean) => void; active?: boolean; onTyping?: (typing: boolean) => void };
export default function InboxNotes({ lang, account, conversation, request, formatDate, focusNote, focusMention, onFocusVisible, active = true, onTyping }: Props) {
  const t = (ru: string, en: string) => lang === 'ru' ? ru : en;
  const panel = usePrivatePanel(request);
  const [notes, setNotes] = useState<Note[]>([]), [before, setBefore] = useState<number | null>(null), [targets, setTargets] = useState<Target[]>([]), [targetCursor, setTargetCursor] = useState<string | null>(null);
  const [draft, setDraft] = useState(''), [mentions, setMentions] = useState<string[]>([]), [edit, setEdit] = useState<Note | null>(null), [editText, setEditText] = useState(''), [editMentions, setEditMentions] = useState<string[]>([]);
  const editorRef = useRef(edit); editorRef.current = edit;
  const [history, setHistory] = useState<{ note: Note; items: Revision[]; before: number | null } | null>(null), [redact, setRedact] = useState<Note | null>(null), [loading, setLoading] = useState(false), [valid, setValid] = useState(false);
  const historyState = useRef(history);historyState.current=history;
  const historyRef = useRef<Note | null>(null), historyCount = useRef(0), historyController = useRef<AbortController | null>(null), notesRef = useRef<Note[]>([]), beforeRef = useRef<number | null>(null), flight = useRef<Promise<void> | null>(null), readController = useRef<AbortController | null>(null), version = useRef(0), noteElements = useRef(new Map<string, HTMLElement>());
  const focusAcknowledged = useRef(new Set<string>()), focusLocated = useRef(''), focusCallback = useRef(onFocusVisible), historyVersion = useRef(0); focusCallback.current = onFocusVisible;
  function storeNotes(value: Note[]) { notesRef.current = value; setNotes(value); }
  function storeHistory(value: typeof history) { historyState.current=value;historyRef.current = value?.note ?? null; historyCount.current = value?.items.length ?? 0; setHistory(value); }
  function applySourcePrivacy(value:Note){
    if(editorRef.current?.id===value.id&&(value.redacted||value.content_expired||!value.allowed_actions.includes('edit'))){editorRef.current=null;setEdit(null);setEditText('');setEditMentions([]);}
    if(!value.redacted&&!value.content_expired)return;
    storeNotes(notesRef.current.map(item=>item.id===value.id?{...item,text:null,mentions:[],redacted:value.redacted||item.redacted,content_expired:value.content_expired||item.content_expired,allowed_actions:[]}:item));
    const previous=historyState.current;if(previous?.note.id===value.id)storeHistory({...previous,note:value,items:previous.items.map(item=>({...item,text:null,mentions:[],redacted:value.redacted||item.redacted,content_expired:value.content_expired||item.content_expired}))});
  }
  function invalidateHistoryReads() { historyVersion.current += 1; historyController.current?.abort('request_replaced'); historyController.current = null; }
  function closeHistory() { invalidateHistoryReads(); storeHistory(null); }
  async function readPages<T>(path: string, parse: (item: unknown) => T, sequence: (item: T) => number, cursorKey: string, beforeKey: string, count: number, before: number | null = null, signal?: AbortSignal, background = false) {
    const items: T[] = []; let cursor = before, previous = before ?? Number.POSITIVE_INFINITY;
    for (let index = 0; index < 5 && items.length < Math.min(500, count); index += 1) {
      const limit = Math.min(100, count - items.length), query = new URLSearchParams({ limit: String(limit) }); if (cursor !== null) query.set(beforeKey, String(cursor));
      const value = numericPage(await panel.api(`${path}?${query}`, { signal, ...(background ? { headers: { 'X-MP-Background': '1' } } : {}) }), parse, cursorKey);
      if (value.items.length > limit) throw new Unconfirmed();
      for (const item of value.items) { const next = sequence(item); if (next >= previous) throw new Unconfirmed(); previous = next; items.push(item); }
      if (value.cursor !== null && (value.items.length !== limit || value.cursor !== previous)) throw new Unconfirmed();
      cursor = value.cursor; if (cursor === null) break;
    }
    return { items, cursor };
  }
  const readNotes = (count: number, before: number | null, signal?: AbortSignal, background = false) => readPages(`/v1/conversations/${conversation}/notes`, item => note(item, account, conversation), item => item.note_sequence, 'next_before_note_sequence', 'before_note_sequence', count, before, signal, background);
  const readRevisions = (id: string, count: number, before: number | null = null, signal?: AbortSignal, background = false) => readPages(`/v1/inbox-notes/${id}/revisions`, item => revision(item, id), item => item.version, 'next_before_version', 'before_version', count, before, signal, background);
  function historyView(latest: Note, value: { items: Revision[]; cursor: number | null }) {
    if ((latest.redacted && value.items.some(item => item.text !== null || !item.redacted)) || value.items.some(item => item.version > latest.version)) throw new Unconfirmed();
    return { note: latest, items: value.items, before: value.cursor };
  }
  async function load(older = false, background = false, freshAfterJoin = false) {
    if (flight.current) { await flight.current; if (freshAfterJoin && panel.alive.current) await load(false, background); return; }
    const stamp = ++version.current, currentHistory = historyRef.current, currentEditor = editorRef.current, historyStamp = historyVersion.current, controller = new AbortController(), deadline = window.setTimeout(() => controller.abort(), 15_000); readController.current = controller; setLoading(true);
    const work = (async () => {
      try {
        const readInit = { signal: controller.signal, ...(background ? { headers: { 'X-MP-Background': '1' } } : {}) };
        const results = await Promise.all([readNotes(older ? 50 : Math.max(50, notesRef.current.length), older ? beforeRef.current : null, controller.signal, background), currentHistory ? panel.api(`/v1/inbox-notes/${currentHistory.id}`, readInit) : Promise.resolve(null), focusNote ? panel.api(`/v1/inbox-notes/${focusNote}`, readInit) : Promise.resolve(null), currentHistory ? readRevisions(currentHistory.id, Math.max(50, historyCount.current), null, controller.signal, background) : Promise.resolve(null), currentEditor ? panel.api(`/v1/inbox-notes/${currentEditor.id}`, readInit) : Promise.resolve(null)]);
        const value = results[0]; let focused: Note | null = null;
        if (focusNote) { focused = note(results[2], account, conversation); if (focused.id !== focusNote) throw new Unconfirmed(); }
        let refreshedHistory: typeof history = null; if (currentHistory && results[3]) { const latest = note(results[1], account, conversation); if (latest.id !== currentHistory.id) throw new Unconfirmed(); refreshedHistory = historyView(latest, results[3]); }
        if (!panel.alive.current || stamp !== version.current) return;
        let latestEditor:Note|null=null;
        if (currentEditor) { latestEditor = note(results[4],account,conversation); if(latestEditor.id!==currentEditor.id)throw new Unconfirmed(); if(editorRef.current?.id===latestEditor.id&&(latestEditor.redacted||latestEditor.content_expired||!latestEditor.allowed_actions.includes('edit'))){editorRef.current=null;setEdit(null);setEditText('');setEditMentions([]);} }
        let nextNotes = [...new Map([...(older ? notesRef.current : []), ...value.items].map(item => [item.id, item])).values()].sort((a, b) => a.note_sequence - b.note_sequence).slice(-500);
        if (focused) { const currentFocus = focused; nextNotes = nextNotes.filter(item => item.id !== currentFocus.id); if (nextNotes.length === 500) nextNotes.shift(); nextNotes.push(currentFocus); nextNotes.sort((a, b) => a.note_sequence - b.note_sequence); }
        // Detail reads may finish after the list snapshot. A known tombstone
        // must also mask that earlier row and its displayed historical bodies.
        const known=[latestEditor,focused,refreshedHistory?.note].filter((item):item is Note=>Boolean(item));
        for(const latest of known){nextNotes=nextNotes.map(item=>item.id===latest.id&&(latest.redacted||latest.version>item.version||(latest.version===item.version&&latest.content_expired))?latest:item);if(refreshedHistory?.note.id===latest.id&&(latest.redacted||latest.content_expired)){refreshedHistory={...refreshedHistory,note:latest,items:refreshedHistory.items.map(item=>({...item,text:null,mentions:[],redacted:latest.redacted||item.redacted,content_expired:latest.content_expired||item.content_expired}))};}}
        storeNotes(nextNotes); beforeRef.current = value.cursor; setBefore(value.cursor);
        if (refreshedHistory && historyStamp === historyVersion.current && historyRef.current?.id === currentHistory?.id) storeHistory(refreshedHistory);
        setValid(true); panel.setError('');
      } catch (cause) { if (stamp === version.current && panel.alive.current) { setValid(false); storeNotes([]); storeHistory(null); if(currentEditor&&editorRef.current?.id===currentEditor.id){editorRef.current=null;setEdit(null);setEditText('');setEditMentions([]);} panel.fail(cause); } }
      finally { clearTimeout(deadline); if (stamp === version.current && panel.alive.current) setLoading(false); }
    })(); flight.current = work; await work; if (flight.current === work) flight.current = null; if (readController.current === controller) readController.current = null;
  }
  async function loadTargets(cursor: string | null = null, background = false) {
    try { const query = new URLSearchParams({ limit: '100' }); if (cursor) query.set('cursor', cursor); const value = page(await panel.api(`/v1/accounts/${account}/inbox-mention-targets?${query}`, background ? { headers: { 'X-MP-Background': '1' } } : {}), target); setTargets(old => cursor ? [...new Map([...old, ...value.items].map(item => [item.membership_id, item])).values()].slice(-1000) : value.items); setTargetCursor(value.next_cursor); }
    catch (cause) { panel.fail(cause); setTargets([]); setTargetCursor(null); }
  }
  async function showHistory(value: Note, older = false) {
    invalidateHistoryReads(); const stamp = historyVersion.current, controller = new AbortController(), deadline = window.setTimeout(() => controller.abort(), 15_000); historyController.current = controller;
    try {
      const latest = note(await panel.api(`/v1/inbox-notes/${value.id}`, { signal: controller.signal }), account, conversation); if (latest.id !== value.id) throw new Unconfirmed();if(stamp!==historyVersion.current)return;applySourcePrivacy(latest);
      const revisions = await readRevisions(value.id, older ? Math.min(500, historyCount.current + 50) : 50, null, controller.signal), refreshed = historyView(latest, revisions);
      if (stamp !== historyVersion.current) return;
      storeHistory(refreshed); panel.setError('');
    } catch (cause) { if (stamp === historyVersion.current) { storeHistory(null); panel.fail(cause); } } finally { clearTimeout(deadline); if (historyController.current === controller) historyController.current = null; }
  }
  const command = usePrivateCommand(panel.api, panel.fail, async (submission: Command, result) => {
    if (!record(result) || !uuid(result.id) || result.account_id !== account || result.conversation_id !== conversation || !integer(result.version, 1) || typeof result.synthetic !== 'boolean' || result.version !== (submission.version ?? 0) + 1 || (submission.objectId && result.id !== submission.objectId)) throw new Unconfirmed();
    const value = note(await panel.api(`/v1/inbox-notes/${result.id}`), account, conversation); if (value.id !== result.id || value.version < result.version || value.synthetic !== result.synthetic) throw new Unconfirmed();
    version.current += 1; readController.current?.abort('request_replaced'); readController.current = null; flight.current = null; storeNotes([...new Map([...notesRef.current, value].map(item => [item.id, item])).values()].sort((a, b) => a.note_sequence - b.note_sequence).slice(-500)); setValid(true); setLoading(false);
    if (!submission.objectId) { setDraft(''); setMentions([]); } else { setEdit(null); setEditText(''); setEditMentions([]); }
    invalidateHistoryReads(); if (historyRef.current?.id === value.id) storeHistory(null); panel.clearError();
  }, () => { setEdit(null); setEditText(''); setEditMentions([]); setValid(false); void load(); });
  useEffect(() => {
    void load(); void loadTargets();
    return () => { version.current += 1; readController.current?.abort('request_replaced'); readController.current = null; flight.current = null; invalidateHistoryReads(); };
  }, []);
  useInboxRefresh(['notes', 'mentions'], async cause => { if (command.working) return false; await load(false, true, (cause === 'metadata' || cause === 'initial')); await loadTargets(null, true); }, active, !command.working);
  useEffect(() => {
    const node = focusNote ? noteElements.current.get(focusNote) : null; if (!node || !focusNote) return; const located = `${focusNote}:${focusMention ?? ''}`; if (focusLocated.current !== located) { focusLocated.current = located; node.scrollIntoView({ block: 'nearest' }); }
    if (!focusMention || focusAcknowledged.current.has(focusMention)) return;
    let shown = false, stopped = false; const acknowledge = () => { if (!stopped && shown && !focusAcknowledged.current.has(focusMention) && document.visibilityState === 'visible' && !document.querySelector('dialog[open]')) { focusAcknowledged.current.add(focusMention); focusCallback.current?.(true); } };
    const observer = new IntersectionObserver(entries => { shown = entries.some(item => item.isIntersecting && item.intersectionRatio > 0); acknowledge(); }, { threshold: [0, 0.1] }); observer.observe(node); document.addEventListener('visibilitychange', acknowledge); document.addEventListener('close', acknowledge, true); return () => { stopped = true; observer.disconnect(); document.removeEventListener('visibilitychange', acknowledge); document.removeEventListener('close', acknowledge, true); };
  }, [focusNote, focusMention, notes]);
  const disabled = command.working || Boolean(command.pending) || !valid;
  function submit() { if (disabled) return; const editing = edit, value = editing ? editText : draft, selectedMentions = editing ? editMentions : mentions; if (!plain(value, 4000, 16000) || selectedMentions.length > 10) return; panel.clearError();
    void command.run({ path: editing ? `/v1/inbox-notes/${editing.id}` : `/v1/conversations/${conversation}/notes`, method: editing ? 'PATCH' : 'POST', key: crypto.randomUUID(), body: { ...(editing ? { expected_version: editing.version } : {}), text: value, mention_membership_ids: selectedMentions }, ...(editing ? { objectId: editing.id, version: editing.version } : {}) }); }
  function startEdit(value: Note) { if (disabled || value.version >= Number.MAX_SAFE_INTEGER) return; panel.clearError(); setEdit(value); setEditText(value.text ?? ''); setEditMentions(value.mentions.map(item => item.membership_id)); }
  const selection = edit ? editMentions : mentions;
  return <section className="inbox-private-panel inbox-notes" aria-label={t('Внутренние заметки', 'Internal notes')}><div className="inbox-private-heading"><h3>{t('Внутренние заметки', 'Internal notes')}</h3><button className="quiet" disabled={loading || command.working} onClick={() => void load()}>{t('Обновить заметки', 'Refresh notes')}</button></div><p className="muted">{t('Видны команде с доступом к аккаунту. Не отправляются клиенту и не меняют статус ответа.', 'Visible to team members with account access. Never sent to the customer and never counted as a reply.')}</p>
    {before !== null && notes.length < 500 && <button className="quiet" disabled={loading || command.working} onClick={() => void load(true)}>{t('Ранние заметки', 'Earlier notes')}</button>}<div className="inbox-note-list">{notes.map(item => <article key={item.id} ref={node => { if (node) noteElements.current.set(item.id, node); else noteElements.current.delete(item.id); }} className={focusNote === item.id ? 'inbox-note focused' : 'inbox-note'}><div className="inbox-private-heading"><strong>{t('Внутренняя заметка', 'Internal note')} #{item.note_sequence}</strong><small>{t('Версия', 'Version')} {item.version} · {item.synthetic ? 'synthetic' : t('Данные аккаунта', 'Account data')}</small></div><p className="inbox-plain">{item.text ?? (item.redacted ? t('Текст скрыт. История доступна только как метаданные.', 'Text redacted. History contains metadata only.') : t('Срок хранения текста истёк.', 'Text retention expired.'))}</p><small>{formatDate(item.updated_at)} · {t('Автор', 'Author')}: <code>{item.author.membership_id}</code></small><code>{item.id}</code>{item.mentions.length > 0 && <p className="inbox-note-mentions">{t('Упоминания', 'Mentions')}: {item.mentions.map(member => <code key={member.membership_id}>{member.membership_id}</code>)}</p>}<div className="inbox-private-actions"><button className="quiet" disabled={command.working} onClick={() => void showHistory(item)}>{t('История заметки', 'Note history')}</button>{item.allowed_actions.includes('edit') && <button className="quiet" disabled={disabled || item.version >= Number.MAX_SAFE_INTEGER} onClick={() => startEdit(item)}>{t('Редактировать заметку', 'Edit note')}</button>}{item.allowed_actions.includes('redact') && <button className="quiet" disabled={disabled || item.version >= Number.MAX_SAFE_INTEGER} onClick={() => setRedact(item)}>{t('Скрыть текст заметки', 'Redact note text')}</button>}</div></article>)}</div>
    {!notes.length && <p className="muted">{loading ? t('Загрузка…', 'Loading…') : t('Внутренних заметок нет.', 'No internal notes.')}</p>}
    {focusNote && onFocusVisible && <button className="quiet" disabled={loading} onClick={()=>onFocusVisible?.(false)}>{t('Отметить упоминание просмотренным', 'Mark mention seen')}</button>}
    <form className="inbox-note-compose" onSubmit={event => { event.preventDefault(); submit(); }}><h4>{edit ? t('Редактирование внутренней заметки', 'Edit internal note') : t('Новая внутренняя заметка', 'New internal note')}</h4><label>{edit ? t('Текст редактируемой заметки', 'Edited note text') : t('Текст внутренней заметки', 'Internal note text')}<textarea aria-label={edit?t('Текст редактируемой заметки','Edited note text'):t('Текст внутренней заметки','Internal note text')} rows={4} maxLength={4000} value={edit ? editText : draft} disabled={disabled} onBlur={() => onTyping?.(false)} onChange={event => { edit ? setEditText(event.target.value) : setDraft(event.target.value); onTyping?.(true); }} /></label><label>{t('Упомянуть сотрудника', 'Mention team member')}<select aria-label={t('Упомянуть сотрудника','Mention team member')} multiple size={Math.min(4, Math.max(2, targets.length))} value={selection} disabled={disabled} onChange={event => { const selected = Array.from(event.target.selectedOptions).map(item => item.value); if (selected.length <= 10) edit ? setEditMentions(selected) : setMentions(selected); }}>{targets.map(item => <option key={item.membership_id} value={item.membership_id}>{item.display_label} · {item.role}</option>)}</select></label><p className="muted">{t('До 10 сотрудников. Текст с @ сам по себе не создаёт упоминание.', 'At most 10 members. Typing @ alone does not create a mention.')}</p>{targetCursor && targets.length < 1000 && <button type="button" className="quiet" disabled={command.working} onClick={() => void loadTargets(targetCursor)}>{t('Ещё сотрудники для упоминания', 'More mention targets')}</button>}<div className="inbox-private-actions"><button className="primary" disabled={disabled || !plain(edit ? editText : draft, 4000, 16000)}>{edit ? t('Сохранить заметку', 'Save note') : t('Добавить заметку', 'Add note')}</button>{edit && <button type="button" className="quiet" disabled={command.working || Boolean(command.pending)} onClick={() => { setEdit(null); setEditText(''); setEditMentions([]); }}>{t('Отменить редактирование заметки', 'Cancel note editing')}</button>}</div></form>
    {command.pending && <div className="retry"><p>{t('Ответ не подтверждён. Повтор сохранит прежний текст, mentions, версию и ключ.', 'Response unconfirmed. Retry preserves the original text, mentions, version and key.')}</p><button className="secondary" disabled={command.working} onClick={command.retry}>{t('Повторить действие заметки', 'Retry note action')}</button></div>}{panel.error && <div role="alert" className="feedback error">{panel.error}</div>}
    {history && <section className="inbox-note-history" aria-label={t('История внутренней заметки', 'Internal note history')}><h4>{t('История внутренней заметки', 'Internal note history')}</h4><code>{history.note.id}</code>{history.items.map(item => <article key={item.version}><strong>{t('Версия', 'Version')} {item.version} · {item.action}</strong><p className="inbox-plain">{item.text ?? (item.redacted ? t('Текст скрыт.', 'Text redacted.') : t('Текст недоступен по retention.', 'Text unavailable under retention.'))}</p><small>{formatDate(item.occurred_at)} · <code>{item.actor.membership_id}</code></small></article>)}{history.before && history.items.length < 500 && <button className="quiet" onClick={() => void showHistory(history.note, true)}>{t('Ранние версии заметки', 'Earlier note revisions')}</button>}<button className="quiet" onClick={closeHistory}>{t('Закрыть историю', 'Close history')}</button></section>}
    {redact && <InboxConfirm lang={lang} title={t('Скрытие текста заметки', 'Redact note text')} onCancel={() => setRedact(null)} onConfirm={() => { const value = redact; setRedact(null); panel.clearError(); void command.run({ path: `/v1/inbox-notes/${value.id}/redact`, method: 'POST', key: crypto.randomUUID(), body: { expected_version: value.version }, objectId: value.id, version: value.version }); }}><p>{t('Текст исчезнет из заметок, поиска, упоминаний и обычного просмотра всех версий. Метаданные и резервные копии сохраняются согласно retention; это не немедленное физическое удаление.', 'Text disappears from notes, search, mentions and ordinary history reads. Metadata and backups remain under retention; this is not immediate physical erasure.')}</p><code>{redact.id}</code></InboxConfirm>}
  </section>;
}
