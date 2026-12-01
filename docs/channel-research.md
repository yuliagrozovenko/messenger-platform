# Исследование каналов: этап A

Дата проверки: **2026-09-29**. Проверялись публичные первичные источники и метаданные upstream; реальные аккаунты не подключались, сообщения не отправлялись. Наличие метода в документации не подтверждает доступ нашего приложения или работу нашего адаптера. Фактическая реализация и результаты тестов описываются в `progress.md`, а возможности — в `capability-matrix.md`.

## Решения

1. `max_bot_api` и `whatsapp_cloud` — отдельные официальные бизнес-интеграции. Они не заменяют пользовательские аккаунты.
2. `whatsapp_web` — изолированный Node.js адаптер с `whatsapp-web.js 1.34.7` как первым кандидатом для QR-прототипа. До live smoke — beta/disabled для продаж. Решение и альтернативы: `adr/0002-connector-engines.md`.
3. `max_web` — исследовательский browser-кандидат, отправка отключена до доказательства устойчивой identity чата/аккаунта. Старые DOM fallback IDs не переносить в публичный API.
4. `max_open_client` — **disabled**, опубликованная архитектура программы несовместима с текущей серверной SaaS. Это не утверждение, что официального API для пользовательских клиентов не существует.

## MAX Open Client API

