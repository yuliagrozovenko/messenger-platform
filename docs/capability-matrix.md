# Capability matrix

Снимок: **2026-09-29**. `supported` = функция документирована в указанной области; `partial` = есть ограничения/eligibility; `unsupported` = данный способ не предоставляет требуемую функцию; `unverified` = достаточных доказательств нет. **Верхняя таблица описывает upstream, а не готовность нашего продукта.** Для каждого реального подключения runtime выдаёт более узкие фактические capabilities и отказывает до включения функции. Неподдержанное действие должно вернуть `capability_not_supported`.

## Документированные upstream-возможности

| Функция | max_web / Playwright candidate | max_bot_api / docs 2026-09-29 | whatsapp_web / wwebjs 1.34.7 | whatsapp_cloud / версия Graph не подтверждена |
|---|---|---|---|---|
| Onboarding | unverified: web-клиент существует, SaaS QR/identity flow не доказан [M0,L] | supported: bot token + `/me`, не обычный аккаунт [M1] | supported: linked device QR, auth strategies; account compatibility требует live [W1] | partial: business assets + официальный signup; не любой личный номер [C1,C2] |
| Отправка текста | unverified: старый DOM-код не доказывает новый адаптер [L] | supported: `/messages` [M2] | supported [W1] | partial: бизнес-отправка и service window документированы; exact contract gate [C1,C5] |
| Приём текста | unverified [L] | supported: `message_created` [M3] | supported: `message` [W1] | partial: бизнес-переписка документирована; webhook contract gate [C1] |
| Media send/receive | unverified [L] | supported: типизированные attachments, uploads; конкретные размеры проверять [M2,M4] | partial: media; видео требует подходящий Chrome/кодеки [W0,W2] | unverified: текущая detailed media spec недоступна в этой проверке [C6] |
| Replies | unverified [L] | supported: message link, ограничения для comments [M2] | supported: quote/reply [W2] | unverified: exact reply contract не прочитан [C6] |
| Delivered | unverified | unverified: delivery-событие в изученном Update не найдено [M3] | partial: ACK API есть, реальные receipts зависят от наблюдения [W1,W2] | unverified: statuses spec не получена [C6] |
| Read | unverified | unverified: read-событие не найдено [M3] | partial: ACK, нельзя обещать read для каждого сообщения [W1,W2] | unverified: statuses spec не получена [C6] |
| Edit | unverified | partial: собственные сообщения, ограничения давности и rate [M6] | partial: метод есть; ограничения web-клиента [W2] | unverified: не объявляем unsupported навсегда без актуальной spec [C6] |
| Delete | unverified | partial: свои в DM, admin-права в группах/каналах [M7] | partial: delete/revoke, доступность по контексту [W2] | unverified [C6] |
| Contacts | unverified | partial: contact attachment/user objects, не полный справочник пользователя [M2] | partial: чтение доступных контактов, не универсальный directory [W1] | unverified: contact book/BSUID требуют актуальный contract [C3,C6] |
| Groups | unverified | partial: доступные боту группы; старые list/add-member endpoints не использовать [M1] | partial: группы документированы, права и аккаунт ограничивают операции [W0,W1] | unverified: текущая eligibility не подтверждена, не утверждаем вечное отсутствие групп [C6] |
| History/import | unverified: DOM bootstrap не экспорт истории [L] | partial: чтение доступных сообщений с правами, не вся личная история [M5] | partial: fetch/sync доступной истории, полнота не гарантирована [W1,W3] | unverified: coexistence/history eligibility gate [C6] |
| Внешние исходящие | unverified: эвристика старого бота недостаточна [L] | unverified: действия другого интегратора не доказаны [M3] | partial: `message_create` + `fromMe` доступны; dedup требует live [W1,W2] | unverified: coexistence/routing и echoes требуют отдельной проверки [C6] |
| Limits | unverified: нет подтверждённого безопасного численного quota | partial: 2 msg/s на conversation, 4000 text chars; остальные limits уточняются [M2] | unverified: нет гарантированного допустимого throughput/«антибана» [W0] | unverified: per-account/quality/market limits и retry проверяются перед live [C6] |

`max_open_client` рассматривается отдельно: **onboarding для server-side SaaS — unsupported в опубликованной архитектуре** [M8]. Для альтернативного клиента на устройстве это программа с approval, App-ID и непубличной полной спецификацией. Все send/receive/media/replies/status/edit/delete/contacts/groups/history/external-outgoing/limits в контексте *нашего адаптера* — `unverified`, runtime disabled. Программа не подключена. Gate не снимается одним наличием App-ID.

## Реализация и уровни доказательств этапа A

