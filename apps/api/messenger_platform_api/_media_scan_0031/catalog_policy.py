"""Pure captured-catalogue policy for the prospective0031 installation phase.

The exact local profile and semantic ACL/shared policies inspect supplied data.
They perform no collection, settings validation, locking, DDL or admission of a
later transaction. Snapshot provenance and uncaptured surfaces remain external.
"""

import hashlib
import json

from .catalog_profile import LOCAL_FAMILY_PINS, RESTORED_CONSTRAINTS_SHA256


class ScannerCatalogPolicyError(ValueError):
    """One fixed diagnostic, without catalogue fields or caller values."""

    def __init__(self):
        super().__init__("media_scan_installation_catalogue_invalid")


def _require(value):
    if value is not True:
        raise ScannerCatalogPolicyError() from None


def _encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _tree(value, budget, depth=0):
    budget[0] -= 1
    _require(budget[0] >= 0 and depth <= 12)
    kind = type(value)
    if kind is str:
        size = len(value.encode("utf-8"))
        budget[1] -= size
        _require(size <= 1048576 and budget[1] >= 0)
    elif kind is int:
        _require(-(2**63) <= value < 2**63)
    elif kind is dict:
        _require(len(value) <= 64)
        for key, item in value.items():
            _require(type(key) is str)
            size = len(key.encode("utf-8"))
            budget[0] -= 1
            budget[1] -= size
            _require(1 <= size <= 128 and budget[0] >= 0 and budget[1] >= 0)
            _tree(item, budget, depth+1)
    elif kind is list:
        _require(len(value) <= 20000)
        for item in value:
            _tree(item, budget, depth+1)
    else:
        _require(value is None or kind is bool)


def validate_scanner_local_catalogue(local, *, administrator="postgres"):
    """Match all31 local families to the frozen PostgreSQL18.6 profile.

    This profile uses the postgres administrator and installation NOLOGIN role.
    A changed administrator, source/definition, nested array, privilege, row,
    type or field is refused. Only top-level family row order is immaterial.
    It does not validate the six separate shared families or grant migration
    authority, and cannot check fields absent from the collector.
    """
    return _validate_local_catalogue(local, administrator=administrator, pre_stamp=False)


def _validate_post_ddl_pre_stamp_local_catalogue(local, *, administrator="postgres"):
    """Match the target structure while the real, unstamped head remains0030."""
    return _validate_local_catalogue(local, administrator=administrator, pre_stamp=True)


