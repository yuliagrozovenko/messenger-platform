# Граница безопасности локального сценария

Реализованы PostgreSQL-only simulator и локальная пользовательская авторизация:
Argon2id, одноразовое подтверждение email, reset, cookie sessions/CSRF, TOTP MFA,
membership RBAC, одноразовые приглашения и [MFA recovery](mfa-recovery.md).
В production доставка писем пока отключена; platform-admin/support access ещё не реализованы.
CLI bootstrap требует APP_ENV=development/test, отдельный admin DB URL и свободный выходной файл.
Он создаёт синтетические user → membership(owner) → workspace → simulator account → API key.
Ключ записывается в локальный secret file один раз; stdout содержит только путь.
Веб-регистрация атомарно пишет encrypted intent в identity email outbox; после commit
local fast path и отдельный worker используют защищённый development mail sink.
SMTP transport default-off; внешняя доставка не проверена. Публичного bootstrap endpoint нет.

## Email outbox

Identity mail доступна только отдельной identity role; tenant invitation mail остаётся
под FORCE RLS/runtime role. Почтовые workers не получают admin credential и credentials
другой роли. Encrypted envelope связан с user/tenant/intent, терминальное состояние
удаляет ciphertext. Claims имеют lease и UUID attempt; состояние и актуальность token
проверяются перед I/O и finish, SQL locks не удерживаются во время транспорта.
Local publish атомарен и идемпотентен по mail UUID. SMTP использует verified implicit TLS,
bounded replies/DATA и default-off operator flag. При cancellation worker ждёт физический
thread; системный DNS не отменяем и не входит в гарантированный wall-clock bound.
SMTP имеет at-least-once семантику, uncertain acceptance допускает повтор того же
одноразового token, но не повтор identity mutation. Это не правило повтора сообщений
мессенджера. [Identity mail](identity-email.md), [invitation mail](invitation-email.md).

## Tenancy и роли PostgreSQL

