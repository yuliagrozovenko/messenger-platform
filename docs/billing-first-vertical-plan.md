# Первый локальный billing vertical — состояние и продолжение 11.10.2026

Первый foundation срез E после Inbox `e82a771` реализован локально: immutable demo
plan/price versions RUB/USD, finite trial/legacy periods, account slots, operator
seats, immutable message-period linkage и owner cancellation с CAS/replay.
Кабинет показывает состояние, лимиты и synthetic режим. `workspace_quotas` теперь
projection текущего периода; late dispatch proof завершает исходный период.
Миграция0019 сохраняет прежние данные и явно маркирует legacy synthetic periods.
Текущий контракт и границы проверок: [billing rules](billing-rules.md),
[verification](verification.md). Срез0020 реализован: invoices/checkout,
независимый fake provider, signed durable intake, paid fact, однократное применение
и reconciliation. [Контракт среза](billing-payments.md). Refund/dispute и полный E,
merchant sandbox/live и platform-admin остаются отдельными условиями.

## Проверяемый результат

Invoice/checkout/payment/renewal/reconcile ниже уже реализованы локально в0020.
Refund/dispute, scheduled downgrade, provider costs и admin остаются требованиями
следующего среза; упоминания этих действий ниже описывают план, а не доступные routes.

Workspace получает явно synthetic trial. MFA owner выбирает demo plan/version,
RUB или USD, slots и seats; сервер создаёт неизменяемый invoice и checkout.
FakePaymentProvider сохраняет платёж в отдельном durable хранилище. Подписанный
fake event проходит receipt commit-before-ACK, проверку object mapping и суммы,
после чего subscription и entitlements включаются одной транзакцией. Backend
ограничивает accounts, invitations и новые sends. Refund/dispute приостанавливает
новые отправки по фиксированной demo policy; reconciliation после потери ответа
или перезапуска сверяет независимое provider state и не повторяет списание.

Return URL открывает состояние checkout и не активирует подписку. Все records
имеют `synthetic=true`, `provider=fake`, `billing_mode=fake`; в UI видно, что это
тестовая оплата. Invoice этого среза не является фискальным документом.

## Контракты и полномочия

- Catalog: immutable plan versions и effective-dated prices, серверные расчёты.
- Subscription: состояние, UTC dates/version, текущие и scheduled entitlements,
  allocations, разрешённые действия.
- Checkout create/read; invoice list/detail; cancellation at period end;
  bounded refund create/read; bounded reconciliation; period usage.
- Mutations: cookie/CSRF, owner с актуальной MFA, Idempotency-Key,
  expected_version, actor-bound hash и сохранённый response snapshot. Fresh session,
  role/scope/MFA/expiry проверяются после последнего lock wait и перед commit/replay.
- Billing read: owner/admin/billing_viewer. Technical usage для developer остаётся;
  billing actions не добавляются автоматически в KEY_ACTIONS.
- Fake confirmation/ingress доступны только в development/test; production routes
  отсутствуют. Нельзя принимать client-supplied tenant_id как authority события.

Money — строгий bounded integer minor units, без float; одна currency на invoice.
Demo RUB/USD имеют precision2, а тестовые цены не являются предложением владельца.
Snapshot фиксирует plan/version, base price, quantities, included caps, extra slot/
seat unit prices, currency и итог. Новая price version не меняет уже выставленный
invoice, pending checkout или текущий оплаченный период. Provider costs отделены.

## Данные и совместимость

Global read-only catalog: plan_versions/prices. Tenant-scoped: subscriptions,
billing_periods, account_allocations, seat_allocations, immutable invoices,
payment_attempts/refunds, webhook receipts и append-only operations journal.
Отдельный защищённый registry связывает provider/merchant/object с local payment
и tenant. Fake provider имеет собственную durable object truth и provider
idempotency; reconciliation не сверяет payment_attempt с самим собой.

Tenant FK включают tenant_id, все tenant tables получают FORCE RLS. Runtime не
owner/BYPASSRLS, identity/mail roles не читают billing; catalog SELECT-only,
journal SELECT/INSERT без UPDATE/DELETE.

Каждая message reservation получает неизменяемый billing_period_id. Renewal не
переносит старые reserves: late MAX result/unknown resolution завершает исходный
period. workspace_quotas может остаться текущей projection; она обновляется при
finalization только если ledger относится к текущему period. Legacy counters и
messages мигрируются в явно `legacy_synthetic` period без invoice/paid claims.
Старые IDs, request hashes/hash versions, idempotency, outbox и usage сохраняются.

## Backend allocation и dispatch

Account create резервирует slot с bounded TTL атомарно с account/audit; verified
connection переводит его в allocated. Provisioning failure/expiry освобождает
reservation; поздний start получает slot заново. Reconnect/restart не создают
второй allocation/invoice. Stop/logout сохраняют allocated slot. Явная deallocation
прекращает новые sends, освобождает slot и сохраняет transcript/documents; первый
срез может ограничиться simulator lifecycle без удаления provider assets.

Один активный membership занимает один seat независимо от account count.
Demo definition: owner/admin/supervisor/operator используют seats; developer и
billing_viewer — нет. Pending invitation резервирует seat до invitation TTL;
supersede/revoke/expire освобождают его, accept атомарно передаёт membership.
Role changes и revoke меняют allocation той же транзакцией. Concurrent create/
accept/role changes не превышают caps.

New send и queued/prepared dispatch проверяют entitlement/period после lock waits.
Suspension до внешнего действия завершает команду и освобождает reserve. После
MAX started подтверждённый результат/usage сохраняются один раз; subscription
change не отменяет произошедший внешний эффект. Replay принятой команды не
резервирует новый лимит и возвращает прежний результат после suspension.

