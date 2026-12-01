import json
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select

from messenger_platform_api import models as m
from test_identity import identity_case as _identity_fixture, db_case as _db_fixture, PASSWORD

identity_case = _identity_fixture
db_case = _db_fixture


async def test_verification_resend_supersedes_old_token_without_account_disclosure(identity_case):
    case, client = identity_case, identity_case.client
    email = f'verify-{uuid4().hex}@example.com'
    assert (await client.post('/v1/auth/register', json={'email': email, 'password': PASSWORD})).status_code == 202
    async with case.engine.connect() as connection:
        case.users.append(await connection.scalar(select(m.users.c.id).where(m.users.c.email == email)))
    directory = Path(case.settings.development_mail_dir)
    before = set(directory.glob('*.json'))
    old_token = json.loads(next(iter(before)).read_text())['token']
    requested = await client.post('/v1/auth/verification-request', json={'email': email})
    assert requested.status_code == 202
    new_file = (set(directory.glob('*.json')) - before).pop()
    new_token = json.loads(new_file.read_text())['token']
    assert (await client.post('/v1/auth/verify-email', json={'token': old_token})).status_code == 400
    assert (await client.post('/v1/auth/verify-email', json={'token': new_token})).status_code == 200
    after = set(directory.glob('*.json'))
    verified = await client.post('/v1/auth/verification-request', json={'email': email})
    absent = await client.post('/v1/auth/verification-request', json={'email': 'absent@example.com'})
    assert verified.status_code == absent.status_code == requested.status_code == 202
    assert verified.json() == absent.json() == requested.json()
    assert set(directory.glob('*.json')) == after
