# Messenger Platform

Read the product requirements, project status and runbook before substantial changes.

Use PostgreSQL for durable state. Mark synthetic events and require provider
identity verification before activating real onboarding. Keep credentials,
sessions and browser profiles in ignored local paths. Use synthetic data for
tests and local demos.

Run Python checks with `uv run --locked ruff check .` and
`uv run --locked python -m pytest -q`. Build the console with
`npm --prefix apps/console ci` and `npm --prefix apps/console run build`.
