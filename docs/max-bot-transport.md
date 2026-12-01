# MAX Bot: текстовый transport и normalizer — 2026-10-11

Это foundations этапа C: собственный typed HTTP transport и чистый normalizer,
проверенные на локальных синтетических fixtures. Они не подключены к публичному API,
jobs или работающему connection. Capability остаётся `prototype`; live account,
реальные сообщения, durable onboarding, provider webhook и MAX delivery/read не проверены.
Данный результат не завершает канал или этап C.

## Источники и происхождение

Первичные документы MAX повторно проверены 2026-10-11:

- [POST /messages](https://dev.max.ru/docs-api/methods/POST/messages): отдельные
  `user_id` для личного адресата и `chat_id` для чата/канала; Authorization содержит
  сам токен, без Bearer и query token. Ответ 200 содержит message. Текст до 4000
  символов; опубликованный лимит — два сообщения в секунду на диалог/чат/канал.
  Для plain text transport явно передаёт `disable_link_preview=true`, чтобы URL
  не добавлял автоматически media preview. Текущая страница метода указывает true;
  английское описание этого флага в pinned schema содержит обратную формулировку.
  Выбрана текущая документация метода; реальное поведение флага ещё требует live-проверки.
- [Обзор API](https://dev.max.ru/docs-api): 400 — недействительный запрос,
  401 — ошибка аутентификации, 429 — превышение числа запросов; 403 описан для
  POST /messages в официальной schema как отсутствие доступа/запрет.
- [Message](https://dev.max.ru/docs-api/objects/Message): timestamp в миллисекундах;
  sender может отсутствовать для канала; пересланный message может иметь null body.
- [POST /subscriptions](https://dev.max.ru/docs-api/methods/POST/subscriptions):
  HTTPS 443 и доверенный TLS; заголовок `X-Max-Bot-Api-Secret` передаёт общий secret,
  это не HMAC. Требуется HTTP 200 за 30 секунд; после длительных ошибок возможна
  автоматическая отписка. HTTP 200 при создании подписки ещё требует `success=true`.
- [Официальная OpenAPI](https://github.com/max-messenger/api-schema/blob/1a4a502fab096aa3a15d83d7ea95667ffb44d2ac/schema.yaml),
  commit `1a4a502fab096aa3a15d83d7ea95667ffb44d2ac` от 2026-09-18, version 0.0.33:
  int64 user/chat IDs; `message_created` содержит timestamp и message, без event_id;
  body содержит mid и seq. Recipient.chat_id nullable. Внутри info.license указана
  Apache 2.0; отдельного LICENSE в корне при проверке не найдено. Код написан здесь
  вручную по HTTP контракту: schema не vendored и generated client не копировался.
  GitHub API подтвердил тот же текущий main commit при повторной проверке;
  schema 126817 bytes, SHA-256 `7e2fd072a67c6f830a02a55671eec88526f6a958b0c71ea4be96acecc3dd700b`.

## Что реализовано

`apps/connector-max/src/messenger_connector_max/text_transport.py`:

- `UserDestination(user_id: str)` и `ChatDestination(chat_id: str)` исключают
  неявное превращение user ID в chat ID. Внутренний существующий
  `SendTextCommand.provider_chat_id` не используется как user ID.
- IDs принимаются как канонические десятичные строки в диапазоне signed int64.
  JSON IDs проверяются как точные int, без bool/float/string coercion. Преобразования
  через JS Number нет; отрицательные chat IDs и значения за 2^53 сохраняются.
  Verified bot ID дополнительно должен быть положительным, как в существующем
  GET /me handshake; это не замена проверки происхождения identity.
- Отправляется один POST с plain text. TLS всегда проверяется; оператор может
  добавить явный CA bundle. Origin фиксирован; trust_env и redirects отключены;
  токен — SecretStr, не попадает в URL, исключение или результат.
- HTTP timeout 15 с и общий async deadline 20 с. Body ограничен 128 KiB при чтении
  chunk 4096. Запрашивается identity encoding; compressed responses отвергаются.
  Невалидный UTF-8/JSON, повторные JSON keys, чрезмерный integer, overflow exponent,
  lone surrogate в любом string/key, более 64 уровней containers и непригодный
  timestamp не проходят. Проверка неизвестных extension fields не меняет их
  семантику; корректные extensions допускаются. Эти пределы — локальная политика адаптера.
- 200 признаётся `provider_accepted` только после проверки message ID, sequence,
  timestamp, текста, identity отправившего бота и точного адресата. Для channel
  допустим отсутствующий sender. `provider_chat_id` может остаться None для dialog;
  ID пользователя не подставляется вместо отсутствующего chat ID.
  Recipient.post_id не принимается: отдельный comment context здесь не поддержан.
- Документированные HTTP 400/401/403/429 возвращают `failed` с фиксированным кодом
  отказа. 429 может содержать bounded numeric Retry-After; HTTP-date не угадывается.
  Любой retry остаётся отдельным решением будущего scheduler после повторной
  авторизации/TTL/лимитов. Этот transport повторов не делает.
- Для non-200 body не читается и не декодируется: HTTP status достаточен для
  описанной классификации, а посторонний body не должен менять её. Cleanup error
  не стирает уже доказанный HTTP отказ или полностью проверенный 200 receipt.
  Ошибка при чтении 200 до завершения проверки остаётся unknown.
- 5xx, redirect, неожиданный статус, timeout, protocol/stream error, потерянный или
  несогласованный ответ 200 дают `outcome_unknown`. Ошибка транспорта до отправки
  также консервативно unknown: доказательства отсутствия внешнего эффекта нет.
  Async task cancellation передаётся владельцу выполнения; тот обязан сохранить
  unknown после возможного dispatch. Нельзя превращать этот случай в новую попытку.

`apps/connector-max/src/messenger_connector_max/bot_api.py`:

- Существующий read-only GET /me теперь использует тот же bounded reader/parser
  из `provider_payload.py`, что и text transport: 128 KiB, chunks 4096, identity
  encoding, strict UTF-8/JSON/int64 и максимум 64 container levels. Parser не
  продублирован; прежние imports parse_payload/MaxContractError сохранены.
- Для запроса и cleanup действует общий async deadline 20 с при HTTP timeout 15 с.
  Redirects и ambient proxies отключены, origin фиксирован, Authorization содержит
  raw SecretStr token с bounded ASCII format. Error body не читается.
- Только literal is_bot=true и точный положительный int64 user_id дают identity;
  bool/float/string coercion нет. Полностью проверенная identity сохраняется при
  последующей ошибке/timeout client cleanup. Ошибка stream до проверки не даёт
  identity; cancellation передаётся caller и не объявляет подключение.
- TLS context требует сертификат и hostname; явный operator CA добавляет доверие
  без insecure fallback. Проверки CA используют локальный synthetic certificate.
  Это hardening prototype handshake, без live GET /me, durable ownership или
  перехода connection в connected/receive-ready.

`apps/connector-max/src/messenger_connector_max/incoming.py`:

- `normalize_message_created` принимает bytes и ранее проверенный ProviderIdentity.
  **Он не проверяет webhook secret и не доказывает tenant/происхождение bytes.**
  ProviderIdentity — объект данных, его наличие не заменяет защищённый onboarding.
- Для личного входящего recipient.user_id должен совпасть с verified bot ID,
  sender должен быть другим пользователем с is_bot=false; reply destination — sender
  user ID. Для group chat нужен chat ID, но принадлежность боту доказывает будущий
  аутентифицированный route, а не сам payload. Channel incoming не поддержан.
- Только непустой text без вложений/forward/reply. Неподдержанный контент/событие,
  self echo и неоднозначная identity дают фиксированную ошибку; ничего молча не
  превращается в incoming text. Форматирование текста не проецируется.
  Recipient.post_id отвергается и здесь, чтобы comment не терял отдельный контекст.
- Stable provider_event_id — версионированный hash `[verified bot ID, type, mid]`.
  Семантический content_hash отдельно включает chat/sender/text/seq/timestamps.
  Один event ID с другим hash требует quarantine. JSON layout и user_locale не
  меняют семантику. Provider seq сохраняется строкой, но не объявляется глобальным
  event sequence. Сообщение не показывается в dataclass repr.

## Точные integration gaps следующего среза

1. Durable connection/provider identity mapping, уникальное владение bot identity,
   зашифрованный токен с key_id и rotation, scoped разрешения и lifecycle generation.
   Identity GET /me не должна автоматически означать connected/receive-ready.
2. Публичный Destination и DB messages.chat_id сейчас знают только chat. Нужен
   совместимый explicit destination kind и отдельный nullable observed chat mapping;
   надо включить kind в idempotency hash и ответ API. Normalizer с None chat ID нельзя
   напрямую отправить в существующий strict IncomingText.provider_chat_id.
3. Отдельный account/generation-bound webhook route с высокоэнтропийным secret,
   constant-time verifier, revocation/rotation и RLS. Tenant из тела не авторитетен;
   internal connector credential не является provider webhook secret. Не использовать
   часовой TTL internal grant как незаметный lifetime подписки MAX.
4. Durable raw receipt с body limit/retention до HTTP 200; нормализация и projection
   могут выполняться после ACK. Повторы не создают второе message/event/usage. Для
   authenticated unsupported/conflicting payload нужен durable quarantine, а не
   потеря после ACK или бесконечные повторы. При rollback/DB outage нельзя ACK 200.
5. Existing ingress разрешает только simulator и возвращает synthetic=true. Его
   receipt/projection общий механизм полезен, но простое снятие gate недопустимо:
   нужно сохранить source provenance, реальные auth proofs и тип адресата. Этот
   normalizer не создаёт delivered/read и не согласовывает unknown send по совпадению
   текста/времени. Без достоверного provider ID автоматический resend запрещён.
6. Connector owner lease/claim token, generation recheck до dispatch и при результате,
   atomic attempt/result/usage. External HTTP нельзя вставить в текущую simulator
   SQL transaction. Обрабатывать crash после POST до result commit как unknown;
   lease не отменяет внешний запрос, уже находящийся в полёте.
7. Durable per-conversation rate budget 2/s, provider 429/backoff, freshness/permissions
   перед фактическим dispatch; ограниченная параллельность между аккаунтами.
   Создание/проверка/восстановление подписки — отдельная reconciled operation.
8. Live проверка только после готового защищённого сценария, с отдельно разрешёнными
   bot account и получателем. Токен не передаётся через чат. Production webhook
   требует доступного владельцу HTTPS endpoint; сейчас такой вызов не выполнялся.

## Проверка

Все provider обращения в `tests/test_max_text_transport.py` используют
httpx.MockTransport с синтетическими ответами. Нет внешнего API I/O или bot credentials.
Набор покрывает точный raw Authorization/query/body, range/coercion, content/identity
binding, partial/malformed/oversized/slow responses, ambiguous outcomes/no retry,
stable dedup identity и isolation по bot ID, unsupported incoming и TLS policy.
Результат focused запуска 2026-10-08: 152 passed (114 новых transport/normalizer
случаев и 38 существующих onboarding/contracts), Ruff и git diff --check прошли.
После независимого review 2026-10-11: 176 passed (138 transport/normalizer и
38 onboarding/contracts) за 2.53 с; одна существующая Starlette/httpx deprecation warning.
Добавлены regression проверки ignored malformed extensions, error body без чтения,
cleanup после доказанного результата, positive bot identity, comment context,
явного URL preview flag и cancellation после dispatch без повторов.
После GET /me hardening и extraction общего parser 2026-10-11: **247 passed**
за 4.30 с (71 новых identity transport, 138 text transport/normalizer и 38
onboarding/contracts), одна существующая deprecation warning; scoped Ruff и
git diff --check прошли. Identity regressions проверяют streaming oversize,
progressing slow body/header deadline, malformed/duplicate/deep/Unicode JSON,
неточную identity, redirects, redaction, cancellation, cleanup и explicit CA.

Команды из нового repo:

```powershell
.venv/Scripts/python.exe -m pytest tests/test_max_identity_transport.py tests/test_max_text_transport.py tests/test_onboarding.py tests/test_contracts.py -q
.venv/Scripts/python.exe -m ruff check apps/connector-max/src/messenger_connector_max tests/test_max_identity_transport.py tests/test_max_text_transport.py tests/test_onboarding.py
```

Durable PostgreSQL receipt, внешняя subscription и полный live send→receive этой
проверкой не заявляются.
