# Identity email: durable outbox и отдельный процесс, 11.10.2026

Регистрация, повторная verification, password reset и уведомления безопасности
записывают письмо в PostgreSQL в той же транзакции, что token/identity mutation и
audit. До commit транспорт не вызывается. Ответ `202` означает принятие запроса;
успех внешней доставки из него не следует. Ошибка локального диска после commit
сохраняет intent и не превращает принятую регистрацию или смену MFA в HTTP error.

`identity_email_outbox` добавлен миграцией `0011`. SMTP transport также используется
отдельным tenant-scoped invitation outbox миграции `0012`; порядок и authorisation
приглашений описаны в `invitations.py`/`invitation_mail.py`. Доставку invitation не
выполняет identity worker.

## Граница данных

Token хранится в `identity_tokens` как verifier. Recipient и одноразовый token для
доставки находятся только в Fernet ciphertext outbox; envelope связан с `mail_id`,
`user_id`, purpose, token ID и notification ID. Composite FK исключает подстановку
чужого token/notification, unique constraint допускает один intent на token или
notification. Перенос ciphertext в другую строку отклоняется до вызова транспорта.

Outbox доступен только non-owner `messenger_identity` (SELECT/INSERT/UPDATE).
Runtime role не читает identity outbox; identity role не читает tenant messages и
invitations. Все процессы проверяют свои DB privileges при запуске. Уведомление
безопасности не содержит пароль, OTP, QR, recovery codes или secret нового фактора.
Первичный набор recovery codes по-прежнему доступен только в HTTP response.

После `delivered`, `expired` или `dead_letter` ciphertext удаляется. Для verify/reset
действует время жизни исходного token (30 минут); security notification имеет
семидневное окно доставки. Metadata ошибки/attempts сохраняется; полный retention
и purge metadata относятся к незавершённому production retention этапу F.

## Доставка и восстановление

`IdentityMailDispatcher` берёт одну due строку через `FOR UPDATE SKIP LOCKED`,
commits claim с UUID attempt и lease 120 секунд, затем выполняет транспорт вне DB
транзакции. Перед I/O повторно проверяет claim и актуальность token; superseded,
consumed и expired tokens не отправляются. Сроки due/lease сравниваются с
PostgreSQL `clock_timestamp()`, который также соответствует DB defaults. Это
устраняет пропуск только что созданного письма при разной точности часов Windows.

Finish применяет результат только для текущего непросроченного attempt. Старый
процесс не завершает и не отправляет claim, который уже забрал другой worker.
При crash после claim intent остаётся durable и становится доступен после lease.
Зафиксированный до отправки consume/revoke предотвращает доставку. Изменение
token после последней проверки и начала I/O не отменяет уже начатое письмо;
сам token всё равно проверяется сервером при использовании.

Доставка SMTP имеет семантику **at least once**. Потеря финального ACK после DATA,
crash после принятия SMTP или hard kill процесса оставляют неоднозначный результат.
Повторная попытка использует тот же token и стабильный Message-ID по mail UUID.
SMTP не гарантирует дедупликацию Message-ID: возможны одинаковые письма; token
одноразовый, а security notification не повторяет identity mutation. Это правило
почтовой доставки не разрешает повторять `outcome_unknown` сообщения мессенджера.

Временные отказы используют exponential backoff с jitter и максимум 6 attempts;
постоянный отказ или исчерпанный бюджет переводят intent в `dead_letter`. Для
uncertain SMTP сохраняется фиксированный код `smtp_outcome_uncertain`. Server
reply, recipient, credentials и ciphertext не включаются в журналы или ошибки.
`delivered` означает успешное завершение local transport либо принятие SMTP
сервером; inbox delivery, bounce, complaint, SPF/DKIM/DMARC и репутация отправителя
требуют отдельной внешней настройки и проверки.

Legacy pending `identity_notifications` из `0010` могут быть приняты в outbox
bounded bridge (до 20 за проход). Новые security intents всегда создаются атомарно
с ciphertext. Worker проверяет legacy intents раз в 30 секунд; API local fast path
также может принять собственные ранее pending уведомления.

## Транспорты и бюджеты

`local` разрешён только в `development`/`test`. Запись идёт во временный файл,
flush/fsync, затем атомарный hard link публикует полный JSON. Повторный mail UUID
проверяет тот же ограниченный payload и не создаёт второго файла. Несовпадение
с существующим файлом становится безопасной постоянной ошибкой. Local JSON
содержит `synthetic_delivery: true`; mail directory является секретным локальным
артефактом и не коммитится.

SMTP **выключен по умолчанию**. Поддерживается operator-configured implicit TLS
(обычно порт 465), проверка hostname/certificate обязательна, TLS не ниже 1.2.
Дополнительный CA можно передать оператором; выключить certificate verification
или включить TLS key logging нельзя. STARTTLS не реализован. Адрес сервера и
credentials не принимаются от API requests.

Timeout по умолчанию 20 секунд, допустимый максимум 30 секунд. Один absolute
deadline ограничивает соединения по всем resolved адресам, TLS, команды, DATA и
ожидание ACK. SMTP reply ограничен 32 строками, 2048 байтами на строку и 16 KiB
суммарно; deadline проверяется перед каждым чтением, включая частичную строку.
Медленная выдача continuation lines не перезапускает бюджет. Wire DATA ограничен
64 KiB; encrypted JSON payload ограничен 16 KiB.

