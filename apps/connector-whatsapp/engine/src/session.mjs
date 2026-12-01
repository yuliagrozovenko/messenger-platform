import { randomUUID } from 'node:crypto';

export class FlowError extends Error {
  constructor(code, status = 409) { super(code); this.code = code; this.status = status; }
}

// One isolated, ephemeral connection per process. This is not a cluster lease.
export class OnboardingSession {
  constructor({ createClient, encodeQr, scope, now = Date.now, ttlMs = 120_000 }) {
    if (!Number.isInteger(ttlMs) || ttlMs < 1 || ttlMs > 300_000) throw new FlowError('invalid_ttl');
    this.createClient = createClient;
    this.encodeQr = encodeQr;
    this.scope = Object.freeze({ ...scope });
    this.now = now;
    this.ttlMs = ttlMs;
    this.generation = 0;
    this.attempt = null;
    this.client = null;
    this.initializing = Promise.resolve();
    this.cleaning = null;
    this.timer = null;
  }

  view() {
    this.expire();
    return {
      ...this.scope, connection_generation: this.generation,
      state: this.attempt?.state ?? 'idle',
      auth_attempt_id: this.attempt?.id ?? null,
      expires_at: this.attempt ? new Date(this.attempt.expiresAt).toISOString() : null,
      identity_verified: this.attempt?.state === 'identity_verified',
      // Deliberately omit QR, identity, token and SDK error bodies.
      messaging_enabled: false, synthetic: false,
    };
  }

  active(attempt) {
    return this.attempt === attempt && this.generation === attempt.generation
      && !['expired', 'canceled', 'failed', 'disconnected', 'degraded'].includes(attempt.state);
  }

  expire() {
    if (this.attempt && this.active(this.attempt) && this.attempt.expiresAt <= this.now()) {
      this.stop('expired');
    }
  }

  assertCurrent(id, generation) {
    this.expire();
    if (!this.attempt || this.attempt.id !== id || this.generation !== generation) {
      throw new FlowError('auth_attempt_not_found', 404);
    }
  }

  start({ confirmOwnedTestAccount, connection_generation }) {
    if (confirmOwnedTestAccount !== true) throw new FlowError('owned_test_account_confirmation_required', 422);
    if (!Number.isInteger(connection_generation) || connection_generation !== this.generation) {
      throw new FlowError('stale_connection_generation');
    }
    if (this.client || this.cleaning) throw new FlowError('runtime_active_or_still_stopping');
    this.generation += 1;
    const attempt = {
      id: randomUUID(), generation: this.generation, state: 'provisioning',
      expiresAt: this.now() + this.ttlMs, qr: null, qrSequence: 0,
    };
    this.attempt = attempt;
    let client;
    try { client = this.createClient(); } catch { attempt.state = 'failed'; throw new FlowError('engine_unavailable', 503); }
    this.client = client;
    client.on('qr', (payload) => {
      if (!this.active(attempt) || !['provisioning', 'awaiting_qr'].includes(attempt.state)
        || attempt.expiresAt <= this.now() || typeof payload !== 'string' || !payload) return;
      // A refresh immediately invalidates the previous image, including while encoding.
      const sequence = ++attempt.qrSequence;
      attempt.qr = null;
      Promise.resolve(this.encodeQr(payload)).then((image) => {
        if (this.active(attempt) && ['provisioning', 'awaiting_qr'].includes(attempt.state)
          && attempt.expiresAt > this.now() && attempt.qrSequence === sequence) {
          attempt.qr = image;
          attempt.state = 'awaiting_qr';
        }
      }).catch(() => { if (this.active(attempt)) this.stop('failed'); });
    });
    client.on('authenticated', () => {
      if (this.active(attempt) && attempt.state !== 'identity_verified') {
        attempt.qr = null; attempt.qrSequence += 1; attempt.state = 'verifying_identity';
      }
    });
    client.on('ready', () => {
      Promise.resolve().then(async () => {
        if (!this.active(attempt)) return;
        const state = await client.getState();
        const identity = client.info?.wid?._serialized;
        if (!this.active(attempt) || attempt.expiresAt <= this.now()) return;
        if (state !== 'CONNECTED' || typeof identity !== 'string' || !identity) {
          this.stop('failed'); return;
        }
        attempt.qr = null;
        attempt.state = 'identity_verified';
        // Identity is observed but not persisted, logged, registered or sold as connected.
      }).catch(() => { if (this.active(attempt)) this.stop('failed'); });
    });
    client.on('auth_failure', () => { if (this.active(attempt)) this.stop('failed'); });
    client.on('disconnected', () => { if (this.active(attempt)) this.stop('disconnected'); });
    this.initializing = Promise.resolve().then(() => client.initialize());
    this.initializing.catch(() => { if (this.active(attempt)) this.stop('failed'); });
    this.timer = setTimeout(() => this.expire(), this.ttlMs);
    this.timer.unref();
    return this.view();
  }

  qr(id, generation) {
    this.assertCurrent(id, generation);
    if (this.attempt.state !== 'awaiting_qr' || !this.attempt.qr) throw new FlowError('qr_unavailable', 404);
    return this.attempt.qr;
  }

  cancel(id, generation) {
    this.assertCurrent(id, generation);
    if (this.attempt.state === 'expired') return this.view();
    this.stop('canceled');
    return this.view();
  }

  stop(state = 'canceled') {
    if (this.attempt) {
      this.attempt.qr = null;
      this.attempt.qrSequence += 1;
      this.attempt.state = state;
    }
    clearTimeout(this.timer);
    if (!this.client || this.cleaning) return;
    const client = this.client;
    // Do not start another runtime until initialization settled and destruction succeeded.
    this.cleaning = this.initializing.catch(() => {}).then(() => client.destroy()).then(() => {
      this.client = null;
      this.cleaning = null;
    }).catch(() => {
      if (this.attempt) this.attempt.state = 'degraded';
      // Retain the fence: failure to prove stop must never allow a new browser owner.
    });
  }

  async drain() { await this.cleaning; }
}
