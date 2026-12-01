# Проверка владения endpoint и публичная HTTPS-доставка

Публичный путь реализован с feature flag `ALLOW_PUBLIC_WEBHOOKS=1` у API и jobs.
По умолчанию он выключен. Добавление HTTPS URL само по себе не вызывает DNS или
HTTP-запрос: endpoint создаётся с `verification_state=pending`, секрет возвращается
только в ответе создания. URL после создания неизменяем: новый URL требует нового
endpoint и новой проверки. Доступ остаётся tenant/account/action-scoped.

`enabled` — отдельная настройка. Включение pending endpoint не подтверждает
владение. Оба producer domain events пропускают pending endpoints, а worker ещё
раз проверяет допуск перед durable claim. Подтверждение начинает доставку только
будущих событий; пропущенная история автоматически не воспроизводится.

## Настройка получателя

1. Создать endpoint и безопасно установить выданный HMAC secret на получателе.
2. Реализовать проверку обычной `X-MP-Signature` по точным raw bytes и timestamp.
3. POST `/v1/webhook-endpoints/{id}/verify` с обязательным `Idempotency-Key`.
   `202` означает commit задания, а не подтверждённое владение.
4. GET `/v1/webhook-endpoints/{id}/verifications/{verification_id}` до terminal state.
   Этот ответ не содержит challenge, proof, ciphertext или содержимое HTTP-ответа.

После перезагрузки UI GET `/v1/webhook-endpoints/{id}/verifications?limit=5` возвращает
`{"items":[...]}` с тем же безопасным view, от новых заданий к старым. Default limit 10,
допустимо 1–20. Это read-only восстановление состояния; GET не создаёт новый challenge.

Кабинет читает последнее задание через `?limit=1` при открытии выбранного аккаунта,
после reload и по кнопке обновления. До успешного чтения новый тест недоступен.
Создание HTTPS endpoint только показывает одноразовый секрет. Для первого запуска
выданный в текущей панели секрет нужно скопировать и подтвердить настройку получателя;
ротация сбрасывает это подтверждение. POST выполняется только по явной кнопке.
При потере ответа ручной повтор использует прежний Idempotency-Key, даже после GET
обновления. Ключ хранится в памяти открытой панели; после reload серверное задание
восстанавливается чтением списка без автоматического POST. Отключённый feature flag
показывает `503 public_webhooks_disabled`, а не успешную постановку проверки.

Worker отправляет подписанный POST с JSON следующей формы:

```json
{
  "schema_version": "v1",
  "event_type": "webhook.verification",
  "synthetic": true,
  "endpoint_id": "<uuid>",
  "verification_id": "<uuid>",
  "challenge": "<random 256-bit base64url value>",
  "expires_at": "<UTC timestamp>"
}
```

Здесь нет сообщений, контактов, workspace/account идентификаторов или другой
клиентской информации. Verification не создаёт domain event, message, delivery
или usage. Тело подписывается обычной HMAC v1 схемой; дополнительно передаются
`X-MP-Verification-ID`, `X-MP-Secret-Version`, `X-MP-Timestamp`.

После проверки подписи получатель отвечает 2xx и **одним** заголовком
`X-MP-Verification-Proof: v1=<64 lowercase hex characters>`. Proof вычисляется:

```python
data = ("mp-webhook-verification-v1\n" + endpoint_id + "\n"
        + verification_id + "\n" + challenge).encode("ascii")
proof = "v1=" + hmac.new(secret.encode(), data, hashlib.sha256).hexdigest()
```

Перед вычислением proof получатель обязан проверить HMAC подписи, допустимый возраст
`X-MP-Timestamp` и `expires_at`, затем тип/версию события. Пример в кабинете использует
явное отклонение через исключение, а не Python `assert`: проверки действуют и с `-O`.
Browser regression извлекает фактически отображённый код, исполняет его с `python -O`
и сравнивает результат с независимым HMAC fixture; неверная подпись, старый timestamp
и истёкший challenge должны отклоняться.

