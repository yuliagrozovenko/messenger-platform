import { randomUUID } from 'node:crypto';

// Node.js 24 runs this TypeScript example directly. No package install needed.
const origin = new URL(process.env.MP_API_URL ?? 'http://127.0.0.1:8000');
if (origin.username || origin.password || origin.search || origin.hash || origin.pathname !== '/' ||
    (origin.protocol !== 'https:' && !(origin.protocol === 'http:' && origin.hostname === '127.0.0.1'))) {
  throw new Error('MP_API_URL must be HTTPS or explicit local development origin');
}
const key = process.env.MP_API_KEY;
const account = process.env.MP_ACCOUNT_ID;
if (!key || !account) throw new Error('Set MP_API_KEY and MP_ACCOUNT_ID without putting secrets in source');
const idempotency = process.env.MP_IDEMPOTENCY_KEY ?? randomUUID();
console.log(JSON.stringify({ idempotency_key: idempotency }));
try {
  const response = await fetch(new URL('/v1/messages', origin), {
    method: 'POST', redirect: 'error', signal: AbortSignal.timeout(15_000),
    headers: { Authorization: `Bearer ${key}`, 'Content-Type': 'application/json', 'Idempotency-Key': idempotency },
    body: JSON.stringify({ account_id: account, destination: { chat_id: 'synthetic-example-chat' },
      content: { type: 'text', text: 'Synthetic TypeScript API example' } }),
  });
  const body = await response.json() as { message_id?: string; operation_id?: string; status?: string; error?: { code?: string } };
  if (response.status !== 202) {
    console.error(JSON.stringify({ http_status: response.status, error: body.error?.code ?? 'request_failed' }));
    process.exitCode = 1;
  } else {
    console.log(JSON.stringify({ message_id: body.message_id, operation_id: body.operation_id, status: body.status }));
  }
} catch {
  console.error('Response uncertain: retry the unchanged request with the same idempotency key');
  process.exitCode = 1;
}
