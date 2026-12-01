# Локальный протокол возвратов и споров

Срез 0021 реализован для независимого синтетического `FakePaymentProvider` поверх
[оплаты 0020](billing-payments.md). Он сохраняет возвраты, споры и ограничения
конкретного оплачиваемого периода в PostgreSQL. Здесь нет реальных списаний,
возвратов или merchant onboarding. Sandbox/live adapters и полный этап E остаются
открытыми; [план проверок](billing-refunds-first-vertical-plan.md) сохраняет их gates.

## Данные и границы ролей

Статическая forward migration 0021 добавляет шесть таблиц:

| Область | Таблицы | Назначение |
|---|---|---|
| Tenant | `billing_refund_attempts` | Actor, original payment/invoice, stable provider key, сумма, reservation и состояние |
| Tenant | `billing_refund_facts` | Неизменяемый подтверждённый возврат, один fact на attempt |
| Tenant | `billing_dispute_facts` | Неизменяемые provider dispute ID, revision, outcome, сумма и время |
| Tenant | `billing_financial_blocks` | Неизменяемое ограничение invoice со scoped refund/dispute evidence |
| Merchant | `billing_fake_refunds` | Независимый refund object и terminal outcome |
| Merchant | `billing_fake_disputes` | Независимый dispute object, opened → won/lost |

Все шесть таблиц имеют FORCE RLS и узкие grants. Scoped FK связывают tenant,
subscription, invoice и payment; merchant objects связаны с исходным provider
payment. Runtime не читает merchant truth; fake-provider не получает tenant
financial tables; ingress сохраняет raw receipt и читает protected payment mapping.
Исходные paid fact, invoice, succeeded payment и usage linkage не переписываются.

Из семи новых guard-функций пять имеют `SECURITY DEFINER`: attempt, refund fact,
deferred fact/attempt pair, dispute fact и financial block. Они проверяют только
конкретное связанное evidence, используют фиксированный `search_path` и явные
`public.` relations. У всех семи отозван PUBLIC EXECUTE; runtime не получает ни
прямого вызова этих функций, ни provider SELECT. Две остальные guard-функции
защищают merchant refund/dispute rows. Такая сверка с собственной fake truth —
локальный synthetic контракт; она не заменяет проверку живого платёжного API.

## Выдача, reservation и повтор

Owner с актуальными cookie, MFA и CSRF выдаёт positive integer minor amount
от 1 до 10¹². Currency и merchant берутся из immutable paid invoice; поддержаны
только его RUB/USD, без конверсии и float. Original payer не заменяет текущие
полномочия владельца workspace: исторический tenant payment тоже можно вернуть.

Выдача возврата и открытие demo-спора используют `expected_version` и
`Idempotency-Key`. Под subscription guard сначала проверяются current authority
и прежний actor-bound command, затем CAS и правила новой операции. Replay того
же user/membership и payload возвращает frozen identifiers; другой actor или
payload получает 409. Frozen 201 подтверждает принятую команду, а не движение денег.

```text
available = paid − confirmed_refunds − created/pending/unknown_refunds
0 < requested_amount <= available
```

Reservation, actor/session journal и stable provider key коммитятся до provider
I/O. Отдельный provider сериализует refunds/disputes по original merchant/payment
parent и независимо проверяет свой остаток. Tenant aggregate guard сериализует
subscription и ограничивает прямые runtime INSERT/state transitions.

Lost response сохраняет `unknown` и весь reserve. Retry, restart и timer не
освобождают его. Только независимо подтверждённый failed outcome переводит attempt
в `failed`; succeeded создаёт immutable fact и `confirmed` в одной транзакции.
Attempt, уже имеющий fact, исключается из reserve sum, чтобы не учесть сумму дважды.
Refund ID допускает только первое присвоение, включая receipt-before-response.

После реальных SQL/provider waits API повторно проверяет исходную session текущего
запроса, membership, MFA и сроки перед возвратом current financial response.
Уже committed durable command остаётся работой jobs после аварии процесса;
worker recovery не выдаёт новый HTTP доступ и не заменяет эту API проверку.

## Signed intake и независимое evidence

`fake-payment-v1` сохраняет прежнюю точную схему. Новый discriminated
`fake-financial-v2` содержит общие payment event fields, `kind` и
`financial_object_id`. `object_id` остаётся **исходным payment object**, поэтому
tenant определяется protected mapping, а не клиентскими metadata.

Общие поля: `schema_version`, `provider`, `synthetic`, `event_id`, `object_id`,
`merchant_id`, `currency`, `amount_minor`, `status`, `occurred_at`.

| Kind | Дополнительное поле | Допустимый outcome |
|---|---|---|
| `refund` | `provider_key` | `succeeded` / `failed` |
| `dispute` | `revision` | `opened` при 1; `won` / `lost` при 2 |

Parser ограничивает raw body 64 KiB, требует точный набор полей, `provider=fake`,
`synthetic=true`, canonical UUID и UTC timestamp. Duplicate JSON keys, nonfinite
numbers, bool вместо integer, extra fields, нулевая финансовая сумма и неверная
revision отклоняются. Exact-byte HMAC, encrypted raw/context/hash, final merchant,
key-version и timestamp checks после waits и commit-before-ACK сохранены.

