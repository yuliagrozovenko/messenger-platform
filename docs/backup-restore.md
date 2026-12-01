# Проверка локального backup/restore

## Схема 0031

Режим `--scanner-0031` выполняет отдельный локальный прогон. Нужны PostgreSQL
18.6, два кластера с одинаковыми encoding и locale, выделенное окно без записи
в исходную базу и пустой целевой кластер. Исходная база содержит `0031` с ролью
`messenger_media_scanner NOLOGIN`. Обычные команды миграции используют `0030`.
Путь явной установки описан в [документации сканера](media-schema-comparison.md).

Перед запуском передайте через защищённую среду процесса три переменные.

| Переменная | Значение |
| --- | --- |
| `SCANNER_BACKUP_SOURCE_ADMIN_URL` | URL asyncpg для `postgres` на `127.0.0.1` и исходной базы проекта |
| `SCANNER_BACKUP_RESTORE_ADMIN_URL` | URL asyncpg для `postgres` на другом локальном порту и служебной базы `postgres` |
| `SCANNER_BACKUP_KEY_FILE` | Закрытый локальный файл с ключом Fernet |

```powershell
.venv/Scripts/python.exe scripts/backup_restore_check.py --scanner-0031
```

Флаги `--pg-bin` и `--artifacts` задают каталог утилит PostgreSQL и каталог
результатов. Используйте `--source-profile restored` для источника,
созданного предыдущим восстановлением. Команда сохраняет и перечитывает
зашифрованный архив, сравнивает хеши всех таблиц, проверяет 40 групп каталога
сканера и каталоги платежей, финансов, Inbox и realtime. По завершении она
повторно проверяет источник и удаляет созданные в целевом кластере базу и роли.
Если проверка останавливается после создания целевой базы, её маркер и OID
сохраняются в файлах `*.target*.json` для разбора.

Локальный прогон от 1 декабря 2026 года восстановил 103 таблицы и 93 строки,
включая по две попытки и структурных результата, один результат AV и одну
проекцию. Историческая привязка домена сохранилась, поэтому после восстановления
состояние сканера оставалось закрытым. Дальнейший запуск требует отдельного
восстановления рабочего домена.

## Схемы 0028–0030

```powershell
.venv/Scripts/python.exe scripts/backup_restore_check.py
```

Команда принимает только созданную этим проектом development DB `messenger_platform`
на `127.0.0.1:55432`. Она сохраняет консистентный pg_dump custom archive через экспортированный
PostgreSQL snapshot, шифрует dump и manifest Fernet и проверяет восстановление именно
сохранённого зашифрованного артефакта.

Восстановление идёт в новую случайно названную `mp_restore_<uuid>` базу. Существующие базы
не перезаписываются. Проверяются все таблицы, количества строк и SHA-256 последовательности
канонических JSONB строк каждой таблицы, revision миграций,
FORCE RLS через настоящую runtime role без superuser/BYPASSRLS, отсутствие межклиентского чтения
и очистка transaction-local context. Затем повторно запускаются forward migrations.
Временная база удаляется только после проверки маркера, созданного этой же командой.
Исходная база не изменяется. Raw pg_dump/pg_restore stderr не выводится, чтобы исключить SQL/PII.

Последний результат18.10.2026: backup `5f7ed61c33924cd78196e682335f1ced`, revision0028,
**83таблицы/7433строки/70FORCE RLS**. Все hashes, encrypted snapshot roundtrip,
ownership/ACLs и migration replay прошли. Все четыре новые authority tables непустые:
shadow31/births1/paid receipts2/first-terminal transition1. Проверены точные12function
definitions/interfaces,29triggers,63non-trigger constraints (включая PG18NOT NULL),
runtime denial, source/cache/shadow, canonical bytes и cleanup binding. Два вызова
неизменённого physical purge освободили тело ровно один раз в rollback probe.
Все прежние financial/private/realtime guards и метры сохранены. Source row hashes
не изменились, marked restore DB удалена. Это synthetic local recovery, не offsite/
production recovery или восстановление media blobs: media fields пока равны нулю.
Начиная с0028 dump/restore сохраняет владельцев функций: роли уже должны существовать
в том же кластере. Удалять ownership через `--no-owner` нельзя.

