# API v0.1: локальный вертикальный сценарий

Этот документ описывает реализованные identity/management и simulator API. Production onboarding,
платежи и вложения пока не реализованы. Первый текстовый [operator inbox](inbox.md)
поддерживает scoped threads/assignment/manual reply; realtime/media/notes ещё нет. Ключ из локального bootstrap
не является сессией пользователя или служебным connector token.

Интеграции используют `Authorization: Bearer <api_key>`; workspace определяется ключом.
Пользовательская сессия использует HttpOnly cookie, `X-Workspace-ID` и `X-CSRF-Token` для изменений.
Membership проверяется на каждый запрос. Регистрация/verification/login/reset не требуют workspace;
создание workspace, приглашения и управление ключами требуют пользовательскую сессию.
У ключа есть actions и список разрешённых account UUID. Секрет запрещено передавать в URL.
Ответы содержат `X-Request-ID` и `Cache-Control: no-store`. Ошибки не возвращают SQL, тела сообщений,
значения ключей или исходные exception bodies:

```json
{"error":{"code":"idempotency_conflict","request_id":"request-uuid"}}
```

| HTTP | code | Действие клиента |
|---|---|---|
| 401 | invalid_api_key | Проверить ключ, срок и отзыв |
| 403 | action_not_allowed | Нужен action scope |
| 401 | session_invalid / invalid_credentials | Повторить вход; секреты не выводить в журнал |
| 401 | mfa_required_or_invalid | Нужен новый действующий OTP; повтор time-step запрещён |
| 403 | csrf_invalid / origin_not_allowed | Проверить cookie/CSRF и единый configured origin |
| 403 | bootstrap_header_required | GET /v1/auth/session требует X-MP-Bootstrap: 1 и same-origin context |
| 409 | session_reauthentication_required | Старой сессии недоступно восстановление CSRF; повторить вход, отзыв сессии не выполнялся |
| 503 | session_bootstrap_unavailable / identity_encryption_not_configured | Состояние входа не подтверждено; проверить конфигурацию и повторить bootstrap, не считать это logout |
| 403 | user_session_required | Интеграционный ключ не заменяет пользовательский вход |
| 403 | workspace_admin_required / owner_required / mfa_required | Проверить роль, полный account scope и MFA |
| 400 | identity_token_invalid / invitation_invalid | Код истёк, отозван, использован или не существует |
| 403 | invitation_recipient_mismatch | Войти под подтверждённым email адресата |
| 409 | last_owner_required | Нельзя удалить/понизить последнего владельца |
| 409 | invitation_authorization_revoked | Приглашающий потерял право выдачи membership |
| 409 | invitation_predates_membership_revocation | Для восстановления отозванного membership требуется новое приглашение после отзыва |
| 404 | not_found | Объект отсутствует или недоступен этому account scope |
| 409 | idempotency_conflict | Тот же ключ уже использован с другим canonical payload |
| 409 | idempotency_key_expired | Не повторять автоматически; выяснить прежний результат |
| 409 | ownership_conflict | Перечитать thread/control_version и явно выбрать новое действие; автоматический claim/reply с новой версией запрещён |
| 409 | assignment_required | Оператор сначала явно берёт unassigned thread |
| 409 | automation_paused | Integration send запрещён manual mode выбранной conversation; не переключать режим автоматически |
| 409 | conversation_resolved | Требуется явный reopen; отправка не создаёт новое списание |
| 404 | assignee_not_found | Target membership отсутствует или не eligible в этом account scope |
| 422 | invalid_cursor | Перечитать первую страницу inbox; cursor не даёт полномочий |
| 409 | account_not_ready | Новую отправку принять нельзя; явный queue_if_offline разрешает очередь |
| 409/422 | capability_not_supported | Возможность отключена; simulator принимает только текст |
| 422 | invalid_request | Исправить типы/поля; text 1–4000 символов, chat_id 1–512 |
| 413 | request_too_large | Уменьшить полученное тело до 64 KiB; chunked не обходит лимит |
| 422 | invalid_message_lifetime | Проверить aware timestamps и срок команды |
| 422 | development_webhook_* / webhook_url_invalid / webhook_address_denied | Исправить URL; loopback разрешён только в dev/test, публичный URL требует HTTPS |
| 409 | endpoint_not_verified / verification_in_progress | Дождаться текущего challenge или завершить проверку владения |
| 429 | verification_rate_limited | Достигнут ограниченный часовой budget проверки endpoint/workspace |
| 503 | public_webhooks_disabled | Публичный HTTPS feature flag не включён оператором развертывания |
| 429 | send_quota_exceeded | Исчерпана демонстрационная квота; Retry-After не обещает её пополнение |
| 409 | subscription_expired / billing_suspended | Новые sends/connections/growing allocations запрещены; scoped history остаётся доступной |
| 409 | account_slot_limit / operator_seat_limit | Нет свободного места с учётом active reservations; перечитать subscription allocations |
| 409 | account_slot_unallocated / invitation_seat_unallocated | Поздний start/acceptance требуют действующей allocation |
| 409 | billing_state_conflict | Перечитать committed subscription/version и явно выбрать новую операцию |
| 409 | billing_not_initialized | Проверить миграцию/создание подписки; не отправлять в обход учёта |
| 400 | idempotency_key_required | Billing cancel/checkout/reconcile требуют visible ASCII Idempotency-Key1–128 |
| 422 | billing_price_unavailable / billing_plan_minimum / billing_amount_invalid | Перечитать finite demo catalog; сумму и caps рассчитывает сервер |
| 409 | billing_proration_unsupported / billing_renewal_unavailable | Действие недоступно для текущего finite периода; автоматическая смена режима запрещена |
| 409 | payment_provider_terminal_conflict | Independent fake payment уже имеет другой terminal outcome |
| 401 | invalid_payment_merchant / invalid_payment_signature | Raw webhook не получает ACK; проверить merchant/key/timestamp и exact bytes |
| 503 | payment_storage_unavailable | Raw receipt не подтверждён; provider может повторить exact event |
| 429 | identity_rate_limited | Повторить после Retry-After; лимит включает неуспешные попытки |
| 503 | storage_unavailable | Нет подтверждения commit; повторить с тем же Idempotency-Key |
| 503 | webhook_encryption_not_configured | Настроить отдельный Fernet key в локальном окружении |

