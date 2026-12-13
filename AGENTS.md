# Messenger Platform

Start with `git status -sb` and the task's files and tests. Preserve other work.
Use [the map](README.md#карта-проекта) for paths and [CONTRIBUTING](CONTRIBUTING.md)
for checks, ownership and handoff. Run focused checks during development and
the full applicable profiles before release. Report skips and unverified scope.

- Use PostgreSQL for durable state. Preserve tenant and account isolation, role
  boundaries, idempotency, versioned contracts and transactional outbox.
- Mark synthetic events. Tests and demos use synthetic data only. Require provider
  identity verification before activating real onboarding. Keep credentials,
  sessions and browser profiles in ignored local paths and out of logs.
- Get explicit approval for live providers, external messages, payments, production
  operations, changes to working databases and publishing.

Read only the relevant sections. For product or cross-module changes check
[requirements](docs/owner-brief.ru.md) and [current status](docs/project-status.md).
For setup, migrations or operations use the [runbook](docs/runbook.md).
For access changes use the [security model](docs/security-model.md).
Historical plans, progress, verification logs and generated catalogues are
reference material. Consult them only for the specific evidence needed.