def _validate_local_catalogue(local, *, administrator, pre_stamp, restored=False):
    try:
        _require(type(pre_stamp) is bool and type(restored) is bool and not (pre_stamp and restored))
        _require(type(administrator) is str and administrator == "postgres")
        _require(type(local) is dict and all(type(key) is str for key in local)
            and set(local) == set(LOCAL_FAMILY_PINS))
        _require(type(local["schema_head"]) is str
            and local["schema_head"] == ("0030" if pre_stamp else "0031"))
        budget = [2000000, 16*1024*1024]
        for group, (kind, length, expected) in LOCAL_FAMILY_PINS.items():
            value = local[group]
            expected_type = {"list": list, "dict": dict, "str": str}[kind]
            _require(type(value) is expected_type and (length is None or len(value) == length))
            _tree(value, budget)
            if pre_stamp and group == "schema_head":
                # The actual0030 value was checked above. The other thirty
                # target-schema pins are identical to the committed profile;
                # no input is copied, rewritten or presented as head0031.
                continue
            if restored and group == "constraints":
                expected = RESTORED_CONSTRAINTS_SHA256
            normalized = sorted(value, key=_encoded) if kind == "list" else value
            _require(hashlib.sha256(_encoded(normalized)).hexdigest() == expected)
    except ScannerCatalogPolicyError:
        raise
    except (KeyError, TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
        raise ScannerCatalogPolicyError() from None


def validate_scanner_installation_catalogue(local, shared, *, database_name, database_oid,
        administrator="postgres"):
    """Check the complete supplied31+6 capture under its installation policies.

    Success means captured metadata matches these policies. It is not permission
    to install/reuse a role or migrate: the collector omits other shared ACL
    dependencies, index operational flags and setting contents. The caller owns
    current database identity, scope continuity and quiescence through cutover.
    """
    return _validate_committed_catalogue(local, shared, database_name=database_name, database_oid=database_oid,
        administrator=administrator, restored=False)


def _validate_committed_catalogue(local, shared, *, database_name, database_oid, administrator, restored):
    from .acl_policy import ScannerAclPolicyError, validate_scanner_local_acl

    try:
        _validate_local_catalogue(local, administrator=administrator, pre_stamp=False, restored=restored)
        validate_scanner_local_acl(local)
        _validate_shared_catalogue_crosslinks(local, shared, database_name=database_name,
            database_oid=database_oid, administrator=administrator)
    except ScannerCatalogPolicyError:
        raise
    except (ScannerAclPolicyError, KeyError, TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
        raise ScannerCatalogPolicyError() from None


def _validate_shared_catalogue_crosslinks(local, shared, *, database_name, database_oid, administrator):
    """Shared/role rules common to fixed committed and pre-stamp entry points."""
    from .role_policy import ScannerIdentityPolicyError, validate_scanner_installation_identity
    from .shared_policy import ScannerSharedScopeError, validate_scanner_shared_scope

    try:
        validate_scanner_shared_scope(shared, database_name=database_name,
            database_oid=database_oid, administrator=administrator)
        validate_scanner_installation_identity(local_role_state=local["role_state"],
            shared_role_flags=shared["role_flags"], membership_edges=shared["membership_edges"],
            role_setting_counts=shared["role_setting_counts"], global_ownership=shared["global_ownership"])
        current = [row for row in shared["global_ownership"] if row["database_oid"] == database_oid]
        _require(len(current) == 1 and current[0]["owned_objects"] == len(local["functions"]))
    except ScannerCatalogPolicyError:
        raise
    except (ScannerIdentityPolicyError, ScannerSharedScopeError,
            KeyError, TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
        raise ScannerCatalogPolicyError() from None


def validate_scanner_installation_evidence(local, shared, supplement, *, database_name, database_oid,
        administrator="postgres"):
    """Compose the37 captured families with three supplementary observations.

    The caller must authenticate one complete, current observation and hold
    quiescence. Supplied OIDs/metadata are not themselves ownership authority,
    and this pure result cannot authorize a later migration or LOGIN change.
    """
    return _validate_committed_evidence(local, shared, supplement, database_name=database_name,
        database_oid=database_oid, administrator=administrator, restored=False)


def validate_scanner_restored_evidence(local, shared, supplement, *, database_name, database_oid,
        administrator="postgres"):
    """Check the independently observed PostgreSQL 18.6 restore profile.

    The caller also verifies the authenticated archive, database identity and
    source rows in the same read-only snapshot. The restore pin covers the
    exact constraint definitions emitted after the qualified pg_restore.
    """
    return _validate_committed_evidence(local, shared, supplement, database_name=database_name,
        database_oid=database_oid, administrator=administrator, restored=True)


def _validate_committed_evidence(local, shared, supplement, *, database_name, database_oid, administrator, restored):
    from .supplement_policy import ScannerSupplementPolicyError, validate_scanner_installation_supplement

    try:
        _validate_committed_catalogue(local, shared, database_name=database_name, database_oid=database_oid,
            administrator=administrator, restored=restored)
        validate_scanner_installation_supplement(local, supplement,
            database_name=database_name, database_oid=database_oid)
        _validate_setting_crosslink(shared, supplement, database_oid=database_oid)
    except ScannerCatalogPolicyError:
        raise
    except (ScannerSupplementPolicyError, KeyError, TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
        raise ScannerCatalogPolicyError() from None


def _validate_setting_crosslink(shared, supplement, *, database_oid):
    expected_settings = {(0 if row["all_databases"] else database_oid, 0, row["setting_count"])
        for row in shared["role_setting_counts"]}
    actual_settings = {(row["database_oid"], row["role_oid"], row["entry_count"])
        for row in supplement["setting_safety"]}
    _require(actual_settings == expected_settings)
