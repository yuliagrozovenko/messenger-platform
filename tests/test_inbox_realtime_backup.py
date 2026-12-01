"""Failure-oriented independent0026 restore catalog validation; no database in pure tests."""
import hashlib
import re

import pytest

from messenger_platform_api import inbox_realtime_models as rt
from test_inbox_collaboration_backup import backup, catalog as old_catalog, ADMINISTRATOR, RESTRICTED_ROLES
from test_inbox_realtime_migration import migration


def catalog():
    old = old_catalog()
    roles = (*RESTRICTED_ROLES, backup.COLLABORATION_MAINTENANCE_ROLE, rt.MAINTENANCE_ROLE)
    functions = {**migration.FUNCTION_SQL, "inbox_realtime_compact": migration.COMPACTION_SQL}
    expression = "(tenant_id = (NULLIF(current_setting('app.tenant_id'::text, true), ''::text))::uuid)"
    constraints = []
    for table in rt.TENANT_TABLES:
        for fk in table.foreign_key_constraints:
            if not fk.name:
                continue
            elements = list(fk.elements)
            constraints.append({"relname": table.name, "conname": fk.name, "contype": "f",
                "condeferrable": False, "condeferred": False, "definition": "FOREIGN KEY ("
                +", ".join(element.parent.name for element in elements)+") REFERENCES "
                +elements[0].column.table.name+"("+", ".join(element.column.name for element in elements)+")"})
    privileges = []
    for role in roles:
        for table in rt.TENANT_TABLES:
            grants = {"SELECT", "INSERT"} if table is rt.events else {"SELECT", "INSERT", "UPDATE"}
            if role != RESTRICTED_ROLES[0]:
                grants = set()
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
                privileges.append({"role": role, "table": table.name, "privilege": privilege, "allowed": privilege in grants})
    return {
        "tables": [{"relname": table.name, "relrowsecurity": True, "relforcerowsecurity": True} for table in rt.TENANT_TABLES],
        "triggers": [{"relname": table, "tgname": name, "tgenabled": "O",
            "tgdeferrable": name == "inbox_refresh_stream_counted_guard", "tginitdeferred": name == "inbox_refresh_stream_counted_guard"}
            for table, name in backup.REALTIME_TRIGGERS],
        "functions": [{"proname": name, "prosecdef": name == "inbox_realtime_compact",
            "proconfig": ["search_path=pg_catalog, public"], "owner": ADMINISTRATOR, "public_execute": False,
            "identity_arguments": "tenant_uuid uuid, batch_limit integer" if name == "inbox_realtime_compact" else "",
            "return_type": "record" if name == "inbox_realtime_compact" else "trigger",
            "result_definition": "TABLE(deleted_events integer, deleted_connections integer, deleted_presence integer, deleted_streams integer, released_bytes bigint)"
                if name == "inbox_realtime_compact" else "trigger",
            "language": "plpgsql", "kind": "f", "definition": statement} for name, statement in functions.items()],
        "policies": [{"tablename": table.name, "policyname": "tenant_boundary", "roles": [RESTRICTED_ROLES[0]],
            "permissive": "PERMISSIVE", "cmd": "ALL", "qual": expression, "with_check": expression} for table in rt.TENANT_TABLES],
        "constraints": constraints,
        "columns": [{"relname": table, "attname": column, "datatype": datatype, "attnotnull": nullable}
            for (table, column), (datatype, nullable) in backup.REALTIME_COLUMN_ATTRIBUTES.items()],
        "indexes": [{"tablename": "inbox_refresh_events", "indexname": name,
            "indexdef": "CREATE INDEX "+name+" ON public.inbox_refresh_events USING btree (tenant_id, "
                +("account_id, " if "account" in name else "")+"occurred_at, id)"}
            for name in ("ix_inbox_refresh_expiry", "ix_inbox_refresh_account_expiry")],
        "privileges": privileges,
        "function_privileges": [{"role": role, "function": name, "allowed":
            (role == rt.MAINTENANCE_ROLE and name == "inbox_realtime_compact")
            or (role == backup.COLLABORATION_MAINTENANCE_ROLE and name == "inbox_purge_expired")}
            for role in roles for name in backup.REALTIME_CAPABILITIES],
        "role_state": [*old["role_state"], {**old["role_state"][-1], "rolname": rt.MAINTENANCE_ROLE}],
    }


