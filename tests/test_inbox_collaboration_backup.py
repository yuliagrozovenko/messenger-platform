"""Failure-oriented private Inbox restore checks; root runs the actual restore."""
from copy import deepcopy
import importlib.util
from pathlib import Path
import sys

import pytest

from messenger_platform_api import inbox_collaboration_models as ic

ROOT = Path(__file__).resolve().parents[1]


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scripts_path = str(ROOT / "scripts")
sys.path.insert(0, scripts_path)
try:
    backup = _load(ROOT / "scripts/backup_restore_check.py", "inbox_backup_checker")
finally:
    sys.path.remove(scripts_path)

migration = _load(ROOT / "apps/api/migrations/versions/0022_inbox_collaboration.py", "inbox_backup_migration")
proof_migration = _load(ROOT / "apps/api/migrations/versions/0023_inbox_attention_evidence.py", "inbox_backup_proof_migration")
private_attention_migration = _load(ROOT / "apps/api/migrations/versions/0025_inbox_private_attention_guard.py", "inbox_backup_private_attention_migration")
ADMINISTRATOR = "synthetic_restore_administrator"
RESTRICTED_ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress")


def catalog():
    functions = {**migration.FUNCTION_SQL, **proof_migration.FUNCTION_SQL,
        "inbox_attention_evidence_guard": private_attention_migration.FUNCTION_SQL, "inbox_purge_expired": migration.PURGE_SQL}
    roles = (*RESTRICTED_ROLES, ic.MAINTENANCE_ROLE)
    policies = []
    constraints = []
    for table in ic.TENANT_TABLES:
        expression = "(tenant_id = (NULLIF(current_setting('app.tenant_id'::text, true), ''::text))::uuid)"
        policies.append({"tablename": table.name, "policyname": "tenant_boundary", "permissive": "PERMISSIVE",
            "roles": [RESTRICTED_ROLES[0]], "cmd": "ALL", "qual": expression, "with_check": expression})
        for constraint in table.foreign_key_constraints:
            if not constraint.name:
                continue
            elements = list(constraint.elements)
            constraints.append({"relname": table.name, "conname": constraint.name, "contype": "f",
                "condeferrable": False, "condeferred": False,
                "definition": "FOREIGN KEY (" + ", ".join(element.parent.name for element in elements)
                    + ") REFERENCES " + elements[0].column.table.name + "("
                    + ", ".join(element.column.name for element in elements) + ")"})
    privileges = []
    for role in roles:
        for table in ic.TENANT_TABLES:
            grants = {"SELECT", "INSERT"} if table.name in backup.COLLABORATION_IMMUTABLE_TABLES else {"SELECT", "INSERT", "UPDATE"}
            if table is ic.conversation_labels:
                grants = {"SELECT", "INSERT", "DELETE"}
            if role != RESTRICTED_ROLES[0]:
                grants = set()
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
                privileges.append({"role": role, "table": table.name, "privilege": privilege, "allowed": privilege in grants})
    return {
        "tables": [{"relname": table.name, "relrowsecurity": True, "relforcerowsecurity": True} for table in ic.TENANT_TABLES],
        "triggers": [{"relname": table, "tgname": trigger, "tgenabled": "O",
            "tgdeferrable": trigger in {"inbox_current_revision_guard", "inbox_attention_evidence_guard"},
            "tginitdeferred": trigger in {"inbox_current_revision_guard", "inbox_attention_evidence_guard"}}
            for table, trigger in backup.COLLABORATION_TRIGGERS],
        "functions": [{"proname": name, "prosecdef": name == "inbox_purge_expired",
            "proconfig": ["search_path=pg_catalog, public"], "owner": ADMINISTRATOR, "public_execute": False,
            "identity_arguments": "tenant_uuid uuid, batch_limit integer" if name == "inbox_purge_expired" else "",
            "return_type": "record" if name == "inbox_purge_expired" else "trigger",
            "result_definition": "TABLE(purged_revisions integer, released_bytes bigint)" if name == "inbox_purge_expired" else "trigger",
            "language": "plpgsql", "kind": "f", "definition": definition} for name, definition in functions.items()],
        "policies": policies, "constraints": constraints,
        "indexes": [{"tablename": table, "indexname": name,
            "indexdef": "CREATE INDEX " + name + " ON public." + table + " USING gin (search_vector)"}
            for table, name in (("messages", "ix_message_search_vector"), ("inbox_note_revisions", "ix_inbox_note_revision_search"),
                               ("inbox_saved_reply_revisions", "ix_inbox_saved_reply_revision_search"))],
        "generated_columns": [{"relname": table, "attname": "search_vector", "generated": "s",
            "expression": "to_tsvector('simple'::regconfig, COALESCE(body, ''::text))"}
            for table in ("messages", "inbox_note_revisions", "inbox_saved_reply_revisions")],
        "privileges": privileges,
        "function_privileges": [{"role": role, "function": name,
            "allowed": role == ic.MAINTENANCE_ROLE and name == "inbox_purge_expired"}
            for role in roles for name in backup.COLLABORATION_FUNCTIONS],
        "role_state": [{"rolname": role, "rolcanlogin": True, "rolsuper": False, "rolcreatedb": False,
            "rolcreaterole": False, "rolinherit": False, "rolbypassrls": False, "member_of_role": False,
            "owns_table": False, "schema_create": False} for role in roles],
    }


