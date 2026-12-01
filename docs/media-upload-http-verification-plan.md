# HTTP qualification quarantine0029 и следующий TCP gate

Исходный source-only план ниже реализован в
`tests/test_media_upload_http.py`; root выполнил3genuine cookie/MFA ASGI/PG cases
за18.81s. Добавленные `tests/test_media_upload_concurrency.py` воспроизвели
SHARE-to-write upgrade deadlock двух metadata/list запросов:2FAIL/14.46s.
После раннего parent write lock до IAM, с прежним `inbox:read`, финальный
совместный профиль прошёл5cases/28.63s. DEV83tables/7433rows и
TEST83tables/60315rows остаются0028 с exact hashes/catalogs; все новые marked
clones удалены. Evidence: `work/media-quarantine-pg-fifth-preservation.json`,
`work/media-quarantine-pg-sixth-preservation.json` и
`work/media-quarantine-pg-seventh-preservation.json`.

Полный app/lifespan/router/middleware/IAM/SQL/AEAD проверен через HTTPX/full
ASGI2.3, включая >64KiB body, потерю reserve/commit ACK и replay без receive,
отказ до raw receive при revoke/cookie/CSRF/origin и over-cap admitted conversion.
Базовый настоящий uvicorn/h11/TCP profile также прошёл2cases/17.78s; подробности
и границы в `media-upload-tcp-plan.md`. Расширенный transport gate остаётся открытым. Source authors
не запускали DB/network/tests и не читали credentials; actual runs выполнял root.

## Fixture и reusable source

Базой должен быть `test_media_storage_quarantine.quarantine_scratch`: он
создаёт UUID-named, comment-marked отдельную БД, проверяет loopback/roles,
мигрирует0028→0029 и удаляет только собственный marked clone. Нельзя подключать
`identity_case` или `control_case` как готовые fixtures: их `db_case` использует
основную TEST DB. Нельзя выдавать admin engine приложению вместо restricted role.

Минимально недостаёт identity engine в той же scratch DB. `quarantine_scratch`
уже валидирует пять TEST role URLs, включая identity, и вычисляет `targets[2]`,
но выдаёт наружу только admin/runtime/cases и искусственный FK session. При
реализации можно добавить только создание/export identity engine из этого
уже проверенного target и включить его в fixture cleanup. Новый HTTP fixture
не должен повторно сканировать env или выводить connection strings.

Seeded bootstrap user не имеет password credential; искусственные session
verifier/cookie_hash и mfa_verified SQL fixture не заменяют login. Создать нового
синтетического пользователя через реальные HTTP endpoints:

1. register с уникальным `synthetic-UUID@example.com` и тестовым password;
2. взять verification token только из новой локальной test mail directory,
   выполнить verify-email;
3. login, проверить HttpOnly/SameSite cookie, сохранить возвращённый CSRF;
4. MFA enroll, разобрать provisioning_uri через pyotp, confirm актуальным OTP;
   проверить ротацию cookie, заменить CSRF значением confirm;
5. создать workspace и simulator account через обычные management endpoints,
   запустить account; это создаёт trial/seat/account allocation обычным путём;
6. создать одну synthetic conversation через `tenant_session(runtime, tenant)`
   по образцу `test_inbox_control.control_case`, без внешнего provider message.

Логику шагов1–5 можно адаптировать из вложенных helpers `register/login/mfa/
workspace/account` в `tests/test_identity.py`; сам fixture не переиспользовать.
`test_media_authority.py` даёт реальные capture/final-gate/revoke patterns,
`test_inbox_realtime.request_for` — построение ASGI headers из настоящего
httpx cookie jar, `test_media_application_wiring.py` — полный app invocation с
forbidden receive и явный lifespan pattern. Нельзя переносить оттуда FakeEngine
или monkeypatch identity/runtime guards в этот integration gate.