## Payment protocol и lock order

Intent/invoice/provider idempotency сохраняются под lock → commit → adapter I/O
вне SQL → отдельная transaction сохраняет mapping/result. Потеря ответа означает
pending/unknown; reconciliation использует прежний provider key. Fake webhook
проверяет HMAC raw bytes, merchant, timestamp window, object mapping, currency и
amount. Unknown/mismatched/conflicting objects уходят в защищённый quarantine.
Duplicate/out-of-order events не повторяют activation/refund; late success по
superseded checkout сохраняет денежный факт без включения устаревшего плана.
Partial refund имеет отдельную запись и не переписывает invoice; amount ограничен
paid − refunded − pending_refunds. Full refund/current-period dispute suspend
новые sends по явно документированной demo policy.

Существующий порядок account → conversation/connection/outbox/message → IAM →
entitlement/period quota сохраняется для send/dispatch. Invitation/member paths:
workspace → соответствующие members/invitation → seat/entitlement guard. Account
create: workspace mutex → slot guard → новая account/allocation. Payment apply:
entitlement/subscription guard → invoice/payment/refund/journal. Payment transaction
не берёт account/member locks после billing guard; allocations считаются под guard
без обратного locking memberships. Нельзя вводить billing → account/member cycle.

## Порядок реализации и gates

1. Period/allocation schema, legacy preservation migration, guards и permissions — выполнено0019.
2. Immutable invoice/checkout → independent fake provider → signed durable intake
   → activation либо paid_unapplied → reconciliation — реализовано0020. Затем
   отдельный следующий срез refund/dispute; эти требования остаются в полной цели E.
3. Console/catalog/invoice/status и integration в account/invitation/send/dispatch.
4. Actual PostgreSQL concurrency/RLS/restore, two-client browser и full regression.

Обязательные проверки: real0019→0020 migration с pending/unknown old reserves;
cross-tenant FK/404 и merchant scopes; concurrent slots/seats/refunds; duplicate,
late/out-of-order/mismatched signed events; lost adapter response/commit/restart;
одна payment/refund/activation; period rollover и late usage в старом period;
suspension queued/prepared/started; cookie/MFA/role/key expiry во время lock waits;
readable history после suspension; encrypted restore новых roles/provider truth.
Новый entitlement hot row требует повторного capacity target, а не вывода из smoke.

Локально можно выбрать конечный trial, UTC periods, finite caps, изменения планов
на границе периода и явную ошибку unsupported immediate proration. Downgrade не
удаляет accounts и допустим только при allocations в target caps. До commercial
launch владелец определяет реальные цены, merchant regions/legal entity/tax,
cycle/trial/grace, seat definition, proration/refund/dispute и retention policy.
Отсутствие этих решений не останавливает synthetic разработку, но fake tests не
подтверждают Stripe/ЮKassa, реальный merchant sandbox или production billing.

## Контракт0020 и требования следующего refund/dispute среза

Invoice snapshot фиксирует predecessor period, target period UUID и конечные UTC
bounds. Актуальность checkout определяется отдельным current intent UUID, а не
только прежним control_version: обычный expiry уже увеличивает эту версию и не
должен отменять допустимый renewal. Owner issuance/refund/cancel используют CAS;
provider apply проверяет current intent, cancellation, сроки и target eligibility.

Activation переключает current_period_id и quota projection атомарно под guard.
Старые usage/reserves/committed остаются в исходных periods. Caps проверяются
заново при apply с DB clock; оплаченный intent при превышении allocations остаётся
awaiting_capacity, без удаления accounts/memberships. Superseded/canceled/expired
intent сохраняет paid fact без активации. Prepaid renewal ждёт своей границы.

Fake provider truth отделяется от local attempt projection и имеет отдельную DB
роль. Protected merchant/object registry определяет tenant; client tenant_id и
return URL не являются authority. ACK подтверждает committed authenticated raw
intake, а не payment activation. Неизвестный mapping сохраняется pending/quarantine
и может восстановиться после restart/reconciliation; сбой записи intake не ACK.

Refund reserve ограничен paid минус confirmed и pending refunds; unknown удерживает
его до доказанного результата. Partial refund не переписывает invoice/usage. Full
refund или dispute текущего периода suspend новые sends; refund прежнего периода
не блокирует независимо оплаченный новый. Duplicate success не снимает финансовую
suspension. Grace deadline конечный, retries его не продлевают.

Обязательные overlap tests следующего среза: CAS checkout/replay, lost provider
response и receipt до mapping commit, duplicate/out-of-order/reconcile, rollover
против admission/late old-period proof, downgrade против slots/seats, cancel
против renewal/expiry, concurrent refund reserve, refund/dispute против dispatch
prepared/started и original owner authority после actual guard wait.

Реализованная схема0020 отделяет immutable invoices/payment facts от mutable attempts
и protected global merchant/object/raw-intake tables. Fake objects/idempotency/event
outbox обслуживает отдельная NOSUPERUSER NOBYPASSRLS роль; runtime не меняет provider
truth. Migration использует static SQL, scoped FK/RLS и immutable triggers, без
импорта изменяемой текущей metadata. Role setup и backup/restore расширяются вместе
со схемой. Catalog/checkout contract должен возвращать stable price_version_id;
currency/effective_from недостаточно для ссылки immutable invoice snapshot.

Backend разделяется по ответственности: checkout owner authority, fake provider
truth, signed raw ingress и apply/reconcile под subscription guard. После этих
PostgreSQL gates реализованы UI purchase/status/reload и actual cold jobs recovery.
Checkout/payment routes описаны в текущем [payment protocol](billing-payments.md);
финальные browser/restore/process результаты фиксируются в verification. Refund
routes и остальные условия полного E ещё не реализованы.
