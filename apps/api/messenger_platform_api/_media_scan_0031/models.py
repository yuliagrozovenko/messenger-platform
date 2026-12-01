"""Isolated0031 metadata composition for explicit caller-owned registries.

Importing this module creates no Table and imports no application registry.
``compose_scanner_metadata`` copies the caller's complete0030 metadata before
adding the five scanner tables. It never mutates the input, including when the
input is the existing global schema registry. This does not register a revision,
grant privileges, select runtime capabilities, or qualify actual autogenerate.

The input uses the project's unqualified public-table convention. Custom naming
conventions and schema-qualified inputs are refused before copying. The caller
supplies the full existing metadata; validating arbitrary legacy schema contents
is outside this constructor. Actual0031 migrate --check remains a separate gate.
"""
from __future__ import annotations

import re

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID


TABLE_NAMES = (
    "media_scan_controls", "media_scan_claims", "media_scan_structural_results",
    "media_scan_antivirus_results", "media_scan_projections",
)
_LABELS = ("control", "claim", "structural", "antivirus", "projection")
_SCOPE = ("tenant_id", "account_id", "conversation_id", "upload_id", "job_id", "blob_id")
_PARENT_KEYS = {
    "media_uploads": ("tenant_id", "account_id", "conversation_id", "id"),
    "media_blobs": ("tenant_id", "account_id", "conversation_id", "upload_id", "blob_id"),
    "media_scan_jobs": ("id",),
}
# Explicit names preserve the independent PostgreSQL capture, including its
# truncated antivirus composite-UNIQUE name. No naming convention derives them.
_UNIQUES = {
    "media_scan_controls": (("media_scan_controls_upload_id_key", ("upload_id",)),),
    "media_scan_claims": (
        ("media_scan_claims_request_id_key", ("request_id",)),
        ("media_scan_claims_lease_id_key", ("lease_id",)),
    ),
    "media_scan_structural_results": (
        ("media_scan_structural_results_fact_id_key", ("fact_id",)),
        ("media_scan_structural_results_job_id_generation_fact_id_key", ("job_id", "generation", "fact_id")),
    ),
    "media_scan_antivirus_results": (
        ("media_scan_antivirus_results_observation_id_key", ("observation_id",)),
        ("media_scan_antivirus_results_job_id_generation_observation__key", ("job_id", "generation", "observation_id")),
    ),
    "media_scan_projections": (("media_scan_projections_projection_id_key", ("projection_id",)),),
}
_EXTRA_FKS = {
    "structural": (("claim", ("job_id", "generation"), "media_scan_claims", ("job_id", "generation")),),
    "antivirus": (
        ("claim", ("job_id", "generation"), "media_scan_claims", ("job_id", "generation")),
        ("structural", ("job_id", "generation", "observation_id"),
            "media_scan_structural_results", ("job_id", "generation", "fact_id")),
    ),
    "projection": (("antivirus", ("job_id", "generation", "observation_id"),
        "media_scan_antivirus_results", ("job_id", "generation", "observation_id")),),
}
_CHECK_SUFFIXES = {
    "control": ("scope", "state"),
    "claim": ("scope", "canonical", "identity", "time"),
    "structural": ("scope", "canonical", "result"),
    "antivirus": ("scope", "canonical", "result"),
    "projection": ("scope", "canonical", "result"),
}
_CONSTRAINT_NAMES = frozenset(
    [name + "_pkey" for name in TABLE_NAMES]
    + [name for values in _UNIQUES.values() for name, _ in values]
    + [f"fk_media_scan_{label}_{parent}" for label in _LABELS for parent in ("upload", "blob", "job")]
    + [f"fk_media_scan_{label}_{suffix}" for label, values in _EXTRA_FKS.items() for suffix, *_ in values]
    + [f"ck_media_scan_{label}_{suffix}" for label, values in _CHECK_SUFFIXES.items() for suffix in values]
)
_INDEX_NAMES = frozenset(("ix_media_scan_control_unsettled", "ix_media_scan_control_projection"))
_RESERVED_NAMES = frozenset(TABLE_NAMES) | _CONSTRAINT_NAMES | _INDEX_NAMES


