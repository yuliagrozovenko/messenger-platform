# Durable invitation email

Migration0012 adds a mail intent to the existing tenant-scoped invitation row.
The invitation, encrypted recipient/token payload and audit record commit in one
transaction. A rolled-back creation publishes no email. Tokens and recipient
payloads are not returned by invitation APIs or written to operational logs.

The existing FORCE RLS policy and runtime grants remain unchanged. The identity
role cannot read invitations; the runtime role cannot read identity email or
credential tables. Ciphertext authenticates the workspace and invitation IDs;
decryption also checks recipient, token verifier and expiry. The shared bounded
payload codec rejects oversized/invalid data. Terminal mail states clear the
encrypted token, while the one-use invitation verifier remains until retention.

`messenger_platform_jobs.invitation_mail_worker` is a separate process with a
4-connection, zero-overflow runtime pool. It processes only explicit tenants or
enabled assignments visible under its configured worker group; it has no global
tenant bypass and no identity/admin credentials. Up to four tenant turns run at
once. This email worker does not add queries to normal message dispatch turns.

```powershell
# Run under an explicitly configured runtime-role environment, no admin URL:
python -m messenger_platform_jobs.invitation_mail_worker --once
```

The local launcher supplies its own project configuration, forces local email,
and excludes SMTP credentials. A local after-commit dispatch preserves the
development UI flow; failed publication leaves a durable intent for the worker.
Local publication uses the shared atomic, stable-ID file transport and tolerates
death after file creation but before status finalization without a second file.

SMTP uses the same operator-controlled, disabled-by-default configuration as
[identity email](identity-email.md). API requests cannot choose a relay, sender,
credentials, TLS policy or arbitrary email content. Real SMTP delivery has not
been executed. Development/test mail is explicitly synthetic and stored only in
the protected project work directory.

Claims use `SKIP LOCKED`, a fresh UUID and a120s lease. I/O happens outside the
SQL transaction. Expired owners cannot finalize; a replacement claim prevents a
late result from overwriting its state. Before sending, the dispatcher rechecks
token use/revocation/expiry and the issuer's current membership permissions.
Revocation, superseding and acceptance cancel unsent intents and clear tokens.
A revocation racing after the final pre-send check cannot retract an in-flight
email; the invitation's acceptance path still rechecks these restrictions.

Retries are bounded to12 attempts inside the invitation's72h validity, with
exponential delay, jitter and a1h maximum delay. Permanent failures and exhausted
budgets become `dead_letter`; expiry becomes `expired`; invalidated invitations
become `canceled`. Legacy pre-0012 rows are explicitly `legacy`, never fabricated
as delivered and never resent from their irreversible token verifiers.
`mail_delivered_at` records an observed transport acknowledgement; changing an
invitation to canceled does not undo a previously sent email.

SMTP acknowledgement loss or process death after delivery may result in repeated
email. Delivery is at-least-once; a stable Message-ID does not promise recipient
deduplication. The invitation token is still one-use and does not create a second
membership. SMTP uncertainty is stored as a fixed safe diagnostic code. A claim
lease alone cannot retract external I/O; orderly assignment removal must wait
for physical transport completion, and hard process/storage failures remain
part of the operational recovery gate.

Focused PostgreSQL tests cover rollback without file/intent, tenant/role denial,
concurrent claims, revoke/expiry/issuer/supersede, encrypted-context substitution,
uncertain retries, stale finalization, local lost-finalization recovery and
permanent/exhausted failures. Full verification is recorded in `verification.md`.
