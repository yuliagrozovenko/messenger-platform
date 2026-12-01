# Локальный E срез: refunds/disputes после 0020

Схема 0021, независимый fake-provider, signed refund/dispute intake, финансовое
применение, bounded reads/effect routes, cold jobs recovery и period-scoped dispatch
реализованы в текущем коде. Targeted PostgreSQL/provider/API/authority/recovery
проверки подтверждены локально. [Текущий протокол](billing-refunds.md) описывает
контракт; разделы ниже сохраняют исходные требования и gates проверки.

Итоговые локальные проверки0021 записаны в [verification](verification.md):1251full
Python,168UI/build, actual refund browser/API/jobs, nonempty encrypted restore
63tables/2421rows/50FORCE RLS и process smoke30/30 с сохранением всех63source hashes.
Все fixtures и policy синтетические; sandbox/live merchant не подключается.
Полный E и A–F остаются открытыми.

## Данные и независимое подтверждение

Предлагается static0021 с четырьмя tenant и двумя merchant таблицами:

- Refund attempts: исходный payment/subscription, positive integer minor amount,
  server currency/merchant, stable provider key и first-assignment-only refund ID.
  Created/pending/unknown резервируют сумму; confirmed/failed — terminal evidence.
- Immutable refund facts: одна подтверждённая сумма на refund attempt.
- Immutable dispute facts: provider dispute identity/revision/status/money/time,
  уникальная запись на revision; старое событие не регрессирует terminal outcome.
- Immutable financial blocks: invoice и конкретный refund/dispute evidence.
  Funded period определяется через immutable invoice.target_period_id; future
  renewal period может ещё не существовать, поэтому не требовать FK к нему.
- Independent fake refunds: merchant/payment-parent FK, stable key/request hash,
  amount/currency и terminal result.
- Independent fake disputes: один dispute на payment для этого demo среза,
  opened → won/lost, monotonic revisions и неизменяемые identity/money.

Scoped FK, FORCE RLS, narrow grants и immutable/provenance guards применяются ко
всем новым таблицам. Original paid fact, invoice и succeeded provider payment
не переписываются возвратом. Миграция сохраняет0020 evidence и usage linkage.

Local aggregate bounds сериализуются subscription guard; DB guard также защищает
прямой runtime INSERT/state transition. Fake provider независимо сериализует
refund/dispute по original merchant/payment object и проверяет свой amount/balance.
Сумма tenant projection сама по себе не подтверждает provider result.

## Выдача возврата, unknown и recovery

Owner с актуальными cookie/MFA/CSRF задаёт strict positive minor amount. Под guard:

```text
available = paid − confirmed_refunds − created/pending/unknown_refunds
0 < requested_amount <= available
```

Reservation, actor-bound journal, frozen identifiers и stable key коммитятся до
provider I/O. Lost response сохраняет unknown и сумму reservation. Только
независимо подтверждённый failure освобождает её; timer/retry этого не делает.
Refund fact и attempt transition коммитятся вместе, не учитывая сумму дважды.

Issuance использует expected_version и Idempotency-Key. Current owner может
возвращать исторические tenant payments; original payer не заменяет полномочия.
Replay другого actor не заимствует ключ. Original session recheck выполняется
после реальных lock/provider waits и перед current financial response.
Owner/admin/billing_viewer имеют bounded GET без account scope; effect routes
остаются явно включаемыми только development/test.

## Подписанный intake

Добавить discriminated refund/dispute event schemas, сохранив fake-payment-v1.
Event/raw object_id остаётся original payment object; signed body содержит
refund/dispute ID и revision. Protected payment mapping определяет tenant:
ingress не получает customer refund-table grants или client tenant authority.

Exact-byte HMAC, encrypted context/hash, final merchant/key/deadline checks и
commit-before-ACK сохраняются. Controller независимо получает provider truth и
сверяет parent payment, merchant, key, object, amount/currency и revision.
Receipt-before-response может связать refund ID по уже committed stable key.
Unknown evidence остаётся pending; contradictory terminal evidence quarantined.

## Ограничения конкретного оплаченного периода

Partial refund сохраняет entitlements и usage. Cumulative confirmed full refund
положительной paid amount создаёт block; zero payment не может быть full-refunded.
Любой подтверждённый dispute создаёт block его invoice. При current funded period
subscription становится suspended с одним version/journal effect под guard.
Событие старого периода не меняет независимо оплаченный current period, его quota,
limits/version. Отдельный unblocked invoice нового периода может активироваться.

Activate проверяет block до применения awaiting_period/awaiting_capacity invoice:
paid fact сохраняется как paid_unapplied. Existing applied early return сохраняется:
duplicate payment success не отменяет финансовую suspension.

Минимальная synthetic dispute policy: opened/lost блокирует новые refunds; уже
выданные refunds сверяются до доказанного исхода. Won записывает resolution, но
block этого периода остаётся до independently paid нового периода. Автоматический
release того же периода требует отдельного verified rule для expiry, cancellation,
full refunds и остальных holds и не входит в этот минимальный срез.

## Dispatch и lock order

Проверять block исходного immutable reserved period при simulator claim/process и
MAX claim/prepared. Здесь проверяется financial impairment, не expiry старого периода.
Добавить bounded cancellation affected queued/prepared работы, включая disconnected
accounts, future not_before и MAX без injected adapter. Lock order:

```text
account → conversation → outbox → message → subscription guard
```

После wait повторить phase/financial check; existing finalization использует exact
prepared attempt ID. Не отменять started/outcome_unknown: late proof завершает
original period once. Financial apply, уже удерживающий subscription guard, не
берёт account locks; cancellation выполняется отдельными bounded turns.

## Проверяемые PostgreSQL gates

- Concurrent refunds сверх остатка: один принимается, другой rejected; unknown
  держит reserve, независимо confirmed failure освобождает его.
- Partial+partial достигают full once; duplicate/reconcile не удваивают fact/block/
  journal/version. Conflicting money/merchant/object не создают block.
- Lost response, receipt before refund binding, cold recovery и crash между tenant
  commit и raw marker; out-of-order dispute revisions сохраняют terminal truth.
- Full refund/dispute current period блокирует fresh admission без новых command/
  outbox/usage; accepted command replay остаётся durable.
- Prepared cancellation не вызывает HTTP; actual guard waits проверяют оба порядка
  cancellation-first/started-first. Started success/failure/unknown сохраняет usage proof.
- Independently paid P2 не меняется при impairment P1; P1 queued releases, P2 sends
  работают. Block prepaid renewal до materialized period препятствует activation.
- Original owner/session/MFA и merchant revoke/key rotation после actual own waits.
- Actual0020→0021 preservation pending/unknown sends и nonempty paid evidence;
  scoped RLS/FK/grants/guards, exact cleanup и nonempty encrypted restore.

Сначала schema/provider/intake/financial apply и actual PG gates, затем owner UI,
actual browser/process recovery и новый encrypted restore. Полный E и A–F остаются
открытыми, даже после прохождения будущего локального refund среза.
