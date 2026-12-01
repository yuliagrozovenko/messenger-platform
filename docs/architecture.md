# Архитектура текущего среза и направление роста

```mermaid
flowchart LR
  Console[React console RU/EN] --> API[FastAPI /v1]
  Integrations[Клиентский API key] --> API
  API --> PG[(Regional PostgreSQL + FORCE RLS)]
  API --> Identity[(Separate identity role: sessions / credentials)]
  Internal[Internal connector ingress] --> PG
  Grant[Account / generation connector credential] --> Internal
  Jobs[Assigned tenant jobs] --> PG
  Jobs --> Simulator[Deterministic synthetic connector]
  Jobs --> Sink[Подписанный dev loopback webhook]
  API --> Max[Durable encrypted MAX onboarding]
  Jobs --> MaxDispatch[MAX prepared / started dispatcher]
  Max --> Mock[Exact injected MockTransport only]
  MaxDispatch --> Mock
  Raw[Authenticated MAX raw webhook fixture] --> PG
  API --> Checkout[Immutable invoice / checkout intent]
  Checkout --> PG
  API --> Fake[Independent synthetic payment role]
  Jobs --> Fake
  Fake --> Intake[Signed encrypted intake role]
  Intake --> PG
  Lab[Protected local WA lab] -. только explicit onboarding .-> WA[WhatsApp Web]
```

```mermaid
erDiagram
  users ||--o{ memberships : joins
  users ||--|| user_credentials : authenticates
  users ||--o{ user_sessions : revokes
  users ||--o{ identity_tokens : verifies
  workspaces ||--o{ workspace_invitations : invites
  workspaces ||--o{ memberships : grants
  workspaces ||--o{ messenger_accounts : owns
  workspaces ||--o{ api_keys : scopes
  workspaces ||--|| workspace_quotas : reserves
  messenger_accounts ||--o{ messages : contains
  messenger_accounts ||--o{ conversations : scopes
  messenger_accounts ||--o{ contacts : references_user
  contacts o|--o{ conversations : primary_user_reference
  conversations ||--o{ messages : orders
  conversations ||--o{ conversation_changes : journals_controls
  memberships o|--o{ conversations : assigned_operator
  memberships ||--o{ conversation_changes : authorizes_actor
  api_keys ||--o{ messages : authorizes
  messages ||--o| outbox_jobs : dispatches_outbound
  messages ||--o| usage_ledger : accounts_outbound
  messenger_accounts ||--o{ connector_credentials : fences
  connector_credentials ||--o{ provider_inbox_events : authenticates
  messages ||--o{ provider_inbox_events : deduplicates
  provider_inbox_events ||--o| delivery_evidence : proves
  messages ||--o{ message_attempts : attempts
  messenger_accounts ||--o{ max_bot_connection_attempts : onboards
  max_bot_connection_attempts ||--o| max_bot_connections : verifies
  messenger_accounts ||--o| max_bot_identity_owners : claims_identity
  max_bot_connections ||--o{ max_dispatch_owners : fences_dispatch
  max_bot_connections ||--o{ max_webhook_routes : authenticates_ingress
  max_webhook_routes ||--o{ max_raw_receipts : stores_encrypted_raw
  max_raw_receipts ||--o| max_incoming_events : deduplicates
  messages ||--o{ event_log : produces
  messenger_accounts ||--o{ webhook_endpoints : filters
  event_log ||--o{ webhook_deliveries : delivers
  webhook_endpoints ||--o{ webhook_deliveries : receives
  webhook_deliveries ||--o{ webhook_replay_requests : deduplicates_replay
  workspaces ||--o{ audit_log : audits
```

Это текущая схема, а не полная ERD будущих C–F. Durable MAX connection и минимальные
contact/conversation/control journal уже реализованы локально. Real runtime_session/profile leases,
полный provider identity/business mapping, subscription/payment/media ещё должны появиться отдельными
сущностями; существующий messenger_account должен сохранить ID и billing slot.
Первичная миграция содержит immutable snapshot `_schema_0001`, дальнейшие изменения — новые
ревизии Alembic, не изменение старого снимка.
