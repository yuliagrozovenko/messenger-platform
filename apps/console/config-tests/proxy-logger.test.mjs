import assert from 'node:assert/strict';
import { EventEmitter, once } from 'node:events';
import { PassThrough, Writable } from 'node:stream';
import test from 'node:test';
import config from '../vite.config.ts';

test('proxy error output removes every query field and retains diagnostics and Error identity', () => {
  const logger = config.customLogger;
  assert.ok(logger);
  const output = [];
  const originalError = console.error;
  console.error = (...parts) => { output.push(parts); };
  try {
    const syntheticCursor = 'SYNTHETIC-CURSOR-DO-NOT-LOG';
    const retainedStack = '\nError: connect ECONNREFUSED 127.0.0.1:8001\n    at syntheticProxyAttempt';
    const error = new Error('SYNTHETIC-OPTIONS-STACK-NOT-PRINTED');
    const options = { error };
    assert.equal(logger.hasErrorLogged(error), false);
    for (const protocol of ['http', 'ws']) {
      logger.error(`\x1b[31m${protocol} proxy error: /v1/accounts/synthetic/inbox-stream?cursor=${syntheticCursor}&other=PRIVATE-QUERY\x1b[39m${retainedStack}`, options);
      assert.deepEqual(output.at(-1), [
        `\x1b[31m${protocol} proxy error: /v1/accounts/synthetic/inbox-stream?[redacted]\x1b[39m${retainedStack}`,
      ]);
    }
    assert.equal(logger.hasErrorLogged(error), true);
    assert.equal(logger.hasWarned, true);
    assert.equal(options.error, error);
    assert.ok(!output.flat().join('\n').includes(syntheticCursor));
    assert.ok(!output.flat().join('\n').includes('PRIVATE-QUERY'));
    assert.ok(!output.flat().join('\n').includes(error.message));
  } finally {
    console.error = originalError;
  }
});

test('ordinary errors, URL-free WS errors and query-free proxy errors retain their exact output', () => {
  const output = [];
  const originalError = console.error;
  console.error = (...parts) => { output.push(parts); };
  try {
    for (const message of [
      '\x1b[31mhttp proxy error: /health\x1b[39m\nError: connect ECONNREFUSED',
      '\x1b[31mws proxy error:\x1b[39m\nError: socket closed',
      'TypeScript error: Is this value optional?\n    at ordinaryCompileFailure',
    ]) {
      config.customLogger.error(message);
      assert.deepEqual(output.at(-1), [message]);
    }
  } finally {
    console.error = originalError;
  }
});

function streamProxy() {
  const entries = Object.entries(config.server.proxy);
  const entry = entries.find(([key]) => new RegExp(key).test('/v1/accounts/synthetic/inbox-stream?cursor=SYNTHETIC'));
  assert.ok(entry);
  const [path, options] = entry;
  assert.equal(new RegExp(path).test('/v1/accounts/synthetic/inbox-stream-extra'), false);
  assert.equal(typeof options.configure, 'function');
  assert.equal(options.changeOrigin, true);
  assert.equal(options.selfHandleResponse, undefined);
  assert.equal(config.server.proxy['/v1'], 'http://127.0.0.1:8000');
  const proxy = new EventEmitter();
  options.configure(proxy, options);
  return proxy;
}

function bridgeFixture(overrides = {}) {
  const upstream = Object.assign(new EventEmitter(), { complete: false });
  const downstream = {
    writableEnded: false, destroyed: false, destroyCalls: [],
    destroy(...args) { this.destroyCalls.push(args); this.destroyed = true; },
    ...overrides,
  };
  streamProxy().emit('proxyRes', upstream, {}, downstream);
  return { upstream, downstream };
}

function assertReleased(upstream) {
  for (const name of ['end', 'aborted', 'error', 'close']) assert.equal(upstream.listenerCount(name), 0);
}

test('aborted upstream destroys the response once and safely absorbs its later ECONNRESET', () => {
  const { upstream, downstream } = bridgeFixture();
  upstream.emit('aborted');
  assert.deepEqual(downstream.destroyCalls, [[]]);
  assert.doesNotThrow(() => upstream.emit('error', new Error('synthetic upstream reset')));
  upstream.emit('close');
  assert.deepEqual(downstream.destroyCalls, [[]]);
  assertReleased(upstream);
});

test('upstream error or incomplete close makes an unfinished response reconnectable', () => {
  for (const event of ['error', 'close']) {
    const { upstream, downstream } = bridgeFixture();
    upstream.emit(event, new Error('synthetic upstream transport failure'));
    assert.deepEqual(downstream.destroyCalls, [[]]);
    if (event !== 'close') upstream.emit('close');
    assertReleased(upstream);
  }
});

test('terminal downstream responses are never destroyed again', () => {
  for (const state of [{ writableEnded: true }, { destroyed: true }]) {
    const { upstream, downstream } = bridgeFixture(state);
    upstream.emit('aborted');
    upstream.emit('error', new Error('synthetic reset after downstream completion'));
    upstream.emit('close');
    assert.deepEqual(downstream.destroyCalls, []);
    assertReleased(upstream);
  }
});

test('normal end and complete responses preserve downstream and unrelated listeners', () => {
  for (const terminal of ['end', 'complete']) {
    const { upstream, downstream } = bridgeFixture();
    const unrelated = () => {};
    upstream.on('end', unrelated);
    if (terminal === 'end') upstream.emit('end');
    else upstream.complete = true;
    upstream.emit('close');
    assert.deepEqual(downstream.destroyCalls, []);
    assert.equal(upstream.listenerCount('end'), 1);
    upstream.off('end', unrelated);
    assertReleased(upstream);
  }
});

test('the stream hook preserves normal piped SSE bytes and completion', async () => {
  const upstream = Object.assign(new PassThrough(), { complete: false });
  const chunks = [];
  const downstream = new Writable({ autoDestroy: false, write(chunk, _encoding, callback) {
    chunks.push(Buffer.from(chunk)); callback();
  } });
  streamProxy().emit('proxyRes', upstream, {}, downstream);
  const finished = once(downstream, 'finish'), closed = once(upstream, 'close');
  upstream.pipe(downstream);
  const data = 'event: ready\ndata: {"synthetic":true}\n\n: keepalive\n\n';
  upstream.end(data);
  await Promise.all([finished, closed]);
  assert.equal(Buffer.concat(chunks).toString(), data);
  assert.equal(downstream.writableEnded, true);
  assert.equal(downstream.destroyed, false);
  assertReleased(upstream);
});
