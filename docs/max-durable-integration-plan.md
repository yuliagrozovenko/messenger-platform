# Durable MAX vertical и оставшиеся gates — 11.10.2026

Synthetic vertical этапа C реализован на настоящем PostgreSQL: защищённый user/MFA
onboarding, mocked identity, encrypted connection, API admission, fenced dispatch,
provider receipt, signed customer webhook и authenticated incoming projection.
Это **не live-канал**. Обычные API/jobs не включают MAX; exact MockTransport разрешён
только в test/development. Capabilities остаются prototype/unverified.

## 1. Адресация и совместимость

Migration0013 добавляет `destination_kind`, `destination_id`, nullable
`observed_provider_chat_id`. Существующие chat IDs backfill как chat. Сохранить
legacy запрос `{chat_id}`, добавить явный user/chat union; MAX IDs — строки с
int64 validation, без float/JavaScript Number. User ID не подставлять в `messages.chat_id`.
`request_hash_version` сохраняет точный старый hash: миграция его не пересчитывает,
legacy/typed chat replay остаются эквивалентны. Проверен реальный upgrade0012→0013
в собственной временной БД с прежней строкой и прежним Idempotency-Key, включая
отключённый account и исчерпанную квоту. Internal command v2 несёт destination,
connection UUID и generation; v1 не принимает user destination. Incoming uniqueness опирается
на стабильную destination identity, а не nullable observed chat.

## 2. Durable onboarding и connection

Migration0014: scoped auth attempts, connection versions и unique ownership claim
`(connector_type, provider_account_id)` с generic conflict без раскрытия другого tenant.
Provider token хранится encrypted с привязанным к строке context; это отдельный секрет,
не internal credential `ci_...`. Тестовый dispatcher расшифровывает выбранную connection;
выдача scoped grants отдельному live connector и production key rotation ещё не реализованы.

GET `/me` выполняется вне SQL transaction. После ответа повторно проверяются actor/session,
attempt TTL/cancel, account generation и ownership, затем commit verified identity.
Mock verification даёт только `test_connected`, synthetic provenance и test_only.
Stored provenance остаётся видимой после запуска обычного приложения без injection.
[Connection protocol](max-connections.md).

## 3. Dispatch вне SQL locks

Migration0015 добавляет connection/attempt/claim IDs, lease fencing token и отдельные
prepared/started состояния. История попыток сохраняется; максимум8 подготовок,
повтор неоднозначного эффекта запрещён. Default simulator worker пропускает MAX.

Интерфейс: claim → prepare → start commit → adapter.send_text → record result.
Перед I/O проверяются permission/key/membership, TTL, connection/generation, owner lease
и durable per-destination budget2/s. HTTP не удерживает SQL session или locks.
Результат связан с attempt/claim/connection; устаревший proof сохраняется как evidence.
Timeout/crash после started означает outcome_unknown, reserve сохраняется,
автоматического resend нет. Uncertain owner не блокирует другие healthy accounts.
Lease expiry не доказывает физическую остановку прежнего runtime.
[Dispatch protocol](max-dispatch.md).

API send также повторно проверяет права после advisory/account waits; IAM locks
удерживаются до commit, а срок ключа и исходная cookie-сессия проверяются после
quota wait. Rejected admission откатывает резерв и все child rows. Replay не
возвращает message/status после отзыва доступа.

## 4. Authenticated raw webhook

Migrations0016/0017: subscription route/secret versions и durable raw receipts — отдельный ingress.
MAX secret проверяется constant-time по отдельному verifier, не как HMAC и не как
connector credential. Tenant/account scope определяется проверенным route;
tenant из JSON не авторитетен. Bounded raw body и auth metadata commit до HTTP200;
storage/pool failure возвращает503. Normalizer/projector сохраняет malformed,
unsupported и conflicting события в quarantine. Stable event dedup сохраняется
через generation changes; иной semantic hash того же ID не создаёт второй message.
Exact raw dedup включает encoding classification: unsupported/legacy receipt не
подавляет поздний корректный identity body. Ciphertext0016 читается по старому context
только с явным legacy marker; новые envelopes привязаны к encoding. Старый normalized
simulator ingress остаётся отдельным. [Raw ingress protocol](max-raw-ingress.md).

## 5. Проверенный сквозной сценарий и следующий шаг

`tests/test_max_vertical.py`: test-only injected MockTransport и настоящий PostgreSQL/RLS:
user → account → token attempt → mocked `/me` → encrypted connection → API accepted
send → jobs → matching provider receipt → signed webhook → authenticated incoming
raw receipt → projection. Проверены ровно одна отправка/usage, отдельный observed
chat ID, подписанная доставка обоих events, duplicate incoming и durable quarantine.
Переподключение через реальный API во время mock POST сохраняет старый ответ без
повторной отправки/списания. Все строки/events явно synthetic.

Focused suites проверяют два tenants с одинаковыми provider IDs, user ID выше2^53, отрицательный
chat ID, ownership conflict, revoke/generation/lease/TTL races, потерянный ответ
без второго POST, duplicate/conflicting incoming и DB failure без ACK.

До live остаются защищённый token UI, production credential grants/rotation,
subscription registration/reconciliation, ingress network deadlines/TLS, bounded
retention, safe physical owner recovery и отдельное разрешение на bot/получателя.
Media и прочие каналы остаются этапом C; shared inbox — этапом D.
Внешние запросы и реальные сообщения не выполнялись. Источники и ограничения
текущего транспорта: [max-bot-transport.md](max-bot-transport.md).