`POST /v1/messages` обязательно получает `Idempotency-Key` длиной 1–128.
Область ключа: workspace + account + send. Под одним ключом даже одновременные запросы создают
одну запись message, outbox и reservation. Canonical hash включает значения тела после Pydantic
нормализации и defaults; автоматическое вычисление default expires_at в hash не входит.
Права проверяются прежде повтора, а readiness/квота — после поиска существующей операции.
Допустимый повтор возвращает текущий результат старой операции, даже если квота исчерпана или account offline.
Срок повторного получения — 7 дней; после него существующий ключ возвращает конфликт,
а не создаёт молчаливый дубль. GC этих tombstones пока не реализован.

`202` возвращается только после commit сообщения, durable outbox, reservation и audit.
Ответ содержит message_id, operation_id, status, account_id, content, destination, expires_at и synthetic=true.
Это принятие в обработку, а не доставка. GET `/v1/messages/{message_id}` возвращает текущий статус.
Simulator достигает только provider_accepted; delivered/read не выдумываются.
Истёкшая в очереди команда становится expired, потерянный после durable claim worker — outcome_unknown.
Автоматического повтора outcome_unknown нет.

Доступны `/v1/accounts`, `/v1/accounts/{id}/capabilities`, `/v1/messages?account_id=...&before=...&limit=50`,
`/v1/events?account_id=...&after=0&limit=50`, `/v1/usage`,
POST `/v1/webhook-endpoints`, GET `/v1/webhook-deliveries?account_id=...`, DELETE `/v1/api-keys/current`.
Account event cursor — монотонное целое sequence. Временная пагинация messages — ограниченная локальная версия;
полноценный непрозрачный cursor и cursor_expired для retention ещё не реализованы.

Webhook endpoint scoped к одному account; повтор доставки сохраняет event_id и delivery_id.
Raw body сериализуется канонически UTF-8. Подпись: `v1=<hex HMAC-SHA256(secret,
ASCII('v1.' + X-MP-Timestamp + '.') + exact_raw_body)>`.
Заголовки: X-MP-Signature, X-MP-Timestamp, X-MP-Event-ID, X-MP-Delivery-ID.
Получатель проверяет HMAC через constant-time compare, допускает ограниченное отклонение timestamp
(например 5 минут) и дедуплицирует event_id. Timestamp меняется при новой попытке.
2xx завершает delivery; 408/429/5xx и transport errors повторяются с backoff+jitter, максимум 12 попыток/24 часа.
Целочисленный ASCII Retry-After до 6 цифр учитывается с верхней границей 3600 секунд;
HTTP-date Retry-After пока не поддержан. Redirect и другие 3xx/4xx завершаются dead_letter.
Ротация и replay описаны в `webhook-management.md`. Публичный HTTPS transport подключён за
default-off feature flag; endpoint activation требует `webhook-verification.md` challenge.

Входящие сообщения имеют `direction=inbound`, `source=live|history_import`, `status=received`,
`operation_id=null` и `expires_at=null`; исходящие сохраняют прежний send contract.
Internal connector ingress работает отдельным ASGI приложением и не доступен через публичный `/v1`.
Customer Bearer keys там не принимаются, Connector tokens не принимаются клиентским API.

Synthetic financial API: cookie GET `/v1/billing/invoices`, `/v1/billing/checkouts`
и detail по UUID. При явном development/test включении доступны owner POST checkout,
`/{id}/simulate`, `/{id}/reconcile`. Frozen201 содержит IDs/version и не подтверждает
оплату. `unknown` после потери create response требует сверки с тем же stable key;
`paid_unapplied` сохраняет оплаченный факт без включения изменённого/отменённого intent.
Default-off POST collection возвращает405 (GET route существует), отдельные effect
routes отсутствуют/404. [Полный контракт](billing-payments.md).
