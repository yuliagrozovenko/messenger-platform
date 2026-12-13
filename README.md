# Messenger Platform

[![CI](https://github.com/yuliagrozovenko/messenger-platform/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/yuliagrozovenko/messenger-platform/actions/workflows/ci.yml)

Платформа для командной переписки и интеграций с мессенджерами. Единый REST API,
кабинет оператора и фоновые процессы используют общую модель сообщений,
подключений и рабочих пространств.

> **Версия 0.1.0, API v1.** Локальный стенд с синтетическими сообщениями и платежами.
> Интеграции MAX и WhatsApp находятся на разных этапах проверки.
> Матрица возможностей описывает статус каждого канала и условия live-проверки.

[Быстрый старт](#быстрый-старт) · [Статус и план](docs/project-status.md) ·
[Карта проекта](#карта-проекта) · [Разработка и тесты](CONTRIBUTING.md) ·
[Архитектура](docs/architecture.md) · [Матрица каналов](docs/capability-matrix.md) ·
[OpenAPI](docs/openapi.json) · [Примеры](examples/README.md)

## Быстрый старт

Нужны Windows, PowerShell, Python 3.12 или 3.13, Node.js 24 и npm.
Из корня клонированного репозитория запустите

```powershell
powershell -ExecutionPolicy Bypass -File scripts/dev.ps1
```

Первый запуск устанавливает закреплённые зависимости, подготавливает локальный
PostgreSQL 18.6 и создаёт два демонстрационных рабочих пространства. Локальные
настройки и данные хранятся в `work/`.

1. Откройте [кабинет](http://127.0.0.1:5173) или [Swagger UI](http://127.0.0.1:8000/docs).
2. Выберите **API key** и вставьте локальный ключ из `work/demo-alpha.json`.
3. Отправьте тестовое сообщение по адресу `shared-provider-chat-id`. Симулятор
   возвращает `provider_accepted`. Статусы доставки и прочтения зависят от событий провайдера.

Для проверки обычного входа зарегистрируйте пользователя через кабинет,
подтвердите адрес из локального почтового ящика `work/mail`, настройте MFA
и создайте рабочее пространство с симулятором. В разделе **Управление доступом**
владельцы и администраторы могут управлять аккаунтами и командой в пределах своей роли.
Для демонстрации счёта,
оплаты, возврата и спора запустите стенд с `scripts/dev.ps1 -FakeBilling`.
[Эксплуатация локального стенда](docs/runbook.md)

## Что реализовано

Операторы работают с общей очередью Inbox, назначениями, заметками, SLA и
обновлениями через SSE. Клиенту доступны веб-чат, история обращений и база
знаний. В кабинете есть отчёты, управление доступом, тарифами и счетами.
[Статус по направлениям и оставшиеся проверки](docs/project-status.md)
отделяет локальные результаты от условий коммерческого запуска.

## Как работает отправка

Кабинет или интеграция отправляет команду в FastAPI. API проверяет доступ
к рабочему пространству, возможности аккаунта и ключ идемпотентности.
В одной транзакции PostgreSQL сохраняет сообщение, резерв лимита и задачу outbox.
Фоновый обработчик передаёт команду адаптеру, сохраняет результат и запускает
доставку подписанного webhook. При неоднозначном результате журнал сохраняет
состояние `outcome_unknown` для безопасного разбора. [Архитектура](docs/architecture.md)

## Карта проекта

| Где начать | Что искать |
| --- | --- |
| [FastAPI](apps/api/messenger_platform_api/main.py) | Фабрика приложения и маршруты. Рядом лежат `identity*`, `inbox*`, `billing*`, `media*`, `web_chat*` |
| [PostgreSQL](apps/api/messenger_platform_api/migrate.py) | SQLAlchemy, [ревизии Alembic](apps/api/migrations/versions) и [дополнительная схема Inbox](apps/api/messenger_platform_api/inbox_views_schema.py) |
| [Обработчики](apps/jobs/messenger_platform_jobs) | `__main__.py`, `worker.py`, почта, доставка webhooks и фоновые сверки |
| [Кабинет](apps/console/src) | React, TypeScript, Vite. Вход через `main.tsx`, оболочка `ConsoleShell.tsx`, диалоги `Inbox.tsx` |
| [MAX](apps/connector-max), [WhatsApp](apps/connector-whatsapp) | Адаптеры и лабораторный Node.js engine. [Границы каналов](docs/capability-matrix.md) |
| [Контракты](packages/contracts), [общий код](packages/common) | Pydantic, возможности каналов, симулятор. [Совместимость](docs/api-compatibility.md) |
| [Запуск](scripts), [инфраструктура](infra) | Windows, Compose, [эксплуатация](docs/runbook.md) и [backup](docs/backup-restore.md) |
| [Тесты](tests), [native media](tests_media), [UI](apps/console/tests), [E2E](apps/console/real-tests) | [Выбор проверки, команды CI и порядок review](CONTRIBUTING.md) |