Это подтверждение знания endpoint secret и обработки challenge на заданном URL.
Обычный 2xx без корректного proof, отражённое тело, duplicate proof headers и
произвольные длинные ответы не подтверждают владение. Тело ответа не читается.
Верификация не является доказательством права собственности на DNS-домен или
бессрочной доступности сервера. SSRF/TLS проверка повторяется при каждой доставке.

## Надёжность и ограничения

Задание хранится в отдельной RLS-таблице с composite FK workspace/account/endpoint,
зашифрованным challenge, сроком 5 минут и fencing по endpoint generation, версии
секрета, attempt token и 30-секундному claim. Каждый job выполняет не более одного
сетевого запроса; потерянный worker не повторяет challenge автоматически. После
сбоя или отрицательного ответа клиент может явно запросить новую проверку с новым
idempotency key. Лимиты — 5 проверок endpoint и 20 workspace за час; одновременно
разрешён один pending/verifying job на endpoint. Повтор прежнего ключа возвращает
то же задание без нового запроса, даже после его завершения.

Состояния job: pending, verifying, succeeded, failed, expired, cancelled. Challenge
ciphertext удаляется при terminal transition. Пока jobs выключен или public flag
отключён, cleanup ожидает следующий запуск разрешённого verifier. Истёкший
challenge в любом случае не может активировать endpoint.

Изменения используют порядок блокировок `workspace (только rate budget) → endpoint
→ verification`; delivery/replay — `delivery → endpoint`. Во время DNS/TLS/HTTP
транзакции и блокировки БД не удерживаются. Проверка cookie session, owner MFA и
текущих key/member scopes повторяется после ожидания mutation lock.

Disable отменяет активную проверку. Ротация отменяет pending challenge старого
секрета и увеличивает generation; поздний ответ не активирует endpoint. Если URL
уже подтверждён, обычная ротация сохраняет этот факт и прежнюю overlap semantics.
Запрос, уже получивший durable claim до disable/rotation, может дойти до сервера;
его устаревший результат не меняет состояние. Формат HMAC и raw domain payload
не меняются. Новый replay требует разрешённого endpoint, а повтор прежнего
idempotency key не создаёт побочных эффектов.

## Transport и локальная совместимость

Публичные проверки и domain deliveries используют только `SafeWebhookTransport`:
все DNS-ответы проходят public-IP policy, соединение закрепляется за числовым IP,
проверяется фактический peer до/после TLS, исходный Host/SNI и цепочка сертификата.
Нет redirects, proxy environment, неограниченного тела ответа или cookie jar.
5 секунд — общий deadline, до 64 KiB входящих header bytes; proof принимается только
в ожидаемом формате. Redirect завершается dead-letter без перехода по Location.

Старые распознанные literal-loopback URLs мигрируют в `development_loopback` /
`development_exempt`, с `verified_at=null`. Новые loopback endpoints явно получают
ту же dev-exemption. Они работают только с APP_ENV=development/test и
ALLOW_LOOPBACK_WEBHOOKS=1, независимо от публичного feature flag. В production
exemption не разрешает доставку. Один проверяющий SSLContext worker переиспользуется
как trust configuration; каждый loopback attempt получает новый HTTP client и
cookie jar, поэтому ответ одного endpoint не переносит cookies в другой.

## Проверка реализации

Регрессионные тесты используют настоящую PostgreSQL runtime role, два tenant,
fault/race barriers, синтетические transports и локальный TLS server с тестовым CA.
Тестовая socket adapter явно отображает synthetic public peer на localhost;
production код такого обхода не предоставляет. Проверяются pending fanout gates,
HMAC proof, concurrent idempotency, expiry/recovery, ротация/disable во время HTTP,
session revocation во время row lock, cross-tenant FK/RLS и изоляция Set-Cookie.
Публичные customer URLs и production egress здесь не проверялись. Egress firewall,
production KMS и эксплуатационная готовность остаются отдельными условиями запуска.

UI regression дополнительно проверяет pending → succeeded/failed, восстановление
после reload, ручное обновление без POST, идемпотентность потерянного ответа, отмену
при disable/rotation и отбрасывание поздних ответов после смены аккаунта, workspace
или сессии. Все browser fixtures синтетические; они не выполняют внешний HTTPS запрос.
