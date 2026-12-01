"""Failure-oriented checks for the isolated restore verifier; no database I/O.

Root separately runs the actual encrypted restore. These checks ensure that an
insecure but identical source/restore catalog cannot count as successful proof.
"""
from copy import deepcopy
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import sys
from uuid import uuid4

import asyncpg
import pytest

from messenger_platform_api import billing_refund_models as rm


ROOT = Path(__file__).resolve().parents[1]


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scripts_path = str(ROOT / 'scripts')
sys.path.insert(0, scripts_path)
try:
    backup = _load(ROOT / 'scripts/backup_restore_check.py', 'refund_backup_checker')
finally:
    sys.path.remove(scripts_path)

migration = _load(ROOT / 'apps/api/migrations/versions/0021_billing_refunds.py', 'refund_backup_migration')
ADMINISTRATOR = 'synthetic_restore_administrator'
RESTRICTED_ROLES = ('messenger_runtime', 'messenger_identity', 'messenger_billing_fake', 'messenger_billing_ingress')


@pytest.mark.parametrize('source,restored', [
    ('CHECK (((a >= 1 AND a <= 100) AND currency=\'RUB\'))', 'CHECK (a >= 1 AND a <= 100 AND currency=\'RUB\')'),
    ('CHECK (((a OR b) OR c))', 'CHECK (a OR b OR c)'),
    ('CHECK (((a AND b) AND (c OR d)))', 'CHECK (a AND b AND (c OR d))'),
    ("CHECK (((x='literal AND (OR)' AND y='a'' OR ''b') AND z=1))", "CHECK (x='literal AND (OR)' AND y='a'' OR ''b' AND z=1)"),
])
def test_restored_check_associativity_keeps_literals_and_mixed_groups(source, restored):
    assert backup.canonical_check_definition(source) == backup.canonical_check_definition(restored)


@pytest.mark.parametrize('source,restored', [
    ('CHECK ((a AND b) OR c)', 'CHECK (a AND (b OR c))'),
    ('CHECK (a>=1 AND a<=100)', 'CHECK (a>=1 OR a<=100)'),
    ("CHECK (x='a AND b')", "CHECK (x='a OR b')"),
    ('CHECK (NOT (a AND b))', 'CHECK (NOT a AND b)'),
    ('CHECK (a>=1 AND a<=100)', 'CHECK (a>=0 AND a<=100)'),
    ('CHECK (CASE WHEN a THEN b AND c ELSE d END)', 'CHECK (CASE WHEN a THEN (b AND c) ELSE d END)'),
])
def test_financial_check_comparison_never_erases_changed_boolean_money_or_opaque_semantics(source, restored):
    assert backup.canonical_check_definition(source) != backup.canonical_check_definition(restored)


def catalog():
    policies = []
    constraints = []
    for table in (*rm.TENANT_TABLES, *rm.MERCHANT_TABLES):
        tenant = table in rm.TENANT_TABLES
        column, context = ('tenant_id', 'app.tenant_id') if tenant else ('merchant_id', 'app.billing_merchant_id')
        expression = f"({column} = (NULLIF(current_setting('{context}'::text, true), ''::text))::uuid)"
        policies.append({'tablename': table.name, 'policyname': 'tenant_boundary' if tenant else 'merchant_boundary',
            'permissive': 'PERMISSIVE', 'roles': [RESTRICTED_ROLES[0] if tenant else RESTRICTED_ROLES[2]],
            'cmd': 'ALL', 'qual': expression, 'with_check': expression})
        for constraint in table.foreign_key_constraints:
            elements = list(constraint.elements)
            constraints.append({'relname': table.name, 'conname': constraint.name, 'contype': 'f',
                'condeferrable': False, 'condeferred': False,
                'definition': 'FOREIGN KEY (' + ', '.join(element.parent.name for element in elements)
                    + ') REFERENCES ' + elements[0].column.table.name + '('
                    + ', '.join(element.column.name for element in elements) + ')'})
    return {
        'tables': [{'relname': table.name, 'relrowsecurity': True, 'relforcerowsecurity': True}
            for table in (*rm.TENANT_TABLES, *rm.MERCHANT_TABLES)],
        'triggers': [{'relname': table, 'tgname': trigger, 'tgenabled': 'O',
            'tgdeferrable': trigger == 'billing_refund_fact_pair_guard',
            'tginitdeferred': trigger == 'billing_refund_fact_pair_guard'}
            for table, trigger in backup.FINANCIAL_TRIGGERS],
        'functions': [{'proname': name, 'prosecdef': name in migration.SEALED_FUNCTIONS,
            'proconfig': ['search_path=pg_catalog, public'], 'owner': ADMINISTRATOR, 'public_execute': False,
            'identity_arguments': '', 'return_type': 'trigger', 'language': 'plpgsql', 'kind': 'f',
            'definition': definition}
            for name, definition in migration.FUNCTION_SQL.items()],
        'policies': policies,
        'constraints': constraints,
    }