Settings задаются явно: environment=test, media_uploads_enabled=True,
оба restricted engines в scratch DB, public_origin=`http://127.0.0.1:5173`,
новая локальная mail directory, свежий identity Fernet key и отдельный media
32-byte KEK/key-ring. Не брать ключи из окружения или старого приложения;
не подменять media key generic identity encryption key. Оба предназначены
только для вновь созданной synthetic fixture.

`httpx.ASGITransport` сам не выполняет lifespan. Обязателен
`async with app.router.lifespan_context(app)` вокруг client: настоящие runtime,
media boundary и identity role guards должны пройти. App shutdown должен
дренировать media cleanup до dispose; fixture дополнительно закрывает engines
и удаляет marked clone, без удаления отдельных sealed source rows.

## Короткий набор из трёх сценариев

### 1. Genuine login → encrypted upload → stable replay → delete

Использовать валидный synthetic UTF-8 text примерно128KiB, SHA256 его точных
bytes. Размер обязан быть >65536 и <=2097152. PNG/decoder/scanner не нужны
для этого quarantine-only vertical.

Все media запросы несут настоящую cookie, Origin и X-Workspace-ID; mutations
несут текущий X-CSRF-Token, metadata/list GET — X-MP-Bootstrap=1. Authorization
Bearer не подставляется. Точные routes:

| Шаг | Запрос | Основные assertions |
|---|---|---|
| reserve | POST /v1/media/uploads, Idempotency-Key, JSON conversation_id/byte_length/sha256/media_type/display_filename | 201, reserved/version1, opaque upload_ticket, no plaintext/crypto controls |
| bytes | PUT /v1/media/uploads/{id}/content, X-Media-Upload-Ticket, application/octet-stream и точный Content-Length | 202, quarantined/version2; >64KiB прошли через raw bypass |
| metadata | GET /v1/media/{id} | 200, scoped safe fields, current uploader delete action |
| list | GET /v1/conversations/{conversation_id}/media | 200, только ожидаемый объект, finite cursor contract |
| reserve replay | тот же POST/key/body | frozen original reserved metadata; claims ticket совпадают, строка AEAD ticket может отличаться |
| commit replay | тот же PUT/ticket/framing | исходный202 metadata, без нового body receive/lease/job/charge/hint |
| delete | DELETE /v1/media/{id}, новый Idempotency-Key, JSON expected_version=2 | 200, deleted/version3 |
| delete replay | тот же DELETE/key/expected_version | точный frozen ответ, без повторного hint/receipt/version |
| visibility | metadata/list после delete | GET404, список скрывает удалённый объект |

Для первого положительного PUT достаточно `content=bytes`: httpx формирует
однозначный Content-Length. Для ASGI stream/chunk tests задавать framing явно,
не допускать автоматический Transfer-Encoding=chunked одновременно с CL.

Приложение не подменяет crypto. Admin reader до delete получает ровно свою
media_uploads/media_blobs запись, строит MediaBlobBinding из пяти scoped UUID,
length/hash/MIME/policy1 и EncryptedMediaBlob из сохранённых envelope columns.
`open_blob` с fixture-only media ring обязан вернуть исходные bytes и hash;
ciphertext отличается от plaintext, имеет D+16, nonce12, wrapped DEK48/wrap
nonce12. В публичных metadata/list нет blob/ticket/job/control IDs, actor,
cookie_hash, ciphertext, wrapped DEK или nonce; ticket разрешён только reserve.
Нет ready/download/scanner proof.

На replay сравнить source hashes/counts, версию, slots/job/allocation и
realtime/audit state до/после: никаких новых hints или charges. Учитывать, что
GET metadata добавляет allowed_actions, поэтому весь GET JSON не обязан быть
побайтно равен commit response. `test_media_storage_quarantine._fingerprints`
можно использовать как уже существующий safe admin hash helper.

### 2. Current revoke запрещает PUT до первого receive

Сначала получить реальный reserve ticket, затем параметризовать изменение
точной текущей membership или реальной cookie session через scratch admin.
Не менять глобальные roles. Для membership revoke ожидается404/not_found,
для session revoke —401/session_invalid. Неверный CSRF можно добавить как
короткую третью координату403/csrf_invalid.

