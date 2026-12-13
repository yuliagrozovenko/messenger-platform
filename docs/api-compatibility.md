# Совместимость контрактов

Публичный API `v1` и внутренняя схема `1.0` используются на локальном этапе разработки.
Перед коммерческим v1 фиксируется baseline OpenAPI/JSON Schema, по которому работают
contract tests. Добавочные optional поля допустимы; удаление/смена семантики/обязательные
поля требуют новой версии. Consumer обязан игнорировать неизвестные optional поля,
producer валидируется строго. Connector отклоняет неизвестную schema version.

Версия webhook закрепляется за endpoint. План уведомления о несовместимости — 90 дней,
с migration guide и changelog; security/provider emergency описывается отдельно и
не обещает контролируемые нами сроки стороннего API. Политика вступит в силу при запуске.

202 подтверждает постоянную запись сообщения и outbox, не доставку. Provider IDs
непрозрачны и scoped к account, публичные IDs независимы от профилей/секретов.
Для кабинета реализован [поток Inbox SSE](inbox-realtime.md) с восстановлением
по курсору. Для вебхуков действует [отдельный порядок повторной доставки](webhook-management.md).
Общего публичного потока для интеграций, полного SDK и предыдущей поддерживаемой
коммерческой схемы пока нет.

Экспорт `docs/openapi.json` отражает default-off public routes, включая cookie-only
financial GET. Checkout/simulate/reconcile/ingress существуют только при явном
development/test fake billing flag и видны в OpenAPI запущенного локального API.
В production их регистрация отсутствует. [Локальный контракт](billing-payments.md).
