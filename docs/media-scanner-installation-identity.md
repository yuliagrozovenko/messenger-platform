# Scanner0031 installation identity policy

`messenger_platform_api._media_scan_0031.validate_scanner_installation_identity`
is a pure policy for the prospective scanner's installation identity. It imports
no checker scripts, authority SQL or database/runtime configuration and performs
no I/O. Its inputs are the complete local `role_state` and independently collected
shared `role_flags`, `membership_edges`, `role_setting_counts` and
`global_ownership` families from one caller-owned observation.

The scanner must be NOLOGIN/NOINHERIT, have no privileged role flags or expiry,
and retain the default connection limit. Its recorded memberships, role-specific
settings, ownership and public-schema CREATE capability must be absent. Exact
field sets, primitive types, duplicate identities and local/shared crosslinks
are checked. Other observed roles are retained for crosschecks; their ordinary
capabilities are not attributed to the scanner. An ALL ROLES database setting
is distinguished from a scanner role setting. Successful validation returns
`None`; failures use one fixed error without supplied metadata.

The caller still has to prove collection completeness, database identity,
snapshot continuity and external quiescence. In particular `global_ownership`
collects only ownership dependencies (`pg_shdepend.deptype='o'`). It cannot prove
the absence of ACL or other dependency kinds. Setting counts cannot prove GUC
contents. This policy is therefore one component of the future complete0031
validator; it does not approve role creation/reuse, a LOGIN transition, a
migration, a catalogue or application startup.

No Alembic revision or service entry point imports this package. Existing
`upgrade head` selection and DEV/TEST0028 remain unchanged. A future permanent
migration must also resolve cluster-wide scanner-role creation: a second
database cannot safely assume that an existing role has the expected rights.

On28October2026 the focused pure suite passed42cases/0skips in0.19s. A separate
inert replay accepted the actual saved NOLOGIN catalogue capture
`329da06a0a6fc2c0031f308d45eac38d8a103f6b3b41a74131329093b99ac0af`,
including all10local/shared roles, existing foreign ownership of other roles,
and its ALL ROLES setting. Neither check connected to PostgreSQL or performed
native work. These results do not establish fresh server state or full0031
qualification. The [composed scanner](verification.md#actual-sql-store-worker-and-windows-inspector-composition)
and its exact cleanup remain separate historical profiles.

The subsequent [captured catalogue policy](media-scanner-catalogue-policy.md)
composes this identity check with all31 local families and six shared families.
It retains the same separate migration, setting-content and dependency gates.
