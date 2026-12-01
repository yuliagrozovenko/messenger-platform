import { test } from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { OnboardingSession } from '../src/session.mjs';

class MockClient extends EventEmitter {
  constructor() { super(); this.destroyed = false; this.info = null; }
  async initialize() {}
  async destroy() { this.destroyed = true; }
  async getState() { return 'CONNECTED'; }
}
const tick = () => new Promise((done) => setImmediate(done));
function fixture(options = {}) {
  const client = new MockClient();
  let now = 1_000;
  const session = new OnboardingSession({ createClient: () => client, encodeQr: async () => 'fixture-image', scope: { tenant_id: 'tenant-a', account_id: 'account-a', user_id: 'user-a' }, now: () => now, ...options });
  return { session, client, advance: (value) => { now = value; } };
}

test('idle performs no initialize and explicit consent is mandatory', () => {
  let created = 0;
  const { session } = fixture({ createClient() { created += 1; return new MockClient(); } });
  assert.equal(session.view().state, 'idle');
  assert.equal(created, 0);
  assert.throws(() => session.start({ connection_generation: 0 }), /confirmation_required/);
  assert.equal(created, 0);
});

test('provider QR only, generation fence, immediate cancel and no stale resurrection', async () => {
  const { session, client } = fixture();
  const view = session.start({ confirmOwnedTestAccount: true, connection_generation: 0 });
  assert.throws(() => session.qr(view.auth_attempt_id, 1), /qr_unavailable/);
  client.emit('qr', 'provider-fixture-not-a-live-qr');
  await tick();
  assert.equal(session.qr(view.auth_attempt_id, 1), 'fixture-image');
  assert.throws(() => session.qr(view.auth_attempt_id, 2), /not_found/);
  assert.throws(() => session.qr('another-attempt', 1), /not_found/);
  session.cancel(view.auth_attempt_id, 1);
  assert.throws(() => session.qr(view.auth_attempt_id, 1), /qr_unavailable/);
  client.emit('qr', 'late-fixture');
  await session.drain();
  assert.equal(client.destroyed, true);
  assert.equal(session.view().state, 'canceled');
  assert.throws(() => session.start({ confirmOwnedTestAccount: true, connection_generation: 0 }), /stale/);
});

test('TTL expires QR at exact boundary and stops the client', async () => {
  const { session, client, advance } = fixture({ ttlMs: 1000 });
  const view = session.start({ confirmOwnedTestAccount: true, connection_generation: 0 });
  client.emit('qr', 'provider-fixture');
  await tick();
  advance(2000);
  assert.equal(session.view().state, 'expired');
  assert.throws(() => session.qr(view.auth_attempt_id, 1), /qr_unavailable/);
  await session.drain();
  assert.equal(client.destroyed, true);
});

test('authenticated or ready without identity never claims identity verification', async () => {
  const { session, client } = fixture();
  session.start({ confirmOwnedTestAccount: true, connection_generation: 0 });
  client.emit('authenticated');
  assert.equal(session.view().identity_verified, false);
  client.emit('ready');
  await tick();
  assert.equal(session.view().state, 'failed');
  assert.equal(session.view().identity_verified, false);
  await session.drain();
});

test('verified SDK state and opaque identity are required; never enables sending', async () => {
  const { session, client } = fixture();
  session.start({ confirmOwnedTestAccount: true, connection_generation: 0 });
  client.info = { wid: { _serialized: 'opaque-business-id@lid' } };
  client.emit('authenticated');
  client.emit('ready');
  await tick();
  assert.equal(session.view().state, 'identity_verified');
  assert.equal(session.view().messaging_enabled, false);
  assert.equal(JSON.stringify(session.view()).includes('opaque-business-id'), false);
  client.emit('qr', 'late-qr');
  await tick();
  assert.equal(session.view().state, 'identity_verified');
  session.stop(); await session.drain();
});

test('failed destroy retains runtime fence and blocks replacement', async () => {
  const { session, client } = fixture();
  client.destroy = async () => { throw new Error('fixture-sensitive-body'); };
  session.start({ confirmOwnedTestAccount: true, connection_generation: 0 });
  session.stop(); await session.drain();
  assert.equal(session.view().state, 'degraded');
  assert.throws(() => session.start({ confirmOwnedTestAccount: true, connection_generation: 1 }), /runtime_active/);
  assert.equal(JSON.stringify(session.view()).includes('fixture-sensitive-body'), false);
});