def _preflight(metadata):
    if type(metadata) is not sa.MetaData:
        raise TypeError("media_scan_metadata_required")
    if metadata.schema is not None or any(table.schema is not None for table in metadata.tables.values()):
        raise ValueError("media_scan_metadata_public_unqualified_required")
    convention = dict(metadata.naming_convention or {})
    if convention not in ({}, {"ix": "ix_%(column_0_label)s"}):
        raise ValueError("media_scan_metadata_custom_naming_convention")
    occupied = {table.name for table in metadata.tables.values()}
    occupied.update(item.name for table in metadata.tables.values()
        for item in (*table.constraints, *table.indexes) if item.name is not None)
    if occupied & _RESERVED_NAMES:
        raise ValueError("media_scan_metadata_name_collision")
    for name, columns in _PARENT_KEYS.items():
        table = metadata.tables.get(name)
        if table is None or any(column not in table.c for column in columns):
            raise ValueError("media_scan_metadata_parent_missing")
        if any(not isinstance(table.c[column].type, sa.Uuid)
                or not table.c[column].type.native_uuid or table.c[column].nullable for column in columns):
            raise ValueError("media_scan_metadata_parent_type")
        if not any(isinstance(constraint, (sa.PrimaryKeyConstraint, sa.UniqueConstraint))
                and tuple(constraint.columns.keys()) == columns
                and constraint.deferrable in (None, False) for constraint in table.constraints):
            raise ValueError("media_scan_metadata_parent_key")


def _column(name, datatype, *, nullable=False):
    # None of the76 scanner columns has an application/server default.
    return sa.Column(name, datatype, nullable=nullable)


def _uuid(name):
    return _column(name, UUID(as_uuid=True))


def _scope():
    return tuple(_uuid(name) for name in _SCOPE)


def _canonical():
    return (_column("envelope", JSONB), _column("canonical_bytes", sa.BigInteger))


def _checks(statement):
    # Same finite, quote-aware extraction style as media_storage_models. CHECK
    # text comes from the authority SQL; the independent fixture tests names and
    # every other metadata shape without deriving expectations from this draft.
    result = []
    for match in re.finditer(r"CONSTRAINT (ck_[a-z0-9_]+) CHECK\(", statement):
        start, depth, quoted, offset = match.end(), 1, False, match.end()
        while offset < len(statement) and depth:
            character = statement[offset]
            if character == "'":
                if quoted and offset + 1 < len(statement) and statement[offset + 1] == "'":
                    offset += 2
                    continue
                quoted = not quoted
            elif not quoted:
                depth += (character == "(") - (character == ")")
            offset += 1
        if depth or quoted:
            raise ValueError("media_scan_metadata_check_invalid")
        result.append(sa.CheckConstraint(statement[start:offset - 1], name=match.group(1)))
    return result


def _fk(label, suffix, columns, parent, remote):
    return sa.ForeignKeyConstraint(columns, [f"{parent}.{column}" for column in remote],
        name=f"fk_media_scan_{label}_{suffix}", deferrable=True, initially="DEFERRED")


def _constraints(name, label, checks):
    primary = ("job_id",) if label == "control" else ("job_id", "generation")
    return (
        sa.PrimaryKeyConstraint(*primary, name=name + "_pkey"),
        *(sa.UniqueConstraint(*columns, name=constraint) for constraint, columns in _UNIQUES[name]),
        _fk(label, "upload", _SCOPE[:4], "media_uploads", _PARENT_KEYS["media_uploads"]),
        _fk(label, "blob", (*_SCOPE[:4], "blob_id"), "media_blobs", _PARENT_KEYS["media_blobs"]),
        _fk(label, "job", ("job_id",), "media_scan_jobs", ("id",)),
        *(_fk(label, suffix, columns, parent, remote)
            for suffix, columns, parent, remote in _EXTRA_FKS.get(label, ())),
        *checks,
    )


