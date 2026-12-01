# Совместимость контрактов

Этап A/B: публичный API `v1`, internal schema `1.0`; ещё не коммерческий stable release.
Перед коммерческим v1 фиксируется baseline OpenAPI/JSON Schema, по которому работают
contract tests. Добавочные optional поля допустимы; удаление/смена семантики/обязательные
поля требуют новой версии. Consumer обязан игнорировать неизвестные optional поля,
producer валидируется строго. Connector отклоняет неизвестную schema version.

Версия webhook закрепляется за endpoint. План уведомления о несовместимости — 90 дней,
с migration guide и changelog; security/provider emergency описывается отдельно и
не обещает контролируемые нами сроки стороннего API. Политика вступит в силу при запуске.

202 подтверждает постоянную запись сообщения и outbox, не доставку. Provider IDs
непрозрачны и scoped к account, публичные IDs независимы от профилей/секретов.
SSE/replay, полный generated SDK и предыдущая поддерживаемая коммерческая схема пока
не реализованы; ранний экспорт OpenAPI не следует выдавать за них.

Экспорт `docs/openapi.json` отражает default-off public routes, включая cookie-only
financial GET. Checkout/simulate/reconcile/ingress существуют только при явном
development/test fake billing flag и видны в OpenAPI запущенного локального API.
В production их регистрация отсутствует. [Локальный контракт](billing-payments.md).
