import { test } from 'node:test';
import assert from 'node:assert/strict';
import { once } from 'node:events';
import { request as httpRequest } from 'node:http';
import { createProtectedServer } from '../src/server.mjs';

const token = 'x'.repeat(43);
async function fixture(t) {
  let starts = 0;
  const server = createProtectedServer({ token, session: {
    view: () => ({ state: 'idle', tenant_id: 'tenant-a' }),
    start: () => { starts += 1; return { state: 'provisioning' }; },
    qr: () => 'fixture-private-image',
  } });
  server.listen(0, '127.0.0.1'); await once(server, 'listening');
  t.after(() => new Promise((done) => { server.closeAllConnections(); server.close(done); }));
  const origin = `http://127.0.0.1:${server.address().port}`;
  return { origin, starts: () => starts, headers: { Origin: origin, Authorization: `Bearer ${token}` } };
}

test('private API rejects missing/wrong auth, cross-site origins and query-token use', async (t) => {
  const { origin, headers, starts } = await fixture(t);
  assert.equal((await fetch(`${origin}/api/state`, { headers: { Origin: origin } })).status, 401);
  assert.equal((await fetch(`${origin}/api/state`, { headers: { ...headers, Authorization: 'Bearer wrong' } })).status, 401);
  assert.equal((await fetch(`${origin}/api/state`, { headers: { ...headers, Origin: 'https://evil.example' } })).status, 403);
  assert.equal((await fetch(`${origin}/api/state?token=${token}`, { headers })).status, 404);
  const badHostStatus = await new Promise((done, fail) => {
    const request = httpRequest(`${origin}/api/state`, { headers: { ...headers, Host: 'evil.example' } }, (response) => {
      response.resume(); done(response.statusCode);
    });
    request.on('error', fail); request.end();
  });
  assert.equal(badHostStatus, 403);
  assert.equal(starts(), 0);
});

test('authorized state/QR use no-store and no public payload leakage', async (t) => {
  const { origin, headers } = await fixture(t);
  const page = await fetch(origin);
  assert.equal(page.status, 200);
  assert.equal((await page.text()).includes(token), false);
  const state = await fetch(`${origin}/api/state`, { headers });
  assert.equal(state.status, 200);
  assert.equal(state.headers.get('cache-control'), 'no-store');
  const qr = await fetch(`${origin}/api/qr`, { headers });
  assert.equal(qr.headers.get('cache-control'), 'no-store');
  assert.equal((await qr.json()).image, 'fixture-private-image');
  const browserGet = await fetch(`${origin}/api/state`, { headers: { Authorization: `Bearer ${token}`, 'Sec-Fetch-Site': 'same-origin' } });
  assert.equal(browserGet.status, 200);
});

test('request body cannot inject tenant, account, browser path or send routes', async (t) => {
  const { origin, headers, starts } = await fixture(t);
  const options = { method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify({ tenant_id: 'tenant-b', confirmOwnedTestAccount: true, connection_generation: 0 }) };
  assert.equal((await fetch(`${origin}/api/start`, options)).status, 422);
  assert.equal((await fetch(`${origin}/api/messages`, options)).status, 404);
  assert.equal(starts(), 0);
});
