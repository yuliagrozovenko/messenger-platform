import { useEffect, useRef, useState } from 'react';
import { record, text, uuid } from './inboxPrivate';

export const reloadFlags = ['list', 'thread', 'notes', 'catalog', 'mentions', 'attention', 'presence'] as const;
export type ReloadFlag = typeof reloadFlags[number];
export type FeedMode = 'starting' | 'connected' | 'degraded' | 'paused' | 'blocked';
type Frame = { event: string; id?: string; data: string };
export class StreamProtocolError extends Error { constructor() { super('stream_response_unconfirmed'); } }
const opaque = (value: unknown): value is string => text(value, 1024) && value.length > 0 && new TextEncoder().encode(value).length <= 1024 && !/[\r\n\u0000]/u.test(value);
const exact = (value: unknown, keys: string[]): value is Record<string, unknown> => record(value) && Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));

// Only complete bounded frames can advance the cursor. Text never enters a log,
// error, URL history or browser storage; the parser also bounds comment lines.
export class SseParser {
  private decoder = new TextDecoder('utf-8', { fatal: true });
  private line = ''; private event: string | undefined; private id: string | undefined;
  private data: string[] = []; private bytes = 0; private afterCr = false;
  *push(chunk: Uint8Array): Iterable<Frame> {
    try {
      for (let offset = 0; offset < chunk.length; offset += 4096) {
        const decoded = this.decoder.decode(chunk.subarray(offset, offset + 4096), { stream: true });
        for (const character of decoded) {
          const point = character.codePointAt(0)!; this.bytes += point < 128 ? 1 : point < 2048 ? 2 : point < 65536 ? 3 : 4;
          if (this.bytes > 65_536) throw new StreamProtocolError();
          if (this.afterCr) { this.afterCr = false; if (character === '\n') continue; }
          if (character === '\r' || character === '\n') { const frame = this.consume(); this.afterCr = character === '\r'; if (frame) yield frame; }
          else this.line += character;
        }
      }
    } catch { throw new StreamProtocolError(); }
  }
  private consume(): Frame | undefined {
    const line = this.line; this.line = '';
    if (!line) {
      let frame: Frame | undefined; if (this.event !== undefined || this.id !== undefined || this.data.length) {
        if (!this.event || !this.data.length) throw new StreamProtocolError();
        frame = { event: this.event, ...(this.id === undefined ? {} : { id: this.id }), data: this.data.join('\n') };
      }
      this.event = undefined; this.id = undefined; this.data = []; this.bytes = 0; return frame;
    }
    if (line.startsWith(':')) return line === ': keepalive' ? { event: 'keepalive', data: '' } : undefined;
    const colon = line.indexOf(':'), field = colon < 0 ? line : line.slice(0, colon); let value = colon < 0 ? '' : line.slice(colon + 1); if (value.startsWith(' ')) value = value.slice(1);
    if (field === 'event' && this.event === undefined) this.event = value;
    else if (field === 'id' && this.id === undefined && opaque(value)) this.id = value;
    else if (field === 'data' && this.data.length < 256) this.data.push(value);
    else throw new StreamProtocolError();
  }
}

export type FeedEvent = { kind: 'ready'; cursor: string; token: string } | { kind: 'refresh'; cursor: string; reload: ReloadFlag[] } | { kind: 'keepalive' | 'auth_lost' | 'resync_required' | 'stream_unavailable' };
export function decodeFeed(frame: Frame, account: string): FeedEvent {
  if (frame.event === 'keepalive') return { kind: 'keepalive' };
  let value: unknown; try { value = JSON.parse(frame.data); } catch { throw new StreamProtocolError(); }
  const base = ['schema_version', 'account_id', 'synthetic'];
  const correctBase = (item: Record<string, unknown>, schema: string) => item.schema_version === schema && item.account_id === account && typeof item.synthetic === 'boolean' && uuid(item.account_id);
  if (frame.event === 'ready' && exact(value, [...base, 'connection_token']) && correctBase(value, 'inbox-stream-v1') && opaque(frame.id) && opaque(value.connection_token)) return { kind: 'ready', cursor: frame.id, token: value.connection_token };
  if (frame.event === 'inbox.refresh' && exact(value, [...base, 'reload']) && correctBase(value, 'inbox-refresh-v1') && opaque(frame.id) && Array.isArray(value.reload) && value.reload.length > 0 && value.reload.length <= reloadFlags.length && value.reload.every(flag => reloadFlags.includes(flag as ReloadFlag)) && new Set(value.reload).size === value.reload.length) return { kind: 'refresh', cursor: frame.id, reload: value.reload as ReloadFlag[] };
  if (['auth_lost', 'resync_required', 'stream_unavailable'].includes(frame.event) && frame.id === undefined && exact(value, base) && correctBase(value, 'inbox-stream-v1')) return { kind: frame.event as 'auth_lost' | 'resync_required' | 'stream_unavailable' };
  throw new StreamProtocolError();
}

