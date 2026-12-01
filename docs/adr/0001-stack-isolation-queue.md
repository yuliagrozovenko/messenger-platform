# ADR 0001: региональный modular monolith и отдельные connectors

Статус: принято для локального этапа A/B, 2026-09-29.

Python 3.12, asyncio, FastAPI, Pydantic, SQLAlchemy, Alembic; PostgreSQL —
единственный источник истины для сообщений, событий, reservations и outbox.
Redis разрешён для presence/лимитов/wake-up, но пока не требуется симулятору.
Media будут храниться в private S3-compatible storage на этапе C/D.
React + TypeScript console независимо собирается и использует публичный /v1.

API, jobs, MAX и WhatsApp — отдельные процессы и команды запуска.
На первом этапе они разделяют схемы Python, но не глобальный singleton runtime.
Контракт не содержит DOM selectors, browser path, phone-as-ID или provider token.
Browser зависимости доступны только WhatsApp/MAX connector images, API их не импортирует.
Контейнер/процесс и профиль на один реальный аккаунт. Прототип не является доказательством
production sandboxing; runtime controller, encrypted snapshots, egress fencing ещё требуются.

PostgreSQL transactional outbox устраняет разрыв commit/publish. Jobs выбирают
записи с row locks, TTL и scoped контекстом; неожиданный результат внешнего действия
становится outcome_unknown. Lease/generation сами не останавливают удалённый браузер:
failover без доказанной остановки владельца запрещён. Exactly-once не обещается.

Runtime role не владеет таблицами и не имеет BYPASSRLS. SET LOCAL context живёт только
в транзакции. Tenant scoped composite FK защищают от смешивания workspace/account.
Миграции и bootstrap используют отдельный административный доступ локальной среды.
Регион — свой DB/storage/keys/workers; автоматической cross-region репликации нет.

Не добавляем Kubernetes/Kafka: начальная цель 100 аккаунтов не доказывает нужду в них.
Путь к 1000 — измеренные ресурсы connector, partitioning runtime по account,
горизонтальные jobs и bounded concurrency. Числа capacity пока не измерены.

Официальные страницы версий проверены: [FastAPI](https://fastapi.tiangolo.com/release-notes/),
[SQLAlchemy](https://www.sqlalchemy.org/download.html), [React](https://react.dev/versions),
[Vite](https://vite.dev/releases), [PostgreSQL Windows](https://www.postgresql.org/download/windows/).
Точные Python зависимости и hashes — `uv.lock`, frontend — `apps/console/package-lock.json`.
Python 3.12 выбран из доступного runtime 3.12.14, не объявляется новейшим Python.
Node 24.19.0 доступен локально. Browser packages закрепляются отдельно.

Локальная Windows среда не содержит Docker/WSL/PostgreSQL. Для настоящих интеграционных
тестов допускается portable PostgreSQL из EDB, связанного официальной страницей PostgreSQL,
в игнорируемом `work/`, bound 127.0.0.1, без установки Windows service.
