# Minimal API clients

These examples send one text message to an explicitly selected account. The local
simulator produces `provider_accepted`; HTTP202 never means delivered/read.
They do not connect to MAX/WhatsApp, create accounts, send retries automatically,
or include credentials in source or URLs. These are examples, not a versioned full SDK.

Set `MP_API_KEY` and `MP_ACCOUNT_ID` in the current terminal from your local generated
key/account. Do not paste credentials into chat or commit an environment file.
`MP_API_URL` defaults to `http://127.0.0.1:8000`. Outside local development use HTTPS.

```powershell
.venv/Scripts/python.exe examples/send.py --idempotency-key example-operation-001
node examples/send.ts
```

For the TypeScript example, set `MP_IDEMPOTENCY_KEY` before retries. Save the original
body and key in your integration's durable operation record. A network timeout can
occur after the platform committed the message. Retry that same request with the
same key; a different body correctly returns409. Do not automatically resend
`outcome_unknown` under a new key.

Equivalent curl request (shell environment variables, synthetic body):

```bash
curl --silent --show-error --max-time 15 \
  --request POST "$MP_API_URL/v1/messages" \
  --header "Authorization: Bearer $MP_API_KEY" \
  --header 'Content-Type: application/json' \
  --header 'Idempotency-Key: example-operation-001' \
  --data @request.json
```

`request.json` contains the selected `account_id`, `destination.chat_id`, and
`content: {"type":"text","text":"Synthetic API example"}`. Curl receives no `--location`
flag. Do not use `--verbose` in logs containing authorization headers.

Use `GET /v1/messages/{message_id}` or signed webhooks to observe the later result.
Webhook receivers must verify HMAC over the exact raw bytes and a bounded timestamp,
then deduplicate `event_id` durably before applying effects. Replay intentionally
keeps the same event and delivery IDs. See `docs/api-errors.md` and `docs/webhook-management.md`.
