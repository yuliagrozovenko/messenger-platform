"""One-use, recipient-bound invitations with an atomic tenant-scoped email intent."""
import hmac
import secrets
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import EmailStr, SecretStr, Field
from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from . import models as m
from .billing_entitlements import (accept_invitation_seat, lock_subscription,
    release_invitation_seat, require_subscription, reserve_invitation_seat)
from .db import set_tenant
from .identity import current_user, digest, throttle
from .identity_mail import require_identity_mail, MailDeliveryError
from .invitation_mail import mail_values, terminate_mail, flush_local_invitation
from .management import Strict, MembershipUpdate, membership_administrator, management_deadlines, record
from .security import utcnow


class InviteCreate(MembershipUpdate):
    email: EmailStr


class InviteAccept(Strict):
    token: SecretStr = Field(min_length=100, max_length=200)


def parse_invitation(token):
    try:
        prefix, tenant, identifier, secret = token.split('_')
        if prefix != 'inv' or len(secret) != 64:
            raise ValueError
        return UUID(hex=tenant), UUID(hex=identifier)
    except ValueError:
        raise HTTPException(400, 'invitation_invalid') from None


async def recheck_actor_session(request, auth, actor):
    # A workspace mutex may have blocked after initial authentication. Recheck
    # the original cookie/CSRF session after acquiring it, before any mutation.
    current = await current_user(request)
    if current['id'] != auth.user_id or current['session_id'] != auth.session_id:
        raise HTTPException(401, 'session_invalid')
    if actor['role'] == 'owner' and not current['mfa_verified']:
        raise HTTPException(403, 'mfa_required')


