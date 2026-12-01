# Порядок блокировок отправки и receipt projection

## Текущие дополнения Inbox и billing — 2026-10-11

После account mutex берётся conversation mutex перед изменением существующих
outbox/message rows; provider receipt и recovery используют тот же порядок.
Перед новым расходом, simulator effect или MAX started держатся актуальные IAM
row locks, затем subscription guard и current period. Quota projection и usage
ledger изменяются только под этим guard. Late proof завершает исходный period,
а не переносит reserve в новый. После последнего ожидания повторяются original
session/key, DB clock, TTL и subscription deadline. [Контракт billing](billing-rules.md).

Management/account create/invitation/MAX authorization используют workspace
`FOR NO KEY UPDATE` mutex, совместимый с FK `KEY SHARE`. `FOR UPDATE` здесь
создавал цикл: creator держит workspace и ждёт subscription, journal writer
держит subscription и ждёт workspace FK. Actual overlap regression подтверждает
wait на exact backend и commit обеих операций с сохранёнными allocations/journal.
Billing helpers не захватывают существующие account/membership/invitation после
subscription guard. Identity current_user держит только короткую session
transaction и не берёт credential row lock; tenant writers не открывают её
внутри identity mutation transaction.

## История исходного account/quota исправления

Проверено на локальном PostgreSQL 18.6, 2026-10-07. Это исправление реальной
взаимной блокировки в simulator load smoke, а не доказательство работы реальных
MAX/WhatsApp каналов или целевой производительности.

API admission, worker claim, финализация, recovery и internal receipt processing
сначала блокируют строку аккаунта. Используется `FOR NO KEY UPDATE`:
в SQLAlchemy это `with_for_update(key_share=True)` без `read=True`. Блокировка
сериализует изменение аккаунта и работу с его сообщениями, но совместима с
`FOR KEY SHARE`, которую PostgreSQL использует для проверки внешнего ключа.
Идентификатор аккаунта эти транзакции не изменяют.

Для существующей операции порядок такой:

1. `messenger_accounts` — mutex аккаунта.
2. `outbox_jobs` — durable claim и его state/generation/expiry.
3. `messages`, затем attempt и usage rows этой операции.
4. `workspace_quotas` — итоговая резервация/списание всего workspace.

Новые отправки получают idempotency advisory lock, проверяют повтор, затем берут
account mutex и проверяют актуальную готовность. После блокировки quota они
создают новые message/outbox/usage rows. Эти ещё не опубликованные строки не
захватываются другой транзакцией, поэтому это не обратный порядок блокировок
существующих операций. Точный повтор остаётся доступен при отключённом аккаунте.
Account mutex удерживается до commit вместе с quota reservation.

В исходном сбое API держал quota и ждал FK lock аккаунта при вставке сообщения,
а worker держал аккаунт и ждал quota. Единый первый account lock устраняет цикл.
Recovery также выбирает аккаунт перед outbox, иначе receipt processor мог держать
аккаунт и message, ожидая outbox, занятый recovery.

`SKIP LOCKED` применяется при выборе кандидата для claim/recovery. Занятый аккаунт
не мешает обработке другого аккаунта. После durable claim worker заново блокирует
account и outbox и проверяет state, generation и expiry **до исполнения** simulator.
Истёкшая операция становится `outcome_unknown`, reserve остаётся для evidence
reconciliation. Если receipt уже разрешил операцию, проснувшийся worker не
исполняет её повторно и не перезаписывает итоговый статус.

`tests/test_message_lock_order.py` использует настоящую runtime DB role,
async barriers и наблюдение `pg_stat_activity.wait_event_type='Lock'`, чтобы
подтвердить фактическое ожидание PostgreSQL. Проверки покрывают admission против
worker для одного и разных аккаунтов, recovery против receipt, expiry/recovery
перед возобновлением worker, receipt перед возобновлением worker и изменение
готовности во время ожидания account lock. Они проверяют statuses, единственный
attempt/event и итоговые reserve/committed, а не только отсутствие исключения.

Настоящий сетевой provider send не должен происходить в этой DB-транзакции.
Текущий synchronous deterministic simulator — единственное исключение; для
реального connector нужны отдельный owner/lease, remote fencing и reconciliation.