def test_private_restore_validator_accepts_the_current_scoped_sealed_contract():
    backup.validate_collaboration_protections(catalog(), ADMINISTRATOR, RESTRICTED_ROLES)
    assert set(backup.COLLABORATION_FUNCTIONS) == {*migration.FUNCTION_SQL, "inbox_purge_expired"}
    assert backup.COLLABORATION_TABLES == tuple(table.name for table in ic.TENANT_TABLES)


@pytest.mark.parametrize("expression", ["OLD.last_inbound_live_sequence=NEW.last_inbound_live_sequence",
    "OLD.last_answered_inbound_sequence=NEW.last_answered_inbound_sequence"])
def test_matching_restore_cannot_drop_one_attention_shortcut_predicate(expression):
    actual = catalog()
    row = next(row for row in actual["functions"] if row["proname"] == "inbox_attention_evidence_guard")
    row["definition"] = row["definition"].replace(expression, "true")
    with pytest.raises(AssertionError):
        backup.validate_collaboration_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize(("field", "value"), [("prosecdef", False), ("proconfig", ["search_path=public,pg_temp"]),
    ("owner", RESTRICTED_ROLES[0]), ("public_execute", True), ("identity_arguments", "batch_limit integer"),
    ("return_type", "jsonb"), ("result_definition", "TABLE(body text)"), ("language", "sql"), ("kind", "p")])
def test_equal_but_unsafe_purge_function_is_not_proof(field, value):
    actual = catalog()
    next(row for row in actual["functions"] if row["proname"] == "inbox_purge_expired")[field] = value
    with pytest.raises(AssertionError):
        backup.validate_collaboration_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize(("original", "replacement"), [("batch_limit>100", "batch_limit>10000"),
    ("FROM public.inbox_note_revisions", "FROM inbox_note_revisions"),
    ("SKIP LOCKED", ""), ("SECURITY DEFINER", ""),
    ("retained_content_bytes=retained_content_bytes-released", "retained_content_bytes=0")])
def test_equal_but_weakened_purge_definition_is_rejected(original, replacement):
    actual = catalog()
    row = next(row for row in actual["functions"] if row["proname"] == "inbox_purge_expired")
    row["definition"] = row["definition"].replace(original, replacement)
    with pytest.raises(AssertionError):
        backup.validate_collaboration_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize(("section", "field", "value"), [("tables", "relforcerowsecurity", False),
    ("tables", "relrowsecurity", False), ("triggers", "tgenabled", "D"), ("policies", "roles", ["public"]),
    ("policies", "cmd", "SELECT"), ("policies", "with_check", "true"),
    ("generated_columns", "generated", ""), ("generated_columns", "expression", "to_tsvector('english'::regconfig, body)"),
    ("indexes", "indexdef", "CREATE INDEX bad ON messages (search_vector)")])
def test_equal_but_insecure_scope_or_search_schema_is_rejected(section, field, value):
    actual = catalog()
    actual[section][0][field] = value
    with pytest.raises(AssertionError):
        backup.validate_collaboration_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize("role", (*RESTRICTED_ROLES[1:], ic.MAINTENANCE_ROLE))
def test_private_select_grant_cannot_leak_to_identity_provider_ingress_or_maintenance(role):
    actual = catalog()
    row = next(row for row in actual["privileges"] if row["role"] == role and row["privilege"] == "SELECT")
    row["allowed"] = True
    with pytest.raises(AssertionError):
        backup.validate_collaboration_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize("role", RESTRICTED_ROLES)
def test_runtime_family_must_not_have_purge_execute(role):
    actual = catalog()
    next(row for row in actual["function_privileges"] if row["role"] == role and row["function"] == "inbox_purge_expired")["allowed"] = True
    with pytest.raises(AssertionError):
        backup.validate_collaboration_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize("field", ["rolsuper", "rolcreatedb", "rolcreaterole", "rolinherit", "rolbypassrls", "member_of_role", "owns_table", "schema_create"])
def test_a_matching_privileged_role_is_rejected(field):
    actual = catalog()
    next(row for row in actual["role_state"] if row["rolname"] == ic.MAINTENANCE_ROLE)[field] = True
    with pytest.raises(AssertionError):
        backup.validate_collaboration_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize("constraint", list(backup.COLLABORATION_SCOPED_CONSTRAINTS))
def test_private_foreign_key_scope_cannot_be_reduced_to_global_uuid(constraint):
    actual = catalog()
    next(row for row in actual["constraints"] if row["conname"] == constraint)["definition"] = "FOREIGN KEY (note_id) REFERENCES inbox_notes(id)"
    with pytest.raises(AssertionError):
        backup.validate_collaboration_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize("section", ["tables", "triggers", "functions", "policies", "privileges", "function_privileges", "role_state"])
def test_overload_or_duplicate_catalog_entry_is_rejected(section):
    actual = catalog()
    actual[section].append(deepcopy(actual[section][0]))
    with pytest.raises(AssertionError):
        backup.validate_collaboration_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize("field", ["tgdeferrable", "tginitdeferred"])
def test_current_revision_and_attention_guards_remain_deferred_commit_checks(field):
    actual = catalog()
    next(row for row in actual["triggers"] if row["tgname"] == "inbox_current_revision_guard")[field] = False
    with pytest.raises(AssertionError):
        backup.validate_collaboration_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize("table", backup.COLLABORATION_TABLES)
async def test_restore_requires_nonempty_each_private_table(table):
    expected = {"table_counts": {name: 1 for name in backup.COLLABORATION_TABLES}}
    expected["table_counts"][table] = 0
    with pytest.raises(AssertionError, match="Nonempty synthetic private Inbox evidence"):
        await backup.verify_collaboration_restore(object(), object(), object(), object(), object(), expected)
