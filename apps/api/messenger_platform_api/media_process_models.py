"""Forward0030 ownership sidecars; declarations do not grant runtime access.

These operational records do not change the immutable0029 canonical slots or
its 65536-byte reservation. Migration/checker integration is a separate gate.
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from . import media_storage_models as media
from . import media_process_0030_sql as sql
from . import identity_models as identity


def _column(name, datatype, *, nullable=False, default=None, primary=False):
    options = {"nullable": nullable, "primary_key": primary}
    if default is not None:
        options["server_default"] = sa.text(default)
    return sa.Column(name, datatype, **options)


def _uuid(name, **options):
    return _column(name, UUID(as_uuid=True), **options)


def _time(name, **options):
    return _column(name, sa.DateTime(timezone=True), **options)


domain = sa.Table("media_process_domain", media.uploads.metadata,
    _column("singleton", sa.Boolean, primary=True, default="true"), _uuid("domain_id", nullable=True),
    _column("active", sa.Boolean, default="false"), _column("activation_epoch", sa.BigInteger, default="0"),
    _time("created_at", default="clock_timestamp()"), _time("activated_at", nullable=True),
    _column("database_oid", sa.BigInteger, nullable=True), _column("database_name", sa.Text, nullable=True),
    sa.UniqueConstraint("domain_id"), sa.CheckConstraint(sql.CHECKS["domain"], name="ck_media_process_domain"))

owners = sa.Table("media_process_owners", media.uploads.metadata,
    _uuid("owner_id", primary=True), _uuid("domain_id"), _uuid("supervisor_id"),
    _column("supervisor_epoch", sa.BigInteger), _uuid("host_id"), _column("driver", sa.Text),
    _column("native_pid", sa.BigInteger), _column("native_birth", sa.Numeric(20, 0)),
    _column("secret_verifier", sa.LargeBinary), _time("registered_at"),
    _column("state", sa.Text, default="'alive'"), _time("dead_at", nullable=True),
    _column("exit_code", sa.BigInteger, nullable=True), sa.UniqueConstraint("domain_id", "owner_id"),
    sa.ForeignKeyConstraint(["domain_id"], [domain.c.domain_id], name="fk_media_process_domain"),
    sa.CheckConstraint(sql.CHECKS["owner"], name="ck_media_process_owner"))

ownership = sa.Table("media_receive_ownership", media.uploads.metadata,
    _uuid("upload_id", primary=True), *(_uuid(name) for name in
        ("tenant_id", "account_id", "conversation_id", "user_id", "membership_id", "session_id",
         "domain_id", "owner_id", "lease_id")),
    _column("generation", sa.BigInteger), _time("bound_at"),
    sa.ForeignKeyConstraint(["domain_id", "owner_id"], [owners.c.domain_id, owners.c.owner_id], name="fk_media_receive_owner"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "conversation_id", "upload_id"],
        [media.uploads.c.tenant_id, media.uploads.c.account_id, media.uploads.c.conversation_id, media.uploads.c.id],
        name="fk_media_receive_owner_upload", deferrable=True, initially="DEFERRED"),
    sa.ForeignKeyConstraint(["user_id", "session_id"], [identity.sessions.c.user_id, identity.sessions.c.id], name="fk_media_receive_owner_session"),
    sa.CheckConstraint(sql.CHECKS["binding"], name="ck_media_receive_ownership"))

sa.Index("ix_media_process_owner_host", owners.c.host_id, owners.c.registered_at, owners.c.owner_id)
sa.Index("ix_media_process_owner_prune", owners.c.state, owners.c.registered_at, owners.c.owner_id)
sa.Index("ix_media_receive_owner_discovery", ownership.c.domain_id, ownership.c.owner_id, ownership.c.upload_id)

ALL_TABLES = (domain, owners, ownership)
TENANT_TABLES = (ownership,)
OWNER_ROLE = sql.OWNER_ROLE
SUPERVISOR_ROLE = sql.SUPERVISOR_ROLE