Вызвать весь app с настоящими headers из `client.build_request`, точным raw_path,
пустым query/root_path и `receive`, который немедленно raises AssertionError.
Response должна прийти без единого receive, без нового blob/job/lease/charge;
до/после fingerprints после самого revoke совпадают. Это не monkeypatch auth:
меняется только источник ASGI тела, genuine IAM/DB gates работают полностью.
На положительном body receive наблюдатель может дополнительно проверить
runtime/identity pools checkedout()==0 — SQL не удерживается через body I/O.

### 3. Combined cap запрещает новый intent; admitted conversion сохраняется

Установить в собственном synthetic subscription storage_bytes_limit меньше
`current Inbox bytes + current media dimensions + D + 65536`. Новый POST reserve
обязан вернуть409/media_storage_limit и не сохранить upload/admission/RT hint.
JSON reserve уже прочитан для валидации — это не доказательство zero receive.
Bulk raw body и ticket на отказавший новый intent вообще не выдаются.

Нельзя требовать cap-отказа для PUT ранее допущенного ticket: контракт прямо
разрешает admitted conversion/cleanup при over-cap/suspended. Полезный короткий
контроль: сначала reserve при достаточном cap, затем уменьшить cap/приостановить
subscription, успешно выполнить соответствующий PUT и delete; второй новый
reserve при этом запрещён. Zero-raw-receive proof относится к revoke, неверной
cookie/CSRF/ticket и replay, а не к повторному cap admission существующего PUT.

## Исправленный integration риск: native UUID types

Root actual restore probe уже встретил asyncpg UUID scalar subclass; strict
MediaBlobBinding принимает точный stdlib UUID. Read-only actual SQLAlchemy
probe подтвердил сохранение driver subclass. `MediaActor.__post_init__` теперь
нормализует шесть уже проверенных UUID через `UUID(int=value.int)`, сохраняя
integer identity; strict tickets/crypto не ослаблены.64pure UUID cases вместе
с169API seams прошли233cases/4.10s; последующие genuine cookie/MFA ASGI/PG tests
выше прошли с actual driver values. Root admin decrypt helpers отдельно
нормализуют собственные checked scoped IDs.

## Что in-process ASGI ещё не доказывает

Эти три сценария проверяют полный app/router/middleware/auth/SQL/crypto, но
transport остаётся in-process ASGI. Они не подтверждают uvicorn h11 framing,
TCP buffering/half-close, сетевой backpressure, разрыв соединения, process death,
два холодных API или global physical receive после restart.

Отдельный root gate — uvicorn только на loopback и той же owned
scratch DB: >64KiB PUT реальными HTTP bytes; затем headers-only HTTP/1.1 PUT
с Content-Length, genuine cookie/ticket после revoke текущего membership и без отправки body, получить
отказ в bounded time. Аналогичный headers-only replay должен вернуть202 без
нового body. Обычный httpx generator, который не был итерирован in-process,
не подменяет этот TCP proof. Cold restart/2process, cancellation-resistant
receiver и verified dead-process reaper остаются отдельными M1 gates.
Описанные positive100 и headers-only replay/denial сценарии теперь выполнены
в `test_media_upload_tcp.py`:2passed/17.78s с normal graceful child cleanup.
Затем отдельный zero-body-after100 EOF/retry case прошёл1/10.40s, а raw framing
profile —3cases/12variants/25.42s; evidence и точные границы описаны в
`media-upload-tcp-plan.md`. Normal host stop с zero-body held upload также прошёл
1case/13.48s: полный application408/serverEOF без клиентского EOF, после reap
exact lease idle/counters0 до deadline/reservation intact. Это idle2s policy
при host grace3s, не forced-cancel proof. Partial-body disconnect,
forced-cancel shutdown, остальные wire/proxy cases и RSS ещё не подтверждены.
