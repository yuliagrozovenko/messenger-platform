"""Persist a send with its outbox, charged period and audit in one transaction."""
from uuid import uuid4

from sqlalchemy import insert

from . import models as m
from .inbox import allocate_message_link


async def enqueue_outbound(session, conversation, values, period_id, *, connection_id=None, generation=None,
                           counts_as_reply=True):
    """The caller holds the account mutex, has reserved quota and owns commit."""
    linkage = await allocate_message_link(session, conversation)
    if not counts_as_reply:
        linkage["reply_covers_incoming_sequence"] = 0
    message = (await session.execute(insert(m.messages).values(**values, **linkage)
        .returning(m.messages))).mappings().one()
    tenant, account, message_id = message["tenant_id"], message["account_id"], message["id"]
    await session.execute(insert(m.outbox).values(id=message["operation_id"], tenant_id=tenant,
        account_id=account, message_id=message_id, state="pending", connection_id=connection_id, generation=generation))
    await session.execute(insert(m.usage).values(id=uuid4(), tenant_id=tenant, account_id=account,
        message_id=message_id, state="reserved", billing_period_id=period_id))
    await session.execute(insert(m.audit).values(id=uuid4(), tenant_id=tenant,
        actor_key_id=message["api_key_id"], actor_user_id=message["actor_user_id"],
        action="message.accepted", object_id=message_id))
    return message