def compose_scanner_metadata(base_metadata):
    """Return a separate0031 registry; never mutate caller/global metadata.

    Tables and all their foreign keys are copied into the new registry. No
    partially built registry is returned on refusal; the caller keeps its original.
    All five tables use schema=None to match existing public metadata identity.
    """
    _preflight(base_metadata)
    # Lazy authority import cannot prewarm or register any model sidecars.
    from messenger_platform_api import media_scan_0031_sql as sql

    if tuple(sql.TABLES) != TABLE_NAMES:
        raise ValueError("media_scan_metadata_authority_tables_changed")
    statements = {name: next(value for value in sql.SCHEMA_SQL
        if value.startswith(f"CREATE TABLE public.{name} (")) for name in TABLE_NAMES}
    checks = {name: _checks(statement) for name, statement in statements.items()}
    found_checks = {item.name for values in checks.values() for item in values}
    expected_checks = {name for name in _CONSTRAINT_NAMES if name.startswith("ck_")}
    if found_checks != expected_checks or sum(map(len, checks.values())) != len(expected_checks):
        raise ValueError("media_scan_metadata_authority_checks_changed")
    metadata = sa.MetaData()
    # Iteration order, unlike sorted_tables, does not warn about legacy cycles;
    # string FK references resolve once every copied table has been registered.
    for table in base_metadata.tables.values():
        table.to_metadata(metadata)

    definitions = (
        (
            _column("last_generation", sa.SmallInteger), _column("unsettled", sa.Boolean),
            _column("projection_pending", sa.Boolean), _column("terminal", sa.Boolean),
            _column("retry_not_before_us", sa.BigInteger, nullable=True),
        ),
        (
            _column("generation", sa.SmallInteger), _uuid("worker_id"), _uuid("request_id"), _uuid("lease_id"),
            _column("secret_verifier", sa.LargeBinary), _column("upload_version", sa.BigInteger),
            _column("required_profile", sa.Integer), _column("byte_length", sa.BigInteger),
            _column("sha256", sa.Text), _column("media_type", sa.Text),
            _column("claimed_at_us", sa.BigInteger), _column("deadline_us", sa.BigInteger),
            _column("quarantine_expires_us", sa.BigInteger), *_canonical(),
        ),
        (
            _column("generation", sa.SmallInteger), _uuid("fact_id"), _column("kind", sa.Text),
            _column("code", sa.Text), _column("received_at_us", sa.BigInteger),
            _column("request_sha256", sa.Text), _column("policy", sa.Text, nullable=True),
            _column("outcome", sa.Text, nullable=True), *_canonical(),
        ),
        (
            _column("generation", sa.SmallInteger), _uuid("observation_id"), _column("outcome", sa.Text),
            _column("code", sa.Text), _column("received_at_us", sa.BigInteger),
            _column("request_sha256", sa.Text), *_canonical(),
        ),
        (
            _column("generation", sa.SmallInteger), _uuid("observation_id"), _uuid("projection_id"),
            _column("disposition", sa.Text), _column("projected_at_us", sa.BigInteger),
            _column("retry_not_before_us", sa.BigInteger, nullable=True), *_canonical(),
        ),
    )
    for name, label, columns in zip(TABLE_NAMES, _LABELS, definitions, strict=True):
        sa.Table(name, metadata, *_scope(), *columns, *_constraints(name, label, checks[name]))
    control = metadata.tables["media_scan_controls"]
    sa.Index("ix_media_scan_control_unsettled", control.c.tenant_id, control.c.account_id,
        control.c.job_id, postgresql_where=control.c.unsettled)
    sa.Index("ix_media_scan_control_projection", control.c.tenant_id, control.c.account_id,
        control.c.job_id, postgresql_where=control.c.projection_pending)
    return metadata