| Connector / internal contract | Локальный scope | Tested locally | Real account | Production/продажа |
|---|---|---|---|---|
| simulator / v1 | Детерминированный outbound text: provider_accepted, failed, expired, outcome_unknown; tenant/account/generation context | Результаты актуального test run — `progress.md`; synthetic не network proof | Не применимо, провайдера нет | Только demo/test |
| web_chat / v1 | Публикуемая страница для текстовых обращений и ответов из Inbox | PostgreSQL и Chromium, публикация, входящие, очередь ответов, повтор и отзыв ссылки, 01.12.2026. [Веб-чат](inbox.md#веб-чат) | Собственный канал | Текст по опубликованной ссылке |
| telegram_bot_api / v1 | Тестовый аккаунт, личные текстовые сообщения по контракту Bot API и ответ из Inbox | PostgreSQL, повтор событий и смена поколения, 02.12.2026. [Внутренний приём](provider-inbox.md#тестовый-telegram) | Требуется приёмка | Только development/test |
| email / v1 | Тестовый ящик для RFC 5322 писем в формате text/plain, темы и цепочки ответов | PostgreSQL, повтор событий и смена поколения. [Внутренний приём](provider-inbox.md#тестовый-email) | Требуется приёмка | Только development/test |
| max_bot_api / v2 | Protected durable synthetic onboarding + queued text dispatch + authenticated raw incoming; normal runtime/media не включены | PostgreSQL vertical/claims/races/dedup +247 transport/contracts mock checks11.10.2026; [результаты](verification.md), [границы](max-durable-integration-plan.md) | **Нет** | Disabled для переписки |
| whatsapp_web / v1, wwebjs 1.34.7 candidate | QR/identity прототип по отдельному runbook; обычный SDK engine не равно реализованный messaging adapter | См. `progress.md`; не переносить upstream feature flags в runtime | **Нет** | Beta/disabled для переписки |
| max_web / v1 candidate | Контракт и исследование; стабильный identity mapping отсутствует | Browser live проверки нет | **Нет** | Disabled |
| whatsapp_cloud / v1 candidate | Access/policy requirements; без подтверждённого onboarding и Graph contract | Локальные contract tests не являются Cloud проверкой | **Нет** | Disabled/requires access |
| max_open_client / candidate | Архитектурный gate | Только документальное исследование | **Нет** | Disabled |

Источник фактических flags — `packages/contracts/src/messenger_contracts/capabilities.py`, а не эта upstream-таблица. При реализации новой функции одновременно обновляются tests, этот документ, runtime capabilities и per-account evidence с engine/web/API version, timestamp и scope теста. До этого doc-supported функция остаётся runtime-unverified. Ни один канал сейчас не доказал v1 text + основные media в личных диалогах на реальном тестовом аккаунте.

## Доказательства

Все ссылки посещены 2026-09-29, кроме отдельных detailed Meta URL в C6: они проверены на доступность, но не прочитаны из-за 429/login. Там `unverified` — сознательный результат, а не отсутствие upstream-функции.
MAX text/update/subscription контракты повторно проверены11.10.2026; pinned schema,
точные источники и оставшиеся integration gates — [max-bot-transport.md](max-bot-transport.md).

- M0: [MAX web link и программа](https://go.max.ru/openclient).
- M1: [MAX Bot API overview, domain/TLS/deprecations](https://dev.max.ru/docs-api).
- M2: [MAX send message](https://dev.max.ru/docs-api/methods/POST/messages).
- M3: [MAX Update events](https://dev.max.ru/docs-api/objects/Update).
- M4: [MAX uploads](https://dev.max.ru/docs-api/methods/POST/uploads).
- M5: [MAX messages query](https://dev.max.ru/docs-api/methods/GET/messages).
- M6: [MAX edit](https://dev.max.ru/docs-api/methods/PUT/messages).
- M7: [MAX delete](https://dev.max.ru/docs-api/methods/DELETE/messages).
- M8: [MAX Open Client условия](https://legal.max.ru/openclient-docs).
- W0: [wwebjs upstream feature list и disclaimer](https://github.com/wwebjs/whatsapp-web.js).
- W1: [wwebjs Client 1.34.7](https://docs.wwebjs.dev/Client.html).
- W2: [wwebjs Message](https://docs.wwebjs.dev/Message.html).
- W3: [wwebjs Chat](https://docs.wwebjs.dev/Chat.html).
- C1: [Meta Cloud API collection overview](https://www.postman.com/meta/whatsapp-business-platform/collection/wlk6lh4/whatsapp-cloud-api).
- C2: [Meta Embedded Signup v4](https://developers.meta.com/resources/videos/unified-onboarding-whatsapp/).
- C3: [Meta BSUID](https://developers.meta.com/resources/videos/whatsapp-usernames/).
- C4: [Meta account evolution](https://developers.meta.com/resources/videos/whatsapp-account-model-evolution/).
- C5: [WhatsApp Business pricing/service window](https://whatsappbusiness.com/products/platform-pricing/).
- C6: точные attempted URLs и результаты доступа — [channel-research.md](channel-research.md).
- L: [read-only source audit](legacy-audit.md); это доказательство ограничений старого кода, не live-проверка.
