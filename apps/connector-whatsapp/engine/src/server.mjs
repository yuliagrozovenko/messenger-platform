import { createServer } from 'node:http';
import { timingSafeEqual, randomBytes, randomUUID } from 'node:crypto';
import { readFile, mkdir, writeFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { OnboardingSession, FlowError } from './session.mjs';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const pages = { '/': ['index.html', 'text/html; charset=utf-8'], '/app.js': ['app.js', 'text/javascript; charset=utf-8'], '/style.css': ['style.css', 'text/css; charset=utf-8'] };

function authorized(header, token) {
  if (typeof header !== 'string' || !header.startsWith('Bearer ')) return false;
  const supplied = Buffer.from(header.slice(7));
  const expected = Buffer.from(token);
  return supplied.length === expected.length && timingSafeEqual(supplied, expected);
}

async function jsonBody(req) {
  if (req.headers['content-type'] !== 'application/json') throw new FlowError('json_required', 415);
  let size = 0;
  const chunks = [];
  for await (const chunk of req) {
    size += chunk.length;
    if (size > 4096) throw new FlowError('request_too_large', 413);
    chunks.push(chunk);
  }
  try {
    const body = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    if (!body || Array.isArray(body) || typeof body !== 'object') throw new Error();
    return body;
  } catch { throw new FlowError('invalid_json', 400); }
}

export function createProtectedServer({ token, session }) {
  if (typeof token !== 'string' || token.length < 32) throw new Error('connect_token_too_short');
  const server = createServer(async (req, res) => {
    res.setHeader('Cache-Control', 'no-store');
    res.setHeader('Pragma', 'no-cache');
    res.setHeader('X-Content-Type-Options', 'nosniff');
    res.setHeader('X-Frame-Options', 'DENY');
    res.setHeader('Referrer-Policy', 'no-referrer');
    res.setHeader('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; img-src data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'");
    const send = (status, value) => { res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(value)); };
    try {
      const host = `127.0.0.1:${server.address().port}`;
      if (req.headers.host !== host) throw new FlowError('host_not_allowed', 403);
      const url = new URL(req.url, `http://${host}`);
      if (req.method === 'GET' && pages[url.pathname] && !url.search) {
        const [file, contentType] = pages[url.pathname];
        res.writeHead(200, { 'Content-Type': contentType });
        res.end(await readFile(resolve(root, 'public', file)));
        return;
      }
      if (!url.pathname.startsWith('/api/') || url.search) throw new FlowError('route_not_found', 404);
      const sameOrigin = req.headers.origin === `http://${host}`
        || (!req.headers.origin && req.headers['sec-fetch-site'] === 'same-origin');
      if (!sameOrigin) throw new FlowError('origin_not_allowed', 403);
      if (!authorized(req.headers.authorization, token)) throw new FlowError('unauthorized', 401);
      if (req.method === 'GET' && url.pathname === '/api/state') return send(200, session.view());
      if (req.method === 'GET' && url.pathname === '/api/qr') {
        const generation = Number(req.headers['x-connection-generation']);
        return send(200, { image: session.qr(req.headers['x-auth-attempt-id'], generation) });
      }
      if (req.method === 'POST' && url.pathname === '/api/start') {
        const body = await jsonBody(req);
        if (Object.keys(body).some((key) => !['confirmOwnedTestAccount', 'connection_generation'].includes(key))) throw new FlowError('unknown_field', 422);
        return send(202, session.start(body));
      }
      if (req.method === 'POST' && url.pathname === '/api/cancel') {
        const body = await jsonBody(req);
        if (Object.keys(body).some((key) => !['auth_attempt_id', 'connection_generation'].includes(key))) throw new FlowError('unknown_field', 422);
        return send(200, session.cancel(body.auth_attempt_id, body.connection_generation));
      }
      throw new FlowError('route_not_found', 404);
    } catch (error) {
      send(error instanceof FlowError ? error.status : 500, { error: error instanceof FlowError ? error.code : 'internal_error' });
    }
  });
  return server;
}

async function main() {
  const port = Number(process.env.WA_LAB_PORT || 8814);
  if (!Number.isInteger(port) || port < 1024 || port > 65535) throw new Error('invalid_port');
  const work = resolve(root, 'work');
  await mkdir(work, { recursive: true, mode: 0o700 });
  const tokenPath = resolve(work, `connect-token-${randomUUID()}.txt`);
  // Rotate every launch. The secret is never printed, put in a URL, or persisted in the browser.
  const token = randomBytes(32).toString('base64url');
  await writeFile(tokenPath, token, { mode: 0o600, flag: 'wx' });
  const session = new OnboardingSession({
    scope: { tenant_id: randomUUID(), account_id: randomUUID(), user_id: randomUUID() },
    createClient() {
      // Loaded only after explicit authorized UI start; server startup performs no provider call.
      // Avoid the vulnerable archive installer in the pinned upstream Puppeteer chain.
      if (!process.env.WA_BROWSER_EXECUTABLE) throw new Error('browser_executable_required');
      return new sdk.Client({
        authStrategy: new sdk.NoAuth(), takeoverOnConflict: false, qrMaxRetries: 3,
        authTimeoutMs: 30_000, webVersionCache: { type: 'none' },
        puppeteer: { headless: true, timeout: 30_000, executablePath: process.env.WA_BROWSER_EXECUTABLE },
      });
    },
    encodeQr: (payload) => qr.toDataURL(payload, { errorCorrectionLevel: 'M', width: 320, margin: 2 }),
  });
  // Imports load code only. Chromium launches solely inside initialize after /api/start.
  const { default: sdk } = await import('whatsapp-web.js');
  const { default: qr } = await import('qrcode');
  const server = createProtectedServer({ token, session });
  server.listen(port, '127.0.0.1', () => {
    console.log(`Local onboarding lab: http://127.0.0.1:${port}`);
    console.log(`Private connect token file: ${tokenPath}`);
    console.log('Idle. Provider access starts only after the owner confirms it on the protected screen.');
  });
  const shutdown = async () => {
    session.stop('canceled');
    server.close();
    await session.drain();
  };
  process.once('SIGINT', shutdown);
  process.once('SIGTERM', shutdown);
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  main().catch(() => { console.error('onboarding_lab_start_failed'); process.exitCode = 1; });
}
