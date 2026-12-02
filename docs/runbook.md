# Локальная эксплуатация

`scripts/dev.ps1` — воспроизводимый Windows bootstrap/run; `scripts/local.py up` — повторный
запуск. Порты127.0.0.1:55432 (DB),8000 (API),5173 (console), отдельно8814 (optional WA lab).
Скрипт не читает старые проекты и не подключается к VPS.

Для payment стенда явно запустить `local.py up --fake-billing` или `dev.ps1 -FakeBilling`;
обычный запуск оставляет effects выключенными. Реальных платежей нет.

`work/dev-env.json` содержит разные migration/runtime/identity/fake-provider/ingress
пароли и dev encryption key.
Runtime процессы не получают DATABASE_ADMIN_URL. ACL work ограничены текущим Windows user и SYSTEM.
Ключи не коммитить, не копировать в тикеты/логи, не отдавать интерфейсу. Demo API key имеет30дней expiry.
При истечении создать отдельный bootstrap output: `local.py exec -m messenger_platform_api.bootstrap
--output work/new-demo.json`, затем добавить tenant к назначению worker. Пользователи управляют
ключами через кабинет; автоматически созданные workspaces получают durable worker assignment.

После Ctrl+C проверить завершение приложения; `local.py pg-stop` останавливает только локальный
pgdata. Не останавливать неизвестные процессы по номеру порта. Dev runner не является production supervisor.
`/health/live` — процесс; `/health/ready` — DB/runtime role. Они не утверждают доступность MAX/WhatsApp.

## Миграции/backup

Миграции: `.venv/Scripts/python.exe scripts/local.py migrate`. Локальный encrypted backup и
проверенное восстановление в отдельную временную DB:
`.venv/Scripts/python.exe scripts/backup_restore_check.py`. См. [условия и результат](backup-restore.md).
Production backup/off-site KMS/media/profile recovery остаются отдельными непроверенными задачами.
Не выполнять destructive Alembic downgrade.
Проверка расхождений схемы в режиме только для чтения доступна командой
`.venv/Scripts/python.exe scripts/local.py exec -m messenger_platform_api.migrate --check`.
Поддержаны базы с единственной ревизией `0030` или `0031`. При совпадении выводится
`No new upgrade operations detected`. Расхождение даёт ненулевой код выхода и
счётчик. Подробнее о покрытии в [описании сравнения](media-schema-comparison.md).
Миграция0019 требует остановить локальные writers: backfill сохраняет lifetime
usage в конечном legacy_synthetic периоде и инициализирует allocations. Не
пересоздавать dev database и не применять новые trial caps к прежним данным.
Миграция0008 не восстанавливает исходный CSRF старых сессий из hash: такой пользователь
получает явное требование повторного входа. Новые сессии поддерживают reload без ротации cookie.
Для HTTPS webhook см. [verification runbook](webhook-verification.md); включение flag
требуется отдельно в API и jobs, pending endpoint не получает клиентские сообщения.
Производственный rollout требует expand/contract, backup verification и rollback image/schema compatibility.

## Docker Compose (ещё не проверен)

Конфигурация требует POSTGRES_PASSWORD, RUNTIME_PASSWORD, IDENTITY_PASSWORD, APP_ENCRYPTION_KEY во внешнем ignored
env-file. `docker compose --env-file <file> -f infra/compose.yaml up --build` поднимает DB/migrate/API/console.
DB не публикуется на host. Initial role script создаёт non-owner runtime; APP_ENV=development.
Jobs profile `worker` запускается только после explicit bootstrap и WORKER_TENANT_IDS.
Containers read-only/cap_drop/no-new-privileges где применимо, application uid10001.
Нужны проверка image tags/digests, сборка и полный docker smoke в среде с Docker; здесь его нет.

### Дополнительное хранилище Inbox

Обычный запуск модуля `messenger_platform_api.migrate` без флагов
устанавливает хранилище после основной миграции. Для существующей базы с
ревизией `0030` или `0031` доступна отдельная команда с тем же административным
подключением.

```bash
python -m messenger_platform_api.migrate --inbox-views
```

Команда повторяема. Она поддерживает схему PostgreSQL `messenger_inbox_views`
с сохранёнными представлениями, избранным, профилями контактов, связями
чатов с контактами, объединениями, передачами между аккаунтами, приоритетами,
сроками отложенных диалогов, командами, настройками автоназначения,
рабочими календарями, сроками SLA первого ответа, эскалациями,
правилами маршрутизации, автоответами, сессиями веб-чата и статьями базы знаний. Текущая ревизия Alembic
сохраняется. При выборочном дампе добавьте эту схему.
Полный `pg_dump` включает её вместе с основной базой.

### Страница веб-чата

Страница `/chat/...` обслуживается тем же хостом, что и кабинет. Прокси
передаёт запросы `/v1/web-chat/...` в API. Настройте `PUBLIC_ORIGIN`
под точный origin страницы, включая схему и порт, и запустите jobs для
пространства. В эксплуатации браузер посетителя использует HTTPS.

Страница `/help/...` использует ту же публикацию. Прокси передаёт запросы
`/v1/public-help/...` в API. До публикации веб-чата менеджер может готовить
статьи в Inbox. Отзыв ссылки закрывает чат и базу знаний. При повторной
публикации новый адрес открывает ранее опубликованные статьи. Черновики
доступны менеджерам выбранного аккаунта. Максимум 100 статей на аккаунт,
до 12 000 символов в статье.

### Отчёты Inbox

`GET /v1/inbox-report` и `GET /v1/inbox-report.csv` используют сессию
владельца с MFA, администратора или руководителя. Отчёт включает аккаунты,
доступные участнику, кроме удалённых и удаляемых. Фильтры `account_id`,
`days` (7 или 30) и `sample` (`live` или `synthetic`) одинаковы для
кабинета и CSV.

Текущая нагрузка считается по открытым диалогам с живой активностью
или действующей передачей. Действующие отложения входят в число
открытых. Назначение, ожидание ответа и просрочка считаются для
очереди без отложенных диалогов. Период активности отмеряется назад
от времени снимка. Входящие считаются по времени приёма, ответы
операторов по подтверждению канала, решения по переходам из
`open` в `resolved` в журнале. Доля первых ответов в срок использует
все целевые сроки SLA, наступившие за период.

Кабинет и CSV показывают до 50 строк по очередям и 50 строк по агентам. Итоговые показатели
учитывают всю выбранную область. Для неотложенных диалогов агенты
показываются по текущему назначению, для активности по автору события.
CSV формирует новый снимок с теми же фильтрами и включает его время.
При превышении времени выполнения запроса API возвращает
`inbox_report_timed_out`. Выберите отдельный аккаунт или более короткий
период.