type Props = { workspace: string; account: string; csrf: string; sessionId: string; blocked: boolean; onReady: () => void; onReload: (flags: ReloadFlag[]) => void; onMode: (mode: FeedMode) => void; onDenied: (status: number) => void };
export function useInboxRealtime(props: Props) {
  const services = useRef(props); services.current = props;
  const context = JSON.stringify([props.workspace, props.account, props.csrf, props.sessionId]); const activeContext = useRef(context); activeContext.current = context;
  const epoch = useRef(0), leaseEpoch = useRef(0), cursor = useRef<string | null>(null), connection = useRef<{ token: string; epoch: number } | null>(null);
  const [mode, setMode] = useState<FeedMode>('starting'), [leaseRevision, setLeaseRevision] = useState(0), [restart, setRestart] = useState(0);
  useEffect(() => {
    const stamp = ++epoch.current; let stopped = false, paused = false, attempt = 0, timer: number | undefined, watchdog: number | undefined, abort: AbortController | null = null;
    cursor.current = null; connection.current = null;
    const current = () => !stopped && stamp === epoch.current && context === activeContext.current && !services.current.blocked;
    const update = (next: FeedMode) => { if (current()) { setMode(next); services.current.onMode(next); } };
    const available = () => document.visibilityState === 'visible' && navigator.onLine !== false;
    const cancelRetry = () => { if (timer !== undefined) clearTimeout(timer); timer = undefined; };
    const disconnect = () => { connection.current = null; abort?.abort('request_replaced'); abort = null; if (watchdog !== undefined) clearInterval(watchdog); watchdog = undefined; };
    function pause() { paused = true; cancelRetry(); disconnect(); update('paused'); }
    function next(delay?: number) { if (!current()) return; if (!available()) { pause(); return; } cancelRetry(); const wait = delay ?? Math.min(30_000, Math.max(1000, 1000 * 2 ** Math.min(attempt++, 5)) * (0.85 + Math.random() * 0.3)); timer = window.setTimeout(() => { timer = undefined; void connect(); }, wait); }
    function denied(status: number) { if (!current()) return; cursor.current = null; disconnect(); setMode('blocked'); services.current.onMode('blocked'); stopped = true; services.current.onDenied(status); }
    async function connect() {
      if (!current()) return; if (!available()) { pause(); return; }
      disconnect(); const controller = new AbortController(); abort = controller; const started = Date.now(); let lastActivity = started, ready = false, retryDelay: number | undefined;
      watchdog = window.setInterval(() => { if (Date.now() - started > 310_000 || (!ready && Date.now() - started >= 15_000) || (ready && Date.now() - lastActivity >= 45_000)) controller.abort(); }, 1000);
      try {
        const query = cursor.current ? `?cursor=${encodeURIComponent(cursor.current)}` : '';
        const response = await fetch(`/v1/accounts/${props.account}/inbox-stream${query}`, { credentials: 'same-origin', cache: 'no-store', signal: controller.signal, headers: { Accept: 'text/event-stream', 'X-Workspace-ID': props.workspace, 'X-MP-Bootstrap': '1', 'X-MP-Background': '1' } });
        if (!current() || abort !== controller) return;
        if ([401, 403, 404].includes(response.status)) { denied(response.status); return; }
        if ([410, 422].includes(response.status)) { cursor.current = null; update('starting'); retryDelay = 1000; return; }
        if (response.status !== 200 || !response.headers.get('content-type')?.toLowerCase().startsWith('text/event-stream') || !response.body) { update('degraded'); const retry = Number(response.headers.get('retry-after')); if ([429,503].includes(response.status) && response.headers.has('retry-after') && Number.isFinite(retry)) retryDelay = Math.min(30_000, Math.max(5000, retry * 1000)); return; }
        const parser = new SseParser(), reader = response.body.getReader();
        try {
          while (current() && abort === controller) {
            const chunk = await reader.read(); if (!current() || abort !== controller) return; if (chunk.done) break;
            for (const raw of parser.push(chunk.value)) {
              if (!current() || abort !== controller) return; const frame = decodeFeed(raw, props.account); lastActivity = Date.now();
              if (frame.kind === 'ready') { if (ready) throw new StreamProtocolError(); ready = true; cursor.current = frame.cursor; connection.current = { token: frame.token, epoch: ++leaseEpoch.current }; attempt = 0; setLeaseRevision(value => value + 1); update('connected'); services.current.onReady(); }
              else if (frame.kind === 'refresh') { if (!ready) throw new StreamProtocolError(); cursor.current = frame.cursor; attempt = 0; services.current.onReload(frame.reload); }
              else if (frame.kind === 'auth_lost') { denied(403); return; }
              else if (frame.kind === 'resync_required') { cursor.current = null; update('starting'); retryDelay = 1000; return; }
              else if (frame.kind === 'stream_unavailable') { update('degraded'); return; }
            }
          }
        } finally { void reader.cancel().catch(() => undefined); reader.releaseLock(); }
        if (current() && abort === controller) update('degraded');
      } catch { if (current() && abort === controller) update('degraded'); }
      finally { if (abort === controller) { disconnect(); if (current()) next(retryDelay); } }
    }
    // Native online/offline is an availability hint; the no-byte watchdog still
    // handles network loss that the browser does not report. Pause retains the
    // actor-bound cursor and never replaces drafts or the authorized context.
    const availability = () => { if (!current()) return; if (!available()) { pause(); return; } if (!paused) return; paused = false; cancelRetry(); update('starting'); void connect(); };
    if (!props.blocked && props.account) { if (available()) void connect(); else pause(); }
    else { setMode(props.blocked ? 'blocked' : 'paused'); services.current.onMode(props.blocked ? 'blocked' : 'paused'); }
    document.addEventListener('visibilitychange', availability); window.addEventListener('online', availability); window.addEventListener('offline', availability);
    return () => { stopped = true; epoch.current += 1; cancelRetry(); disconnect(); cursor.current = null; document.removeEventListener('visibilitychange', availability); window.removeEventListener('online', availability); window.removeEventListener('offline', availability); };
  }, [context, props.blocked, restart]);
  return { mode, leaseRevision, connection: () => connection.current, restart: () => { cursor.current = null; connection.current = null; setMode('starting'); services.current.onMode('starting'); setRestart(value => value + 1); } };
}
