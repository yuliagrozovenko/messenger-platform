# Connector contract v1 — 29.09.2026

## Реализованная граница

`messenger_contracts` — чистые модели Pydantic v2, импорт не запускает browser/SDK/network. JSON schemas в `packages/contracts/schemas/v1`. Поля команды: `schema_version=v1`, `command_type=send_text`, `command_id`, `tenant_id`, `account_id`, `connection_generation`, `provider_chat_id`, типизированный `payload`, `expires_at`. UUID платформы отделены от непрозрачных строк provider ID. Числовые chat IDs, нецелая/нулевая generation, неизвестные поля/версии, naive timestamps и неизвестный payload отклоняются. `TextPayload` ограничен 4000 символами как локальный лимит прототипа, а не универсальное обещание provider limits.

`MessageEvent` обязательно несёт tenant/account/generation, command/event IDs, timestamp и `synthetic`. Payload события статуса не содержит QR, токен, текст сообщения, телефон или provider exception. Статусы: accepted, queued, sending, provider_accepted, delivered, read, failed, canceled, outcome_unknown, expired. Наличие статуса в schema не означает, что конкретный connector умеет его достоверно выдавать.

Worker обязан получать trusted account generation из durable lease, сравнивать перед внешним действием и перед фиксацией результата. Сам контракт не является lease и не останавливает процесс на другом узле. При неизвестном исходе запрещён слепой повтор; требуется reconciliation. Reconnect не должен сбрасывать долговременный dedup. API acceptance и provider acceptance — разные события.

## Simulator

```python
from messenger_contracts.simulator import DeterministicSimulator

event = DeterministicSimulator().execute(
    command, active_generation=trusted_generation, now=utc_now,
)
```

При одинаковых входных данных результат детерминирован. Scope synthetic IDs включает tenant/account/command. Просроченная команда даёт `expired`, устаревшая generation — `StaleGeneration`, accepted outcome — только synthetic `provider_accepted`. Отдельные test-only outcomes моделируют `outcome_unknown` и `failed`; delivered/read не выдумываются. Параметр outcome не предоставляется клиенту публичного API. Simulator не имеет сети, не хранит журнал/dedup и не является доказательством совместимости с живыми аккаунтами.

## Runtime capabilities

`capabilities_for(connector_type)` возвращает version, availability, synthetic и признаки с уровнями supported/partial/unsupported/unverified и evidence. Это возможности нашего кода, отдельно от возможностей опубликованного provider API в capability matrix. Реальная отправка во всех адаптерах пока disabled/unverified; simulator явно маркирован. MAX Open Client disabled: опубликованные условия запрещают серверный SaaS proxy сценарий. Изменение требует отдельного подтверждения применимости, не только выдачи SDK.

Самостоятельные процессы `messenger_connector_max.app:app` и `messenger_connector_whatsapp.app:app` предоставляют `/health/live`, `/health/ready`, `/v1/capabilities/{connector_type}`. Ready означает готовность служебного процесса; ответ явно содержит `messaging=disabled` и `qr=disabled`, а не успешный login. В этих Python сервисах нет незащищённых routes для токенов, QR или отправки.

## MAX official identity prototype

`MaxBotIdentityClient.verify_identity(SecretStr(...))` выполняет только `GET https://platform-api2.max.ru/me`, передаёт токен в Authorization, не в URL. TLS verification обязательна; редиректы и ambient proxy отключены. Для требуемого дополнительного CA оператор явно передаёт `ca_bundle`; insecure fallback отсутствует. Ответ проверяется на `is_bot=true` и корректный int64 `user_id`, который переводится в opaque string без потери точности. Все ошибки фиксированы и не содержат provider body/токен.

