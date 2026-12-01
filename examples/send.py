"""One explicit send. Keep the same --idempotency-key after an uncertain response."""
import argparse
import json
import os
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chat-id', default='synthetic-example-chat')
    parser.add_argument('--text', default='Synthetic API example')
    parser.add_argument('--idempotency-key', default=str(uuid4()))
    args = parser.parse_args()
    base = os.getenv('MP_API_URL', 'http://127.0.0.1:8000').rstrip('/')
    url = urlsplit(base)
    if url.username or url.password or url.query or url.fragment or url.path:
        raise SystemExit('MP_API_URL must be an origin without credentials or path')
    if url.scheme != 'https' and not (url.scheme == 'http' and url.hostname == '127.0.0.1'):
        raise SystemExit('Use HTTPS, or the explicit local development origin')
    account = str(UUID(os.environ['MP_ACCOUNT_ID']))
    key = os.environ['MP_API_KEY']
    # An idempotency key is not a credential. Save it with your own operation record.
    print(json.dumps({'idempotency_key': args.idempotency_key}))
    try:
        with httpx.Client(base_url=base, timeout=15, trust_env=False, follow_redirects=False) as client:
            response = client.post('/v1/messages', headers={'Authorization': 'Bearer ' + key,
                'Idempotency-Key': args.idempotency_key}, json={'account_id': account,
                'destination': {'chat_id': args.chat_id}, 'content': {'type': 'text', 'text': args.text}})
    except httpx.HTTPError:
        raise SystemExit('Response uncertain: retry the unchanged request with the same idempotency key') from None
    if response.status_code != 202:
        code = response.json().get('error', {}).get('code', 'request_failed')
        raise SystemExit(f'{response.status_code}: {code}')
    body = response.json()
    print(json.dumps({name: body[name] for name in ('message_id', 'operation_id', 'status')}))


if __name__ == '__main__':
    main()