Подпись доказывает приём, но сама не создаёт финансовый fact. Controller вне tenant
SQL locks получает independent stored event, текущий refund/dispute и succeeded
parent payment. Затем сверяет event/body, merchant, parent/mapping, stable key,
financial object, amount/currency, time и revision с immutable tenant invoice.
Историческая dispute revision подтверждается независимым immutable event outbox;
поздний opened не откатывает won/lost. Поддельное или противоречивое evidence
quarantined; ещё отсутствующий paid projection/refund binding остаётся pending.

Если финансовое событие пришло **до paid projection**, payment attempt получает
durable `financial_evidence_pending`. Provision/retry сохраняет этот marker даже
при lost response. Paid fact может быть записан, но activation остаётся fenced:
ограничение снимается только после commit financial facts/holds и terminal markers
**всех** protected pending raws исходного payment. Между tenant commit и отдельным
raw marker crash безопасно повторяет application. Холодные jobs проверяют retained
markers bounded batches; updated_at вращает ещё unavailable работу без starvation.

## Ограничение оплачиваемого периода

Partial refund не меняет entitlements или usage. Cumulative confirmed refunds,
равные положительной paid amount, создают один `full_refund` block. Zero payment
не считается полностью возвращённым. Любой независимо доказанный dispute создаёт
`dispute` block; его основание и resolution сохраняются отдельно.

Block относится к `invoice.target_period_id`, включая ещё не materialized prepaid
renewal period. Если это current funded period, subscription становится suspended
с одним version/journal effect. Новые отправки отклоняются backend до command,
outbox и usage reservation. Сохранённый accepted replay и чтение истории остаются
доступны по текущим правам; suspension не удаляет данные. Полный экспорт — отдельный
не завершённый gate продукта.

Impairment старого P1 не меняет current P2, его quota, limits и control version.
Очередь P1 проверяется по собственному immutable reserved period. Отдельный
unblocked paid invoice может активировать новый период при соблюдении исходных
deadline, predecessor, cancellation и capacity rules; proration здесь нет.

Activation проверяет финансовый block до awaiting_period/awaiting_capacity и
сохраняет paid fact как `paid_unapplied`. Duplicate success уже applied payment
не снимает suspension. Demo policy: opened/lost запрещает **новые** refunds;
ранее выданные сверяются до terminal proof. Won сохраняет outcome и разрешает
новую refund issuance при наличии остатка, но hold того же периода автоматически
не снимается. Verified resume policy для этого периода остаётся отдельным gate.

## Dispatch и аварии

Simulator claim/process и MAX claim/prepared проверяют block исходного reserved
period перед irreversible effect. Отдельная bounded cancellation работает и для
offline accounts, future not_before и MAX без adapter. Lock order:

```text
account → conversation → outbox → message → subscription guard
```

После guard wait повторно читаются durable phase и financial state. Queued и exact
prepared attempt до dispatch_started завершаются `failed` с
`billing_financial_block`, освобождая reservation один раз; provider HTTP не
вызывается. Started, outcome_unknown и ambiguous claimed simulator работа не
объявляются отменёнными: late proof завершает исходный period once, а неизвестный
исход сохраняет reserve и запрет слепого повторения. Financial application,
удерживающая subscription guard, не берёт account/conversation locks.

Cold jobs также восстанавливают committed fake confirm/open/resolve commands вне
SQL locks. Frozen journal связывается с original parent и actor evidence; resolve
требует independently verified tenant dispute mapping. Terminal refund state и
dispute facts/revision исключают уже законченные или противоположные terminal
commands. Transport uncertainty не создаёт fact, timer не считает command успехом;
schema/constraint/internal SQL failures остаются fatal с fixed safe code.

## Доступность API и оставшиеся проверки

Cookie financial reads доступны owner/admin/billing_viewer без account scope:

- `GET /v1/billing/refunds` и `/{id}`;
- `GET /v1/billing/disputes` и `/{id}`;
- `GET /v1/billing/financial-blocks`;
- `GET /v1/billing/checkouts/{id}/financial` — owned balance, latest dispute и holds.

Lists bounded 1–100, default 50; RLS и current-authority checks действуют на чтение.
Reads и сохранённая synthetic история в console доступны и при выключенном fake
billing. Effect routes зарегистрированы только при явном development/test
`billing_fake_enabled`; default launcher их не включает. `up --fake-billing`
включает только локальный стенд. POST issuance, reconciliation и fake outcome
commands требуют owner cookie/MFA/CSRF; API key не даёт финансовых полномочий.

Проверки0021 зафиксированы в [verification](verification.md):1251 full Python,
168 UI, final build, actual refund browser/API/jobs, nonempty encrypted restore
63tables/2421rows/50FORCE RLS и owned2API+2jobs smoke30/30 с exact cleanup.
Последний restore checker отдельно проверен58cases и actual restore после исправления
эквивалентного CHECK deparser formatting. Данные синтетические; полный E и A–F
не объявлены завершёнными.