Официальный [раздел MAX](https://dev.max.ru/docs/open-api) ведёт на [программу Open Client](https://go.max.ru/openclient). [Условия программы](https://legal.max.ru/openclient-docs) требуют одобрения заявки, сертификата и App-ID; полные методы и способы авторизации выдаются участникам. Публичный landing перечисляет SDK, шаблон и дизайн-систему, но доступный SDK/технический контракт для нашего приложения не получен.

Существеннее допуска архитектурное ограничение: запросы идут с устройства пользователя непосредственно в MAX; серверы разработчика, шлюзы и передача пользовательских данных на его инфраструктуру запрещены опубликованными условиями. Наш server-side API, журнал сообщений и общий inbox противоречат этому описанию. Вывод — инженерное сопоставление требований, не обещание юридического допуска.

Gate: получить и проверить условия MAX, прямо допускающие запрошенную серверную модель, затем App-ID, технический контракт и доступные функции. Альтернативный продукт — клиент на устройстве пользователя — требует отдельного согласованного изменения требований; молча заменять им SaaS нельзя. Заявки не подавались, методы авторизации не выдумывались.

## MAX Bot API

Официальный [обзор](https://dev.max.ru/docs-api) подтверждает `https://platform-api2.max.ru`, токен в `Authorization`, необходимость корректной цепочки доверия CA и прекращение `GET /chats` с июня 2026. `POST /chats/{chatId}/members` ограничен с 9 сентября и удаляется **30 сентября 2026**. Эти старые методы не включать в новый адаптер. TLS verification не отключать; доверенный CA передавать отдельной конфигурацией после проверки происхождения.

[Отправка](https://dev.max.ru/docs-api/methods/POST/messages) документирует текст до 4000 символов, вложения, reply/forward link и не более **2 сообщений/сек в один диалог/чат/канал**. Общий лимит аккаунта не выводим из этой цифры. [События](https://dev.max.ru/docs-api/objects/Update) включают создание/редактирование/удаление сообщений. Delivered/read в изученном перечне не обнаружены: не синтезировать из успешного HTTP. Документация рекомендует webhook для production вместо ограниченного long polling.

[Чтение сообщений](https://dev.max.ru/docs-api/methods/GET/messages) зависит от доступного чата и прав бота; это не импорт произвольной личной истории. Для onboarding сначала проверяется `/me` и `is_bot`, затем identity связывается с ожидаемым workspace. Создание бота/получение токена — действие владельца, не агентская регистрация.

## WhatsApp: что удалось перепроверить

[Коллекция Meta Cloud API](https://www.postman.com/meta/whatsapp-business-platform/collection/wlk6lh4/whatsapp-cloud-api) описывает официальный бизнес-канал, требующий business assets. Cloud API не является универсальным QR-доступом к личному аккаунту.

Подробные страницы `developers.facebook.com` в этой сессии вернули **429**, ошибку доступа либо страницу **Not Logged In**. Это не доказательство отсутствия функций. Через другие первичные страницы Meta подтверждены:

- [Embedded Signup v4](https://developers.meta.com/resources/videos/unified-onboarding-whatsapp/) — новый единый onboarding; материал Meta от 16.06.2026. Точная дата прекращения v2/v3 из исходного brief **не подтверждена**. Перед интеграцией открыть доступную актуальную спецификацию v4 и не переносить параметры старого flow по догадке.
- [BSUID и usernames](https://developers.meta.com/resources/videos/whatsapp-usernames/) — identity пользователя может не быть номером телефона. Внутренние IDs должны хранить тип и scope; phone и username — необязательные атрибуты, не primary key.
- [Изменение account model](https://developers.meta.com/resources/videos/whatsapp-account-model-evolution/) — разделение identity/phone assets и messaging/billing assets; номер может использоваться несколькими интеграциями. Нельзя переименовывать старые WABA IDs в новые типы по эвристике либо deregister общий номер при удалении нашей интеграции. Rollout для конкретного приложения не проверен.
- [Публичная страница pricing](https://whatsappbusiness.com/products/platform-pricing/) по состоянию на просмотр описывает оплату доставленных сообщений по рынку/категории и service window 24 часа. Заявленное в brief изменение с 01.10.2026 **не удалось подтвердить** подробным rate card. В коде не фиксировать правило вечной бесплатности: eligibility отправки и стоимость — разные решения, pricing хранится с effective date и источником.

Повторная проверка перед live gate обязательна для [coexistence](https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/onboarding-business-app-users/), [groups](https://developers.facebook.com/documentation/business-messaging/whatsapp/groups), [conversation routing](https://developers.facebook.com/documentation/business-messaging/whatsapp/conversation-routing/overview/), [BSUID](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-scoped-user-ids/), [rate cards](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing/), permissions, supported Graph version и account eligibility. Эти URL — очередь проверки, а не утверждение, что недоступная страница была прочитана.

Cloud policy: подтверждённое incoming-событие открывает разрешённое окно; expiry и opt-out проверяются повторно непосредственно перед dispatch. Вне окна требуется явно выбранный доступный одобренный template с языком и параметрами. Автоматическая замена обычного текста на платный template запрещена. Сохранённые ответы операторов — отдельная сущность. Пока policy и текущий контракт не проверены, реальные отправки остаются отключены.

## Зафиксированные upstream версии и лицензии

| Компонент | Наблюдаемая версия 2026-09-29 | Первичный источник | Значение для проекта |
|---|---|---|---|
| whatsapp-web.js | 1.34.7, Node >=18, Puppeteer 24.38.0 | [package](https://raw.githubusercontent.com/wwebjs/whatsapp-web.js/main/package.json), [release](https://github.com/wwebjs/whatsapp-web.js/releases/tag/v1.34.7), npm registry | Apache-2.0; pin точной версии, lock и SBOM при установке |
| Baileys | 7.0.0-rc14, Node >=20; legacy 6.7.24 | [package](https://raw.githubusercontent.com/WhiskeySockets/Baileys/master/package.json), [releases](https://github.com/WhiskeySockets/Baileys/releases) | MIT у верхнего пакета, но зависимость `libsignal` требует отдельного анализа |
| WAHA | release 2026.9.1 от 22.09.2026 | [release](https://github.com/devlikeapro/waha/releases/tag/2026.9.1), GitHub release API | Конкретная edition/image и digest не установлены; это не pin рабочего image |
| WAHA Core | Apache-2.0 в LICENSE, `UNLICENSED` в package.json | [LICENSE](https://raw.githubusercontent.com/devlikeapro/waha/core/LICENSE), [package](https://raw.githubusercontent.com/devlikeapro/waha/core/package.json) | Нельзя переносить вывод о лицензии Core на произвольный Plus image/engine/bundle |
| Playwright Python | 1.63.0 в PyPI | [PyPI](https://pypi.org/project/playwright/), [LICENSE](https://github.com/microsoft/playwright-python/blob/main/LICENSE) | Apache-2.0 у Playwright; Chromium/кодеки/другие зависимости учитываются отдельно |

Метаданные registry проверены read-only HTTPS запросами. Версия на mutable branch — снимок исследования, не воспроизводимый pin. Финальные runtime версии задаёт lock-файл соответствующего приложения; если выбирается отличная версия, matrix и ADR обновляются.

Baileys [release rc11](https://github.com/WhiskeySockets/Baileys/releases/tag/v7.0.0-rc11) прямо сообщает про GPLv3 `libsignal` и работу над заменой. Это причина дополнительного gate для коммерческого распространения bundle; разделение процессов само по себе не доказывает соблюдение лицензии. Условия библиотек также не являются разрешением провайдера на автоматизацию аккаунта. Для выбранного engine обязательны notices, проверка транзитивных лицензий и уязвимостей.

## Граница результата

Исследование подтверждает пригодные направления разработки и конкретные ограничения. Оно не подтверждает ни один реальный аккаунт, media roundtrip, reconnect, производительность на 100/1000 сессий или SLA. Следующий факт, который нужен для продвижения канала из beta, — воспроизводимый протокол `live-smoke.md` на разрешённом аккаунте и получателе.
