import { useEffect, useRef, useState } from 'react';

export type PrivateRequest = (path: string, init?: RequestInit) => Promise<unknown>;
export type Command = { path: string; method: 'POST' | 'PATCH' | 'PUT'; key: string; body: Record<string, unknown>; objectId?: string; version?: number };
export type Page<T> = { items: T[]; has_more: boolean; next_cursor: string | null };
export type Label = { id: string; account_id: string; name: string; color: string; version: number; archived_at: string | null; created_at: string; synthetic: boolean; allowed_actions: string[] };
export type SavedReply = { id: string; account_id: string; title: string | null; body: string | null; version: number; archived_at: string | null; content_expired: boolean; created_at: string; synthetic: boolean; allowed_actions: string[] };
export type Target = { membership_id: string; user_id: string; role: string; display_label: string };
export type Mention = { id: string; account_id: string; conversation_id: string; note_id: string; note_version: number; seen_at: string | null; created_at: string; preview: string | null };
export type SearchHit = { kind: 'message' | 'note'; id: string; account_id: string; conversation_id: string; created_at: string; snippet: string; note_version: number | null };
export class Unconfirmed extends Error { readonly status = 0; readonly code = 'response_unconfirmed'; constructor() { super('— · response_unconfirmed'); } }
export class Replaced extends Error {}
export const record = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === 'object' && !Array.isArray(value);
export const integer = (value: unknown, min = 0): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value >= min;
export const uuid = (value: unknown): value is string => typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);
export const text = (value: unknown, max: number): value is string => typeof value === 'string' && Array.from(value).length <= max && !/[\u0000\ud800-\udfff]/u.test(value.replace(/[\ud800-\udbff][\udc00-\udfff]/g, ''));
export function date(value: unknown): value is string {
  if (typeof value !== 'string') return false; const parts = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,6})?(?:Z|\+00:00)$/.exec(value); if (!parts) return false;
  const parsed = new Date(value); return Number.isFinite(parsed.getTime()) && [parsed.getUTCFullYear(), parsed.getUTCMonth() + 1, parsed.getUTCDate(), parsed.getUTCHours(), parsed.getUTCMinutes(), parsed.getUTCSeconds()].every((part, index) => part === Number(parts[index + 1]));
}
export const nullableDate = (value: unknown) => value === null || date(value);
export const actions = (value: unknown): value is string[] => Array.isArray(value) && value.length <= 10 && value.every(item => typeof item === 'string' && item.length <= 40) && new Set(value).size === value.length;
export function plain(value: string, max: number, bytes: number) { return text(value, max) && value.trim().length > 0 && new TextEncoder().encode(value).length <= bytes; }
export function page<T>(value: unknown, parse: (item: unknown) => T, max = 100): Page<T> {
  if (!record(value) || !Array.isArray(value.items) || value.items.length > max || typeof value.has_more !== 'boolean' || (value.next_cursor !== null && !text(value.next_cursor, 4096)) || value.has_more !== Boolean(value.next_cursor)) throw new Unconfirmed();
  return { items: value.items.map(parse), has_more: value.has_more, next_cursor: value.next_cursor as string | null };
}
export function label(value: unknown, account: string): Label {
  if (!record(value) || !uuid(value.id) || value.account_id !== account || !text(value.name, 64) || !plain(value.name, 64, 256) || !['gray', 'red', 'orange', 'yellow', 'green', 'blue', 'purple'].includes(String(value.color)) || !integer(value.version, 1) || !nullableDate(value.archived_at) || !date(value.created_at) || typeof value.synthetic !== 'boolean' || !actions(value.allowed_actions)) throw new Unconfirmed();
  return value as unknown as Label;
}
export function savedReply(value: unknown, account: string): SavedReply {
  if (!record(value) || !uuid(value.id) || value.account_id !== account || !integer(value.version, 1) || !nullableDate(value.archived_at) || !date(value.created_at) || typeof value.synthetic !== 'boolean' || typeof value.content_expired !== 'boolean' || !actions(value.allowed_actions)
    || (value.title !== null && !text(value.title, 120)) || (value.body !== null && !text(value.body, 4000)) || ((value.archived_at || value.content_expired) && (value.title !== null || value.body !== null)) || (!value.archived_at && !value.content_expired && (!plain(String(value.title ?? ''), 120, 480) || !plain(String(value.body ?? ''), 4000, 16000)))) throw new Unconfirmed();
  return value as unknown as SavedReply;
}
export function target(value: unknown): Target {
  if (!record(value) || !uuid(value.membership_id) || !uuid(value.user_id) || !text(value.role, 30) || !text(value.display_label, 120)) throw new Unconfirmed();
  return value as unknown as Target;
}
export function mention(value: unknown, account: string): Mention {
  if (!record(value) || !uuid(value.id) || value.account_id !== account || !uuid(value.conversation_id) || !uuid(value.note_id) || !integer(value.note_version, 1) || !nullableDate(value.seen_at) || !date(value.created_at) || (value.preview !== null && !text(value.preview, 4000))) throw new Unconfirmed();
  return value as unknown as Mention;
}
export function searchHit(value: unknown, account: string): SearchHit {
  if (!record(value) || !['message', 'note'].includes(String(value.kind)) || !uuid(value.id) || value.account_id !== account || !uuid(value.conversation_id) || !date(value.created_at) || !text(value.snippet, 4000) || (value.kind === 'note' ? !integer(value.note_version, 1) : value.note_version !== null)) throw new Unconfirmed();
  return value as unknown as SearchHit;
}
export function timezone(value?: string) { try { if (value && new Intl.DateTimeFormat('en', { timeZone: value }).resolvedOptions().timeZone) return value; } catch { /* Display a stated UTC fallback. */ } return 'UTC'; }
export function formatter(lang: 'ru' | 'en', zone: string, locale?: string) {
  let chosen = lang === 'ru' ? 'ru-RU' : 'en-US';
  if (locale && locale.toLowerCase().startsWith(lang)) try { chosen = Intl.getCanonicalLocales(locale)[0] ?? chosen; } catch { /* Use language locale. */ }
  return (value?: string | null) => value ? new Intl.DateTimeFormat(chosen, { timeZone: zone, dateStyle: 'short', timeStyle: 'medium' }).format(new Date(value)) : '—';
}