def router(authenticate):
    routes = APIRouter(prefix='/v1/invitations', tags=['Workspace invitations'])

    @routes.post('', status_code=201)
    async def create(body: InviteCreate, request: Request, auth=Depends(authenticate)):
        try:
            require_identity_mail(request.app.state.settings)
        except MailDeliveryError:
            raise HTTPException(503, "email_delivery_not_configured") from None
        await throttle(request, 'invite:' + str(auth.user_id), 10)
        actor = await membership_administrator(auth)
        await recheck_actor_session(request, auth, actor)
        if body.revoked:
            raise HTTPException(422, 'invalid_request')
        if body.role == 'owner' and actor['role'] != 'owner':
            raise HTTPException(403, 'owner_required')
        if body.all_accounts and body.role in ('operator', 'supervisor'):
            raise HTTPException(422, 'explicit_account_scopes_required')
        accounts = set(body.account_ids)
        found = set((await auth.session.execute(select(m.accounts.c.id).where(m.accounts.c.id.in_(accounts)))).scalars())
        if found != accounts:
            raise HTTPException(404, 'not_found')
        email = str(body.email).lower()
        identifier = uuid4()
        token = f'inv_{auth.tenant_id.hex}_{identifier.hex}_{secrets.token_hex(32)}'
        superseded = (await auth.session.execute(select(m.invitations.c.id).where(
            m.invitations.c.email == email, m.invitations.c.used_at.is_(None),
            m.invitations.c.revoked_at.is_(None)).with_for_update())).scalars().all()
        subscription, period, now = await lock_subscription(auth.session, auth.tenant_id)
        now = await management_deadlines(auth, request, None, actor)
        require_subscription(subscription, period, now)
        await auth.session.execute(update(m.invitations).where(m.invitations.c.email == email,
            m.invitations.c.used_at.is_(None), m.invitations.c.revoked_at.is_(None))
            .values(revoked_at=now, **terminate_mail("canceled", "invitation_superseded")))
        for prior_id in superseded:
            await release_invitation_seat(auth.session, subscription, prior_id, now)
        expires = now + timedelta(hours=72)
        await auth.session.execute(insert(m.invitations).values(id=identifier, tenant_id=auth.tenant_id,
            email=email, verifier=digest(token), role=body.role, all_accounts=body.all_accounts,
            account_ids=sorted(accounts), invited_by_user_id=auth.user_id, expires_at=expires, created_at=now,
            **mail_values(request.app.state.settings, auth.tenant_id, identifier, email, token, expires)))
        await reserve_invitation_seat(auth.session, subscription, identifier, body.role, expires, now)
        await record(auth, 'invitation.created', identifier)
        require_subscription(subscription, period, await management_deadlines(auth, request, None, actor))
        await auth.session.commit()
        await flush_local_invitation(request, auth.tenant_id, identifier)
        return {'id': str(identifier), 'expires_at': expires, 'status': 'pending'}

    @routes.get('')
    async def list_invitations(auth=Depends(authenticate)):
        await membership_administrator(auth)
        fields = ('id', 'email', 'role', 'all_accounts', 'account_ids', 'expires_at', 'used_at', 'revoked_at',
                  'mail_state', 'mail_attempts', 'mail_delivered_at', 'mail_last_error')
        rows = (await auth.session.execute(select(*(m.invitations.c[name] for name in fields)))).mappings().all()
        return {'items': [dict(row) for row in rows]}

    @routes.delete('/{invitation_id}', status_code=204)
    async def revoke(invitation_id: UUID, request: Request, auth=Depends(authenticate)):
        actor = await membership_administrator(auth)
        await recheck_actor_session(request, auth, actor)
        found = await auth.session.scalar(select(m.invitations.c.id).where(m.invitations.c.id == invitation_id,
            m.invitations.c.used_at.is_(None)).with_for_update())
        if not found:
            raise HTTPException(404, 'not_found')
        subscription, _, now = await lock_subscription(auth.session, auth.tenant_id)
        now = await management_deadlines(auth, request, None, actor)
        await auth.session.execute(update(m.invitations).where(m.invitations.c.id == invitation_id)
            .values(revoked_at=now, **terminate_mail("canceled", "invitation_revoked")))
        await release_invitation_seat(auth.session, subscription, invitation_id, now)
        await record(auth, 'invitation.revoked', invitation_id)
        await management_deadlines(auth, request, None, actor)
        await auth.session.commit()

    @routes.post('/accept')
    async def accept(body: InviteAccept, request: Request, user=Depends(current_user)):
        await throttle(request, 'invite-accept:' + str(user['id']), 10)
        supplied = body.token.get_secret_value()
        tenant_id, identifier = parse_invitation(supplied)
        async with AsyncSession(request.app.state.engine) as session, session.begin():
            await set_tenant(session, tenant_id)
            # Shared lock order with every membership/invitation mutation.
            await session.execute(select(m.workspaces.c.id).with_for_update(key_share=True))
            # A logout/reset can revoke this identity session while this request
            # waits for the workspace lock. Keep the original cookie/CSRF context
            # and revalidate it before changing tenant membership.
            current = await current_user(request)
            if current['id'] != user['id'] or current['session_id'] != user['session_id']:
                raise HTTPException(401, 'session_invalid')
            user = current
            invitation = (await session.execute(select(m.invitations).where(m.invitations.c.id == identifier)
                .with_for_update())).mappings().first()
            if (not invitation or invitation['used_at'] or invitation['revoked_at']
                    or invitation['expires_at'] <= utcnow()
                    or not hmac.compare_digest(invitation['verifier'], digest(supplied))):
                raise HTTPException(400, 'invitation_invalid')
            if invitation['email'] != user['email']:
                raise HTTPException(403, 'invitation_recipient_mismatch')
            issuer = (await session.execute(select(m.memberships).where(
                m.memberships.c.user_id == invitation['invited_by_user_id'], m.memberships.c.revoked_at.is_(None))
                .with_for_update(read=True))).mappings().first()
            if (not issuer or not (issuer['role'] == 'owner' or (issuer['role'] == 'admin' and issuer['all_accounts']))
                    or (invitation['role'] == 'owner' and issuer['role'] != 'owner')):
                raise HTTPException(409, 'invitation_authorization_revoked')
            if invitation['role'] == 'owner' and not user['mfa_verified']:
                raise HTTPException(403, 'mfa_required')
            member = (await session.execute(select(m.memberships).where(m.memberships.c.user_id == user['id'])
                .with_for_update())).mappings().first()
            if member and not member['revoked_at']:
                raise HTTPException(409, 'membership_already_active')
            if member and invitation['created_at'] <= member['revoked_at']:
                raise HTTPException(409, 'invitation_predates_membership_revocation')
            values = dict(role=invitation['role'], all_accounts=invitation['all_accounts'],
                          account_ids=invitation['account_ids'], revoked_at=None)
            if member:
                await session.execute(update(m.memberships).where(m.memberships.c.id == member['id'])
                    .values(**values, access_generation=member['access_generation'] + 1))
                membership_id = member['id']
            else:
                membership_id = uuid4()
                await session.execute(insert(m.memberships).values(id=membership_id, tenant_id=tenant_id, user_id=user['id'], **values))
            subscription, period, now = await lock_subscription(session, tenant_id)
            current = await current_user(request)
            if current['id'] != user['id'] or current['session_id'] != user['session_id']:
                raise HTTPException(401, 'session_invalid')
            if invitation['role'] == 'owner' and not current['mfa_verified']:
                raise HTTPException(403, 'mfa_required')
            if invitation['expires_at'] <= now:
                raise HTTPException(400, 'invitation_invalid')
            require_subscription(subscription, period, now)
            await accept_invitation_seat(session, subscription, identifier, membership_id, invitation['role'], now)
            mail_update = terminate_mail("canceled", "invitation_used") if invitation["mail_state"] in ("pending", "dispatching") else {}
            await session.execute(update(m.invitations).where(m.invitations.c.id == identifier)
                .values(used_at=now, **mail_update))
            await session.execute(insert(m.audit).values(id=uuid4(), tenant_id=tenant_id,
                actor_user_id=user['id'], action='invitation.accepted', object_id=identifier))
            current = await current_user(request)
            if current['id'] != user['id'] or current['session_id'] != user['session_id']:
                raise HTTPException(401, 'session_invalid')
            if invitation['role'] == 'owner' and not current['mfa_verified']:
                raise HTTPException(403, 'mfa_required')
            now = await session.scalar(select(func.clock_timestamp()))
            if invitation['expires_at'] <= now:
                raise HTTPException(400, 'invitation_invalid')
            require_subscription(subscription, period, now)
        return {'workspace_id': str(tenant_id), 'role': invitation['role']}

    return routes
