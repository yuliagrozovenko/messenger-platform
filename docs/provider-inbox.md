# Внутренняя граница входящих событий

`messenger_platform_api.connector_ingress:app` — отдельное ASGI-приложение.
Его нельзя монтировать в публичный клиентский API или публиковать через frontend proxy.
В development и test доступен симулятор. Для тестовых обновлений Telegram и писем Email применяются отдельные флаги и маршруты.

Контроллер вызывает `issue_connector_credential(engine, settings, tenant_id=UUID,
account_id=UUID, generation=int, actor_user_id=UUID|None)` через доверенную внутреннюю функцию.
Она проверяет account/generation, сохраняет SHA-256 verifier и grant_proof, пишет audit.
Секрет `ci_...` возвращается один раз; expiry 60–3600 секунд. Публичной mint route нет.
Ключ авторизует только один tenant/account/generation. Клиентский `mp_...` не проходит внутреннюю
аутентификацию, а `ci_...` не проходит аутентификацию публичного API.
Внутренний HTTP body ограничен 64 KiB, включая streamed body. Ответы имеют no-store/nosniff.
После ожидания account lock credential проверяется повторно: отзыв во время ожидания вступает в силу.

Внутренний метод: `POST /internal/v1/provider-events`,
`Authorization: Connector <credential>`. Тело не принимает tenant/account scope:
они определяются исключительно проверенным credential. Смена generation/отзыв/expiry
останавливают новые приёмы до записи receipt. Входящие события блокируются для deleting/deleted/suspended account.
Текущий worker отправки не пользуется этим HTTP endpoint; unit/integration fixtures вызывают
сервис или отдельное внутреннее ASGI-приложение.

Поддержаны normalized `incoming_text` и `message_status`. Входящий текст сохраняется в messages
с direction=inbound, status=received, actor_origin=external_contact; поля исходящей команды nullable.
Dedup receipt: tenant + account + generation + connector_type + event_kind + provider_event_id.
Тот же receipt с изменённым canonical payload возвращает 409 provider_event_conflict.
Само входящее сообщение дедуплицируется по tenant + account + provider_chat_id + provider_message_id
**в том числе после смены generation**. Другой текст под той же message identity карантинируется;
автоматическое угадывание edit/delete не выполняется.

Receipt, проекция messages, event_log и webhook delivery записываются одной transaction.
HTTP 202 выдаётся после commit. При ошибке хранения — 503 без ACK; повтор безопасен.
Статус quarantined означает, что receipt надёжно сохранён, но его нельзя безопасно применить.
Ручной replay карантина пока не реализован; неизвестный mapping никогда не присваивается первому tenant/account.
source=history_import сохраняет receipt+message без live event, webhook, outbox или usage.
Incoming text тоже не резервирует исходящую квоту.

Status receipt требует отдельное evidence. Сейчас разрешено только kind=simulator_fixture,
и provider_status обязан совпадать с нормализованным status. Поля delivered/read через эту
границу разрешены исключительно APP_ENV=test для проверки статусов, никогда обычным simulator send.
Синтетическое происхождение сохраняется в evidence и domain event.
Перед включением реального адаптера понадобятся фактическая проверка provider signature/receipt,
подтверждённый account mapping, capability eligibility и отдельные реальные smoke tests.

Evidence записывается независимо от того, изменяет ли оно текущее состояние.
Read не регрессирует в delivered/provider_accepted/failed; delivered не регрессирует в accepted.
Уже canceled/expired/failed не переписываются поздним receipt. Доказательство для outcome_unknown
может завершить прежнюю операцию, разрешив её reservation ровно один раз, без новой send attempt.
Неизвестный/неоднозначный provider message mapping, чужой command_id и неправильный тип evidence
остаются в карантине. Composite FK и FORCE RLS действуют на credentials, receipts и delivery_evidence.

Проверки: `python scripts/local.py test tests/test_provider_inbox.py -q`.
Они используют отдельную PostgreSQL test DB и runtime role, не SQLite и не настоящий мессенджер.

## Тестовый Telegram

При `TELEGRAM_TEST_ENABLED=1` в development и test доступен
`POST /internal/v1/telegram-test/updates`. Контроллер выдаёт scoped
credential подключённого тестового аккаунта. Запрос использует
`Authorization: Connector <credential>` и синтетическое Bot API
обновление с полями `update_id` и `message`. В сообщении обязательны
`message_id`, `date` в секундах Unix, `text`, `chat.type=private`,
положительный целочисленный `chat.id` и совпадающий `from.id`
с `from.is_bot=false`. Повтор обновления возвращает сохранённый
receipt. Повтор сообщения после смены поколения сохраняет прежний
диалог и сообщение.

Ответы ставятся в общую очередь Inbox и направляются только в
личные чаты, откуда уже поступил текст. Worker записывает
`provider_accepted` с отметкой `synthetic=true` после проверки
синтетического ответа в формате Bot API. Смена поколения блокирует
ожидающие ответы и отзывает доступ прежнего credential.
[Telegram Bot API](https://core.telegram.org/bots/api)

## Тестовый Email

В development и test флаг `EMAIL_TEST_ENABLED=1` включает тестовые
ящики с адресом `<account-id>@inbox.example.test`. Контроллер с
credential текущего поколения отправляет письма в
`POST /internal/v1/email-test/messages` с
`Authorization: Connector <credential>` и `Content-Type: message/rfc822`.
Поддерживаются односоставные письма `text/plain` до 64 KiB с одним
`From`, одним `To`, `Date` с часовым поясом и уникальным `Message-ID`.
Для адресов используются зарезервированные тестовые домены. Тема
ограничена 200 символами, текст 4000 символами.

Получатель должен совпадать с адресом того же аккаунта. Письмо с новым
`Message-ID` открывает диалог. `In-Reply-To` связывает его с уже
известным входящим письмом или принятым тестовым ответом того же
отправителя в этом ящике. Если родитель ещё неизвестен, контроллер
получает 409 и может повторить запрос после поступления родителя.
Повтор `Message-ID` сохраняет прежний результат даже после перезапуска
аккаунта. Изменённое содержимое с тем же идентификатором даёт конфликт.

Ответ из Inbox фиксирует входящее письмо на момент постановки в очередь.
Worker формирует RFC 5322 ответ с `In-Reply-To` и темой `Re:`,
проверяет формат и сохраняет локальный `provider_accepted` с
`synthetic=true`. Старое поколение с ожидающим ответом завершается
со статусом ошибки и освобождает квоту. Для подключения внешнего ящика
требуется проверка владения, доверенный источник входящих событий и
приёмка SMTP.
