"""Encrypted local backup and destructive-free restore rehearsal in a new temporary DB.

Never targets an existing database for restore/drop. Only this project's loopback
development database is accepted. Production/off-site backups need a separate runbook.
"""
import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import io
from importlib import import_module
import json
import os
from copy import deepcopy
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4
import zipfile

import asyncpg
from cryptography.fernet import Fernet
from sqlalchemy.engine import make_url

from local import environment, ROOT, WORK, PG
from inbox_storage_check import (OWNER as STORAGE_OWNER, TABLES as STORAGE_TABLES, SOURCE_READ_TABLES as STORAGE_SOURCE_READ_TABLES,
    reject_storage_probe, verify_storage_purge_rollback_probe)
# Preserve explicit0028 exports used by existing owned controllers. Routing in
# this controller goes exclusively through the exact-head dispatcher below.
from inbox_storage_check import (storage_protections as storage_protections,
    validate_storage_protections as validate_storage_protections,
    verify_storage_resource_meter as verify_storage_resource_meter)
from media_storage_0029_restore import verify_storage_purge_rollback_probe_0029
from storage_schema_dispatch import select_storage_checker

PAYMENT_TENANT_TABLES = ('billing_invoices', 'billing_payment_attempts', 'billing_payment_facts',
                         'billing_provider_object_mappings')
PAYMENT_MERCHANT_TABLES = ('billing_merchants', 'billing_fake_objects', 'billing_fake_events',
                           'billing_payment_raw_receipts')
PAYMENT_TABLES = (*PAYMENT_TENANT_TABLES, *PAYMENT_MERCHANT_TABLES)
PAYMENT_TRIGGERS = {
    'billing_invoices': 'billing_invoice_immutable',
    'billing_payment_attempts': 'billing_payment_attempt_immutable',
    'billing_payment_facts': 'billing_payment_fact_immutable',
    'billing_provider_object_mappings': 'billing_provider_mapping_immutable',
    'billing_fake_objects': 'billing_fake_object_immutable',
    'billing_fake_events': 'billing_fake_event_immutable',
    'billing_payment_raw_receipts': 'billing_payment_raw_immutable',
}
PAYMENT_FAKE_ROLE = 'messenger_billing_fake'
PAYMENT_INGRESS_ROLE = 'messenger_billing_ingress'
FINANCIAL_TENANT_TABLES = ('billing_refund_attempts', 'billing_refund_facts',
                           'billing_dispute_facts', 'billing_financial_blocks')
FINANCIAL_MERCHANT_TABLES = ('billing_fake_refunds', 'billing_fake_disputes')
FINANCIAL_TABLES = (*FINANCIAL_TENANT_TABLES, *FINANCIAL_MERCHANT_TABLES)
FINANCIAL_TRIGGERS = (
    ('billing_refund_attempts', 'billing_refund_attempt_immutable'),
    ('billing_refund_facts', 'billing_refund_fact_guard'),
    ('billing_refund_facts', 'billing_refund_fact_immutable'),
    ('billing_refund_facts', 'billing_refund_fact_pair_guard'),
    ('billing_dispute_facts', 'billing_dispute_fact_guard'),
    ('billing_dispute_facts', 'billing_dispute_fact_immutable'),
    ('billing_financial_blocks', 'billing_financial_block_guard'),
    ('billing_financial_blocks', 'billing_financial_block_immutable'),
    ('billing_fake_refunds', 'billing_fake_refund_immutable'),
    ('billing_fake_disputes', 'billing_fake_dispute_immutable'),
)
FINANCIAL_FUNCTIONS = ('billing_refund_attempt_guard', 'billing_refund_fact_guard',
    'billing_refund_fact_pair_guard', 'billing_dispute_fact_guard', 'billing_financial_block_guard',
    'billing_fake_refund_guard', 'billing_fake_dispute_guard')
SEALED_FINANCIAL_FUNCTIONS = frozenset(FINANCIAL_FUNCTIONS[:5])
FINANCIAL_SCOPED_CONSTRAINTS = {
    'fk_billing_refund_attempt_invoice': ('billing_refund_attempts',
        'FOREIGN KEY (tenant_id, subscription_id, invoice_id) REFERENCES billing_invoices(tenant_id, subscription_id, id)'),
    'fk_billing_refund_attempt_payment': ('billing_refund_attempts',
        'FOREIGN KEY (tenant_id, subscription_id, payment_attempt_id) REFERENCES billing_payment_attempts(tenant_id, subscription_id, id)'),
    'fk_billing_refund_fact_attempt': ('billing_refund_facts',
        'FOREIGN KEY (tenant_id, subscription_id, payment_attempt_id, invoice_id, refund_attempt_id) REFERENCES billing_refund_attempts(tenant_id, subscription_id, payment_attempt_id, invoice_id, id)'),
    'fk_billing_dispute_fact_invoice': ('billing_dispute_facts',
        'FOREIGN KEY (tenant_id, subscription_id, invoice_id) REFERENCES billing_invoices(tenant_id, subscription_id, id)'),
    'fk_billing_dispute_fact_payment': ('billing_dispute_facts',
        'FOREIGN KEY (tenant_id, subscription_id, payment_attempt_id) REFERENCES billing_payment_attempts(tenant_id, subscription_id, id)'),
    'fk_billing_financial_block_invoice': ('billing_financial_blocks',
        'FOREIGN KEY (tenant_id, subscription_id, invoice_id) REFERENCES billing_invoices(tenant_id, subscription_id, id)'),
    'fk_billing_financial_block_refund': ('billing_financial_blocks',
        'FOREIGN KEY (tenant_id, subscription_id, invoice_id, refund_fact_id) REFERENCES billing_refund_facts(tenant_id, subscription_id, invoice_id, id)'),
    'fk_billing_financial_block_dispute': ('billing_financial_blocks',
        'FOREIGN KEY (tenant_id, subscription_id, invoice_id, dispute_fact_id) REFERENCES billing_dispute_facts(tenant_id, subscription_id, invoice_id, id)'),
    'fk_billing_fake_refund_payment': ('billing_fake_refunds',
        'FOREIGN KEY (merchant_id, payment_object_id) REFERENCES billing_fake_objects(merchant_id, id)'),
    'fk_billing_fake_dispute_payment': ('billing_fake_disputes',
        'FOREIGN KEY (merchant_id, payment_object_id) REFERENCES billing_fake_objects(merchant_id, id)'),
}

REALTIME_TABLES = ('inbox_refresh_streams',
 'inbox_refresh_events',
 'inbox_realtime_budgets',
 'inbox_stream_connections',
 'inbox_presence')
REALTIME_MAINTENANCE_ROLE = 'messenger_inbox_realtime_maintenance'
REALTIME_FUNCTIONS = ('inbox_refresh_stream_guard',
 'inbox_refresh_stream_counted_guard',
 'inbox_refresh_event_guard',
 'inbox_refresh_event_immutable',
 'inbox_realtime_budget_guard',
 'inbox_stream_connection_guard',
 'inbox_presence_guard',
 'inbox_realtime_compact')
REALTIME_TRIGGERS = (('inbox_refresh_streams', 'inbox_refresh_stream_guard'),
 ('inbox_refresh_streams', 'inbox_refresh_stream_counted_guard'),
 ('inbox_refresh_events', 'inbox_refresh_event_guard'),
 ('inbox_refresh_events', 'inbox_refresh_event_immutable'),
 ('inbox_realtime_budgets', 'inbox_realtime_budget_guard'),
 ('inbox_stream_connections', 'inbox_stream_connection_guard'),
 ('inbox_presence', 'inbox_presence_guard'))
REALTIME_SCOPED_CONSTRAINTS = {'fk_inbox_presence_actor': ('inbox_presence',
                             'FOREIGN KEY (tenant_id, membership_id, user_id) REFERENCES '
                             'memberships(tenant_id, id, user_id)'),
 'fk_inbox_presence_connection': ('inbox_presence',
                                  'FOREIGN KEY (tenant_id, account_id, connection_id, membership_id, '
                                  'user_id, membership_generation, session_id) REFERENCES '
                                  'inbox_stream_connections(tenant_id, account_id, id, membership_id, '
                                  'user_id, membership_generation, session_id)'),
 'fk_inbox_presence_conversation': ('inbox_presence',
                                    'FOREIGN KEY (tenant_id, account_id, conversation_id) REFERENCES '
                                    'conversations(tenant_id, account_id, id)'),
 'fk_inbox_refresh_event_stream': ('inbox_refresh_events',
                                   'FOREIGN KEY (tenant_id, account_id, stream_id) REFERENCES '
                                   'inbox_refresh_streams(tenant_id, account_id, id)'),
 'fk_inbox_refresh_stream_account': ('inbox_refresh_streams',
                                     'FOREIGN KEY (tenant_id, account_id) REFERENCES '
                                     'messenger_accounts(tenant_id, id)'),
 'fk_inbox_refresh_stream_actor': ('inbox_refresh_streams',
                                   'FOREIGN KEY (tenant_id, membership_id, user_id) REFERENCES '
                                   'memberships(tenant_id, id, user_id)'),
 'fk_inbox_stream_connection_account': ('inbox_stream_connections',
                                        'FOREIGN KEY (tenant_id, account_id) REFERENCES '
                                        'messenger_accounts(tenant_id, id)'),
 'fk_inbox_stream_connection_actor': ('inbox_stream_connections',
                                      'FOREIGN KEY (tenant_id, membership_id, user_id) REFERENCES '
                                      'memberships(tenant_id, id, user_id)'),
 'fk_inbox_stream_connection_personal': ('inbox_stream_connections',
                                         'FOREIGN KEY (tenant_id, account_id, personal_stream_id, '
                                         'membership_id, user_id, membership_generation) REFERENCES '
                                         'inbox_refresh_streams(tenant_id, account_id, id, membership_id, '
                                         'user_id, membership_generation)'),
 'fk_inbox_stream_connection_shared': ('inbox_stream_connections',
                                       'FOREIGN KEY (tenant_id, account_id, shared_stream_id) REFERENCES '
                                       'inbox_refresh_streams(tenant_id, account_id, id)')}
REALTIME_COLUMNS = {'inbox_presence': ('id',
                    'tenant_id',
                    'account_id',
                    'connection_id',
                    'conversation_id',
                    'membership_id',
                    'user_id',
                    'membership_generation',
                    'session_id',
                    'viewing',
                    'typing',
                    'heartbeat_sequence',
                    'view_expires_at',
                    'typing_expires_at',
                    'synthetic',
                    'created_at',
                    'updated_at'),
 'inbox_realtime_budgets': ('tenant_id',
                            'event_rows',
                            'retained_bytes',
                            'stream_rows',
                            'connection_rows',
                            'presence_rows',
                            'policy_version',
                            'updated_at',
                            'policy_sequence'),
 'inbox_refresh_events': ('id',
                          'tenant_id',
                          'account_id',
                          'stream_id',
                          'sequence',
                          'reload_mask',
                          'metadata_bytes',
                          'occurred_at',
                          'synthetic',
                          'created_at'),
 'inbox_refresh_streams': ('id',
                           'tenant_id',
                           'account_id',
                           'kind',
                           'membership_id',
                           'user_id',
                           'membership_generation',
                           'next_sequence',
                           'retained_floor',
                           'event_rows',
                           'retained_bytes',
                           'is_counted',
                           'synthetic',
                           'created_at',
                           'updated_at'),
 'inbox_stream_connections': ('id',
                              'tenant_id',
                              'account_id',
                              'membership_id',
                              'user_id',
                              'membership_generation',
                              'session_id',
                              'mfa_generation',
                              'recovery_generation',
                              'shared_stream_id',
                              'personal_stream_id',
                              'process_key',
                              'version',
                              'expires_at',
                              'hard_expires_at',
                              'closed_at',
                              'synthetic',
                              'created_at',
                              'updated_at')}
REALTIME_FUNCTION_BODY_HASHES = {'inbox_presence_guard': '26428ff0899946a9f0aa43a678314d2448faccff6da49cb3344905132d8631df',
 'inbox_realtime_budget_guard': '62d920f03d6bb425ba42762811b93341d9ea44475254db09cc5d7195dbe66d7a',
 'inbox_realtime_compact': 'ff8f804299bda10df8ed179b17e272381dbd402d8a524291110199a45cc69832',
 'inbox_refresh_event_guard': '2489fcbf2690231f62eefe71ebf98800246cb34fca427dd956eb255b7b53ab67',
 'inbox_refresh_event_immutable': '889cee514cdf8c605a63fcb7f52cfc288e2ae7d7278906b6396a6b266f145699',
 'inbox_refresh_stream_counted_guard': '1713cee185014a6331d7108fff98eb3d4f3cbd980d15bffaca42befdc2ad1285',
 'inbox_refresh_stream_guard': '92a576bd9caab3d9ca2f4233e8c8649c38770bd2567a81bae54c691893506828',
 'inbox_stream_connection_guard': '3ed5467f0cbf4b9dc2f220670a9621a99bca465604c29da8a09df6beddbfef6b'}
REALTIME_COLUMN_ATTRIBUTES = {('inbox_presence', 'account_id'): ('uuid', True),
 ('inbox_presence', 'connection_id'): ('uuid', True),
 ('inbox_presence', 'conversation_id'): ('uuid', True),
 ('inbox_presence', 'created_at'): ('timestamp with time zone', True),
 ('inbox_presence', 'heartbeat_sequence'): ('bigint', True),
 ('inbox_presence', 'id'): ('uuid', True),
 ('inbox_presence', 'membership_generation'): ('bigint', True),
 ('inbox_presence', 'membership_id'): ('uuid', True),
 ('inbox_presence', 'session_id'): ('uuid', True),
 ('inbox_presence', 'synthetic'): ('boolean', True),
 ('inbox_presence', 'tenant_id'): ('uuid', True),
 ('inbox_presence', 'typing'): ('text', True),
 ('inbox_presence', 'typing_expires_at'): ('timestamp with time zone', False),
 ('inbox_presence', 'updated_at'): ('timestamp with time zone', True),
 ('inbox_presence', 'user_id'): ('uuid', True),
 ('inbox_presence', 'view_expires_at'): ('timestamp with time zone', True),
 ('inbox_presence', 'viewing'): ('boolean', True),
 ('inbox_realtime_budgets', 'connection_rows'): ('bigint', True),
 ('inbox_realtime_budgets', 'event_rows'): ('bigint', True),
 ('inbox_realtime_budgets', 'policy_sequence'): ('bigint', True),
 ('inbox_realtime_budgets', 'policy_version'): ('integer', True),
 ('inbox_realtime_budgets', 'presence_rows'): ('bigint', True),
 ('inbox_realtime_budgets', 'retained_bytes'): ('bigint', True),
 ('inbox_realtime_budgets', 'stream_rows'): ('bigint', True),
 ('inbox_realtime_budgets', 'tenant_id'): ('uuid', True),
 ('inbox_realtime_budgets', 'updated_at'): ('timestamp with time zone', True),
 ('inbox_refresh_events', 'account_id'): ('uuid', True),
 ('inbox_refresh_events', 'created_at'): ('timestamp with time zone', True),
 ('inbox_refresh_events', 'id'): ('uuid', True),
 ('inbox_refresh_events', 'metadata_bytes'): ('smallint', True),
 ('inbox_refresh_events', 'occurred_at'): ('timestamp with time zone', True),
 ('inbox_refresh_events', 'reload_mask'): ('smallint', True),
 ('inbox_refresh_events', 'sequence'): ('bigint', True),
 ('inbox_refresh_events', 'stream_id'): ('uuid', True),
 ('inbox_refresh_events', 'synthetic'): ('boolean', True),
 ('inbox_refresh_events', 'tenant_id'): ('uuid', True),
 ('inbox_refresh_streams', 'account_id'): ('uuid', True),
 ('inbox_refresh_streams', 'created_at'): ('timestamp with time zone', True),
 ('inbox_refresh_streams', 'event_rows'): ('bigint', True),
 ('inbox_refresh_streams', 'id'): ('uuid', True),
 ('inbox_refresh_streams', 'is_counted'): ('boolean', True),
 ('inbox_refresh_streams', 'kind'): ('text', True),
 ('inbox_refresh_streams', 'membership_generation'): ('bigint', False),
 ('inbox_refresh_streams', 'membership_id'): ('uuid', False),
 ('inbox_refresh_streams', 'next_sequence'): ('bigint', True),
 ('inbox_refresh_streams', 'retained_bytes'): ('bigint', True),
 ('inbox_refresh_streams', 'retained_floor'): ('bigint', True),
 ('inbox_refresh_streams', 'synthetic'): ('boolean', True),
 ('inbox_refresh_streams', 'tenant_id'): ('uuid', True),
 ('inbox_refresh_streams', 'updated_at'): ('timestamp with time zone', True),
 ('inbox_refresh_streams', 'user_id'): ('uuid', False),
 ('inbox_stream_connections', 'account_id'): ('uuid', True),
 ('inbox_stream_connections', 'closed_at'): ('timestamp with time zone', False),
 ('inbox_stream_connections', 'created_at'): ('timestamp with time zone', True),
 ('inbox_stream_connections', 'expires_at'): ('timestamp with time zone', True),
 ('inbox_stream_connections', 'hard_expires_at'): ('timestamp with time zone', True),
 ('inbox_stream_connections', 'id'): ('uuid', True),
 ('inbox_stream_connections', 'membership_generation'): ('bigint', True),
 ('inbox_stream_connections', 'membership_id'): ('uuid', True),
 ('inbox_stream_connections', 'mfa_generation'): ('bigint', True),
 ('inbox_stream_connections', 'personal_stream_id'): ('uuid', True),
 ('inbox_stream_connections', 'process_key'): ('character varying(64)', True),
 ('inbox_stream_connections', 'recovery_generation'): ('bigint', True),
 ('inbox_stream_connections', 'session_id'): ('uuid', True),
 ('inbox_stream_connections', 'shared_stream_id'): ('uuid', True),
 ('inbox_stream_connections', 'synthetic'): ('boolean', True),
 ('inbox_stream_connections', 'tenant_id'): ('uuid', True),
 ('inbox_stream_connections', 'updated_at'): ('timestamp with time zone', True),
 ('inbox_stream_connections', 'user_id'): ('uuid', True),
 ('inbox_stream_connections', 'version'): ('bigint', True)}
