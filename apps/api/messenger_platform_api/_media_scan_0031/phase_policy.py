"""Pure policy for the fixed POST_DDL_PRE_STAMP installation phase.

The real Alembic head is still0030 while the target0031 catalogue is installed
in the caller's existing transaction. This entry point never proxies/replaces
that head and cannot accept a caller-selected expected revision. It validates
supplied metadata only: provenance, original transaction continuity, locks,
quiescence, role creation, deadlines and the eventual stamp/COMMIT are external.
No SQL, environment, role provisioning or migration occurs here.
"""

from .acl_policy import ScannerAclPolicyError, _validate_post_ddl_pre_stamp_acl
from .catalog_policy import (
    ScannerCatalogPolicyError,
    _validate_post_ddl_pre_stamp_local_catalogue,
    _validate_setting_crosslink,
    _validate_shared_catalogue_crosslinks,
)
from .supplement_policy import ScannerSupplementPolicyError, _validate_post_ddl_pre_stamp_supplement


__all__ = ["ScannerPostDdlPreStampPolicyError", "validate_post_ddl_pre_stamp_evidence"]


class ScannerPostDdlPreStampPolicyError(ValueError):
    """One fixed diagnostic without schema fields, names or supplied values."""

    def __init__(self):
        super().__init__("media_scan_post_ddl_pre_stamp_evidence_invalid")


def validate_post_ddl_pre_stamp_evidence(local, shared, supplement, *, database_name, database_oid,
        administrator="postgres"):
    """Check genuine0030 head plus the complete target31+6+3 metadata profile.

    The separate committed public validators still require genuine0031. This
    function inspects the caller's original objects without changing them. None
    means these supplied values matched the fixed phase policy; it does not
    authorize role reuse/LOGIN, a later transaction, scanner startup or a COMMIT.
    """
    try:
        _validate_post_ddl_pre_stamp_local_catalogue(local, administrator=administrator)
        _validate_post_ddl_pre_stamp_acl(local)
        _validate_shared_catalogue_crosslinks(local, shared, database_name=database_name,
            database_oid=database_oid, administrator=administrator)
        _validate_post_ddl_pre_stamp_supplement(local, supplement, database_name=database_name,
            database_oid=database_oid)
        _validate_setting_crosslink(shared, supplement, database_oid=database_oid)
    except ScannerPostDdlPreStampPolicyError:
        raise
    except (ScannerCatalogPolicyError, ScannerAclPolicyError, ScannerSupplementPolicyError,
            KeyError, TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
        raise ScannerPostDdlPreStampPolicyError() from None