Исторический результат11.10.2026: backup `e0f312b560f542eb80cc6c7d73d6d87c`, revision0020,
57 таблиц,1769 строк,44 FORCE RLS. Snapshot-consistent encrypted roundtrip,
canonical hashes всех таблиц и migration replay прошли. Непустые8 payment tables:
invoices/attempts/facts/mappings/objects/events/raw по4, merchant1. Четыре настоящие
restricted роли, tenant/merchant context reset, scoped deferred current-intent FK,
точные grants, definitions и rollback mutation probes семи guards проверены.
Inbox3contacts/35conversations/14changes; foundation billing26subscriptions/
28periods/33account allocations/32seat allocations/36changes. Исходная база
не изменялась, marked temporary restore DB удалена. Все данные synthetic.

Исторический результат 11.10.2026: backup `b922dabd6efd4815943d32d291eabb58`, revision0019,
49 таблиц,1284 строки, table row hashes и encrypted roundtrip,
36 таблиц с FORCE RLS, runtime/identity role checks и migration replay прошли.
Проверены email role boundaries: runtime не читает identity outbox/credentials/sessions/tokens,
identity не читает tenant invitations. Все три DB URLs проверяются на этот же loopback
кластер до подключения. Проверены также8 MAX tables: identity role не имеет SELECT,
runtime без tenant context не видит строк. MAX tables в этом dev snapshot пусты;
nonempty encrypted token/raw сохранение и contextual integrity проверяются отдельными PG tests.
Непустой Inbox snapshot содержит2 contacts,28 conversations и10 conversation_changes;
строки и связи сохранены по каноническим row hashes. Identity role не имеет SELECT
на эти три таблицы, runtime без tenant context не видит строк; runtime имеет INSERT,
но не UPDATE/DELETE на append-only conversation_changes. Эти границы проверены
после восстановления настоящими DB-ролями.
Billing snapshot содержит20 subscriptions,20 periods,26 account allocations,
24 seat allocations и12 append-only changes. Все строки сохранены по hashes;
identity role не читает эти пять таблиц, runtime без tenant context не видит строк.
Global plan/price catalog доступен runtime только на SELECT; journal разрешает
INSERT, запрещает UPDATE/DELETE. Immutable catalog/journal/usage-period triggers
включены после восстановления. Это synthetic учёт, не подтверждение оплаты.
Временная база удалена. Это synthetic development dataset,
не измерение production RTO/RPO, не проверка большого media storage или аппаратной потери данных.

Артефакты: `work/backups/*.fernet`, отдельный local key `work/backups/local-backup.key`,
отчёт без секретов `work/backup-restore-report.json`. Всё исключено из Git и наследует ACL `work/`.
Оригинальный APP_ENCRYPTION_KEY также нужен для восстановления зашифрованных MFA/webhook secrets.
В production backup key должен храниться отдельно от архива и application encryption key;
нужны off-site хранение в разрешённом регионе, KMS, rotation/retention и регулярные restore drills.
Текущая команда намеренно не применима к production.
Запуск с `python -O`/отключёнными assert запрещён до подключения к базе; отрицательная CLI-проверка пройдена.

В0020 rehearsal дополнительно требует непустых8 synthetic payment таблиц: сначала
создать и явно подтвердить локальный checkout с `up --fake-billing`. Проверяются
encrypted raw/provider/financial row hashes, FORCE RLS, точные grants четырёх ролей,
tenant/merchant context reset, scoped deferred current-intent FK и определения
семи immutable guards; каждый guard проверяется mutation с rollback в новой restore DB.
Роли и их пароли уже должны существовать в том же кластере: pg_dump не резервирует
cluster credentials. Ограничения offsite/rekey/profile/media восстановления остаются.