def test_financial_verifier_accepts_the_scoped_migration_contract():
    backup.validate_financial_protections(catalog(), ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize(('field', 'value'), [
    ('prosecdef', False), ('proconfig', ['search_path=public, pg_temp']),
    ('owner', RESTRICTED_ROLES[0]), ('public_execute', True), ('identity_arguments', 'scope uuid'),
    ('return_type', 'jsonb'), ('language', 'sql'), ('kind', 'p'),
])
def test_equal_but_unsealed_function_catalog_is_rejected(field, value):
    actual = catalog()
    actual['functions'][0][field] = value
    with pytest.raises(AssertionError):
        backup.validate_financial_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize('definition', [
    "CREATE FUNCTION public.billing_refund_attempt_guard() RETURNS trigger AS $$ EXECUTE 'SELECT 1'; $$ LANGUAGE plpgsql",
    "CREATE FUNCTION public.billing_refund_attempt_guard() RETURNS trigger AS $$ SELECT * FROM billing_fake_refunds; $$ LANGUAGE plpgsql",
    "CREATE FUNCTION public.billing_refund_attempt_guard() RETURNS trigger AS $$ DECLARE x billing_fake_refunds%ROWTYPE; $$ LANGUAGE plpgsql",
    "CREATE FUNCTION public.billing_refund_attempt_guard() RETURNS trigger AS $$ SELECT * FROM pg_temp.billing_fake_refunds; $$ LANGUAGE plpgsql",
])
def test_equal_but_unqualified_or_dynamic_definer_is_rejected(definition):
    actual = catalog()
    actual['functions'][0]['definition'] = definition
    with pytest.raises(AssertionError):
        backup.validate_financial_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize(('section', 'field', 'value'), [
    ('tables', 'relrowsecurity', False), ('tables', 'relforcerowsecurity', False),
    ('triggers', 'tgenabled', 'D'), ('policies', 'roles', ['public']),
    ('policies', 'cmd', 'SELECT'), ('policies', 'permissive', 'RESTRICTIVE'),
    ('policies', 'with_check', 'true'),
])
def test_equal_but_weakened_scope_or_guard_catalog_is_rejected(section, field, value):
    actual = catalog()
    actual[section][0][field] = value
    with pytest.raises(AssertionError):
        backup.validate_financial_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize('expression', [
    "(tenant_id = (NULLIF(current_setting('app.other_tenant_id'::text, true), ''::text))::uuid)",
    "(tenant_id = (NULLIF(current_setting('app.tenant_id'::text, true), ''::text))::uuid) OR true",
])
def test_policy_with_context_bypass_is_rejected_even_when_using_matches_check(expression):
    actual = catalog()
    actual['policies'][0].update(qual=expression, with_check=expression)
    with pytest.raises(AssertionError):
        backup.validate_financial_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize('section', ['tables', 'triggers', 'functions', 'policies'])
def test_additional_matching_name_or_overload_is_rejected(section):
    actual = catalog()
    actual[section].append(deepcopy(actual[section][0]))
    with pytest.raises(AssertionError):
        backup.validate_financial_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize('field', ['tgdeferrable', 'tginitdeferred'])
def test_refund_fact_pair_must_be_a_deferred_commit_guard(field):
    actual = catalog()
    next(row for row in actual['triggers'] if row['tgname'] == 'billing_refund_fact_pair_guard')[field] = False
    with pytest.raises(AssertionError):
        backup.validate_financial_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize('constraint', list(backup.FINANCIAL_SCOPED_CONSTRAINTS))
def test_financial_scope_cannot_be_replaced_by_an_unscoped_foreign_key(constraint):
    actual = catalog()
    next(row for row in actual['constraints'] if row['conname'] == constraint)['definition'] = (
        'FOREIGN KEY (invoice_id) REFERENCES billing_invoices(id)')
    with pytest.raises(AssertionError):
        backup.validate_financial_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize('table', backup.FINANCIAL_TABLES)
async def test_financial_restore_requires_nonempty_evidence_before_marking_proof(table):
    expected = {'table_counts': {name: 1 for name in backup.FINANCIAL_TABLES}}
    expected['table_counts'][table] = 0
    with pytest.raises(AssertionError, match='Nonempty synthetic refund/dispute evidence'):
        await backup.verify_financial_restore(object(), object(), object(), object(), object(), expected)


class Savepoint:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        self.connection.entered += 1

    async def __aexit__(self, kind, value, traceback):
        self.connection.rolled_back += kind is not None

    async def start(self):
        self.connection.entered += 1

    async def rollback(self):
        self.connection.rolled_back += 1


class RejectionConnection:
    def __init__(self, failure=None):
        self.failure = failure
        self.entered = 0
        self.rolled_back = 0

    def transaction(self):
        return Savepoint(self)

    async def execute(self, statement, *values):
        if self.failure is not None:
            raise self.failure


async def test_expected_guard_rejection_rolls_back_the_savepoint():
    connection = RejectionConnection(asyncpg.CheckViolationError('synthetic guard rejection'))
    await backup.reject_financial_probe(connection, 'UPDATE synthetic SET value=$1', 1)
    assert connection.entered == connection.rolled_back == 1


async def test_invalid_probe_accepted_by_database_is_a_failure_and_rolls_back():
    connection = RejectionConnection()
    with pytest.raises(AssertionError, match='accepted invalid evidence'):
        await backup.reject_financial_probe(connection, 'UPDATE synthetic SET value=$1', 1)
    assert connection.entered == connection.rolled_back == 1


async def test_unrelated_sql_error_does_not_count_as_a_verified_guard():
    connection = RejectionConnection(asyncpg.UndefinedTableError('synthetic schema failure'))
    with pytest.raises(asyncpg.UndefinedTableError):
        await backup.reject_financial_probe(connection, 'UPDATE synthetic SET value=$1', 1)
    assert connection.entered == connection.rolled_back == 1


class InterruptedBoundsConnection(RejectionConnection):
    def __init__(self):
        super().__init__()
        self.original = {'tenant_id': uuid4(), 'subscription_id': uuid4(), 'invoice_id': uuid4(),
            'merchant_id': uuid4(), 'amount_minor': 100, 'currency': 'USD'}
        self.statements = []

    async def fetchrow(self, statement):
        return self.original

    async def fetchval(self, statement):
        return datetime(2026, 10, 13, tzinfo=timezone.utc)

    async def execute(self, statement, *values):
        self.statements.append(statement)
        if 'INSERT INTO billing_invoices' in statement:
            raise OSError('synthetic interrupted restore probe')


async def test_interrupted_bound_probe_rolls_back_role_switches_and_provider_rows():
    connection = InterruptedBoundsConnection()
    with pytest.raises(OSError, match='synthetic interrupted restore probe'):
        await backup.verify_financial_bounds_rollback(connection, RESTRICTED_ROLES[0], RESTRICTED_ROLES[2])
    assert connection.entered == connection.rolled_back == 1
    statements = connection.statements
    assert 'SET LOCAL ROLE "messenger_billing_fake"' in statements
    assert 'SET LOCAL ROLE "messenger_runtime"' in statements
    assert any("set_config('app.billing_merchant_id'" in statement for statement in statements)
    assert any("set_config('app.tenant_id'" in statement for statement in statements)
    assert not any(statement.startswith(('GRANT', 'REVOKE', 'ALTER ROLE', 'DELETE', 'DROP')) for statement in statements)