REALTIME_CAPABILITIES = (*REALTIME_FUNCTIONS, 'inbox_purge_expired')

COLLABORATION_TABLES = (
    'inbox_notes',
    'inbox_note_revisions',
    'inbox_note_mentions',
    'inbox_mention_receipts',
    'inbox_labels',
    'conversation_labels',
    'inbox_saved_replies',
    'inbox_saved_reply_revisions',
    'inbox_read_markers',
    'inbox_changes',
    'inbox_resource_usage',
)
COLLABORATION_MAINTENANCE_ROLE = 'messenger_inbox_maintenance'
COLLABORATION_FUNCTIONS = ('inbox_evidence_immutable', 'inbox_revision_guard', 'inbox_note_guard',
    'inbox_catalog_guard', 'inbox_current_revision_guard', 'inbox_revision_insert_guard',
    'inbox_mention_insert_guard', 'inbox_marker_guard', 'inbox_link_guard', 'inbox_resource_guard',
    'inbox_attention_guard', 'inbox_membership_generation_guard', 'inbox_attention_evidence_guard',
    'inbox_purge_expired')
COLLABORATION_TRIGGERS = (
    ('inbox_notes', 'inbox_note_guard'),
    ('inbox_notes', 'inbox_current_revision_guard'),
    ('inbox_note_revisions', 'inbox_note_revision_immutable'),
    ('inbox_note_revisions', 'inbox_note_revision_insert'),
    ('inbox_note_revisions', 'inbox_current_revision_guard'),
    ('inbox_note_mentions', 'inbox_note_mention_immutable'),
    ('inbox_note_mentions', 'inbox_note_mention_insert'),
    ('inbox_mention_receipts', 'inbox_mention_receipt_guard'),
    ('inbox_labels', 'inbox_label_guard'),
    ('conversation_labels', 'inbox_label_link_guard'),
    ('inbox_saved_replies', 'inbox_saved_reply_guard'),
    ('inbox_saved_replies', 'inbox_current_revision_guard'),
    ('inbox_saved_reply_revisions', 'inbox_saved_reply_revision_immutable'),
    ('inbox_saved_reply_revisions', 'inbox_saved_reply_revision_insert'),
    ('inbox_saved_reply_revisions', 'inbox_current_revision_guard'),
    ('inbox_read_markers', 'inbox_read_marker_guard'),
    ('inbox_changes', 'inbox_change_immutable'),
    ('inbox_resource_usage', 'inbox_resource_guard'),
    ('messages', 'inbox_message_coverage_guard'),
    ('messenger_accounts', 'inbox_account_sequence_guard'),
    ('conversations', 'inbox_conversation_attention_guard'),
    ('memberships', 'inbox_membership_generation_guard'),
    ('messages', 'inbox_attention_evidence_guard'),
    ('conversations', 'inbox_attention_evidence_guard'),
)
COLLABORATION_SCOPED_CONSTRAINTS = {
    'fk_inbox_note_author': ('inbox_notes', 'FOREIGN KEY (tenant_id, author_membership_id, author_user_id) REFERENCES memberships(tenant_id, id, user_id)'),
    'fk_inbox_note_conversation': ('inbox_notes', 'FOREIGN KEY (tenant_id, account_id, conversation_id) REFERENCES conversations(tenant_id, account_id, id)'),
    'fk_inbox_note_revision_actor': ('inbox_note_revisions', 'FOREIGN KEY (tenant_id, actor_membership_id, actor_user_id) REFERENCES memberships(tenant_id, id, user_id)'),
    'fk_inbox_note_revision_note': ('inbox_note_revisions', 'FOREIGN KEY (tenant_id, account_id, conversation_id, note_id) REFERENCES inbox_notes(tenant_id, account_id, conversation_id, id)'),
    'fk_inbox_mention_revision': ('inbox_note_mentions', 'FOREIGN KEY (tenant_id, account_id, conversation_id, note_id, version) REFERENCES inbox_note_revisions(tenant_id, account_id, conversation_id, note_id, version)'),
    'fk_inbox_mention_target': ('inbox_note_mentions', 'FOREIGN KEY (tenant_id, target_membership_id, target_user_id) REFERENCES memberships(tenant_id, id, user_id)'),
    'fk_inbox_receipt_mention': ('inbox_mention_receipts', 'FOREIGN KEY (tenant_id, account_id, mention_id, target_membership_id, target_membership_generation, target_user_id) REFERENCES inbox_note_mentions(tenant_id, account_id, id, target_membership_id, target_membership_generation, target_user_id)'),
    'fk_inbox_receipt_target': ('inbox_mention_receipts', 'FOREIGN KEY (tenant_id, target_membership_id, target_user_id) REFERENCES memberships(tenant_id, id, user_id)'),
    'fk_inbox_label_account': ('inbox_labels', 'FOREIGN KEY (tenant_id, account_id) REFERENCES messenger_accounts(tenant_id, id)'),
    'fk_inbox_label_creator': ('inbox_labels', 'FOREIGN KEY (tenant_id, creator_membership_id, creator_user_id) REFERENCES memberships(tenant_id, id, user_id)'),
    'fk_conversation_label_actor': ('conversation_labels', 'FOREIGN KEY (tenant_id, actor_membership_id, actor_user_id) REFERENCES memberships(tenant_id, id, user_id)'),
    'fk_conversation_label_conversation': ('conversation_labels', 'FOREIGN KEY (tenant_id, account_id, conversation_id) REFERENCES conversations(tenant_id, account_id, id)'),
    'fk_conversation_label_label': ('conversation_labels', 'FOREIGN KEY (tenant_id, account_id, label_id) REFERENCES inbox_labels(tenant_id, account_id, id)'),
    'fk_inbox_saved_reply_account': ('inbox_saved_replies', 'FOREIGN KEY (tenant_id, account_id) REFERENCES messenger_accounts(tenant_id, id)'),
    'fk_inbox_saved_reply_creator': ('inbox_saved_replies', 'FOREIGN KEY (tenant_id, creator_membership_id, creator_user_id) REFERENCES memberships(tenant_id, id, user_id)'),
    'fk_inbox_saved_reply_revision_actor': ('inbox_saved_reply_revisions', 'FOREIGN KEY (tenant_id, actor_membership_id, actor_user_id) REFERENCES memberships(tenant_id, id, user_id)'),
    'fk_inbox_saved_reply_revision_reply': ('inbox_saved_reply_revisions', 'FOREIGN KEY (tenant_id, account_id, saved_reply_id) REFERENCES inbox_saved_replies(tenant_id, account_id, id)'),
    'fk_inbox_read_marker_actor': ('inbox_read_markers', 'FOREIGN KEY (tenant_id, membership_id, user_id) REFERENCES memberships(tenant_id, id, user_id)'),
    'fk_inbox_read_marker_conversation': ('inbox_read_markers', 'FOREIGN KEY (tenant_id, account_id, conversation_id) REFERENCES conversations(tenant_id, account_id, id)'),
    'fk_inbox_change_account': ('inbox_changes', 'FOREIGN KEY (tenant_id, account_id) REFERENCES messenger_accounts(tenant_id, id)'),
    'fk_inbox_change_actor': ('inbox_changes', 'FOREIGN KEY (tenant_id, actor_membership_id, actor_user_id) REFERENCES memberships(tenant_id, id, user_id)'),
    'fk_inbox_change_conversation': ('inbox_changes', 'FOREIGN KEY (tenant_id, account_id, conversation_id) REFERENCES conversations(tenant_id, account_id, id)'),
    'fk_inbox_change_label': ('inbox_changes', 'FOREIGN KEY (tenant_id, account_id, label_id) REFERENCES inbox_labels(tenant_id, account_id, id)'),
    'fk_inbox_change_note': ('inbox_changes', 'FOREIGN KEY (tenant_id, account_id, conversation_id, note_id) REFERENCES inbox_notes(tenant_id, account_id, conversation_id, id)'),
    'fk_inbox_change_reply': ('inbox_changes', 'FOREIGN KEY (tenant_id, account_id, saved_reply_id) REFERENCES inbox_saved_replies(tenant_id, account_id, id)'),
}
COLLABORATION_IMMUTABLE_TABLES = frozenset(('inbox_note_revisions', 'inbox_note_mentions',
    'inbox_saved_reply_revisions', 'inbox_changes'))

ALL_BILLING_EVIDENCE_TABLES = (*PAYMENT_TABLES, *FINANCIAL_TABLES)
ALL_TENANT_EVIDENCE_TABLES = (*PAYMENT_TENANT_TABLES, *FINANCIAL_TENANT_TABLES)


def _boolean_parts(expression, operator):
    """Split only unquoted SQL Boolean operators outside every parenthesis."""
    parts, start, depth, quote, position = [], 0, 0, None, 0
    while position < len(expression):
        char = expression[position]
        if quote:
            if char == quote:
                if position + 1 < len(expression) and expression[position + 1] == quote:
                    position += 2
                    continue
                quote = None
        elif char in "'\"":
            quote = char
        elif char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
            if depth < 0:
                raise ValueError('invalid_catalog_check_expression')
        elif depth == 0 and expression[position:position+len(operator)] == operator:
            before = expression[position-1] if position else ''
            after = expression[position+len(operator):position+len(operator)+1]
            if not (before.isalnum() or before in '_$') and not (after.isalnum() or after in '_$'):
                parts.append(expression[start:position].strip())
                position += len(operator)
                start = position
                continue
        position += 1
    if quote or depth != 0:
        raise ValueError('invalid_catalog_check_expression')
    return [*parts, expression[start:].strip()] if parts else [expression]


def canonical_check_definition(definition):
    """Flatten associative AND/OR only; leaves and mixed grouping remain exact.

pg_dump reparses BETWEEN-expanded nested AND nodes into one AND node. Removing
all parentheses would also erase security-relevant mixed AND/OR precedence.
This bounded catalog parser keeps SQL literals/casts/functions opaque and uses
an explicit Boolean tree. Unsupported CASE/escaped-string syntax fails closed
to exact original-text comparison rather than guessing semantic equivalence.
"""
    if (not definition.startswith('CHECK ') or 'CASE ' in definition or "E'" in definition
            or '$$' in definition or len(definition) > 65536):
        return definition

    def tree(expression):
        expression = expression.strip()
        while expression.startswith('(') and expression.endswith(')'):
            candidate = expression[1:-1]
            try:
                _boolean_parts(candidate, 'OR')
            except ValueError:
                break  # The first/last parentheses do not enclose the whole expression.
            expression = candidate.strip()
        for operator in ('OR', 'AND'):
            parts = _boolean_parts(expression, operator)
            if len(parts) > 1:
                children = []
                for part in parts:
                    child = tree(part)
                    children.extend(child[1:]) if child[0] == operator else children.append(child)
                return [operator, *children]
        return ['leaf', expression]

    try:
        return json.dumps(tree(definition[6:]), separators=(',', ':'))
    except (ValueError, RecursionError):
        return definition


def comparable_financial_protections(protections):
    result = deepcopy(protections)
    for row in result['constraints']:
        if row['contype'] == 'c':
            row['definition'] = canonical_check_definition(row['definition'])
    return result


def comparable_storage_protections(protections):
    result = deepcopy(protections)
    for row in result['constraints']:
        if row['kind'] == 'c':
            row['definition'] = canonical_check_definition(row['definition'])
    return result


def identifier(value):
    return '"' + value.replace('"', '""') + '"'


def parameters(url, database=None):
    value = make_url(url)
    return dict(host=value.host, port=value.port, user=value.username,
                password=value.password, database=database or value.database)


def pg_environment(args):
    return {**os.environ, 'PGHOST': args['host'], 'PGPORT': str(args['port']),
            'PGUSER': args['user'], 'PGPASSWORD': args['password']}


async def command(executable, arguments, env, input_bytes=None):
    result = await asyncio.to_thread(subprocess.run, [str(executable), *arguments], env=env,
        input=input_bytes, capture_output=True, timeout=120, cwd=ROOT)
    if result.returncode:
        # Never echo SQL/data, connection secrets, or raw tool stderr.
        raise RuntimeError(f'{Path(executable).name} failed with exit code {result.returncode}')
    return result.stdout