Системный DNS resolver Python не отменяем. Его задержка может превысить бюджет;
после возврата resolver просроченный deadline запрещает дальнейший socket I/O.
Это **не** обещание полного wall-clock upper bound 30 секунд с учётом DNS.
Процесс удерживает слот до физического завершения thread: отмена coroutine, смена
worker assignment и повторные cancel не запускают дополнительные SMTP threads.
Hard kill процесса остаётся uncertain и восстанавливается по lease.

Identity worker выполняет одну физическую delivery за раз, DB pool 2 + 0 overflow.
Invitation worker имеет отдельный bounded tenant scheduler. Эти бюджеты относятся
к одному процессу; общее число процессов задаёт оператор.

## Запуск и configuration

Локальная воспроизводимая команда проекта `python scripts/local.py up` запускает
отдельные `identitymail` и `invitationmail` процессы. Launcher принудительно ставит
`local`, SMTP flag `0`, собственный `work/mail`, не наследует SMTP secrets, admin DB
URL и произвольные env vars в mail workers. Identity child получает только identity
DB URL; invitation child получает только tenant runtime DB URL. Python child
использует действительный base interpreter с venv packages в PYTHONPATH; launcher
владеет PID, завершает и reap-ит child. Console запускает Node/Vite напрямую.

Для самостоятельного процесса после настройки его окружения:

```text
python -m messenger_platform_jobs.identity_mail_worker
python -m messenger_platform_jobs.identity_mail_worker --once
python -m messenger_platform_jobs.identity_mail_worker --once --user-id <UUID>
```

`--once` принимает до 20 legacy уведомлений и выполняет один bounded delivery turn.
Optional `--user-id` ограничивает и adoption legacy notices, и delivery одним user;
его разрешено задавать только вместе с `--once`. Это диагностический режим для
fixture-isolated проверок; обычный continuous worker обслуживает общую identity
очередь. Проверка пустой очереди сама по себе не защищает smoke от concurrent
enqueue чужого пользователя, поэтому mail worker smoke передаёт собственный UUID.
Понадобятся `IDENTITY_DATABASE_URL`, `APP_ENCRYPTION_KEY`, `APP_ENV` и transport
configuration. Worker не читает `DATABASE_URL` или `DATABASE_ADMIN_URL`.

Для будущей разрешённой внешней проверки operator задаёт:

| Variable | Назначение |
|---|---|
| `IDENTITY_MAIL_TRANSPORT=smtp` | Выбор transport |
| `ALLOW_SMTP_IDENTITY_EMAIL=1` | Явное включение внешней доставки |
| `IDENTITY_SMTP_HOST`, `IDENTITY_SMTP_PORT` | Operator-owned server; default port 465 |
| `IDENTITY_SMTP_FROM` | Envelope/header sender |
| `IDENTITY_SMTP_USERNAME`, `IDENTITY_SMTP_PASSWORD` | Optional auth; оба либо ни одного; только mail worker |
| `IDENTITY_SMTP_TIMEOUT_SECONDS` | Default 20, максимум 30 |
| `IDENTITY_SMTP_CA_FILE` | Optional дополнительный доверенный CA |

API может принять encrypted intents без SMTP credentials: разрешённый режим и
encryption key нужны enqueue стороне, server/auth settings нужны только отдельному
worker. Неправильная worker configuration останавливает процесс фиксированной
ошибкой и сохраняет очередь. Секреты задаются через deployment secret storage,
не через shell output, request body или git. В рамках этой поставки внешний SMTP
не включался, внешние письма не отправлялись.

## Локальные доказательства

```text
.venv/Scripts/python.exe scripts/local.py test tests/test_identity_email.py tests/test_identity.py tests/test_identity_races.py tests/test_mfa_recovery.py -q
.venv/Scripts/python.exe scripts/local.py test tests/test_local_mail_env.py -q
.venv/Scripts/python.exe -m pytest tests/test_mail_transport.py tests/test_local_mail_env.py -q
```

Real PostgreSQL tests покрывают rollback без mail file, atomic security mutation
и encrypted notification, encrypted context binding, role denial, concurrent claim,
token expiry/consume/supersession между claim и I/O, stale attempt, retry/backoff,
permanent failure/dead-letter, local crash после publish до finish и успешный HTTP
ack при недоступном local transport. Reset race использует enqueue barrier внутри
транзакции; одно valid reset token сохраняется при одновременных requests.
Отдельный scoped-worker regression выполняет настоящий identity role turn на
PostgreSQL: письмо user A доставлено, pending token outbox и legacy notification
user B остаются побайтово равны прежним строкам, чужой notification не принят
в outbox и не опубликован в local mail directory.

Mock tests покрывают verified TLS/default-off, bounded replies/partial-line и
multiline drip, DATA deadline, safe fixed errors, atomic local publish, cancellation
до физического окончания SMTP thread (включая actual TenantScheduler assignment
change), per-role env whitelist и direct Python child interpreter. Эти проверки
не являются доказательством внешней SMTP/mailbox delivery.

Первичные источники проверены 11.10.2026: Python 3.12
[smtplib](https://docs.python.org/3.12/library/smtplib.html),
[asyncio tasks/cancellation](https://docs.python.org/3.12/library/asyncio-task.html),
[RFC 5321](https://www.rfc-editor.org/info/rfc5321/). SMTP acceptance и возможность
повтора при потере окончательного ответа учитываются в выбранной at-least-once
модели; отмена await не рассматривается как остановка физического thread.