Это проверка bot identity, не доступ к обычному MAX аккаунту и не активация connection. Перед последующей активацией API обязан проверить владение identity и конфликт tenant ownership. Live вызовов не выполняли: протестирован HTTP MockTransport. Официальные источники: [GET /me](https://dev.max.ru/docs-api/methods/GET/me), [обзор API](https://dev.max.ru/docs-api). Проверено 29.09.2026.

## QR lifecycle prototype

`AuthAttemptRegistry` — локальная in-memory модель, не production-хранилище. Attempt scoped к authenticated user + tenant + account + generation. TTL 120 секунд, максимум 300. Перед созданием/чтением/cancel/publish/reveal обязательна connect permission. Контекст должен приходить из проверенной membership, не JSON клиента. Новая попытка аннулирует предыдущую. Истечение срока и cancel стирают QR из доступного состояния; более старая generation не может заменить новую.

Модуль не генерирует QR, не принимает OTP/2FA и не имеет операции «успешный login». Artifact может дать только адаптер после ответа провайдера. Представление attempt не сериализует секрет. Возврат QR допускается только защищённому UI с no-store, без CDN/logs/webhooks. Для API/нескольких workers эту модель необходимо перенести в защищённое durable storage и реальные leases.

## Отдельный WhatsApp onboarding lab

`apps/connector-whatsapp/engine` использует pinned whatsapp-web.js 1.34.7 и qrcode 1.5.4; npm lock фиксирует Puppeteer и транзитивные зависимости. SDK выбран как самостоятельный browser runtime, Python API не импортирует его. [SDK Client](https://docs.wwebjs.dev/Client.html), [ClientInfo](https://docs.wwebjs.dev/ClientInfo.html) проверены 29.09.2026. Это неофициальный engine и не подтверждение допуска коммерческого SaaS.

Локальная страница слушает только `127.0.0.1:8814`. При запуске генерируется секрет в `engine/work/connect-token-<uuid>.txt`; выводится только путь. Пользователь вводит ключ в password-поле, JS хранит его только в оперативной памяти и использует Authorization. Host/Origin/Sec-Fetch-Site checks блокируют внешние страницы; no-store, CSP и запрет framing действуют для всех ответов. Сервер startup не запускает Chromium и не обращается к WhatsApp. Явная кнопка с подтверждением владения тестовым аккаунтом начинает провайдерский flow.

На процесс выделяется один случайный lab tenant/account/user scope; запрос не может подменить scope, browser path или команду. Это изолированная проверка, не подключение к workspace публичного API. Attempt имеет random UUID, generation, TTL 120 секунд. QR кодируется только из реального SDK `qr` event; refreshed QR заменяет предыдущий. `authenticated` не даёт успеха: нужны `ready`, `getState()=CONNECTED` и непустой opaque `info.wid._serialized`. Результат называется `identity_verified`; отправка всё равно отключена. QR, identity и SDK ошибки не выводятся в логи.

NoAuth и отключённый web cache не сохраняют долгосрочную session. Во время работы Chromium имеет временный профиль на диске: разрешённый live smoke проводится на защищённой локальной машине/диске, с отдельным процессом. TTL/cancel закрывают клиент. Если остановка не подтверждена, fence сохраняется и новый runtime запрещён. Это не распределённые leases и не production encryption/session storage. После smoke владелец вручную проверяет и при необходимости удаляет тестовую привязку в Linked Devices; закрытие browser не объявляется provider logout.

Подготовка без Chromium и provider access:

```powershell
cd apps/connector-whatsapp/engine
$env:PUPPETEER_SKIP_DOWNLOAD='true'
npm.cmd ci --ignore-scripts --no-audit --no-fund
npm.cmd test
```

`npm audit --omit=dev` выявил 5 high по цепочке Puppeteer/browser installer/extract-zip; это gate перед production, см. [отчёт](whatsapp-engine-audit.md). npm install scripts выключены также в локальном `.npmrc`. Небезопасный browser installer не используется, автоматическая загрузка Chromium не включена. На установленной ветке нет patch fix; непроверенное major обновление не выдаётся за исправленную совместимость.

Только после разрешённого тестового аккаунта и согласованного live smoke: оператор явно задаёт `WA_BROWSER_EXECUTABLE` полным путём к отдельно установленному актуальному Chrome, затем выполняет `npm.cmd start`, открывает локальную страницу, вводит ключ из указанного файла и подтверждает начало подключения. Без этой переменной начало flow вернёт `engine_unavailable`, без browser download. Совместимость выбранного browser должна быть проверена в smoke. Сам prototype не отправляет сообщения; проверка send/receive потребует следующего этапа и явно согласованного получателя. Никаких реальных аккаунтов, QR или external sends в разработке не использовано.

## Совместимость и проверки

Internal v1 команды валидируются строго. Новый неизвестный тип/поле/версия не исполняется старым worker. Расширение требует согласованного обновления producer/consumer и contract tests; публичная API compatibility policy описывается отдельно. JSON schema regeneration: `python -m messenger_contracts.schema` при настроенном PYTHONPATH.

Python tests: `tests/test_contracts.py`, `tests/test_onboarding.py`. Node tests запускаются без SDK/network/browser и проверяют consent, ownership boundary, generation/TTL/cancel, отсутствие fake success, stale event fencing, failed destroy, auth/origin/Host/no-store и запрет отправки. Эти mock checks не заменяют live compatibility/security review перед пилотом.

На 29.09.2026: 38 Python tests и 9 Node tests прошли; ruff passed. Отдельный импорт установленного SDK и создание Client(NoAuth) подтверждены, `browserStarted=false`. Дополнительный background startup smoke не выполнен: автоматическая проверка отклонила Start-Process/Stop-Process, сообщив только `blocked by policy`; вместо этого HTTP boundary проверен Node integration tests без запуска провайдера. Live QR/identity/send/receive не проверены.