async def counts(connection):
    names = await connection.fetch("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
    return {row['tablename']: await connection.fetchval('SELECT count(*) FROM ' + identifier(row['tablename'])) for row in names}


async def fingerprints(connection, tables):
    # Deterministic JSONB ordering avoids row/column physical storage assumptions.
    # Only digests enter the encrypted manifest; rows and credentials never print.
    result = {}
    for name in tables:
        checksum = hashlib.sha256()
        rows = await connection.fetch('SELECT to_jsonb(t)::text AS body FROM ' + identifier(name)
                                      + ' AS t ORDER BY to_jsonb(t)::text')
        for row in rows:
            encoded = row['body'].encode('utf-8')
            checksum.update(len(encoded).to_bytes(8, 'big'))
            checksum.update(encoded)
        result[name] = checksum.hexdigest()
    return result


async def payment_protections(connection):
    """Definitions contain no row payloads, role passwords or merchant secrets."""
    tables = await connection.fetch("""SELECT relname,relrowsecurity,relforcerowsecurity FROM pg_class
        WHERE relnamespace='public'::regnamespace AND relname=ANY($1::text[]) ORDER BY relname""", PAYMENT_TABLES)
    triggers = await connection.fetch("""SELECT c.relname,t.tgname,t.tgenabled::text AS tgenabled,
        pg_get_triggerdef(t.oid) AS trigger_definition,pg_get_functiondef(t.tgfoid) AS function_definition
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        WHERE c.relnamespace='public'::regnamespace AND t.tgname=ANY($1::text[])
        ORDER BY c.relname,t.tgname""", list(PAYMENT_TRIGGERS.values()))
    policies = await connection.fetch("""SELECT tablename,policyname,permissive,roles,cmd,qual,with_check
        FROM pg_policies WHERE schemaname='public' AND tablename=ANY($1::text[])
        ORDER BY tablename,policyname""", PAYMENT_TABLES)
    intent = await connection.fetch("""SELECT conname,condeferrable,condeferred,pg_get_constraintdef(oid) AS definition
        FROM pg_constraint WHERE conrelid='public.billing_subscriptions'::regclass
        AND conname='fk_billing_subscription_current_intent'""")
    return {'tables': [dict(row) for row in tables], 'triggers': [dict(row) for row in triggers],
            'policies': [dict(row) for row in policies], 'current_intent': [dict(row) for row in intent]}


async def payment_scope_counts(connection):
    merchants = await connection.fetch('SELECT id FROM billing_merchants ORDER BY id')
    merchant_counts = {}
    for merchant in merchants:
        merchant_counts[str(merchant['id'])] = {table: await connection.fetchval(
            'SELECT count(*) FROM ' + identifier(table) + ' WHERE merchant_id=$1', merchant['id'])
            for table in (*PAYMENT_MERCHANT_TABLES[1:], *FINANCIAL_MERCHANT_TABLES, 'billing_provider_object_mappings')}
    tenants = await connection.fetch('SELECT DISTINCT tenant_id FROM billing_invoices ORDER BY tenant_id')
    tenant_counts = {}
    for tenant in tenants:
        tenant_counts[str(tenant['tenant_id'])] = {table: await connection.fetchval(
            'SELECT count(*) FROM ' + identifier(table) + ' WHERE tenant_id=$1', tenant['tenant_id'])
            for table in ALL_TENANT_EVIDENCE_TABLES}
    return {'merchants': merchant_counts, 'tenants': tenant_counts}


async def financial_protections(connection):
    tables = await connection.fetch("""SELECT relname,relrowsecurity,relforcerowsecurity FROM pg_class
        WHERE relnamespace='public'::regnamespace AND relname=ANY($1::text[]) ORDER BY relname""", FINANCIAL_TABLES)
    triggers = await connection.fetch("""SELECT c.relname,t.tgname,t.tgenabled::text AS tgenabled,
        t.tgdeferrable,t.tginitdeferred,pg_get_triggerdef(t.oid) AS trigger_definition,
        pg_get_functiondef(t.tgfoid) AS function_definition
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        WHERE c.relnamespace='public'::regnamespace AND t.tgname=ANY($1::text[])
        ORDER BY c.relname,t.tgname""", [trigger for _, trigger in FINANCIAL_TRIGGERS])
    functions = await connection.fetch("""SELECT p.proname,p.prosecdef,p.proconfig,r.rolname AS owner,
        pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        p.prorettype::regtype::text AS return_type,l.lanname AS language,p.prokind::text AS kind,
        pg_get_functiondef(p.oid) AS definition,
        EXISTS (SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) acl
            WHERE acl.grantee=0 AND acl.privilege_type='EXECUTE') AS public_execute
        FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_language l ON l.oid=p.prolang
        WHERE p.pronamespace='public'::regnamespace AND p.proname=ANY($1::text[]) ORDER BY p.proname""",
        FINANCIAL_FUNCTIONS)
    policies = await connection.fetch("""SELECT tablename,policyname,permissive,roles,cmd,qual,with_check
        FROM pg_policies WHERE schemaname='public' AND tablename=ANY($1::text[])
        ORDER BY tablename,policyname""", FINANCIAL_TABLES)
    constraints = await connection.fetch("""SELECT c.relname,k.conname,k.contype::text AS contype,
        k.condeferrable,k.condeferred,pg_get_constraintdef(k.oid) AS definition
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY($1::text[]) ORDER BY c.relname,k.conname""",
        FINANCIAL_TABLES)
    return {'tables': [dict(row) for row in tables], 'triggers': [dict(row) for row in triggers],
        'functions': [dict(row) for row in functions], 'policies': [dict(row) for row in policies],
        'constraints': [dict(row) for row in constraints]}


def validate_financial_protections(protections, administrator, restricted_roles):
    """Reject insecure source/restore equality, not just a changed fingerprint."""
    assert {row['relname'] for row in protections['tables']} == set(FINANCIAL_TABLES)
    assert len(protections['tables']) == len(FINANCIAL_TABLES)
    assert all(row['relrowsecurity'] and row['relforcerowsecurity'] for row in protections['tables'])
    assert {(row['relname'], row['tgname']) for row in protections['triggers']} == set(FINANCIAL_TRIGGERS)
    assert len(protections['triggers']) == len(FINANCIAL_TRIGGERS)
    assert all(row['tgenabled'] == 'O' for row in protections['triggers'])
    pair = [row for row in protections['triggers'] if row['tgname'] == 'billing_refund_fact_pair_guard']
    assert len(pair) == 1 and pair[0]['tgdeferrable'] and pair[0]['tginitdeferred']
    assert {row['proname'] for row in protections['functions']} == set(FINANCIAL_FUNCTIONS)
    assert len(protections['functions']) == len(FINANCIAL_FUNCTIONS)
    assert administrator not in restricted_roles
    for row in protections['functions']:
        assert row['prosecdef'] is (row['proname'] in SEALED_FINANCIAL_FUNCTIONS)
        assert row['proconfig'] == ['search_path=pg_catalog, public']
        assert row['owner'] == administrator and not row['public_execute']
        assert row['identity_arguments'] == '' and row['return_type'] == 'trigger'
        assert row['language'] == 'plpgsql' and row['kind'] == 'f'
        definition = row['definition']
        assert not re.search(r'\bEXECUTE\b|\bpg_temp\b', definition, re.IGNORECASE)
        assert not re.search(r'\b(?:FROM|JOIN|UPDATE|INTO|ON)\s+(?!public\.)billing_[a-z_]+\b',
            definition, re.IGNORECASE)
        assert not re.search(r'(?<!public\.)\bbilling_[a-z_]+%ROWTYPE', definition, re.IGNORECASE)
    assert {row['tablename'] for row in protections['policies']} == set(FINANCIAL_TABLES)
    assert len(protections['policies']) == len(FINANCIAL_TABLES)
    for row in protections['policies']:
        tenant = row['tablename'] in FINANCIAL_TENANT_TABLES
        assert row['policyname'] == ('tenant_boundary' if tenant else 'merchant_boundary')
        assert row['roles'] == [restricted_roles[0] if tenant else PAYMENT_FAKE_ROLE]
        assert row['permissive'] == 'PERMISSIVE' and row['cmd'] == 'ALL'
        assert row['qual'] == row['with_check']
        column, context = ('tenant_id', 'app.tenant_id') if tenant else ('merchant_id', 'app.billing_merchant_id')
        expression = re.sub(r'\s+|[()]|::text\b', '', row['qual'])
        assert expression == column + "=NULLIFcurrent_setting'" + context + "',true,''::uuid"
    assert {row['relname'] for row in protections['constraints']} == set(FINANCIAL_TABLES)
    for name, (table, definition) in FINANCIAL_SCOPED_CONSTRAINTS.items():
        rows = [row for row in protections['constraints'] if row['conname'] == name and row['relname'] == table]
        assert len(rows) == 1 and rows[0]['contype'] == 'f'
        assert rows[0]['definition'].replace('public.', '') == definition


async def realtime_protections(connection, restricted_roles):
    """Metadata catalog only; separate cleanup capabilities never read source rows."""
    roles = [*restricted_roles, COLLABORATION_MAINTENANCE_ROLE, REALTIME_MAINTENANCE_ROLE]
    tables = await connection.fetch("""SELECT relname,relrowsecurity,relforcerowsecurity FROM pg_class
        WHERE relnamespace='public'::regnamespace AND relname=ANY($1::text[]) ORDER BY relname""", REALTIME_TABLES)
    triggers = await connection.fetch("""SELECT c.relname,t.tgname,t.tgenabled::text AS tgenabled,
        t.tgdeferrable,t.tginitdeferred FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        WHERE c.relnamespace='public'::regnamespace AND t.tgname=ANY($1::text[]) ORDER BY c.relname,t.tgname""",
        [name for _, name in REALTIME_TRIGGERS])
    functions = await connection.fetch("""SELECT p.proname,p.prosecdef,p.proconfig,r.rolname AS owner,
        pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        p.prorettype::regtype::text AS return_type,pg_get_function_result(p.oid) AS result_definition,
        l.lanname AS language,p.prokind::text AS kind,pg_get_functiondef(p.oid) AS definition,
        EXISTS (SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) acl
            WHERE acl.grantee=0 AND acl.privilege_type='EXECUTE') AS public_execute
        FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_language l ON l.oid=p.prolang
        WHERE p.pronamespace='public'::regnamespace AND p.proname=ANY($1::text[]) ORDER BY p.proname""", REALTIME_FUNCTIONS)
    policies = await connection.fetch("""SELECT tablename,policyname,permissive,roles,cmd,qual,with_check
        FROM pg_policies WHERE schemaname='public' AND tablename=ANY($1::text[]) ORDER BY tablename,policyname""", REALTIME_TABLES)
    constraints = await connection.fetch("""SELECT c.relname,k.conname,k.contype::text AS contype,
        k.condeferrable,k.condeferred,pg_get_constraintdef(k.oid) AS definition
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid WHERE c.relnamespace='public'::regnamespace
        AND c.relname=ANY($1::text[]) ORDER BY c.relname,k.conname""", REALTIME_TABLES)
    columns = await connection.fetch("""SELECT c.relname,a.attname,a.attnotnull,
        format_type(a.atttypid,a.atttypmod) AS datatype FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY($1::text[])
            AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attnum""", REALTIME_TABLES)
    indexes = await connection.fetch("""SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public'
        AND tablename=ANY($1::text[]) ORDER BY tablename,indexname""", REALTIME_TABLES)
    privileges = []
    for role in roles:
        for table in REALTIME_TABLES:
            for privilege in ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER'):
                privileges.append({'role': role, 'table': table, 'privilege': privilege,
                    'allowed': await connection.fetchval('SELECT has_table_privilege($1,$2,$3)', role, table, privilege)})
    function_privileges = []
    for role in roles:
        for name in REALTIME_CAPABILITIES:
            signature = '(uuid,integer)' if name in ('inbox_realtime_compact', 'inbox_purge_expired') else '()'
            function_privileges.append({'role': role, 'function': name, 'allowed': await connection.fetchval(
                "SELECT has_function_privilege($1,$2,'EXECUTE')", role, 'public.'+name+signature)})
    role_state = await connection.fetch("""SELECT rolname,rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolinherit,rolbypassrls,
        EXISTS (SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid) AS member_of_role,
        EXISTS (SELECT 1 FROM pg_class WHERE relnamespace='public'::regnamespace AND relowner=pg_roles.oid) AS owns_table,
        has_schema_privilege(rolname,'public','CREATE') AS schema_create FROM pg_roles
        WHERE rolname=ANY($1::text[]) ORDER BY rolname""", roles)
    return {'tables': [dict(row) for row in tables], 'triggers': [dict(row) for row in triggers],
        'functions': [dict(row) for row in functions], 'policies': [dict(row) for row in policies],
        'constraints': [dict(row) for row in constraints], 'columns': [dict(row) for row in columns],
        'indexes': [dict(row) for row in indexes], 'privileges': privileges,
        'function_privileges': function_privileges, 'role_state': [dict(row) for row in role_state]}


def validate_realtime_protections(actual, administrator, restricted_roles):
    """An equally weakened source and restore is rejected independently."""
    roles = [*restricted_roles, COLLABORATION_MAINTENANCE_ROLE, REALTIME_MAINTENANCE_ROLE]
    assert len(roles) == len(set(roles)) and administrator not in roles
    assert len(actual['tables']) == 5 and {row['relname'] for row in actual['tables']} == set(REALTIME_TABLES)
    assert all(row['relrowsecurity'] and row['relforcerowsecurity'] for row in actual['tables'])
    assert len(actual['triggers']) == len(REALTIME_TRIGGERS)
    assert {(row['relname'], row['tgname']) for row in actual['triggers']} == set(REALTIME_TRIGGERS)
    for row in actual['triggers']:
        deferred = row['tgname'] == 'inbox_refresh_stream_counted_guard'
        assert row['tgenabled'] == 'O' and row['tgdeferrable'] is deferred and row['tginitdeferred'] is deferred
    assert len(actual['functions']) == len(REALTIME_FUNCTIONS)
    assert {row['proname'] for row in actual['functions']} == set(REALTIME_FUNCTIONS)
    for row in actual['functions']:
        sealed = row['proname'] == 'inbox_realtime_compact'
        assert row['prosecdef'] is sealed and row['proconfig'] == ['search_path=pg_catalog, public']
        assert row['owner'] == administrator and not row['public_execute']
        assert row['identity_arguments'] == ('tenant_uuid uuid, batch_limit integer' if sealed else '')
        assert row['return_type'] == ('record' if sealed else 'trigger')
        assert row['result_definition'] == ('TABLE(deleted_events integer, deleted_connections integer, '
            'deleted_presence integer, deleted_streams integer, released_bytes bigint)' if sealed else 'trigger')
        assert row['language'] == 'plpgsql' and row['kind'] == 'f'
        match = re.search(r'\bAS\s+(\$[A-Za-z0-9_]*\$)(.*?)\1', row['definition'], re.IGNORECASE | re.DOTALL)
        assert match and hashlib.sha256(' '.join(match.group(2).split()).encode()).hexdigest() == REALTIME_FUNCTION_BODY_HASHES[row['proname']]
    assert len(actual['policies']) == 5 and {row['tablename'] for row in actual['policies']} == set(REALTIME_TABLES)
    for row in actual['policies']:
        assert row['policyname'] == 'tenant_boundary' and row['roles'] == [restricted_roles[0]]
        assert row['cmd'] == 'ALL' and row['permissive'] == 'PERMISSIVE' and row['qual'] == row['with_check']
        expression = re.sub(r'\s+|[()]|::text\b', '', row['qual'])
        assert expression == "tenant_id=NULLIFcurrent_setting'app.tenant_id',true,''::uuid"
    expected_columns = {(table, column) for table, columns in REALTIME_COLUMNS.items() for column in columns}
    assert len(actual['columns']) == len(expected_columns)
    assert {(row['relname'], row['attname']) for row in actual['columns']} == expected_columns
    for row in actual['columns']:
        assert (row['datatype'], row['attnotnull']) == REALTIME_COLUMN_ATTRIBUTES[(row['relname'], row['attname'])]
    for name, (table, definition) in REALTIME_SCOPED_CONSTRAINTS.items():
        found = [row for row in actual['constraints'] if row['conname'] == name and row['relname'] == table]
        assert len(found) == 1 and found[0]['contype'] == 'f' and not found[0]['condeferrable']
        assert found[0]['definition'].replace('public.', '') == definition
    for name in ('ix_inbox_refresh_expiry', 'ix_inbox_refresh_account_expiry'):
        found = [row for row in actual['indexes'] if row['tablename'] == 'inbox_refresh_events' and row['indexname'] == name]
        assert len(found) == 1 and 'USING btree (tenant_id,' in found[0]['indexdef']
    expected_privileges = set()
    for role in roles:
        for table in REALTIME_TABLES:
            grants = {'SELECT', 'INSERT'} if table == 'inbox_refresh_events' else {'SELECT', 'INSERT', 'UPDATE'}
            if role != restricted_roles[0]:
                grants = set()
            expected_privileges.update((role, table, privilege, privilege in grants)
                for privilege in ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER'))
    assert len(actual['privileges']) == len(expected_privileges)
    assert {(row['role'], row['table'], row['privilege'], row['allowed']) for row in actual['privileges']} == expected_privileges
    capabilities = {(REALTIME_MAINTENANCE_ROLE, 'inbox_realtime_compact'), (COLLABORATION_MAINTENANCE_ROLE, 'inbox_purge_expired')}
    expected_functions = {(role, name, (role, name) in capabilities) for role in roles for name in REALTIME_CAPABILITIES}
    assert len(actual['function_privileges']) == len(expected_functions)
    assert {(row['role'], row['function'], row['allowed']) for row in actual['function_privileges']} == expected_functions
    assert len(actual['role_state']) == len(roles) and {row['rolname'] for row in actual['role_state']} == set(roles)
    for row in actual['role_state']:
        assert not any(row[key] for key in ('rolsuper', 'rolcreatedb', 'rolcreaterole', 'rolinherit', 'rolbypassrls',
            'member_of_role', 'owns_table', 'schema_create'))


async def verify_realtime_resource_meter(admin, *, require_nonempty=True):
    """Measure all retained rows, original actors and actual contiguous floors."""
    assert not await admin.fetchval("""SELECT count(*) FROM (
        SELECT tenant_id FROM inbox_refresh_streams UNION SELECT tenant_id FROM inbox_refresh_events
        UNION SELECT tenant_id FROM inbox_stream_connections UNION SELECT tenant_id FROM inbox_presence) occupied
        WHERE NOT EXISTS (SELECT 1 FROM inbox_realtime_budgets budget WHERE budget.tenant_id=occupied.tenant_id)""")
    rows = await admin.fetch("""SELECT budget.*,
        (SELECT count(*) FROM inbox_refresh_events WHERE tenant_id=budget.tenant_id) AS measured_events,
        (SELECT coalesce(sum(metadata_bytes),0) FROM inbox_refresh_events WHERE tenant_id=budget.tenant_id) AS measured_bytes,
        (SELECT count(*) FROM inbox_refresh_streams WHERE tenant_id=budget.tenant_id) AS measured_streams,
        (SELECT count(*) FROM inbox_stream_connections WHERE tenant_id=budget.tenant_id) AS measured_connections,
        (SELECT count(*) FROM inbox_presence WHERE tenant_id=budget.tenant_id) AS measured_presence
        FROM inbox_realtime_budgets budget ORDER BY tenant_id""")
    assert rows or not require_nonempty
    for row in rows:
        assert row['policy_version'] == 1 and row['policy_sequence'] >= 0
        for counter, measured in (('event_rows', 'events'), ('retained_bytes', 'bytes'), ('stream_rows', 'streams'),
            ('connection_rows', 'connections'), ('presence_rows', 'presence')):
            assert row[counter] == row['measured_'+measured]
        assert row['event_rows'] <= 1000000 and row['retained_bytes'] == row['event_rows']*128 <= 134217728
        assert row['stream_rows'] <= 10000 and row['connection_rows'] <= 1000 and row['presence_rows'] <= 1000
    assert not await admin.fetchval("""SELECT count(*) FROM inbox_refresh_streams stream LEFT JOIN LATERAL (
        SELECT count(*) AS rows,min(sequence) AS first,max(sequence) AS last,coalesce(sum(metadata_bytes),0) AS bytes
        FROM inbox_refresh_events event WHERE event.tenant_id=stream.tenant_id AND event.account_id=stream.account_id
            AND event.stream_id=stream.id) measured ON true
        WHERE NOT stream.is_counted OR stream.event_rows<>measured.rows OR stream.retained_bytes<>measured.bytes
            OR stream.event_rows<>stream.next_sequence-stream.retained_floor OR stream.retained_floor<0
            OR (stream.event_rows>0 AND (measured.first<>stream.retained_floor+1 OR measured.last<>stream.next_sequence))""")
    assert not await admin.fetchval("""SELECT count(*) FROM (SELECT tenant_id,account_id FROM inbox_refresh_streams
        GROUP BY tenant_id,account_id HAVING sum(event_rows)>100000) excessive""")
    assert not await admin.fetchval("""SELECT count(*) FROM inbox_refresh_events
        WHERE sequence<=0 OR reload_mask NOT BETWEEN 1 AND 127 OR metadata_bytes<>128
            OR NOT isfinite(occurred_at) OR NOT isfinite(created_at)""")
    assert not await admin.fetchval("""SELECT count(*) FROM inbox_stream_connections connection
        JOIN inbox_refresh_streams shared ON shared.tenant_id=connection.tenant_id AND shared.account_id=connection.account_id
            AND shared.id=connection.shared_stream_id JOIN inbox_refresh_streams personal ON personal.tenant_id=connection.tenant_id
            AND personal.account_id=connection.account_id AND personal.id=connection.personal_stream_id
        WHERE shared.kind<>'shared' OR personal.kind<>'personal' OR personal.membership_id<>connection.membership_id
            OR personal.user_id<>connection.user_id OR personal.membership_generation<>connection.membership_generation
            OR connection.mfa_generation<0 OR connection.recovery_generation<0 OR connection.version<=0
            OR NOT isfinite(connection.expires_at) OR NOT isfinite(connection.hard_expires_at)
            OR connection.expires_at>connection.hard_expires_at OR connection.hard_expires_at>connection.created_at+interval '5 minutes'
            OR connection.expires_at>connection.updated_at+interval '30 seconds'
            OR (connection.closed_at IS NULL AND connection.expires_at<=connection.updated_at)""")
    assert not await admin.fetchval("""SELECT count(*) FROM inbox_presence WHERE heartbeat_sequence<=0
        OR typing NOT IN ('none','reply','note') OR (typing<>'none' AND NOT viewing)
        OR view_expires_at>updated_at+interval '30 seconds'
        OR (typing='none' AND typing_expires_at IS NOT NULL)
        OR (typing<>'none' AND (typing_expires_at IS NULL OR typing_expires_at<=updated_at
            OR typing_expires_at>updated_at+interval '8 seconds'))""")


async def verify_realtime_rollback_probes(admin, runtime_role):
    event = await admin.fetchrow('SELECT id,tenant_id,stream_id FROM inbox_refresh_events ORDER BY id LIMIT 1')
    stream = await admin.fetchrow('SELECT id,tenant_id FROM inbox_refresh_streams ORDER BY id LIMIT 1')
    connection = await admin.fetchrow('SELECT id FROM inbox_stream_connections ORDER BY id LIMIT 1')
    presence = await admin.fetchrow('SELECT id FROM inbox_presence ORDER BY id LIMIT 1')
    assert event and stream and connection and presence, 'Nonempty realtime evidence is required for rollback probes'
    await reject_financial_probe(admin, 'UPDATE inbox_refresh_events SET reload_mask=reload_mask WHERE id=$1', event['id'])
    await reject_financial_probe(admin, 'UPDATE inbox_stream_connections SET version=version WHERE id=$1', connection['id'])
    await reject_financial_probe(admin, 'UPDATE inbox_presence SET heartbeat_sequence=heartbeat_sequence WHERE id=$1', presence['id'])
    await reject_financial_probe(admin, 'UPDATE inbox_realtime_budgets SET event_rows=1000001,retained_bytes=128000128 WHERE tenant_id=$1', stream['tenant_id'])
    await reject_financial_probe(admin, 'SELECT * FROM public.inbox_realtime_compact($1,101)', stream['tenant_id'])
    transaction = admin.transaction()
    await transaction.start()
    try:
        await admin.execute('SET LOCAL ROLE '+identifier(runtime_role))
        await admin.execute("SELECT set_config('app.tenant_id',$1,true)", str(stream['tenant_id']))
        try:
            async with admin.transaction():
                await admin.execute('UPDATE inbox_refresh_streams SET next_sequence=next_sequence+1,event_rows=event_rows+1,retained_bytes=retained_bytes+128 WHERE id=$1', stream['id'])
                await admin.execute('SET CONSTRAINTS inbox_refresh_stream_counted_guard IMMEDIATE')
                raise AssertionError('Restored stream committed a missing durable signal')
        except asyncpg.CheckViolationError:
            pass
        for statement in ('DELETE FROM inbox_refresh_events WHERE id=$1', 'SELECT * FROM public.inbox_realtime_compact($1,1)'):
            nested = admin.transaction()
            await nested.start()
            try:
                with_value = event['id'] if statement.startswith('DELETE') else stream['tenant_id']
                try:
                    await admin.execute(statement, with_value)
                except asyncpg.InsufficientPrivilegeError:
                    pass
                else:
                    raise AssertionError('Runtime acquired sealed realtime cleanup capability')
            finally:
                await nested.rollback()
    finally:
        await transaction.rollback()
    # Compaction may now or later find expired evidence; whatever it releases
    # is exact, bounded, and completely rolled back in the restored target.
    transaction = admin.transaction()
    await transaction.start()
    try:
        before = await fingerprints(admin, await counts(admin))
        await admin.execute('SET LOCAL ROLE '+identifier(REALTIME_MAINTENANCE_ROLE))
        result = await admin.fetchrow('SELECT * FROM public.inbox_realtime_compact($1,1)', stream['tenant_id'])
        assert sum(result[name] for name in ('deleted_events', 'deleted_connections', 'deleted_presence', 'deleted_streams')) <= 1
        assert result['released_bytes'] == result['deleted_events']*128
        await admin.execute('RESET ROLE')
        await verify_realtime_resource_meter(admin)
        after = await fingerprints(admin, await counts(admin))
        assert {table: value for table, value in after.items() if table not in REALTIME_TABLES} == {
            table: value for table, value in before.items() if table not in REALTIME_TABLES}
    finally:
        await transaction.rollback()
    assert await fingerprints(admin, await counts(admin)) == before


async def verify_realtime_restore(admin, runtime, identity, fake, ingress, expected):
    if not expected.get('realtime_protections'):
        return
    roles = [await connection.fetchval('SELECT current_user') for connection in (runtime, identity, fake, ingress)]
    actual = await realtime_protections(admin, roles)
    validate_realtime_protections(actual, await admin.fetchval('SELECT current_user'), roles)
    assert comparable_financial_protections(actual) == comparable_financial_protections(expected['realtime_protections'])
    for table in REALTIME_TABLES:
        assert expected['table_counts'].get(table, 0)>0, 'Nonempty synthetic realtime evidence is required'
        assert await runtime.fetchval('SELECT count(*) FROM '+identifier(table)) == 0
        for connection in (identity, fake, ingress):
            try:
                await connection.fetchval('SELECT count(*) FROM '+identifier(table))
            except asyncpg.InsufficientPrivilegeError:
                pass
            else:
                raise AssertionError('Restricted identity/provider role read realtime actor evidence')
    tenants = await admin.fetch('SELECT tenant_id FROM inbox_realtime_budgets ORDER BY tenant_id')
    for tenant in (*tenants, tenants[0]):
        async with runtime.transaction():
            await runtime.execute("SELECT set_config('app.tenant_id',$1,true)", str(tenant['tenant_id']))
            for table in REALTIME_TABLES:
                assert await runtime.fetchval('SELECT count(*) FROM '+identifier(table)) == await admin.fetchval(
                    'SELECT count(*) FROM '+identifier(table)+' WHERE tenant_id=$1', tenant['tenant_id'])
                assert await runtime.fetchval('SELECT count(*) FROM '+identifier(table)+' WHERE tenant_id<>$1', tenant['tenant_id']) == 0
    for table in REALTIME_TABLES:
        assert await runtime.fetchval('SELECT count(*) FROM '+identifier(table)) == 0
    await verify_realtime_resource_meter(admin)
    await verify_realtime_rollback_probes(admin, roles[0])
    assert await fingerprints(admin, expected['table_counts']) == expected['table_fingerprints']


async def collaboration_protections(connection, restricted_roles):
    """Exact schema/privilege catalog, with no private rows or credential values."""
    roles = [*restricted_roles, COLLABORATION_MAINTENANCE_ROLE]
    tables = await connection.fetch("""SELECT relname,relrowsecurity,relforcerowsecurity FROM pg_class
        WHERE relnamespace='public'::regnamespace AND relname=ANY($1::text[]) ORDER BY relname""", COLLABORATION_TABLES)
    triggers = await connection.fetch("""SELECT c.relname,t.tgname,t.tgenabled::text AS tgenabled,
        t.tgdeferrable,t.tginitdeferred,pg_get_triggerdef(t.oid) AS trigger_definition,
        pg_get_functiondef(t.tgfoid) AS function_definition FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        WHERE c.relnamespace='public'::regnamespace AND t.tgname=ANY($1::text[]) ORDER BY c.relname,t.tgname""",
        list({name for _, name in COLLABORATION_TRIGGERS}))
    functions = await connection.fetch("""SELECT p.proname,p.prosecdef,p.proconfig,r.rolname AS owner,
        pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        p.prorettype::regtype::text AS return_type,pg_get_function_result(p.oid) AS result_definition,
        l.lanname AS language,p.prokind::text AS kind,pg_get_functiondef(p.oid) AS definition,
        EXISTS (SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) acl
            WHERE acl.grantee=0 AND acl.privilege_type='EXECUTE') AS public_execute
        FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_language l ON l.oid=p.prolang
        WHERE p.pronamespace='public'::regnamespace AND p.proname=ANY($1::text[]) ORDER BY p.proname""",
        COLLABORATION_FUNCTIONS)
    policies = await connection.fetch("""SELECT tablename,policyname,permissive,roles,cmd,qual,with_check
        FROM pg_policies WHERE schemaname='public' AND tablename=ANY($1::text[]) ORDER BY tablename,policyname""",
        COLLABORATION_TABLES)
    constraints = await connection.fetch("""SELECT c.relname,k.conname,k.contype::text AS contype,
        k.condeferrable,k.condeferred,pg_get_constraintdef(k.oid) AS definition
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY($1::text[]) ORDER BY c.relname,k.conname""",
        (*COLLABORATION_TABLES, 'messages', 'conversations', 'memberships', 'messenger_accounts'))
    indexes = await connection.fetch("""SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public'
        AND tablename=ANY($1::text[]) ORDER BY tablename,indexname""",
        (*COLLABORATION_TABLES, 'messages'))
    generated = await connection.fetch("""SELECT c.relname,a.attname,a.attgenerated::text AS generated,
        pg_get_expr(d.adbin,d.adrelid) AS expression FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY($1::text[]) AND a.attname='search_vector'
        ORDER BY c.relname""", ('messages', 'inbox_note_revisions', 'inbox_saved_reply_revisions'))
    privileges = []
    for role in roles:
        for table in COLLABORATION_TABLES:
            for privilege in ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER'):
                privileges.append({'role': role, 'table': table, 'privilege': privilege,
                    'allowed': await connection.fetchval('SELECT has_table_privilege($1,$2,$3)', role, table, privilege)})
    function_privileges = []
    for role in roles:
        for name in COLLABORATION_FUNCTIONS:
            signature = '(uuid,integer)' if name == 'inbox_purge_expired' else '()'
            function_privileges.append({'role': role, 'function': name, 'allowed': await connection.fetchval(
                "SELECT has_function_privilege($1,$2,'EXECUTE')", role, 'public.' + name + signature)})
    role_state = await connection.fetch("""SELECT rolname,rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolinherit,rolbypassrls,
        EXISTS (SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid) AS member_of_role,
        EXISTS (SELECT 1 FROM pg_class WHERE relnamespace='public'::regnamespace AND relowner=pg_roles.oid) AS owns_table,
        has_schema_privilege(rolname,'public','CREATE') AS schema_create
        FROM pg_roles WHERE rolname=ANY($1::text[]) ORDER BY rolname""", roles)
    return {'tables': [dict(row) for row in tables], 'triggers': [dict(row) for row in triggers],
        'functions': [dict(row) for row in functions], 'policies': [dict(row) for row in policies],
        'constraints': [dict(row) for row in constraints], 'indexes': [dict(row) for row in indexes],
        'generated_columns': [dict(row) for row in generated], 'privileges': privileges,
        'function_privileges': function_privileges, 'role_state': [dict(row) for row in role_state]}


def validate_collaboration_protections(actual, administrator, restricted_roles, *, storage_authority=False):
    """Matching insecure source and restore cannot prove a private Inbox backup."""
    roles = [*restricted_roles, COLLABORATION_MAINTENANCE_ROLE]
    assert len(roles) == len(set(roles)) and administrator not in roles
    assert len(actual['tables']) == 11 and {row['relname'] for row in actual['tables']} == set(COLLABORATION_TABLES)
    assert all(row['relrowsecurity'] and row['relforcerowsecurity'] for row in actual['tables'])
    assert len(actual['triggers']) == len(COLLABORATION_TRIGGERS)
    assert {(row['relname'], row['tgname']) for row in actual['triggers']} == set(COLLABORATION_TRIGGERS)
    for row in actual['triggers']:
        deferred = row['tgname'] in {'inbox_current_revision_guard', 'inbox_attention_evidence_guard'}
        assert row['tgenabled'] == 'O' and row['tgdeferrable'] is deferred and row['tginitdeferred'] is deferred
    assert len(actual['functions']) == len(COLLABORATION_FUNCTIONS)
    assert {row['proname'] for row in actual['functions']} == set(COLLABORATION_FUNCTIONS)
    for row in actual['functions']:
        sealed = row['proname'] == 'inbox_purge_expired'
        assert row['prosecdef'] is sealed and row['proconfig'] == ['search_path=pg_catalog, public']
        assert row['owner'] == administrator and not row['public_execute']
        assert row['identity_arguments'] == ('tenant_uuid uuid, batch_limit integer' if sealed else '')
        assert row['return_type'] == ('record' if sealed else 'trigger')
        if sealed:
            assert row['result_definition'] == 'TABLE(purged_revisions integer, released_bytes bigint)'
        assert row['language'] == 'plpgsql' and row['kind'] == 'f'
        definition = row['definition']
        assert not re.search(r'\bEXECUTE\b|\bpg_temp\b', definition, re.IGNORECASE)
        assert not re.search(r'\b(?:FROM|JOIN|UPDATE|INTO|ON)\s+(?!public\.)(?:inbox_[a-z_]+|messages|conversations|messenger_accounts|memberships)\b',
            definition, re.IGNORECASE)
        if sealed:
            assert re.search(r'batch_limit>100(?![0-9])', re.sub(r'\s+', '', definition))
            assert 'retained_content_bytes=retained_content_bytes-released' in re.sub(r'\s+', '', definition)
            assert 'SKIP LOCKED' in definition and 'SECURITY DEFINER' in definition
        if row['proname'] == 'inbox_attention_evidence_guard':
            assert 'reply_confirmed_at IS NOT NULL' in definition and 'event_log' not in definition
            assert "IF TG_TABLE_NAME='conversations' AND TG_OP='UPDATE' THEN" in definition
            assert 'OLD.last_inbound_live_sequence=NEW.last_inbound_live_sequence' in definition
            assert 'OLD.last_answered_inbound_sequence=NEW.last_answered_inbound_sequence' in definition
        if row['proname'] == 'inbox_attention_guard':
            assert 'Confirmed reply coverage proof is immutable' in definition
    owner_policies = [row for row in actual['policies'] if row['policyname'] == 'inbox_storage_owner']
    tenant_policies = [row for row in actual['policies'] if row['policyname'] != 'inbox_storage_owner']
    owner_tables = set(COLLABORATION_TABLES) & set(STORAGE_SOURCE_READ_TABLES) if storage_authority else set()
    assert len(owner_policies) == len(owner_tables) and {row['tablename'] for row in owner_policies} == owner_tables
    for row in owner_policies:
        assert row['roles'] == [STORAGE_OWNER] and row['cmd'] == 'ALL' and row['permissive'] == 'PERMISSIVE'
        assert row['qual'] == row['with_check'] == 'true'
    assert len(tenant_policies) == 11 and {row['tablename'] for row in tenant_policies} == set(COLLABORATION_TABLES)
    for row in tenant_policies:
        assert row['policyname'] == 'tenant_boundary' and row['roles'] == [restricted_roles[0]]
        assert row['cmd'] == 'ALL' and row['permissive'] == 'PERMISSIVE' and row['qual'] == row['with_check']
        expression = re.sub(r'\s+|[()]|::text\b', '', row['qual'])
        assert expression == "tenant_id=NULLIFcurrent_setting'app.tenant_id',true,''::uuid"
    for name, (table, definition) in COLLABORATION_SCOPED_CONSTRAINTS.items():
        found = [row for row in actual['constraints'] if row['conname'] == name and row['relname'] == table]
        assert len(found) == 1 and found[0]['contype'] == 'f'
        assert found[0]['definition'].replace('public.', '') == definition
    for table, name in (('messages', 'ix_message_search_vector'), ('inbox_note_revisions', 'ix_inbox_note_revision_search'),
                        ('inbox_saved_reply_revisions', 'ix_inbox_saved_reply_revision_search')):
        found = [row for row in actual['indexes'] if row['tablename'] == table and row['indexname'] == name]
        assert len(found) == 1 and 'USING gin (search_vector)' in found[0]['indexdef']
    assert len(actual['generated_columns']) == 3
    assert {row['relname'] for row in actual['generated_columns']} == {'messages', 'inbox_note_revisions', 'inbox_saved_reply_revisions'}
    for row in actual['generated_columns']:
        assert row['attname'] == 'search_vector' and row['generated'] == 's'
        assert "to_tsvector('simple'::regconfig," in row['expression']
    expected_privileges = set()
    for role in roles:
        for table in COLLABORATION_TABLES:
            grants = {'SELECT', 'INSERT'} if table in COLLABORATION_IMMUTABLE_TABLES else {'SELECT', 'INSERT', 'UPDATE'}
            if table == 'conversation_labels':
                grants = {'SELECT', 'INSERT', 'DELETE'}
            if storage_authority and table == 'inbox_resource_usage':
                grants = {'SELECT'}
            if role != restricted_roles[0]:
                grants = set()
            for privilege in ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER'):
                expected_privileges.add((role, table, privilege, privilege in grants))
    assert len(actual['privileges']) == len(expected_privileges)
    assert {(row['role'], row['table'], row['privilege'], row['allowed']) for row in actual['privileges']} == expected_privileges
    expected_functions = {(role, name, role == COLLABORATION_MAINTENANCE_ROLE and name == 'inbox_purge_expired')
        for role in roles for name in COLLABORATION_FUNCTIONS}
    assert len(actual['function_privileges']) == len(expected_functions)
    assert {(row['role'], row['function'], row['allowed']) for row in actual['function_privileges']} == expected_functions
    assert len(actual['role_state']) == len(roles) and {row['rolname'] for row in actual['role_state']} == set(roles)
    for row in actual['role_state']:
        assert not any(row[key] for key in ('rolsuper', 'rolcreatedb', 'rolcreaterole', 'rolinherit', 'rolbypassrls',
            'member_of_role', 'owns_table', 'schema_create'))


async def verify_collaboration_restore(admin, runtime, identity, fake, ingress, expected):
    for table in COLLABORATION_TABLES:
        assert expected['table_counts'].get(table, 0) > 0, 'Nonempty synthetic private Inbox evidence is required'
    roles = [await connection.fetchval('SELECT current_user') for connection in (runtime, identity, fake, ingress)]
    actual = await collaboration_protections(admin, roles)
    administrator = await admin.fetchval('SELECT current_user')
    validate_collaboration_protections(actual, administrator, roles,
        storage_authority=expected.get('storage_protections') is not None)
    assert comparable_financial_protections(actual) == comparable_financial_protections(expected['collaboration_protections'])
    for connection in (identity, fake, ingress):
        for table in COLLABORATION_TABLES:
            try:
                await connection.fetchval('SELECT count(*) FROM ' + identifier(table))
            except asyncpg.InsufficientPrivilegeError:
                pass
            else:
                raise AssertionError('Restricted non-Inbox role read private collaboration')
    for table in COLLABORATION_TABLES:
        assert await runtime.fetchval('SELECT count(*) FROM ' + identifier(table)) == 0
    tenants = await admin.fetch('SELECT DISTINCT tenant_id FROM inbox_notes ORDER BY tenant_id')
    for tenant in (*tenants, tenants[0]):
        async with runtime.transaction():
            await runtime.execute("SELECT set_config('app.tenant_id',$1,true)", str(tenant['tenant_id']))
            for table in COLLABORATION_TABLES:
                assert await runtime.fetchval('SELECT count(*) FROM ' + identifier(table)) == await admin.fetchval(
                    'SELECT count(*) FROM ' + identifier(table) + ' WHERE tenant_id=$1', tenant['tenant_id'])
                assert await runtime.fetchval('SELECT count(*) FROM ' + identifier(table) + ' WHERE tenant_id<>$1', tenant['tenant_id']) == 0
    for table in COLLABORATION_TABLES:
        assert await runtime.fetchval('SELECT count(*) FROM ' + identifier(table)) == 0
    async with admin.transaction(isolation='repeatable_read', readonly=True):
        await verify_snapshot_preservation(admin, roles, expected)
    probe_options = {'schema_revision': expected['schema_revision']}
    if expected['schema_revision'] == '0030':
        probe_options['restricted_roles'] = roles
    await verify_collaboration_rollback_probes(admin, roles[0], **probe_options)
    async with admin.transaction(isolation='repeatable_read', readonly=True):
        await verify_snapshot_preservation(admin, roles, expected)


async def verify_storage_restore(admin, runtime, identity, fake, ingress, expected):
    roles = [await connection.fetchval('SELECT current_user') for connection in (runtime, identity, fake, ingress)]
    async with admin.transaction(isolation='repeatable_read', readonly=True):
        checker = await verify_snapshot_preservation(admin, roles, expected)
    for connection in (runtime, identity, fake, ingress):
        for table in checker.protected_tables:
            await reject_storage_probe(connection, 'SELECT count(*) FROM ' + identifier(table), state='42501')
    async with admin.transaction(isolation='repeatable_read', readonly=True):
        await verify_snapshot_preservation(admin, roles, expected)


def _manifest_storage_revision(value):
    if type(value) is not str or value not in {'0028', '0029', '0030'}:
        raise RuntimeError('backup_restore_revision_invalid')
    return value


async def storage_snapshot_checker(connection, *, manifest_revision=None):
    """Select an exact single head only inside a stable read-only snapshot."""
    if (not connection.is_in_transaction()
            or await connection.fetchval('SHOW transaction_isolation') not in {'repeatable read', 'serializable'}
            or await connection.fetchval('SHOW transaction_read_only') != 'on'):
        raise RuntimeError('backup_storage_snapshot_required')
    rows = await connection.fetch('SELECT version_num FROM public.alembic_version ORDER BY version_num')
    if len(rows) != 1:
        raise RuntimeError('backup_storage_schema_revision_invalid')
    return select_storage_checker(rows[0]['version_num'], manifest_revision=manifest_revision)


def _process_restore_callback(module_name, callback_name):
    """Import one fixed0030 helper lazily; old checkpoints need neither helper."""
    try:
        module = import_module(module_name)
    except ImportError:
        raise RuntimeError('backup_process_restore_helper_unavailable') from None
    callback = getattr(module, callback_name, None)
    if not callable(callback):
        raise RuntimeError('backup_process_restore_helper_interface_invalid')
    return callback


async def verify_storage_snapshot(connection, roles, table_counts, *, manifest_revision=None, saved=None):
    """Collect, validate and independently audit the exact selected storage schema."""
    if saved is not None:
        manifest_revision = _manifest_storage_revision(manifest_revision)
    checker = await storage_snapshot_checker(connection, manifest_revision=manifest_revision)
    if any(table_counts.get(table, 0) <= 0 for table in checker.protected_tables):
        raise RuntimeError('backup_storage_nonempty_evidence_required')
    actual = await checker.collect(connection, roles)
    if actual is None:
        raise RuntimeError('backup_storage_catalog_required')
    administrator = await connection.fetchval('SELECT current_user')
    checker.validate(actual, administrator, roles, normalize_check=canonical_check_definition)
    if saved is not None:
        assert comparable_storage_protections(actual) == comparable_storage_protections(saved)
    if checker.schema_revision == '0030':
        snapshot = _process_restore_callback('media_process_0030_restore', 'verify_storage_snapshot_0030')
        # The manifest retains the first raw catalogue; the frozen helper
        # independently captures/validates it again in this same RO snapshot.
        await snapshot(connection, verify_collaboration_resource_meter,
            manifest_revision=checker.schema_revision, administrator=administrator, restricted_roles=roles,
            normalize_check=canonical_check_definition, require_nonempty=True, require_ownership_nonempty=True)
    else:
        await verify_collaboration_resource_meter(connection)
        if checker.requires_readonly_snapshot:
            await checker.verify_source(connection, require_nonempty=True)
        else:
            await checker.verify_source(connection)
    return checker, actual


async def verify_snapshot_preservation(connection, roles, expected, *, exact_catalogs=False):
    """All saved rows and all five catalogues plus independent source arithmetic.

    The caller owns the READ ONLY RR/serializable snapshot. Restored CHECK
    definitions use the existing qualified normalization; source-after compares
    exact source catalogues by passing exact_catalogs=True.
    """
    revision = _manifest_storage_revision(expected.get('schema_revision'))
    saved_storage = expected.get('storage_protections')
    if saved_storage is None:
        raise RuntimeError('backup_storage_catalog_required')
    saved_realtime = expected.get('realtime_protections')
    if type(saved_realtime) is not dict or not saved_realtime:
        raise RuntimeError('backup_realtime_catalog_required')
    checker, storage = await verify_storage_snapshot(connection, roles, expected['table_counts'],
        manifest_revision=revision, saved=saved_storage)
    assert await counts(connection) == expected['table_counts']
    assert await fingerprints(connection, expected['table_counts']) == expected['table_fingerprints']
    assert await payment_protections(connection) == expected['payment_protections']
    for actual, saved in (
            (await financial_protections(connection), expected['financial_protections']),
            (await collaboration_protections(connection, roles), expected['collaboration_protections'])):
        assert (actual == saved if exact_catalogs else
            comparable_financial_protections(actual) == comparable_financial_protections(saved))
    realtime = await realtime_protections(connection, roles)
    assert (realtime == saved_realtime if exact_catalogs else
        comparable_financial_protections(realtime) == comparable_financial_protections(saved_realtime))
    await verify_realtime_resource_meter(connection)
    if exact_catalogs:
        assert storage == saved_storage
    return checker


async def verify_collaboration_resource_meter(admin):
    """Reconstruct retained logical occupancy without returning any private text."""
    rows = await admin.fetch("""SELECT usage.*,
        (SELECT coalesce(sum(original_content_bytes),0) FROM inbox_note_revisions
            WHERE tenant_id=usage.tenant_id AND body IS NOT NULL) +
        (SELECT coalesce(sum(original_content_bytes),0) FROM inbox_saved_reply_revisions
            WHERE tenant_id=usage.tenant_id AND body IS NOT NULL) +
        (SELECT coalesce(sum(retained_metadata_bytes),0) FROM inbox_changes
            WHERE tenant_id=usage.tenant_id) AS measured_bytes,
        (SELECT count(*) FROM inbox_notes WHERE tenant_id=usage.tenant_id) AS measured_notes,
        (SELECT count(*) FROM inbox_note_revisions WHERE tenant_id=usage.tenant_id) +
        (SELECT count(*) FROM inbox_saved_reply_revisions WHERE tenant_id=usage.tenant_id) AS measured_revisions,
        (SELECT count(*) FROM inbox_note_mentions WHERE tenant_id=usage.tenant_id) AS measured_mentions,
        (SELECT count(*) FROM inbox_read_markers WHERE tenant_id=usage.tenant_id) +
        (SELECT count(*) FROM inbox_mention_receipts WHERE tenant_id=usage.tenant_id) AS measured_markers,
        (SELECT count(*) FROM inbox_labels WHERE tenant_id=usage.tenant_id) AS measured_labels,
        (SELECT count(*) FROM inbox_saved_replies WHERE tenant_id=usage.tenant_id) AS measured_saved_replies,
        (SELECT count(*) FROM inbox_changes WHERE tenant_id=usage.tenant_id) AS measured_changes
        FROM inbox_resource_usage usage ORDER BY tenant_id""")
    assert rows
    for row in rows:
        assert row['retained_content_bytes'] == row['measured_bytes']
        for counter in ('notes', 'revisions', 'mentions', 'markers', 'labels', 'saved_replies', 'changes'):
            assert row[counter] == row['measured_' + counter]
    # Validate the immutable byte evidence, rather than trusting summed counters
    # that could share the same stale error. Payload never enters this metadata.
    cursor = admin.cursor('SELECT * FROM inbox_changes ORDER BY tenant_id,account_id,sequence')
    async with admin.transaction():
        async for row in cursor:
            snapshot = row['response_snapshot']
            resources = row['resource_metadata']
            if isinstance(snapshot, str):
                snapshot = json.loads(snapshot)
            if isinstance(resources, str):
                resources = json.loads(resources)
            value = {'change_id': str(row['id']), 'tenant_id': str(row['tenant_id']), 'account_id': str(row['account_id']),
                'sequence': row['sequence'], 'command_scope': row['command_scope'], 'idempotency_key': row['idempotency_key'],
                'request_hash': row['request_hash'], 'action': row['action'], 'object_version': row['object_version'],
                'actor_user_id': str(row['actor_user_id']), 'actor_membership_id': str(row['actor_membership_id']),
                'actor_session_id': str(row['actor_session_id']),
                **{name: str(row[name]) if row[name] is not None else None for name in
                    ('conversation_id', 'note_id', 'label_id', 'saved_reply_id')},
                'response_snapshot': snapshot, 'resource_metadata': resources}
            encoded = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
            assert len(encoded) == row['retained_metadata_bytes']


async def verify_collaboration_rollback_probes(admin, runtime_role, *, schema_revision=None, restricted_roles=None):
    """Complete the ordinary phase, then run the version-specific purge proof."""
    if schema_revision is not None:
        schema_revision = _manifest_storage_revision(schema_revision)
    if admin.is_in_transaction():
        raise RuntimeError('backup_collaboration_probe_requires_idle_connection')
    async with admin.transaction(isolation='repeatable_read', readonly=True):
        checker = await storage_snapshot_checker(admin, manifest_revision=schema_revision)
    process_probe = None
    if checker.schema_revision == '0030':
        if schema_revision != '0030':
            raise RuntimeError('backup_restore_revision_invalid')
        if (type(restricted_roles) not in (list, tuple) or len(restricted_roles) != 4
                or runtime_role != restricted_roles[0] or runtime_role != 'messenger_runtime'
                or not all(type(role) is str and re.fullmatch(r'[a-z_][a-z0-9_]{0,62}', role) for role in restricted_roles)
                or len(set(restricted_roles)) != 4):
            raise RuntimeError('backup_process_restore_roles_invalid')
        restricted_roles = tuple(restricted_roles)
        process_probe = _process_restore_callback('media_process_0030_restore_probe', 'verify_storage_purge_rollback_probe_0030')
        administrator = await admin.fetchval('SELECT current_user')
    revision = await _verify_collaboration_rollback_phase(admin, runtime_role, checker)
    if checker.schema_revision == '0029':
        if revision is None or admin.is_in_transaction():
            raise RuntimeError('backup_collaboration_probe_phase_invalid')
        await verify_storage_purge_rollback_probe_0029(admin, runtime_role, revision, verify_collaboration_resource_meter)
    elif checker.schema_revision == '0030':
        if revision is None or admin.is_in_transaction():
            raise RuntimeError('backup_collaboration_probe_phase_invalid')
        await process_probe(admin, runtime_role, revision, verify_collaboration_resource_meter,
            manifest_revision=checker.schema_revision, administrator=administrator, restricted_roles=restricted_roles,
            normalize_check=canonical_check_definition)


async def _verify_collaboration_rollback_phase(admin, runtime_role, checker):
    """No proof-only rows survive. Exercise restored guards and sealed release."""
    process_settle, phase_error, started = None, None, False
    if checker.schema_revision == '0030':
        if admin.is_in_transaction() is not False:
            raise RuntimeError('backup_process_restore_ordinary_requires_idle_connection')
        process_settle = _process_restore_callback(
            'media_process_0030_restore_probe', '_settle_rollback')
    transaction = admin.transaction()
    if process_settle is None:
        # Preserve the original0028/0029 BEGIN/error contract.
        await transaction.start()
    try:
        if process_settle is not None:
            # An interrupted BEGIN can already be active on the server.
            await transaction.start()
            started = True
        storage_authority = await admin.fetchval("SELECT to_regclass('public.media_resource_usage')") is not None
        if not storage_authority:
            raise RuntimeError('backup_storage_catalog_required')
        note = await admin.fetchrow('SELECT * FROM inbox_notes ORDER BY created_at,id LIMIT 1')
        revision = await admin.fetchrow('SELECT * FROM inbox_note_revisions WHERE body IS NOT NULL ORDER BY occurred_at,id LIMIT 1')
        assert note is not None and revision is not None, 'Retained private note/revision evidence is required'
        tenant = note['tenant_id']
        await reject_financial_probe(admin, 'UPDATE inbox_notes SET version=version WHERE id=$1', note['id'])
        await reject_financial_probe(admin, 'DELETE FROM inbox_notes WHERE id=$1', note['id'])
        await reject_financial_probe(admin, 'UPDATE inbox_note_revisions SET body=body WHERE id=$1', revision['id'])
        await reject_financial_probe(admin, 'DELETE FROM inbox_note_revisions WHERE id=$1', revision['id'])
        for table in ('inbox_note_mentions', 'inbox_changes'):
            row = await admin.fetchrow('SELECT id FROM ' + identifier(table) + ' ORDER BY id LIMIT 1')
            assert row is not None
            await reject_financial_probe(admin, 'DELETE FROM ' + identifier(table) + ' WHERE id=$1', row['id'])
        await admin.execute('SET LOCAL ROLE ' + identifier(runtime_role))
        await admin.execute("SELECT set_config('app.tenant_id',$1,true)", str(tenant))
        meter_reject = reject_storage_probe if storage_authority else reject_financial_probe
        meter_options = {"state": "42501"} if storage_authority else {}
        await meter_reject(admin, 'UPDATE inbox_resource_usage SET retained_content_bytes=retained_content_bytes-1 WHERE tenant_id=$1', tenant, **meter_options)
        await meter_reject(admin, 'UPDATE inbox_resource_usage SET notes=100001 WHERE tenant_id=$1', tenant, **meter_options)
        try:
            async with admin.transaction():
                await admin.fetchrow('SELECT * FROM public.inbox_purge_expired($1,1)', tenant)
        except asyncpg.InsufficientPrivilegeError:
            pass
        else:
            raise AssertionError('Runtime has private payload purge capability')
        await admin.execute('RESET ROLE')
        await reject_financial_probe(admin, 'SELECT * FROM public.inbox_purge_expired($1,101)', tenant)
        if storage_authority:
            if checker.schema_revision in {'0029', '0030'}:
                # Return only after finally rolls back this ordinary RW phase.
                # The wrapper then runs that exact revision's separate purge.
                return revision
            await verify_storage_purge_rollback_probe(admin, runtime_role, revision, verify_collaboration_resource_meter)
            return
        # Temporary probe content is already expired. Its original evidence stays
        # intact while body and exact bytes are released by the isolated role.
        expired_note, expired_revision = uuid4(), uuid4()
        await admin.execute('SET LOCAL ROLE ' + identifier(runtime_role))
        await admin.execute("SELECT set_config('app.tenant_id',$1,true)", str(revision['tenant_id']))
        await admin.execute('SELECT id FROM messenger_accounts WHERE tenant_id=$1 AND id=$2 FOR NO KEY UPDATE',
            revision['tenant_id'], revision['account_id'])
        sequence = await admin.fetchval('UPDATE conversations SET next_note_sequence=next_note_sequence+1 '
            'WHERE tenant_id=$1 AND account_id=$2 AND id=$3 RETURNING next_note_sequence',
            revision['tenant_id'], revision['account_id'], revision['conversation_id'])
        await admin.execute('''INSERT INTO inbox_notes
            (id,tenant_id,account_id,conversation_id,note_sequence,author_user_id,author_membership_id,author_membership_generation,synthetic)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)''', expired_note, revision['tenant_id'], revision['account_id'],
            revision['conversation_id'], sequence, revision['actor_user_id'], revision['actor_membership_id'],
            await admin.fetchval('SELECT access_generation FROM memberships WHERE id=$1', revision['actor_membership_id']), revision['synthetic'])
        payload = 'Synthetic retained restore probe'
        await admin.execute('''INSERT INTO inbox_note_revisions
            (id,tenant_id,account_id,conversation_id,note_id,version,action,body,actor_user_id,actor_membership_id,actor_session_id,
             original_content_bytes,content_hash,occurred_at,body_expires_at,synthetic)
            VALUES ($1,$2,$3,$4,$5,1,'create',$6,$7,$8,$9,$10,$11,$12,$13,$14)''', expired_revision, revision['tenant_id'],
            revision['account_id'], revision['conversation_id'], expired_note, payload, revision['actor_user_id'],
            revision['actor_membership_id'], revision['actor_session_id'], len(payload.encode('utf-8')),
            hashlib.sha256(payload.encode('utf-8')).hexdigest(), datetime(1970, 1, 1, tzinfo=timezone.utc),
            datetime(1970, 2, 1, tzinfo=timezone.utc), revision['synthetic'])
        await admin.execute('UPDATE inbox_resource_usage SET notes=notes+1,revisions=revisions+1,retained_content_bytes=retained_content_bytes+$2 '
            'WHERE tenant_id=$1', revision['tenant_id'], len(payload.encode('utf-8')))
        await admin.execute('SET CONSTRAINTS ALL IMMEDIATE')
        before = await admin.fetchval('SELECT retained_content_bytes FROM inbox_resource_usage WHERE tenant_id=$1', revision['tenant_id'])
        await admin.execute('RESET ROLE')
        await admin.execute('SET LOCAL ROLE ' + identifier(COLLABORATION_MAINTENANCE_ROLE))
        result = await admin.fetchrow('SELECT * FROM public.inbox_purge_expired($1,100)', revision['tenant_id'])
        assert result['purged_revisions']>=1 and result['released_bytes']>=len(payload.encode('utf-8'))
        await admin.execute('RESET ROLE')
        assert await admin.fetchval('SELECT body FROM inbox_note_revisions WHERE id=$1', expired_revision) is None
        assert await admin.fetchval('SELECT original_content_bytes FROM inbox_note_revisions WHERE id=$1', expired_revision) == len(payload.encode('utf-8'))
        after = await admin.fetchval('SELECT retained_content_bytes FROM inbox_resource_usage WHERE tenant_id=$1', revision['tenant_id'])
        assert before-after == result['released_bytes']
    except BaseException as error:
        if process_settle is None:
            raise
        phase_error = error
        if isinstance(error, Exception) and not isinstance(error, TimeoutError):
            raise RuntimeError('backup_process_restore_ordinary_phase_invalid') from None
        raise
    finally:
        if process_settle is None:
            await transaction.rollback()
        else:
            try:
                # The pinned helper shields one bounded cleanup task, including
                # raw ROLLBACK after uncertain BEGIN. It cannot rerun proof.
                await process_settle(admin, transaction, started)
            except asyncio.CancelledError:
                # A repeated cancellation during cleanup must not replace the
                # original ordinary-phase timeout/cancellation after settlement.
                if not isinstance(phase_error, (TimeoutError, asyncio.CancelledError)):
                    raise
            except Exception:
                # Cleanup failure dominates; the caller must discard this
                # connection and must never advance to the paid probe.
                raise RuntimeError('backup_process_restore_ordinary_rollback_failed') from None


async def verify_payment_restore(admin, runtime, identity, fake, ingress, expected):
    """Read restored evidence with real restricted roles; mutate only rollback probes."""
    for table in PAYMENT_TABLES:
        assert expected['table_counts'][table] > 0, 'Nonempty synthetic payment evidence is required'
    actual = await payment_protections(admin)
    assert actual == expected['payment_protections']
    assert len(actual['tables']) == 8 and all(row['relrowsecurity'] and row['relforcerowsecurity'] for row in actual['tables'])
    assert {(row['relname'], row['tgname']) for row in actual['triggers']} == set(PAYMENT_TRIGGERS.items())
    assert all(row['tgenabled'] == 'O' for row in actual['triggers'])
    assert len(actual['current_intent']) == 1
    assert actual['current_intent'][0]['condeferrable'] and actual['current_intent'][0]['condeferred']
    intent_definition = actual['current_intent'][0]['definition']
    assert 'FOREIGN KEY (tenant_id, id, current_intent_id)' in intent_definition
    assert 'billing_payment_attempts(tenant_id, subscription_id, id)' in intent_definition
    privileges = ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER')
    grants = {
        runtime: {'billing_invoices': {'SELECT', 'INSERT'}, 'billing_payment_attempts': {'SELECT', 'INSERT', 'UPDATE'},
                  'billing_payment_facts': {'SELECT', 'INSERT'}, 'billing_provider_object_mappings': {'SELECT', 'INSERT'},
                  'billing_refund_attempts': {'SELECT', 'INSERT', 'UPDATE'}, 'billing_refund_facts': {'SELECT', 'INSERT'},
                  'billing_dispute_facts': {'SELECT', 'INSERT'}, 'billing_financial_blocks': {'SELECT', 'INSERT'}},
        identity: {},
        fake: {'billing_merchants': {'SELECT'}, 'billing_fake_objects': {'SELECT', 'INSERT', 'UPDATE'},
               'billing_fake_events': {'SELECT', 'INSERT', 'UPDATE'}, 'billing_fake_refunds': {'SELECT', 'INSERT', 'UPDATE'},
               'billing_fake_disputes': {'SELECT', 'INSERT', 'UPDATE'}},
        ingress: {'billing_merchants': {'SELECT'}, 'billing_payment_raw_receipts': {'SELECT', 'INSERT', 'UPDATE'},
                  'billing_provider_object_mappings': {'SELECT'}},
    }
    for connection, allowed in grants.items():
        assert await connection.fetchval("""SELECT count(*) FROM pg_roles WHERE rolname=current_user
            AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolinherit OR rolbypassrls)""") == 0
        assert await connection.fetchval("SELECT count(*) FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname=current_user)") == 0
        assert await connection.fetchval("SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tableowner=current_user") == 0
        assert not await connection.fetchval("SELECT has_schema_privilege(current_user,'public','CREATE')")
        for name in FINANCIAL_FUNCTIONS:
            assert not await connection.fetchval("SELECT has_function_privilege(current_user,$1,'EXECUTE')", 'public.' + name + '()')
        for table in ALL_BILLING_EVIDENCE_TABLES:
            for action in privileges:
                assert await connection.fetchval("SELECT has_table_privilege(current_user,$1,$2)",
                    'public.' + table, action) is (action in allowed.get(table, set()))
    assert await fake.fetchval('SELECT current_user') == PAYMENT_FAKE_ROLE
    assert await ingress.fetchval('SELECT current_user') == PAYMENT_INGRESS_ROLE
    for connection in (fake, ingress):
        for table in expected['table_counts']:
            if table in grants[connection]:
                continue
            for action in privileges:
                assert not await connection.fetchval("SELECT has_table_privilege(current_user,$1,$2)", 'public.' + table, action)
    # A transaction-local merchant selection never grants tenant rights, and
    # an ingress merchant may only read the immutable object registry projection.
    for connection, tables in ((fake, (*PAYMENT_MERCHANT_TABLES[:3], *FINANCIAL_MERCHANT_TABLES)),
                               (ingress, ('billing_merchants', 'billing_payment_raw_receipts', 'billing_provider_object_mappings'))):
        for table in tables:
            assert await connection.fetchval('SELECT count(*) FROM ' + identifier(table)) == 0
        for merchant, counts_by_table in expected['payment_scope_counts']['merchants'].items():
            async with connection.transaction():
                await connection.execute("SELECT set_config('app.billing_merchant_id',$1,true)", merchant)
                for table in tables:
                    column = 'id' if table == 'billing_merchants' else 'merchant_id'
                    count = 1 if table == 'billing_merchants' else counts_by_table[table]
                    assert await connection.fetchval('SELECT count(*) FROM ' + identifier(table)) == count
                    assert await connection.fetchval('SELECT count(*) FROM ' + identifier(table)
                        + ' WHERE ' + identifier(column) + '::text<>$1', merchant) == 0
        for table in tables:
            assert await connection.fetchval('SELECT count(*) FROM ' + identifier(table)) == 0
    for table in ALL_TENANT_EVIDENCE_TABLES:
        assert await runtime.fetchval('SELECT count(*) FROM ' + identifier(table)) == 0
    for tenant, counts_by_table in expected['payment_scope_counts']['tenants'].items():
        async with runtime.transaction():
            await runtime.execute("SELECT set_config('app.tenant_id',$1,true)", tenant)
            for table in ALL_TENANT_EVIDENCE_TABLES:
                assert await runtime.fetchval('SELECT count(*) FROM ' + identifier(table)) == counts_by_table[table]
                assert await runtime.fetchval('SELECT count(*) FROM ' + identifier(table) + ' WHERE tenant_id::text<>$1', tenant) == 0
    for table in ALL_TENANT_EVIDENCE_TABLES:
        assert await runtime.fetchval('SELECT count(*) FROM ' + identifier(table)) == 0
    # Exercise each restored trigger, not just its catalog presence. These valid
    # alternative values reach the guards before constraint checks. All probes
    # roll back in the disposable target; the source is read-only throughout.
    probes = {
        'billing_invoices': 'amount_minor=amount_minor',
        'billing_payment_facts': 'amount_minor=amount_minor',
        'billing_provider_object_mappings': 'provider_object_id=provider_object_id',
        'billing_payment_attempts': "provider_key=CASE WHEN provider_key='restore_probe_a' THEN 'restore_probe_b' ELSE 'restore_probe_a' END",
        'billing_fake_objects': "request_hash=CASE WHEN request_hash=repeat('a',64) THEN repeat('b',64) ELSE repeat('a',64) END",
        'billing_fake_events': "body=CASE WHEN body='{}'::jsonb THEN '{\"restore_probe\":true}'::jsonb ELSE '{}'::jsonb END",
        'billing_payment_raw_receipts': "raw_sha256=CASE WHEN raw_sha256=repeat('a',64) THEN repeat('b',64) ELSE repeat('a',64) END",
    }
    for table, assignment in probes.items():
        try:
            async with admin.transaction():
                await admin.execute('UPDATE ' + identifier(table) + ' SET ' + assignment
                    + ' WHERE id=(SELECT id FROM ' + identifier(table) + ' ORDER BY id LIMIT 1)')
                raise AssertionError('Restored payment immutable trigger allowed mutation')
        except asyncpg.CheckViolationError:
            pass
    assert await fingerprints(admin, PAYMENT_TABLES) == {table: expected['table_fingerprints'][table] for table in PAYMENT_TABLES}


async def reject_financial_probe(connection, statement, *values):
    try:
        async with connection.transaction():
            await connection.execute(statement, *values)
            raise AssertionError('Restored financial guard accepted invalid evidence')
    except asyncpg.CheckViolationError:
        pass


async def verify_financial_restore(admin, runtime, identity, fake, ingress, expected):
    """Check sealed definitions and exercise restored guards with rollback only."""
    for table in FINANCIAL_TABLES:
        assert expected['table_counts'][table] > 0, 'Nonempty synthetic refund/dispute evidence is required'
    actual = await financial_protections(admin)
    assert comparable_financial_protections(actual) == comparable_financial_protections(expected['financial_protections']), {
        category: [
            {'row': index, 'fields': sorted(key for key in set(row) | set(prior)
                if row.get(key) != prior.get(key)), **({'name': row['conname'], 'type': row['contype'],
                    'source_definition': prior['definition'], 'restored_definition': row['definition']}
                    if category == 'constraints' else {})}
            for index, (row, prior) in enumerate(zip(actual[category], expected['financial_protections'][category]))
            if row != prior]
        for category in actual if actual[category] != expected['financial_protections'][category]}
    administrator = await admin.fetchval('SELECT current_user')
    roles = [await connection.fetchval('SELECT current_user') for connection in (runtime, identity, fake, ingress)]
    validate_financial_protections(actual, administrator, roles)
    probes = {
        'billing_refund_attempts': "provider_key=CASE WHEN provider_key='restore_probe_a' THEN 'restore_probe_b' ELSE 'restore_probe_a' END",
        'billing_refund_facts': 'amount_minor=amount_minor',
        'billing_dispute_facts': 'revision=revision',
        'billing_financial_blocks': 'kind=kind',
        'billing_fake_refunds': "request_hash=CASE WHEN request_hash=repeat('a',64) THEN repeat('b',64) ELSE repeat('a',64) END",
        'billing_fake_disputes': 'amount_minor=amount_minor+1',
    }
    for table, assignment in probes.items():
        column, context = ('tenant_id', 'app.tenant_id') if table in FINANCIAL_TENANT_TABLES else (
            'merchant_id', 'app.billing_merchant_id')
        row = await admin.fetchrow('SELECT id,' + identifier(column) + ' AS context_id FROM ' + identifier(table) + ' ORDER BY id LIMIT 1')
        assert row is not None
        async with admin.transaction():
            await admin.execute("SELECT set_config($1,$2,true)", context, str(row['context_id']))
            await reject_financial_probe(admin, 'UPDATE ' + identifier(table) + ' SET ' + assignment + ' WHERE id=$1', row['id'])
            await reject_financial_probe(admin, 'DELETE FROM ' + identifier(table) + ' WHERE id=$1', row['id'])
    await verify_financial_bounds_rollback(admin, roles[0], roles[2])
    assert await fingerprints(admin, ALL_BILLING_EVIDENCE_TABLES) == {
        table: expected['table_fingerprints'][table] for table in ALL_BILLING_EVIDENCE_TABLES}


async def verify_financial_bounds_rollback(admin, runtime_role, fake_role):
    """Create coherent test evidence only in one rolled-back restore transaction.

SET LOCAL ROLE applies the exact restricted privileges without granting any role
membership. Independent fake truth and tenant projections share this disposable
transaction solely so every probe can be rolled back without deleting evidence.
No source row or restored subscription, period, usage or original paid row changes.
"""
    original = await admin.fetchrow("""SELECT p.tenant_id,p.subscription_id,p.invoice_id,p.merchant_id,
        i.amount_minor,i.currency FROM billing_payment_attempts p JOIN billing_invoices i
            ON i.tenant_id=p.tenant_id AND i.id=p.invoice_id
        JOIN billing_payment_facts f ON f.tenant_id=p.tenant_id AND f.attempt_id=p.id
        WHERE f.kind='paid' AND f.amount_minor=i.amount_minor AND f.currency=i.currency AND i.amount_minor>0
        ORDER BY p.id LIMIT 1""")
    assert original is not None, 'A positive immutable paid invoice is required for restored financial probes'
    tenant, merchant = original['tenant_id'], original['merchant_id']
    invoice, target_period, payment, payment_object, payment_event, refund_attempt, refund_object = [uuid4() for _ in range(7)]
    payment_key, refund_key = 'restore_payment:' + payment.hex, 'restore_refund:' + refund_attempt.hex
    now = await admin.fetchval('SELECT clock_timestamp()')
    other_time = now + timedelta(microseconds=1)
    transaction = admin.transaction()
    await transaction.start()
    try:
        await admin.execute('SET LOCAL ROLE ' + identifier(fake_role))
        await admin.execute("SELECT set_config('app.billing_merchant_id',$1,true)", str(merchant))
        await admin.execute("""INSERT INTO billing_fake_objects
            (id,merchant_id,provider_key,request_hash,amount_minor,currency)
            VALUES ($1,$2,$3,$4,$5,$6)""", payment_object, merchant, payment_key, 'a' * 64,
            original['amount_minor'], original['currency'])
        await admin.execute("UPDATE billing_fake_objects SET state='succeeded',confirmed_at=$2 WHERE id=$1", payment_object, now)
        payment_body = {'schema_version': 'fake-payment-v1', 'provider': 'fake', 'synthetic': True,
            'event_id': str(payment_event), 'object_id': str(payment_object), 'merchant_id': str(merchant),
            'currency': original['currency'], 'amount_minor': original['amount_minor'], 'status': 'succeeded',
            'occurred_at': now.isoformat().replace('+00:00', 'Z')}
        await admin.execute("""INSERT INTO billing_fake_events (id,merchant_id,object_id,type,occurred_at,body)
            VALUES ($1,$2,$3,'payment.succeeded',$4,$5::jsonb)""", payment_event, merchant, payment_object, now, json.dumps(payment_body))
        await admin.execute('SET LOCAL ROLE ' + identifier(runtime_role))
        await admin.execute("SELECT set_config('app.tenant_id',$1,true)", str(tenant))
        await admin.execute("""INSERT INTO billing_invoices
            (id,tenant_id,subscription_id,predecessor_period_id,target_period_id,kind,plan_version_id,price_version_id,
             currency,precision,amount_minor,account_slot_limit,operator_seat_limit,send_limit,storage_bytes_limit,
             price_snapshot,target_begins_at,target_ends_at,expires_at,synthetic,created_at)
            SELECT $1,tenant_id,subscription_id,predecessor_period_id,$2,kind,plan_version_id,price_version_id,
                currency,precision,amount_minor,account_slot_limit,operator_seat_limit,send_limit,storage_bytes_limit,
                price_snapshot,target_begins_at,target_ends_at,$4::timestamptz+interval '15 minutes',true,$4
            FROM billing_invoices WHERE tenant_id=$5 AND id=$3""", invoice, target_period, original['invoice_id'], now, tenant)
        await admin.execute("""INSERT INTO billing_payment_attempts
            (id,tenant_id,subscription_id,invoice_id,merchant_id,provider_key,provider_object_id,state)
            VALUES ($1,$2,$3,$4,$5,$6,$7,'paid_unapplied')""", payment, tenant, original['subscription_id'], invoice,
            merchant, payment_key, payment_object)
        await admin.execute("""INSERT INTO billing_provider_object_mappings
            (id,tenant_id,attempt_id,merchant_id,provider_object_id) VALUES ($1,$2,$3,$4,$5)""",
            uuid4(), tenant, payment, merchant, payment_object)
        await admin.execute("""INSERT INTO billing_payment_facts
            (id,tenant_id,attempt_id,provider_event_id,provider_object_id,amount_minor,currency,paid_at)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8)""", uuid4(), tenant, payment, payment_event, payment_object,
            original['amount_minor'], original['currency'], now)
        await admin.execute("""INSERT INTO billing_refund_attempts
            (id,tenant_id,subscription_id,payment_attempt_id,invoice_id,merchant_id,provider_key,amount_minor,currency)
            VALUES ($1,$2,$3,$4,$5,$6,$7,1,$8)""", refund_attempt, tenant, original['subscription_id'], payment,
            invoice, merchant, refund_key, original['currency'])
        await admin.execute("UPDATE billing_refund_attempts SET state='unknown' WHERE id=$1", refund_attempt)
        await reject_financial_probe(admin, "UPDATE billing_refund_attempts SET state='failed' WHERE id=$1", refund_attempt)
        await reject_financial_probe(admin, """INSERT INTO billing_refund_attempts
            (id,tenant_id,subscription_id,payment_attempt_id,invoice_id,merchant_id,provider_key,amount_minor,currency)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)""", uuid4(), tenant, original['subscription_id'], payment,
            invoice, merchant, 'restore_over_reserve:' + uuid4().hex, original['amount_minor'], original['currency'])
        assert await admin.fetchval('SELECT state FROM billing_refund_attempts WHERE id=$1', refund_attempt) == 'unknown'
        await admin.execute('SET LOCAL ROLE ' + identifier(fake_role))
        await admin.execute("""INSERT INTO billing_fake_refunds
            (id,merchant_id,payment_object_id,provider_key,request_hash,amount_minor,currency)
            VALUES ($1,$2,$3,$4,$5,1,$6)""", refund_object, merchant, payment_object, refund_key, 'b' * 64, original['currency'])
        await reject_financial_probe(admin, """INSERT INTO billing_fake_refunds
            (id,merchant_id,payment_object_id,provider_key,request_hash,amount_minor,currency)
            VALUES ($1,$2,$3,$4,$5,$6,$7)""", uuid4(), merchant, payment_object, 'restore_provider_excess:' + uuid4().hex,
            'c' * 64, original['amount_minor'], original['currency'])
        await admin.execute("UPDATE billing_fake_refunds SET state='failed',confirmed_at=$2 WHERE id=$1", refund_object, now)
        await admin.execute('SET LOCAL ROLE ' + identifier(runtime_role))
        await admin.execute("UPDATE billing_refund_attempts SET state='failed',provider_refund_id=$2 WHERE id=$1", refund_attempt, refund_object)
        await reject_financial_probe(admin, "UPDATE billing_refund_attempts SET state='unknown' WHERE id=$1", refund_attempt)
        full_attempt, full_refund, full_event, full_fact = [uuid4() for _ in range(4)]
        full_key = 'restore_full_refund:' + full_attempt.hex
        await admin.execute("""INSERT INTO billing_refund_attempts
            (id,tenant_id,subscription_id,payment_attempt_id,invoice_id,merchant_id,provider_key,amount_minor,currency)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)""", full_attempt, tenant, original['subscription_id'], payment,
            invoice, merchant, full_key, original['amount_minor'], original['currency'])
        await admin.execute('SET LOCAL ROLE ' + identifier(fake_role))
        await admin.execute("""INSERT INTO billing_fake_refunds
            (id,merchant_id,payment_object_id,provider_key,request_hash,amount_minor,currency)
            VALUES ($1,$2,$3,$4,$5,$6,$7)""", full_refund, merchant, payment_object, full_key, 'd' * 64,
            original['amount_minor'], original['currency'])
        await admin.execute("UPDATE billing_fake_refunds SET state='succeeded',confirmed_at=$2 WHERE id=$1", full_refund, now)
        refund_body = {'schema_version': 'fake-financial-v2', 'provider': 'fake', 'synthetic': True,
            'event_id': str(full_event), 'object_id': str(payment_object), 'merchant_id': str(merchant),
            'kind': 'refund', 'financial_object_id': str(full_refund), 'provider_key': full_key,
            'currency': original['currency'], 'amount_minor': original['amount_minor'], 'status': 'succeeded',
            'occurred_at': now.isoformat().replace('+00:00', 'Z')}
        await admin.execute("""INSERT INTO billing_fake_events (id,merchant_id,object_id,type,occurred_at,body)
            VALUES ($1,$2,$3,'refund.succeeded',$4,$5::jsonb)""", full_event, merchant, payment_object, now, json.dumps(refund_body))
        await admin.execute('SET LOCAL ROLE ' + identifier(runtime_role))
        fact_statement = """INSERT INTO billing_refund_facts
            (id,tenant_id,subscription_id,payment_attempt_id,invoice_id,merchant_id,refund_attempt_id,
             provider_event_id,provider_refund_id,amount_minor,currency,refunded_at)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)"""
        fact_values = (full_fact, tenant, original['subscription_id'], payment, invoice, merchant, full_attempt,
            full_event, full_refund, original['amount_minor'], original['currency'], now)
        await reject_financial_probe(admin, fact_statement, *(*fact_values[:7], uuid4(), *fact_values[8:]))
        await reject_financial_probe(admin, fact_statement, *(*fact_values[:8], uuid4(), *fact_values[9:]))
        await reject_financial_probe(admin, fact_statement, *(*fact_values[:-1], other_time))
        await reject_financial_probe(admin, "UPDATE billing_refund_attempts SET state='confirmed',provider_refund_id=$2 WHERE id=$1",
            full_attempt, full_refund)
        try:
            async with admin.transaction():
                await admin.execute(fact_statement, *fact_values)
                await admin.execute('SET CONSTRAINTS billing_refund_fact_pair_guard IMMEDIATE')
                raise AssertionError('Restored refund fact committed without confirmed attempt')
        except asyncpg.CheckViolationError:
            pass
        await admin.execute(fact_statement, *fact_values)
        await admin.execute("UPDATE billing_refund_attempts SET state='confirmed',provider_refund_id=$2 WHERE id=$1", full_attempt, full_refund)
        await admin.execute('SET CONSTRAINTS billing_refund_fact_pair_guard IMMEDIATE')
        block_statement = """INSERT INTO billing_financial_blocks
            (id,tenant_id,subscription_id,invoice_id,kind,refund_fact_id,occurred_at)
            VALUES ($1,$2,$3,$4,'full_refund',$5,$6)"""
        await reject_financial_probe(admin, block_statement, uuid4(), tenant, original['subscription_id'], invoice, uuid4(), now)
        await reject_financial_probe(admin, block_statement, uuid4(), tenant, original['subscription_id'], invoice,
            full_fact, other_time)
        await admin.execute(block_statement, uuid4(), tenant, original['subscription_id'], invoice, full_fact, now)
        assert await admin.fetchval('SELECT state FROM billing_refund_attempts WHERE id=$1', full_attempt) == 'confirmed'
        assert await admin.fetchval('SELECT count(*) FROM billing_financial_blocks WHERE invoice_id=$1', invoice) == 1
        # Independently stored dispute and its event are required even on the
        # refunded period; forged revision/event cannot create a second hold.
        dispute, dispute_event, dispute_fact = [uuid4() for _ in range(3)]
        await admin.execute('SET LOCAL ROLE ' + identifier(fake_role))
        await admin.execute("""INSERT INTO billing_fake_disputes
            (id,merchant_id,payment_object_id,status,revision,amount_minor,currency,occurred_at)
            VALUES ($1,$2,$3,'opened',1,$4,$5,$6)""", dispute, merchant, payment_object,
            original['amount_minor'], original['currency'], now)
        dispute_body = {**refund_body, 'event_id': str(dispute_event), 'kind': 'dispute',
            'financial_object_id': str(dispute), 'revision': 1, 'status': 'opened'}
        del dispute_body['provider_key']
        await admin.execute("""INSERT INTO billing_fake_events (id,merchant_id,object_id,type,occurred_at,body)
            VALUES ($1,$2,$3,'dispute.opened',$4,$5::jsonb)""", dispute_event, merchant, payment_object, now, json.dumps(dispute_body))
        await admin.execute('SET LOCAL ROLE ' + identifier(runtime_role))
        dispute_statement = """INSERT INTO billing_dispute_facts
            (id,tenant_id,subscription_id,payment_attempt_id,invoice_id,merchant_id,provider_dispute_id,
             provider_event_id,revision,status,amount_minor,currency,occurred_at)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,1,'opened',$9,$10,$11)"""
        dispute_values = (dispute_fact, tenant, original['subscription_id'], payment, invoice, merchant,
            dispute, dispute_event, original['amount_minor'], original['currency'], now)
        await reject_financial_probe(admin, dispute_statement, *(*dispute_values[:7], uuid4(), *dispute_values[8:]))
        await reject_financial_probe(admin, dispute_statement, *(*dispute_values[:6], uuid4(), *dispute_values[7:]))
        await reject_financial_probe(admin, dispute_statement, *(*dispute_values[:-1], other_time))
        await admin.execute(dispute_statement, *dispute_values)
        await admin.execute("""INSERT INTO billing_financial_blocks
            (id,tenant_id,subscription_id,invoice_id,kind,dispute_fact_id,occurred_at)
            VALUES ($1,$2,$3,$4,'dispute',$5,$6)""", uuid4(), tenant, original['subscription_id'], invoice, dispute_fact, now)
        assert await admin.fetchval('SELECT count(*) FROM billing_financial_blocks WHERE invoice_id=$1', invoice) == 2
    finally:
        await transaction.rollback()


async def run():
    if not __debug__:
        raise RuntimeError('Optimized Python mode is forbidden: backup verification checks must execute')
    env = environment()
    source = parameters(env['DATABASE_ADMIN_URL'])
    for key in ('DATABASE_ADMIN_URL', 'DATABASE_URL', 'IDENTITY_DATABASE_URL',
                'BILLING_FAKE_DATABASE_URL', 'BILLING_INGRESS_DATABASE_URL'):
        selected = parameters(env[key])
        if (env.get('APP_ENV') != 'development' or selected['host'] != '127.0.0.1'
                or selected['port'] != 55432 or selected['database'] != 'messenger_platform'):
            raise RuntimeError('Only the isolated local development database is accepted')
    folder = WORK / 'backups'
    folder.mkdir(exist_ok=True)
    key_path = folder / 'local-backup.key'
    if not key_path.exists():
        with key_path.open('xb') as file:
            file.write(Fernet.generate_key())
    key = key_path.read_bytes()
    source_connection = await asyncpg.connect(**source)
    try:
        async with source_connection.transaction(isolation='repeatable_read', readonly=True):
            snapshot = await source_connection.fetchval('SELECT pg_export_snapshot()')
            original = await counts(source_connection)
            original_fingerprints = await fingerprints(source_connection, original)
            source_checker = await storage_snapshot_checker(source_connection)
            version = source_checker.schema_revision
            if any(original.get(table, 0) <= 0 for table in ALL_BILLING_EVIDENCE_TABLES):
                raise RuntimeError('Backup rehearsal requires nonempty owned synthetic payment/refund/dispute evidence at0021')
            if any(original.get(table, 0) <= 0 for table in COLLABORATION_TABLES):
                raise RuntimeError('Backup rehearsal requires nonempty owned synthetic Inbox collaboration evidence at0025')
            original_payment_protections = await payment_protections(source_connection)
            original_financial_protections = await financial_protections(source_connection)
            restricted_roles = [parameters(env[name])['user'] for name in
                ('DATABASE_URL', 'IDENTITY_DATABASE_URL', 'BILLING_FAKE_DATABASE_URL', 'BILLING_INGRESS_DATABASE_URL')]
            validate_financial_protections(original_financial_protections, source['user'], restricted_roles)
            source_checker, original_storage_protections = await verify_storage_snapshot(
                source_connection, restricted_roles, original)
            original_collaboration_protections = await collaboration_protections(source_connection, restricted_roles)
            validate_collaboration_protections(original_collaboration_protections, source['user'], restricted_roles,
                storage_authority=original_storage_protections is not None)
            original_realtime_protections = None
            if any(table in original for table in REALTIME_TABLES):
                if any(original.get(table, 0) <= 0 for table in REALTIME_TABLES):
                    raise RuntimeError('Backup rehearsal requires all five nonempty synthetic realtime tables at0026')
                original_realtime_protections = await realtime_protections(source_connection, restricted_roles)
                validate_realtime_protections(original_realtime_protections, source['user'], restricted_roles)
                await verify_realtime_resource_meter(source_connection)
            if original_realtime_protections is None:
                raise RuntimeError('backup_realtime_catalog_required')
            original_payment_scopes = await payment_scope_counts(source_connection)
            tenants = await source_connection.fetch('SELECT id FROM workspaces ORDER BY id LIMIT 2')
            tenant_counts = {str(row['id']): await source_connection.fetchval(
                'SELECT count(*) FROM messages WHERE tenant_id=$1', row['id']) for row in tenants}
            # Function ownership is part of the sealed capability boundary.
            # This same-cluster rehearsal restores with the isolated admin and
            # must retain the NOLOGIN storage-function owner as well as ACLs.
            dump = await command(PG / 'pg_dump.exe', ['--format=custom', '--snapshot=' + snapshot,
                '--dbname=' + source['database']], pg_environment(source))
    finally:
        await source_connection.close()
    manifest = {'schema_revision': version, 'table_counts': original, 'table_fingerprints': original_fingerprints,
                'payment_protections': original_payment_protections, 'payment_scope_counts': original_payment_scopes,
                'financial_protections': original_financial_protections,
                'collaboration_protections': original_collaboration_protections,
                'storage_protections': original_storage_protections,
                'realtime_protections': original_realtime_protections,
                'tenant_message_counts': tenant_counts,
                'dump_sha256': hashlib.sha256(dump).hexdigest(), 'synthetic_development_only': True}
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w') as container:
        container.writestr('database.dump', dump)
        container.writestr('manifest.json', json.dumps(manifest))
    backup_id = uuid4().hex
    backup_file = folder / (backup_id + '.fernet')
    backup_file.write_bytes(Fernet(key).encrypt(archive.getvalue()))
    # Restore the saved encrypted artifact, not the in-memory pg_dump result.
    with zipfile.ZipFile(io.BytesIO(Fernet(key).decrypt(backup_file.read_bytes()))) as container:
        restored_dump = container.read('database.dump')
        expected = json.loads(container.read('manifest.json'))
    assert hashlib.sha256(restored_dump).hexdigest() == expected['dump_sha256']
    target = 'mp_restore_' + backup_id
    control = await asyncpg.connect(**parameters(env['DATABASE_ADMIN_URL'], 'postgres'))
    created = False
    runtime = None
    admin = None
    identity = None
    fake = None
    ingress = None
    try:
        await control.execute('CREATE DATABASE ' + identifier(target))
        created = True
        await control.execute('COMMENT ON DATABASE ' + identifier(target) + " IS 'messenger-platform restore rehearsal " + backup_id + "'")
        await command(PG / 'pg_restore.exe', ['--exit-on-error', '--dbname=' + target],
                      pg_environment(source), restored_dump)
        admin = await asyncpg.connect(**parameters(env['DATABASE_ADMIN_URL'], target))
        async with admin.transaction(isolation='repeatable_read', readonly=True):
            await verify_snapshot_preservation(admin, restricted_roles, expected)
        protections = await admin.fetch("""SELECT c.relrowsecurity, c.relforcerowsecurity FROM pg_class c
            JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind='r'
            AND (c.relname='workspaces' OR EXISTS (SELECT 1 FROM pg_attribute a
                WHERE a.attrelid=c.oid AND a.attname IN ('tenant_id','merchant_id') AND NOT a.attisdropped)
                OR c.relname='billing_merchants')""")
        assert protections and all(row['relrowsecurity'] and row['relforcerowsecurity'] for row in protections)
        runtime = await asyncpg.connect(**parameters(env['DATABASE_URL'], target))
        assert await runtime.fetchval('SELECT count(*) FROM messages') == 0
        identity = await asyncpg.connect(**parameters(env['IDENTITY_DATABASE_URL'], target))
        assert not await identity.fetchval("SELECT has_table_privilege(current_user,'public.messages','SELECT')")
        assert await identity.fetchval('SELECT count(*) FROM user_credentials') == expected['table_counts']['user_credentials']
        assert await identity.fetchval("SELECT count(*) FROM pg_roles WHERE rolname=current_user AND (rolsuper OR rolbypassrls)") == 0
        assert await identity.fetchval("SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tableowner=current_user") == 0
        fake = await asyncpg.connect(**parameters(env['BILLING_FAKE_DATABASE_URL'], target))
        ingress = await asyncpg.connect(**parameters(env['BILLING_INGRESS_DATABASE_URL'], target))
        await verify_payment_restore(admin, runtime, identity, fake, ingress, expected)
        await verify_financial_restore(admin, runtime, identity, fake, ingress, expected)
        await verify_collaboration_restore(admin, runtime, identity, fake, ingress, expected)
        await verify_storage_restore(admin, runtime, identity, fake, ingress, expected)
        await verify_realtime_restore(admin, runtime, identity, fake, ingress, expected)
        # Email backup verification includes the newly split dispatch boundaries,
        # not merely table hashes under the owner role.
        assert not await identity.fetchval("SELECT has_table_privilege(current_user,'public.workspace_invitations','SELECT')")
        for table in ('user_credentials', 'user_sessions', 'identity_tokens', 'identity_email_outbox'):
            assert not await runtime.fetchval("SELECT has_table_privilege(current_user,$1,'SELECT')", 'public.' + table)
        assert await identity.fetchval('SELECT count(*) FROM identity_email_outbox') == expected['table_counts']['identity_email_outbox']
        max_tables = ('max_bot_connection_attempts', 'max_bot_identity_owners', 'max_bot_connections',
                      'max_dispatch_owners', 'max_destination_rates', 'max_webhook_routes',
                      'max_raw_receipts', 'max_incoming_events')
        for table in max_tables:
            assert table in expected['table_counts']
            assert not await identity.fetchval("SELECT has_table_privilege(current_user,$1,'SELECT')", 'public.' + table)
            assert await runtime.fetchval('SELECT count(*) FROM ' + identifier(table)) == 0
        inbox_tables = ('contacts', 'conversations', 'conversation_changes')
        for table in inbox_tables:
            assert table in expected['table_counts']
            assert not await identity.fetchval("SELECT has_table_privilege(current_user,$1,'SELECT')", 'public.' + table)
            assert await runtime.fetchval('SELECT count(*) FROM ' + identifier(table)) == 0
        assert await runtime.fetchval("SELECT has_table_privilege(current_user,'public.conversation_changes','INSERT')")
        assert not await runtime.fetchval("SELECT has_table_privilege(current_user,'public.conversation_changes','UPDATE')")
        assert not await runtime.fetchval("SELECT has_table_privilege(current_user,'public.conversation_changes','DELETE')")
        billing_tables = ('billing_subscriptions', 'billing_periods', 'billing_account_allocations',
                          'billing_seat_allocations', 'billing_changes')
        for table in billing_tables:
            assert table in expected['table_counts']
            assert not await identity.fetchval("SELECT has_table_privilege(current_user,$1,'SELECT')", 'public.' + table)
            assert await runtime.fetchval('SELECT count(*) FROM ' + identifier(table)) == 0
        for table in ('billing_plan_versions', 'billing_prices'):
            assert await runtime.fetchval('SELECT count(*) FROM ' + identifier(table)) == expected['table_counts'][table]
            for action in ('INSERT', 'UPDATE', 'DELETE'):
                assert not await runtime.fetchval("SELECT has_table_privilege(current_user,$1,$2)", 'public.' + table, action)
            assert not await identity.fetchval("SELECT has_table_privilege(current_user,$1,'SELECT')", 'public.' + table)
        assert await runtime.fetchval("SELECT has_table_privilege(current_user,'public.billing_changes','INSERT')")
        for action in ('UPDATE', 'DELETE'):
            assert not await runtime.fetchval("SELECT has_table_privilege(current_user,'public.billing_changes',$1)", action)
        for trigger in ('billing_catalog_immutable', 'billing_change_immutable', 'usage_billing_period_immutable'):
            assert await admin.fetchval("SELECT count(*) FROM pg_trigger WHERE tgname=$1 AND tgenabled='O'", trigger) >= 1
        assert await runtime.fetchval("SELECT count(*) FROM pg_roles WHERE rolname=current_user AND (rolsuper OR rolbypassrls)") == 0
        assert await runtime.fetchval("SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tableowner=current_user") == 0
        for tenant, count in expected['tenant_message_counts'].items():
            async with runtime.transaction():
                await runtime.execute("SELECT set_config('app.tenant_id',$1,true)", tenant)
                assert await runtime.fetchval('SELECT count(*) FROM messages') == count
                assert await runtime.fetchval('SELECT count(*) FROM messages WHERE tenant_id::text<>$1', tenant) == 0
        assert await runtime.fetchval('SELECT count(*) FROM messages') == 0
        # Replay only the saved revision on this new restore target. A newer
        # source-tree head must never silently upgrade an older backup proof.
        replay_revision = expected['schema_revision']
        if not isinstance(replay_revision, str) or re.fullmatch(r'[0-9]{4}', replay_revision) is None:
            raise RuntimeError('backup_restore_revision_invalid')
        migration_env = {**env, 'DATABASE_ADMIN_URL': make_url(env['DATABASE_ADMIN_URL']).set(database=target).render_as_string(hide_password=False)}
        await command(sys.executable, ['-m', 'messenger_platform_api.migrate', '--revision', replay_revision], migration_env)
        async with admin.transaction(isolation='repeatable_read', readonly=True):
            await verify_snapshot_preservation(admin, restricted_roles, expected)
        report = {'backup_id': backup_id, 'schema_revision': version, 'tables_verified': len(original),
                  'row_counts_verified': sum(original.values()), 'table_row_hashes_verified': True, 'snapshot_consistent': True,
                  'encrypted_roundtrip': True, 'rls_runtime_verified': True, 'identity_role_verified': True,
                  'email_role_boundary_verified': True,
                  'max_role_boundary_verified': True,
                  'inbox_role_boundary_verified': True,
                  'inbox_rows_verified': {table: expected['table_counts'][table] for table in inbox_tables},
                  'billing_role_boundary_verified': True,
                  'billing_catalog_read_only_verified': True,
                  'billing_immutable_triggers_verified': True,
                  'billing_rows_verified': {table: expected['table_counts'][table] for table in billing_tables},
                  'payment_role_boundary_verified': True,
                  'payment_merchant_rls_verified': True,
                  'payment_immutable_trigger_probes_verified': True,
                  'payment_protection_definitions_verified': True,
                  'payment_current_intent_scope_verified': True,
                  'payment_nonempty_rows_verified': {table: expected['table_counts'][table] for table in PAYMENT_TABLES},
                  'financial_role_boundary_verified': True,
                  'financial_merchant_rls_verified': True,
                  'financial_immutable_trigger_probes_verified': True,
                  'financial_triggers_verified': len(FINANCIAL_TRIGGERS),
                  'financial_protection_definitions_verified': True,
                  'financial_sealed_definers_verified': len(SEALED_FINANCIAL_FUNCTIONS),
                  'financial_public_function_execute_revoked_verified': len(FINANCIAL_FUNCTIONS),
                  'financial_scoped_constraints_verified': len(FINANCIAL_SCOPED_CONSTRAINTS),
                  'financial_balance_and_evidence_rollback_probes_verified': True,
                  'financial_nonempty_rows_verified': {table: expected['table_counts'][table] for table in FINANCIAL_TABLES},
                  'collaboration_role_boundary_verified': True,
                  'collaboration_protection_definitions_verified': True,
                  'collaboration_triggers_verified': len(COLLABORATION_TRIGGERS),
                  'collaboration_scoped_constraints_verified': len(COLLABORATION_SCOPED_CONSTRAINTS),
                  'collaboration_sealed_purge_verified': True,
                  'collaboration_immutable_and_purge_rollback_probes_verified': True,
                  'collaboration_retained_resource_meter_verified': True,
                  'collaboration_generated_search_indexes_verified': True,
                  'collaboration_nonempty_rows_verified': {table: expected['table_counts'][table] for table in COLLABORATION_TABLES},
                  'force_rls_tables_verified': len(protections), 'migration_replay': True,
                  'source_modified': False, 'temporary_database_removed': False}
        if expected.get('realtime_protections'):
            report.update({'realtime_role_boundary_verified': True, 'realtime_protection_definitions_verified': True,
                'realtime_original_actor_scopes_verified': True, 'realtime_triggers_verified': len(REALTIME_TRIGGERS),
                'realtime_scoped_constraints_verified': len(REALTIME_SCOPED_CONSTRAINTS),
                'realtime_separate_sealed_compaction_verified': True, 'realtime_bounded_compaction_rollback_verified': True,
                'realtime_capacity_and_retained_floors_verified': True, 'realtime_fixed_metadata_unit_policy_version': 1,
                'realtime_nonempty_rows_verified': {table: expected['table_counts'][table] for table in REALTIME_TABLES}})
        if expected.get('storage_protections'):
            report.update({'storage_role_boundary_verified': True, 'storage_function_ownership_preserved': True,
                'storage_protection_definitions_verified': True, 'storage_source_cache_shadow_verified': True,
                'storage_receipt_and_first_terminal_bindings_verified': True,
                'storage_direct_meter_and_unpaired_charge_rollback_probes_verified': True,
                'storage_unchanged_physical_purge_once_verified': True,
                'storage_unchanged_physical_purge_repeat_verified': True,
                'storage_schema_checker_revision': expected['schema_revision'],
                'storage_nonempty_rows_verified': {table: expected['table_counts'][table] for table in
                    (STORAGE_TABLES if version == '0028' else source_checker.protected_tables)}})
            if version == '0029':
                report.update({'storage_0029_independent_media_source_audit_verified': True,
                    'storage_0029_media_compatible_legacy_purge_rollback_verified': True,
                    'media_scanner_http_process_or_production_readiness': False})
            elif version == '0030':
                report.update({'storage_0030_independent_media_ownership_audit_verified': True,
                    'storage_0030_media_compatible_paid_purge_rollback_verified': True,
                    'storage_0030_historical_ownership_preserved': True,
                    'media_operational_restore_readiness': False,
                    'media_scanner_ready_download_or_production_readiness': False})
    finally:
        if runtime:
            await runtime.close()
        if admin:
            await admin.close()
        if identity:
            await identity.close()
        if fake:
            await fake.close()
        if ingress:
            await ingress.close()
        if created:
            marker = await control.fetchval("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=$1", target)
            if marker != 'messenger-platform restore rehearsal ' + backup_id:
                raise RuntimeError('Restore target ownership marker changed; refusing cleanup')
            await control.execute('DROP DATABASE ' + identifier(target))
            assert not await control.fetchval('SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname=$1)', target)
        await control.close()
    source_verification = await asyncpg.connect(**source)
    try:
        async with source_verification.transaction(isolation='repeatable_read', readonly=True):
            await verify_snapshot_preservation(source_verification, restricted_roles, expected, exact_catalogs=True)
    finally:
        await source_verification.close()
    report['source_row_hashes_unchanged_verified'] = True
    report['temporary_database_removed'] = True
    (WORK / 'backup-restore-report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report))


async def collect_scanner_backup_foundation(connection):
    roles = ['messenger_runtime', 'messenger_identity', 'messenger_billing_fake', 'messenger_billing_ingress']
    payment = await payment_protections(connection)
    financial = await financial_protections(connection)
    collaboration = await collaboration_protections(connection, roles)
    realtime = await realtime_protections(connection, roles)
    assert {row['relname'] for row in payment['tables']} == set(PAYMENT_TABLES)
    assert all(row['relrowsecurity'] and row['relforcerowsecurity'] for row in payment['tables'])
    assert {(row['relname'], row['tgname']) for row in payment['triggers']} == set(PAYMENT_TRIGGERS.items())
    assert all(row['tgenabled'] == 'O' for row in payment['triggers'])
    validate_financial_protections(financial, 'postgres', roles)
    validate_collaboration_protections(collaboration, 'postgres', roles, storage_authority=True)
    validate_realtime_protections(realtime, 'postgres', roles)
    await verify_realtime_resource_meter(connection, require_nonempty=False)

    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()

    raw = {'payment': payment, 'financial': financial, 'collaboration': collaboration, 'realtime': realtime}
    portable = {name: comparable_financial_protections(value) if name != 'payment' else value for name, value in raw.items()}
    return {'exact': {name: digest(value) for name, value in raw.items()},
            'restore': {name: digest(value) for name, value in portable.items()}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scanner-0031', action='store_true', help='Verify scanner backup on a separate local cluster')
    parser.add_argument('--source-profile', choices=('installation', 'restored'))
    parser.add_argument('--pg-bin', type=Path)
    parser.add_argument('--artifacts', type=Path)
    args = parser.parse_args(argv)
    if not args.scanner_0031:
        if any(value is not None for value in (args.source_profile, args.pg_bin, args.artifacts)):
            parser.error('These options require --scanner-0031')
        asyncio.run(run())
        return

    api_path = str(ROOT / 'apps' / 'api')
    sys.path.insert(0, api_path)
    try:
        try:
            from media_scan_0031_backup import ScannerBackupError, run_scanner_backup
        except ImportError:
            raise SystemExit('Scanner backup checker unavailable') from None
        try:
            report = asyncio.run(run_scanner_backup(environment=os.environ, pg_bin=args.pg_bin or PG,
                directory=args.artifacts or WORK / 'backups', reconstruct_inbox=verify_collaboration_resource_meter,
                collect_foundation=collect_scanner_backup_foundation, source_profile=args.source_profile or 'installation'))
        except ScannerBackupError as error:
            raise SystemExit(str(error)) from None
        except Exception:
            raise SystemExit('Scanner backup or restore verification failed') from None
    finally:
        sys.path.remove(api_path)
    print(json.dumps(report))


if __name__ == '__main__':
    main()
