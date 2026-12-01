# Webhook rotation, replay и отключение

Работают явный dev/test loopback и публичный HTTPS transport за выключенным по умолчанию
`ALLOW_PUBLIC_WEBHOOKS`. Публичный endpoint допускается к доставке только после
[проверки владения](webhook-verification.md); production egress не проверен.

GET `/v1/webhook-endpoints?account_id=...` требует `webhooks:read` и возвращает только доступные
account endpoints: URL, enabled, secret_version, предыдущую активную версию и срок overlap.
Ciphertext и plaintext ключей в списке отсутствуют. GET `/v1/webhook-deliveries/{id}` показывает
state, attempts, replay_count и cycle_started_at. Чужие tenant/account IDs возвращают 404.

## Ротация

POST `/v1/webhook-endpoints/{id}/rotate-secret` с JSON `{"overlap_seconds":300}` требует
`webhooks:write`. Overlap ограничен 0–3600 секундами; default 300. Новая версия увеличивается на один,
новый случайный секрет возвращается только в этом ответе. В БД хранятся только Fernet ciphertext
текущего и, на время overlap, предыдущего секрета. При overlap=0 предыдущий ciphertext удаляется сразу.
Нельзя выполнить следующую ротацию, пока прежний overlap активен: 409 secret_rotation_overlap_active.
Потерянный HTTP-ответ не даёт повторно получить plaintext; после разрешённого срока нужна новая ротация.

Основная подпись прежнего формата остаётся в `X-MP-Signature`; номер её ключа — `X-MP-Secret-Version`.
Во время overlap добавляются `X-MP-Previous-Signature` и `X-MP-Previous-Secret-Version`.
Обе подписи рассчитаны над теми же точными raw body bytes и timestamp:

`HMAC-SHA256(secret, ASCII('v1.' + timestamp + '.') + raw_body)`.

`v1` — версия алгоритма, secret_version — версия ключа конкретного endpoint.
После previous_secret_expires_at старая подпись больше не создаётся. Worker удаляет истёкший ciphertext
при следующем tenant scan, даже если delivery jobs отсутствуют. При выключенном worker очистка ждёт запуска,
но проверка expiry при формировании подписи действует независимо от очистки.
Получатель должен выбирать известную ему версию, проверять HMAC constant-time, ограничивать возраст
timestamp и удалить старый verifier не позднее согласованного срока overlap. Отправленный ранее HTTP-запрос
невозможно отозвать ротацией; отклонённая старая подпись попадёт под обычную retry policy.

## Повтор доставки

POST `/v1/webhook-deliveries/{id}/replay`, обязательный `Idempotency-Key` длиной 1–128,
требует `webhooks:write`. Повтор разрешён для terminal states delivered/dead_letter при enabled endpoint.
Публичный pending endpoint возвращает 409 endpoint_not_verified; enabled=true не обходит проверку.
Pending/delivering возвращает 409 delivery_in_progress, в том числе для истёкшего claim:
сначала worker должен завершить recovery текущей попытки. Одновременный replay не создаёт
ещё одну отправку поверх активного HTTP-запроса.

Новый replay сохраняет **event_id, delivery_id и raw payload**. Attempts обнуляется,
cycle_started_at устанавливается в текущее время; затем действует новый бюджет 12 попыток/24 часа.
Original created_at остаётся прежним и больше не используется как начало нового retry cycle.
Максимум — 10 ручных replay cycles на одну delivery; далее 409 webhook_replay_limit.

Область idempotency replay: tenant + delivery + operation. Таблица запросов хранит ключ и номер replay.
Повтор того же ключа возвращает текущую delivery и прежний replay_number, duplicate=true, без нового цикла,
даже если delivery снова закончилась или лимит уже исчерпан. Эта таблица и mutation audit неизменяемы runtime role.
Replay не создаёт message/event/send attempt/reservation и не меняет usage или платежи.
Каждый HTTP claim имеет новый attempt_token; CAS по нему не даёт запоздавшему worker переписать
результат новой попытки/нового replay cycle. Webhook остаётся at-least-once: получатель дедуплицирует event_id.

## Отключение

PATCH `/v1/webhook-endpoints/{id}` с `{"enabled":false}` запрещает новые claims для endpoint.
Pending delivery при scan становится dead_letter с endpoint_disabled без HTTP-запроса;
новые domain events не создают delivery для выключенного endpoint. Replay выключенного endpoint возвращает 409.
Повторное enabled=true не воспроизводит пропущенные события и не возобновляет dead-letter автоматически:
для существующей terminal delivery требуется явный scoped replay.
HTTP-запрос, начатый до disable, может закончиться; отключение не обещает отмену внешнего эффекта.

Mutations используют PostgreSQL row locks и повторно проверяют актуальные key/member scopes после ожидания lock.
Rotation/replay/enable/disable пишут audit без секретов. API errors не включают тела получателей или plaintext.

Проверки: `python scripts/local.py test tests/test_webhook_management.py tests/test_worker.py -q`.
Используются настоящая PostgreSQL runtime role, настоящий локальный HTTP sink для обеих подписей,
а также fault injection для stale claim/result. Проверок с внешними customer endpoints не было.
