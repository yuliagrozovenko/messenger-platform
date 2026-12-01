# Synthetic invoice и payment protocol — миграция0020

Этот локальный срез продолжает finite periods/slots/seats из0019. Реальных денег,
merchant sandbox, фискализации и внешних платежных сервисов нет. Все catalog,
invoice, attempt, provider objects/events и receipts имеют synthetic provenance.
Demo RUB/USD prices не являются коммерческим предложением.

## Включение и полномочия

`local.py init` создаёт отдельные LOGIN roles `messenger_billing_fake` и
`messenger_billing_ingress` только в собственном loopback PostgreSQL и encrypted
synthetic merchant. Credentials остаются в закрытом gitignored `work/dev-env.json`.
`local.py up --fake-billing` либо `dev.ps1 -FakeBilling` явно включает стенд.
Обычный `up` выключает его, даже при inherited флаге. Production не регистрирует
checkout mutation, fake confirmation/reconcile и payment ingress routes.

API и jobs получают только необходимые runtime/provider/ingress URL; identity/mail
workers и console не получают billing roles. Startup проверяет точный role name,
отсутствие memberships, ownership, superuser/BYPASSRLS/CREATE privileges и FORCE RLS.
Fake role читает собственный merchant и меняет только independent objects/events.
Ingress читает merchant и protected mapping; пишет только encrypted raw receipts.
Runtime читает и добавляет scoped immutable финансовые records, не читает provider
truth/raw/merchant secrets. Identity role не получает финансовых permissions.

Financial reads доступны cookie owner/admin/billing_viewer без account scope.
Checkout, confirmation и reconcile требуют owner с актуальными MFA/CSRF; API key
не получает billing authority. Actor/session/member и deadlines перепроверяются
после SQL wait и после provider I/O перед отдачей текущих финансовых данных.

## Выставление и independent truth

Owner выбирает price version, число slots/seats и purchase/renewal. Сервер проверяет
finite catalog, plan minimum и `expected_version`; amount — bounded integer minor
units, currency RUB/USD, precision2. Клиент не передаёт amount/actor/tenant authority.
Invoice фиксирует price/plan snapshot, base/unit prices, quantities, caps, UTC target
period и payment deadline30 минут. Invoice после INSERT не меняется.

Под subscription guard одной transaction сохраняются invoice, attempt, stable
provider idempotency key, current intent, control version и actor-bound journal.
Тот же actor/payload/Idempotency-Key восстанавливает frozen201 IDs даже после оплаты;
другой actor или payload получает409. CAS conflict возвращает текущую authorized
subscription после materialized expiry. Замена действующей paid подписки в середине
периода отклоняется как `billing_proration_unsupported`.

После commit provider I/O выполняется вне tenant/IAM locks. Fake provider сохраняет
object в собственной merchant-scoped таблице под отдельной ролью. Потеря ответа
оставляет local attempt `unknown`; повтор stable key восстанавливает тот же object.
Отдельная transaction сохраняет immutable merchant/object→tenant/attempt mapping.
Frozen201 и GET/return navigation не доказывают оплату и не включают entitlements.

Явный owner `/simulate` сохраняет actor-bound outcome command до independent I/O.
Provider terminal state неизменяем; повтор того же outcome не создаёт второй event,
противоположный outcome409. Это тестовое действие, доступное только на стенде.

## Intake и применение

Raw webhook проверяет exact bytes, bounded strict JSON, HMAC, merchant, key version
и окно DB timestamp ±300 секунд. Повторная проверка после INSERT закрывает merchant
FK wait перед commit. Duplicate exact bytes возвращает прежний receipt; conflicting
authenticated bytes сохраняются encrypted в quarantine. Ciphertext context связывает
merchant, receipt/event/object IDs, size, hash и key version. Raw download API нет.
ACK следует только после commit; storage failure возвращает503, raw INSERT откатывается.
Unknown mapping сохраняется durable pending и может появиться раньше create response.

Controller сверяет receipt, protected mapping, immutable invoice и independent
provider object/key/state/currency/amount. Только provider `confirmed_at` становится
paid timestamp. Paid fact и journal append-only; duplicate receipts или повтор после
потери local projection response не создают второй fact/application.

| Условие применения оплаченного invoice | Итог |
|---|---|
| current intent, predecessor, deadline и вместимость совпадают | `applied`, finite paid period и caps одной transaction |
| будущий target begin | `awaiting_period`, paid fact сохранён, текущие entitlements прежние |
| действующие allocations превышают выбранные caps | `awaiting_capacity`, никакие accounts/members не удаляются |
| intent заменён, отменён, predecessor изменён или deadline нарушен | `paid_unapplied`, денежный факт сохранён |
| provider failed | `failed`, paid fact/активации нет |

Expiry control-version сам по себе не отменяет current invoice intent. Предоплаченное
продление применяется на границе периода; deadline проверяется по времени оплаты,
а target end — по текущему DB времени. Quota projection переключается на новый
period, прежние ledger reserves и late settlement сохраняют исходный period UUID.
Payment apply не берёт account/member locks после subscription guard.

## Recovery и ограниченные очереди

Jobs раз в5 секунд выполняет bounded tenant reconcile. Current intent получает
приоритет; остальные unpaid attempts вращаются по oldest updated_at, чтобы старые
pending объекты не скрывали lost-response попытки. Known raw receipts фильтруются
по immutable tenant mapping до LIMIT100; очереди чужих tenants не вытесняют рабочий.
Unknown mappings остаются pending; trusted global turn назначает им bounded retry
deadline. Explicit owned-object reconcile может обойти этот backoff.

Provider event доставляется в raw intake до durable delivery marker. Crash после
raw commit безопасно повторяет exact event; crash после tenant apply до receipt
marker повторяет evidence без второго paid fact/period. Controller не сверяет local
attempt с самим собой и не посылает повторное independent списание.

Ожидаемые ошибки payment domain/storage/transport получают фиксированный безопасный
diagnostic и retry не чаще5 секунд; обычный jobs продолжает messaging того же tenant.
`--once` явно завершает такую проверку ошибкой. Unsafe startup configuration и
programming errors остаются fatal и не маскируются общим catch Exception. SQL schema,
data/constraint и unsupported/internal failures не переводят invoice в unknown;
они завершаются фиксированной ошибкой без SQL/parameters, в том числе внутри provision.

## Открытые условия

Refund/dispute, partial refund bounds, финансовое suspension, proration, scheduled
downgrade, provider costs, merchant operations/admin и sandbox/live adapters ещё
не реализованы. [Следующий refund/dispute срез](billing-refunds-first-vertical-plan.md)
зафиксирован как план. Receipt retention/rekey/offsite recovery и безопасный административный
протокол merchant revocation/rotation требуют отдельного среза. Проверенный local
restore использует роли того же кластера; это не резервная копия cluster credentials.
Этот срез не закрывает commercial capacity, полный E, A–F или acceptance26.
