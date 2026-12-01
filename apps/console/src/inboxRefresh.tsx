import { createContext, useContext, useEffect, useRef } from 'react';
import { reloadFlags, type FeedMode, type ReloadFlag } from './inboxRealtime';

export type RefreshCause = 'initial' | 'metadata' | 'watchdog' | 'fallback';
type Entry = { flags: ReloadFlag[]; read: (cause: RefreshCause) => Promise<boolean | void>; active: () => boolean; available: () => boolean; pending: RefreshCause | null; flight: Promise<void> | null; alive: boolean };
const priority = (cause: RefreshCause) => cause === 'metadata' ? 3 : cause === 'initial' ? 2 : cause === 'watchdog' ? 1 : 0;

// Only fixed metadata reasons are queued. Each mounted resource keeps one
// active read and one coalesced follow-up; no text, cursor or actor is retained.
export class InboxRefreshHub {
  private entries = new Set<Entry>(); private timer: number | undefined; private interval: number | undefined;
  private initialized = false; private stopped = true; private mode: FeedMode = 'starting';
  start() { this.stopped = false; this.resetTimer(); }
  stop() { this.stopped = true; this.initialized = false; if (this.timer !== undefined) clearTimeout(this.timer); if (this.interval !== undefined) clearTimeout(this.interval); this.timer = undefined; this.interval = undefined; for (const entry of this.entries) entry.pending = null; }
  allowBootstrap() { if (this.stopped) return; this.initialized = true; this.request([...reloadFlags], 'initial', 0); }
  ready() { return !this.stopped && this.initialized && !['starting', 'paused', 'blocked'].includes(this.mode) && navigator.onLine !== false; }
  setMode(mode: FeedMode) { const previous = this.mode; this.mode = mode; if(previous!==mode)this.resetTimer(); if (mode === 'degraded' && !this.initialized) this.allowBootstrap(); else if (mode === 'degraded' && previous !== 'degraded') this.request([...reloadFlags], 'watchdog'); if (mode === 'blocked' || mode === 'starting') { this.initialized = false; for (const entry of this.entries) entry.pending = null; } }
  private resetTimer() {
    if (this.interval !== undefined) clearTimeout(this.interval); this.interval = undefined;
    if (this.stopped || ['starting', 'paused', 'blocked'].includes(this.mode)) return;
    const tick = () => { if (this.stopped) return; this.request([...reloadFlags], this.mode === 'connected' ? 'watchdog' : 'fallback', 0); this.interval = window.setTimeout(tick, this.mode === 'connected' ? 30_000 : 5000); };
    this.interval = window.setTimeout(tick, this.mode === 'connected' ? 30_000 : 5000);
  }
  register(flags: ReloadFlag[], read: Entry['read'], active: Entry['active'], available: Entry['available']) {
    const entry: Entry = { flags, read, active, available, pending: null, flight: null, alive: true }; this.entries.add(entry);
    return () => { entry.alive = false; entry.pending = null; this.entries.delete(entry); };
  }
  request(flags: ReloadFlag[], cause: RefreshCause = 'metadata', delay = 200) {
    if (!this.ready()) return;
    for (const entry of this.entries) if (entry.alive && entry.active() && entry.flags.some(flag => flags.includes(flag))) { if (!entry.pending || priority(cause) > priority(entry.pending)) entry.pending = cause; }
    if (delay === 0) { if (this.timer !== undefined) clearTimeout(this.timer); this.timer = undefined; void this.flush(); }
    else this.schedule(delay);
  }
  wake() { if (this.ready()) this.schedule(0); }
  private schedule(delay: number) { if (this.timer !== undefined || this.stopped) return; this.timer = window.setTimeout(() => { this.timer = undefined; void this.flush(); }, delay); }
  private async flush() {
    if (!this.ready() || document.visibilityState !== 'visible') return;
    const work: Promise<void>[] = [];
    for (const entry of this.entries) {
      if (!entry.alive || !entry.active() || !entry.available() || !entry.pending || entry.flight) continue;
      const cause = entry.pending; entry.pending = null;
      const flight = Promise.resolve().then(async () => { try { if(!this.ready()||!entry.alive||!entry.active())return;const refreshed = await entry.read(cause); if (refreshed === false && entry.alive && !entry.pending) entry.pending = cause; } catch { /* The scoped panel reports its own safe error. */ } finally { if (entry.flight === flight) entry.flight = null; } }); entry.flight = flight; work.push(flight);
    }
    await Promise.allSettled(work);
    if (this.ready() && [...this.entries].some(entry => entry.alive && entry.active() && entry.available() && entry.pending && !entry.flight)) this.schedule(200);
  }
}

export const InboxRefreshContext = createContext<InboxRefreshHub | null>(null);
export function useInboxRefresh(flags: ReloadFlag[], read: Entry['read'], active = true, available = true) {
  const hub = useContext(InboxRefreshContext), services = useRef({ read, active, available }); services.current = { read, active, available };
  const signature = flags.join(',');
  useEffect(() => hub?.register(flags, cause => services.current.read(cause), () => services.current.active, () => services.current.available), [hub, signature]);
  useEffect(() => { if (active) hub?.request(flags,'watchdog',0); }, [hub, active]);
  useEffect(() => { if (active && available) hub?.wake(); }, [hub, active, available]);
}