// Each private panel has its own request generation and frozen command. Changing
// the owning Inbox key unmounts it; no private state is persisted in browser storage.
export function usePrivatePanel(request: PrivateRequest) {
  const alive = useRef(true), generation = useRef(0), controllers = useRef(new Set<AbortController>());
  const [error, updateError] = useState(''), conflictError = useRef<string | null>(null);
  function setError(value: string) { updateError(!value && conflictError.current ? conflictError.current : value); }
  function clearError() { conflictError.current = null; updateError(''); }
  useEffect(() => { alive.current = true; return () => { alive.current = false; generation.current += 1; for (const controller of controllers.current) controller.abort('request_replaced'); controllers.current.clear(); }; }, []);
  async function api(path: string, init: RequestInit = {}) {
    if (!alive.current) throw new Replaced();
    const stamp = generation.current, controller = new AbortController(); controllers.current.add(controller);
    try { const value = await request(path, { ...init, signal: init.signal ? AbortSignal.any([controller.signal, init.signal]) : controller.signal }); if (!alive.current || stamp !== generation.current) throw new Replaced(); return value; }
    finally { controllers.current.delete(controller); }
  }
  function fail(cause: unknown) { if (alive.current && !(cause instanceof Replaced) && !['context_changed', 'access_changed', 'request_replaced'].includes((cause as Error).message)) { const message = (cause as Error).message.slice(0, 256); if ((cause as { status?: number }).status === 409) conflictError.current = message; updateError(message); } }
  return { api, error, setError, clearError, fail, alive };
}
export function usePrivateCommand(api: PrivateRequest, fail: (cause: unknown) => void, confirm: (command: Command, result: unknown) => Promise<void>, onConflict: () => void) {
  const [pending, setPending] = useState(false), [working, setWorking] = useState(false);
  const pendingRef = useRef<Command | null>(null), workingRef = useRef(false), alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; pendingRef.current = null; }; }, []);
  function clear() { pendingRef.current = null; setPending(false); }
  async function run(command: Command) {
    if (workingRef.current || (pendingRef.current && pendingRef.current.key !== command.key)) return;
    pendingRef.current = command; setPending(true); workingRef.current = true; setWorking(true);
    try { const result = await api(command.path, { method: command.method, headers: { 'Idempotency-Key': command.key }, body: JSON.stringify(command.body) }); await confirm(command, result); if (alive.current) clear(); }
    catch (cause) {
      if (!alive.current || cause instanceof Replaced || ['context_changed', 'access_changed', 'request_replaced'].includes((cause as Error).message)) return;
      const failure = cause as { status?: number; code?: string };
      if (failure.status && failure.status < 500 && failure.code !== 'response_unconfirmed') { clear(); if (failure.status === 409) onConflict(); }
      fail(cause);
    } finally { if (alive.current) { workingRef.current = false; setWorking(false); } }
  }
  return { pending, working, run, retry: () => pendingRef.current && void run(pendingRef.current) };
}