def test_realtime_restore_catalog_matches_static_source_and_keeps_old_validator_compatible():
    backup.validate_realtime_protections(catalog(), ADMINISTRATOR, RESTRICTED_ROLES)
    backup.validate_collaboration_protections(old_catalog(), ADMINISTRATOR, RESTRICTED_ROLES)
    assert tuple(table.name for table in rt.TENANT_TABLES) == backup.REALTIME_TABLES
    assert set(backup.REALTIME_FUNCTIONS) == {*migration.FUNCTION_SQL, "inbox_realtime_compact"}
    for row in catalog()["functions"]:
        match = re.search(r"\bAS\s+(\$[A-Za-z0-9_]*\$)(.*?)\1", row["definition"], re.IGNORECASE | re.DOTALL)
        assert hashlib.sha256(" ".join(match.group(2).split()).encode()).hexdigest() == backup.REALTIME_FUNCTION_BODY_HASHES[row["proname"]]


@pytest.mark.parametrize(("field", "value"), [("prosecdef", False), ("public_execute", True),
    ("proconfig", ["search_path=public,pg_temp"]), ("owner", RESTRICTED_ROLES[0]),
    ("identity_arguments", "batch_limit integer"), ("result_definition", "TABLE(body text)")])
def test_matching_restore_cannot_weaken_sealed_compaction(field, value):
    actual = catalog()
    next(row for row in actual["functions"] if row["proname"] == "inbox_realtime_compact")[field] = value
    with pytest.raises(AssertionError):
        backup.validate_realtime_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize(("name", "original", "replacement"), [
    ("inbox_realtime_compact", "batch_limit>100", "batch_limit>10000"),
    ("inbox_realtime_compact", "SKIP LOCKED", ""),
    ("inbox_realtime_compact", "retained_floor=prefix_floor", "retained_floor=0"),
    ("inbox_realtime_compact", "connection.closed_at IS NOT NULL", "true"),
    ("inbox_refresh_stream_counted_guard", "sequence=NEW.next_sequence", "sequence=head"),
    ("inbox_stream_connection_guard", "retained_count>=1000", "retained_count>=10000"),
    ("inbox_presence_guard", "NEW.heartbeat_sequence<=OLD.heartbeat_sequence", "false"),
    ("inbox_realtime_budget_guard", "NEW.policy_sequence<OLD.policy_sequence", "false")])
def test_matching_restore_cannot_change_exact_guard_body(name, original, replacement):
    actual = catalog()
    row = next(row for row in actual["functions"] if row["proname"] == name)
    assert original in row["definition"]
    row["definition"] = row["definition"].replace(original, replacement)
    with pytest.raises(AssertionError):
        backup.validate_realtime_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize(("section", "field", "value"), [("tables", "relforcerowsecurity", False),
    ("triggers", "tgenabled", "D"), ("policies", "roles", ["public"]), ("policies", "with_check", "true"),
    ("columns", "attname", "private_preview"), ("columns", "datatype", "text"), ("columns", "attnotnull", False),
    ("constraints", "definition", "FOREIGN KEY (membership_id) REFERENCES memberships(id)"),
    ("indexes", "indexdef", "CREATE INDEX weak ON inbox_refresh_events (id)")])
def test_matching_restore_cannot_weaken_scope_shape_or_index(section, field, value):
    actual = catalog()
    actual[section][0][field] = value
    with pytest.raises(AssertionError):
        backup.validate_realtime_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize(("role", "function"), [(role, "inbox_realtime_compact") for role in
    (*RESTRICTED_ROLES, backup.COLLABORATION_MAINTENANCE_ROLE)] + [(rt.MAINTENANCE_ROLE, "inbox_purge_expired")])
def test_existing_maintenance_and_runtime_roles_cannot_gain_new_compaction(role, function):
    actual = catalog()
    next(row for row in actual["function_privileges"] if row["role"] == role and row["function"] == function)["allowed"] = True
    with pytest.raises(AssertionError):
        backup.validate_realtime_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)


@pytest.mark.parametrize("role", (*RESTRICTED_ROLES[1:], backup.COLLABORATION_MAINTENANCE_ROLE, rt.MAINTENANCE_ROLE))
def test_new_actor_evidence_is_not_readable_to_other_roles(role):
    actual = catalog()
    next(row for row in actual["privileges"] if row["role"] == role and row["privilege"] == "SELECT")["allowed"] = True
    with pytest.raises(AssertionError):
        backup.validate_realtime_protections(actual, ADMINISTRATOR, RESTRICTED_ROLES)