- В `scripts/local.py up` процессы получают переменные по списку для своей роли.
  Административное подключение остаётся у инструментов миграции. API получает
  runtime и identity, jobs получает runtime и две роли обслуживания Inbox.
  При явном включении тестовых платежей оба получают роли provider и ingress.
  У консоли нет URL базы, ключей и настроек почты. Почтовые процессы используют
  локальную доставку. [Порядок запуска и изоляция тестов](runbook.md#проверки-с-postgresql).
- Runtime должен иметь NOSUPERUSER NOBYPASSRLS и не быть владельцем messages. Startup и readiness проверяют это.
- Все tenant tables имеют ENABLE и FORCE ROW LEVEL SECURITY. Predicate сравнивает tenant_id
  с `NULLIF(current_setting('app.tenant_id', true), '')::uuid`. У workspaces predicate проверяет id.
- Контекст задаётся `set_config(..., true)` внутри транзакции; commit/rollback очищает его на pooled connection.
- Runtime не получает доступ к global users. Audit разрешает INSERT/SELECT; UPDATE/DELETE не выданы.
- Отдельная identity DB role имеет доступ только к identity данным, включая users,
  credentials/sessions/tokens/rate counters, recovery codes/replacement attempts и уведомления;
  не имеет SELECT messages. Jobs не получают её пароль. Startup проверяет обе роли.
- Composite references tenant/account/message, tenant/account/event и tenant/account/endpoint
  блокируют межклиентские связи независимо от application filter. Account UUID сам по себе недостаточен.
- Интеграционные тесты выполняются настоящей runtime role; admin применяется только для isolated fixtures/migration.
  SQLite и superuser как замена runtime test не используются.
- Synthetic payments добавляют merchant-scoped FORCE RLS и отдельные точные роли
  без inheritance/memberships/ownership; protected mapping immutable, financial
  facts/invoices append-only, raw payload encrypted и context-bound. Проверки
  merchant/key/signature deadline повторяются после SQL writes до commit/ACK.
  [Платёжный протокол и границы](billing-payments.md).

RLS — защита от ошибки application query, а не от компрометации самого DB role.
Приложение вправе менять transaction context, поэтому утечка runtime DB credentials всё равно серьёзна.
DB не должен быть опубликован наружу. Runtime также не должен состоять в привилегированных ролях;
локальная provision script создаёт отдельный минимальный role.

## Ключи и права

API key содержит случайный 256-bit секрет, tenant/id для поиска и SHA-256 verifier в БД.
Сравнение constant-time; prefix хранит только часть key UUID. Ключ содержит expiry,
account_ids и action scopes. Каждая route проверяет action и доступ к account, а затем RLS.
Тело не может передать tenant_id. GET message дополнительно фильтрует account scope.
DELETE current key немедленно запрещает новые запросы. Worker перед simulator dispatch повторно проверяет
отзыв/expiry/scopes, generation, состояние account и TTL. Already completed effects отзыв не отменяет.
Ключи scoped к integration. Создание/ротация/отзыв других ключей и изменение membership
требуют пользовательскую сессию; свой ключ интеграция может отозвать сама. Ротация сохраняет
точный срок действия исходного ключа. Выданный пользователем ключ дополнительно ограничен
его текущими role/account scopes; отзыв membership блокирует ключ и ещё не отправленную очередь.
Список участников `GET /v1/memberships` относится к выбранному рабочему пространству.
Для пользовательской сессии поле `viewer` сообщает ID своего membership, роль и
`can_manage`. Например, `{"membership_id":"…","role":"admin","can_manage":false}`
означает администратора с доступом к отдельным аккаунтам. Email участников
доступны только владельцу с подтверждённой MFA и администратору со всеми
аккаунтами. Ответ для интеграционного ключа сохраняет прежний формат `items`.
Send admission повторно проверяет ключ/membership после account wait и удерживает
их locks до commit. Replay проверяет их после advisory wait. Исходная cookie-сессия
и expiry ключа проверяются также после общей quota wait; отказ откатывает резерв.

Worker получает явный список tenant assignments; глобального BYPASSRLS/scanning credential у него нет.
Fair scheduler исполняет максимум 32 tenant turns одновременно, возвращая завершённый tenant
в хвост очереди. Проверены более 32 assignments и отдельный медленный tenant. Это не capacity SLA.
Claim атомарен, FIFO по account, account row locks и SKIP LOCKED исключают конкурирующие claims.
Это защита simulator jobs; browser profile leases, удалённый fencing и реальный connector supervisor ещё не реализованы.
После потери durable claim операция карантинируется как outcome_unknown и сама не повторяется.

MAX synthetic connection/dispatch/raw ingress используют дополнительные FORCE RLS
таблицы с scoped composite FK. Token/raw envelopes связаны с tenant/account/connection
и immutable generation/claim context; сырые payload и secrets не возвращаются в
диагностике. Webhook provider header secret отделён от API key, internal credential
и customer HMAC. Только exact mocked transports в test/development включают этот
vertical; stored test provenance не объявляется live capability после restart.
[Границы MAX](max-durable-integration-plan.md).

## Webhooks

HTTP literal-loopback sink с портом >=1024 разрешён только с APP_ENV=development/test
и ALLOW_LOOPBACK_WEBHOOKS=1; его статус явно development_exempt. Публичные HTTPS endpoints
создаются pending и не получают domain events до HMAC ownership challenge. Verification
и public delivery требуют default-off ALLOW_PUBLIC_WEBHOOKS=1. HTTPS transport закрепляет
проверенный DNS IP, проверяет peer до/после TLS, сертификат и исходный Host/SNI;
metadata/private/reserved адреса, credentials, redirects и proxy environment запрещены.
URL и сетевой адрес проверяются при каждой попытке. Response body не загружается и
не журналируется. Timeout 5 секунд, bounded retry budget.

Локальные synthetic DNS/TLS тесты не доказывают готовность production egress: публичные
customer URLs не проверялись, egress firewall и deployment hardening ещё необходимы.
Endpoint HMAC secret шифруется Fernet под APP_ENCRYPTION_KEY; plaintext возвращается только при создании/ротации.
Реализованы ограниченный overlap, versioned dual signatures и очистка истёкшего предыдущего секрета.
Local encryption не заменяет production KMS; подробности в [webhook-management](webhook-management.md)
и [verification protocol](webhook-verification.md).

## Непокрытые условия запуска

Secrets не должны попадать в git/images/localStorage. Локальные credential files требуют ограниченного доступа
учётной записи ОС; portable setup применяет соответствующие ACL. При публикации понадобятся TLS,
security headers proxy, распределённая abuse protection, deploy secret storage и отдельное хранение backup keys,
media quarantine, scoped realtime и отдельная независимая security проверка. API ограничивает
полученные байты тела до 64 KiB до JSON parsing; identity имеет durable DB rate counters.
Текущая API обработка ошибок скрывает SQL/parameters и не выводит текст исключений.
Portable init и Compose также отключают SQL statement/bind parameter logging и подробные
DETAIL/HINT/QUERY/CONTEXT в PostgreSQL. Это сохраняет безопасные короткие error messages;
не включать подробное payload/statement logging при отладке production.
Параметры описаны в [PostgreSQL 18 logging](https://www.postgresql.org/docs/18/runtime-config-logging.html).
У тестов/симулятора нет телефонных номеров, provider cookies или настоящей переписки.

Подробности и проверенные race-сценарии: [identity-security](identity-security.md).

Первый [inbox](inbox.md) применяет FORCE RLS и scoped destination/contact/conversation/
actor FK. Control journal runtime только добавляет и читает. Cookie/CSRF control
mutations выполняют account→conversation→sorted memberships, затем повторно читают
исходную identity/MFA после SQL waits и перед commit. Assignment не расширяет scope;
developer/billing не читают transcript. Key не меняет ownership/mode/status.
Inbox и legacy messages/events reads держат действующие IAM SHARE locks и проверяют
cookie session/key expiry после data query. Manual policy действует на оба send
пути и перед dispatch; started result/unknown не заменяются фиктивной cancellation.
