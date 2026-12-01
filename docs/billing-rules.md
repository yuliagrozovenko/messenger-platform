# Локальная подписка, учёт и synthetic оплата — этап E

Реализованы versioned demo catalog, конечный trial, периоды учёта, account slots,
operator seats и отмена в конце периода. Миграция0020 добавляет immutable invoice,
checkout, независимый fake-provider state, подписанный encrypted raw intake,
однократное применение оплаченного периода, предоплаченное продление и сверку.
Все данные этого среза synthetic; реальные деньги не списываются. Refund/dispute,
proration/downgrade и merchant sandbox остаются следующими условиями E.
По умолчанию `payment_available=false`; включение требует backend development/test
и явного локального `up --fake-billing`, настройка интерфейса его не включает.
[Подробный контракт платежей](billing-payments.md).

## Каталог и период

Новый workspace получает7 суток trial:2 logical account slots,3 operator seats,
10000 отправок и storage cap10 MiB. Начиная с0025 этот cap ограничивает
logical retained Inbox content: UTF-8 notes/saved replies и immutable command
metadata, с атомарным учётом и отдельной capability для освобождения expired bytes.
Формула и row budgets описаны в [Inbox collaboration](inbox-collaboration.md).
Это частичный meter: uploads, media, profiles, customer messages, physical DB/WAL
и backups им ещё не измеряются; общее ограничение хранилища не объявлено доказанным.
Demo Basic/Team имеют версии и цены RUB/USD в целых minor units с precision=2.
Цены — тестовые значения, не коммерческое предложение. Catalog runtime имеет
только SELECT; UPDATE/DELETE версий запрещены также immutable trigger.

Migration0018→0019 сохраняет старые сообщения, hash versions, replay, outbox,
состояния usage и все quota counters. Старый workspace получает конечный30-дневный
`legacy_synthetic` период и вместимость не меньше существующих logical accounts
и активных counted memberships+pending invitations. Это не оплаченная подписка.
Внутренние bootstrap/load fixtures явно создают `legacy_synthetic` с конечными
caps1000/1000 и периодом30 суток; клиентский API создаёт ограниченный trial.

Период имеет UTC timestamps и стабильный UUID. `workspace_quotas` — проекция
текущего периода. `usage_ledger.billing_period_id` обязателен, tenant scoped
и неизменяем после INSERT. Старый резерв завершается в исходном периоде,
даже если текущий период уже заменён; счётчики нового периода не изменяются.
Это свойство сохраняется при применении оплаченного периода и предоплаченного
продления: позднее подтверждение queued/started операции завершает исходный резерв.

## Отправки

Accepted send в одной PostgreSQL transaction создаёт message, outbox, usage,
резерв периода и quota projection, conversation sequence и audit. Порядок:
account/conversation/connection/IAM → subscription → period → quota/ledger.
Каждый billing writer держит subscription mutex. Replay прежде readiness/лимитов
возвращает прежний результат без нового резерва, после свежей проверки полномочий.
Ошибка поздней записи/истёкшие cookie/key/TTL или период откатывают весь admission.

| Итог send operation | Учёт | Деньги |
|---|---|---|
| queued/sending | reserved в исходном периоде | Не списываются |
| synthetic provider_accepted | committed один раз | Не списываются |
| expired/failed до acceptance | released | Не списываются |
| outcome_unknown | reserve остаётся; автоматический resend запрещён | Не списываются |
| поздняя проверенная receipt | завершает старый reserve один раз | Не списываются |
| webhook retry/GET/idempotent POST | без дополнительного расхода | Не списываются |

Worker проверяет актуальные subscription/allocation/IAM/deadlines после guard
перед simulator effect или durable MAX `started`. Поздний результат already-started
MAX POST сохраняется после suspension/смены периода, без повторного POST. Provider
I/O вне SQL. Incoming/status projection и scoped transcript reads не блокируются
только из-за billing suspension; новые sends запрещены. MAX использует только
явно внедрённый MockTransport. Ручной audited unknown reconciliation ещё отсутствует.

## Места

Logical account учитывается один раз. Создание резервирует slot на15 минут,
успешный simulator start или verified mock MAX identity переводит его в allocated.
Истёкший reserve освобождается; поздний start заново проверяет вместимость.
Reconnect/restart не добавляет slot. Stop удерживает allocated slot.
Simulator `POST /v1/accounts/{id}/deallocate` освобождает slot, повышает generation,
сохраняет messages/history. Для реальных connector deallocation ещё не реализован.
Failed/canceled/expired MAX onboarding освобождает только reserved slot;
неуспешный reconnect сохраняет allocated slot.

Counted roles: owner/admin/supervisor/operator. developer/billing_viewer не занимают
operator seat. Pending counted-role invitation резервирует seat до expires_at;
supersede/revoke/expiry освобождают её. Acceptance атомарно переносит ту же
allocation на membership. Role promotion/revocation меняют allocation в одной
transaction с membership после current authority проверки.

## API и интерфейс

Cookie owner/admin/billing_viewer читают `GET /v1/billing/catalog` и
`GET /v1/billing/subscription`, в том числе без account scope. API keys этих
permissions не получают. Owner с текущими MFA/CSRF выполняет
`POST /v1/billing/subscription/cancel` с `expected_version` и обязательным
visible ASCII `Idempotency-Key`1–128. CAS conflict возвращает409 с committed
subscription summary. Append-only journal хранит actor/hash/version и ответ;
повтор из новой действующей сессии того же actor восстанавливает прежний ответ.
Чужой actor/изменённый payload — конфликт.

Cancel сохраняет доступ до конечной даты. Jobs materialize suspended/canceled
после срока с system journal/audit. Backend проверяет дату даже без jobs.
Запланированная отмена действует на конце текущего периода также при past_due
или grace_period; grace не продлевает дату отмены. Без отмены grace ограничен
grace_ends_at. Past_due не разрешает новые sends и после deadline становится suspended.
Cleanup резервов ограничен1000 строк каждого вида за проход. Внутренний таймер
jobs ограничивает housekeeping queries и не является источником полномочий.

GET `/v1/usage` сохраняет send_limit/reserved/committed и
`billing_mode=synthetic_non_monetary`, добавляет period UUID/kind/UTC bounds.
429 send_quota_exceeded не обещает пополнение после Retry-After.
UI «Подписка и лимиты» RU/EN показывает trial/legacy mode, места, период и
демо-цены, отдельно помечает storage cap без usage. При явном включении локального
provider добавляет создание immutable счета, тестовое подтверждение, историю и
сверку checkout. Owner выполняет эффекты; admin/billing_viewer читают историю.
Остальные обязательные работы — в [плане E](billing-first-vertical-plan.md).
