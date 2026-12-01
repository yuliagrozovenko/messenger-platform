# Следующий Inbox media vertical: bounded upload, реальный scan и private download

**M1 END-TO-END NOT IMPLEMENTED. План обновлён 28.10.2026.**
Это план полного M1; проверенные локальные срезы перечислены отдельно ниже.
Документ не меняет foundation 0026, индекс 0027, существующие данные, grants,
request hashes или результаты проверки realtime. Текущий realtime описан отдельно
в [inbox-realtime.md](inbox-realtime.md), результаты — в
[verification.md](verification.md). Полный [owner scope A–F](owner-brief.ru.md)
остаётся открытым. Media, реальные MAX/WhatsApp accounts и capacity gate не закрыты.

Первый проверяемый результат M1: authorized operator загружает маленький PNG/TXT
в private quarantine, настоящий worker проверяет структуру и ClamAV, а current
authorized reader скачивает только проверенные bytes. Следующий M2 добавляет
типизированные message attachments, bounded send pins и provider capability.
M3 добавляет private S3 adapter и разрешённый provider incoming fetch. M1 не
изображает загруженный файл как уже отправленное customer message и не объявляет
media support у существующего текстового connector.

Исторический Windows-прототип в ignored `work/media-inspection-prototype` проверил
реальный Pillow12.3.0:75 PNG/TXT cases,6 process-fault,6 pipe-fault,9 protocol cases
и отдельный hard timeout прошли после review fixes. Все82 process reports имеют
Job active0 и закрытые exact handles. Исправлены cleanup до успешного enrollment,
PLTE pixel range, полный Bidi_Control и bounded single-record output. Исторический
первый71-case run сохранён. Это inspection/containment experiment, не tracked
application implementation, Linux evidence, антивирус или M1 readiness. Основная
API `.venv` остаётся без Pillow. На том срезе antivirus database set был неполон
из-за официального CDN429; последующая подготовка баз и всё ещё закрытый AV gate
описаны в [prerequisites](media-scanner-prerequisites.md).

После prototype реализованы отдельные tracked [inspection/INSTREAM компоненты](media-components.md).
Отдельный Windows/Python3.12 profile прошёл **299 tests**, включая98 native checks;
base без Pillow — **201**. Новый Windows adapter использует creation-time Job
enrollment, bounded nonblocking pipes и resolution-aware polling; prototype
evidence не подменяет эти результаты. На том этапе upload/storage/schema/scanner
orchestration, durable proof и download ещё не были реализованы. Linux selector
выключен; последующие локальные срезы не квалифицируют Linux.

Также реализован отдельный original-authority компонент `media_auth.py`:
immutable actor, current action-aware short SQL scopes/final checks и non-touch
cookie/MFA/member fences. Он прошёл57 focused checks, включая actual PG races,
но в том component profile ещё не был подключён к routes/body/tickets/storage.
Existing realtime gates остаются read-only и не используются как разрешение
на upload write.

Исторический [storage authority план](inbox-storage-authority-next-plan.md)
отделял proposed0028 exact meter/capability cutover от будущих upload/blob,
scanner proof и download migrations. Его initial read-only inventory сам по себе
не применял миграцию; завершённый0028 и последующие default-off local upload/
quarantine срезы описаны в [progress](progress.md) и [verification](verification.md).

## Проверенная связка scanner components,28.10.2026

После отдельных upload/quarantine, SQL store и worker checks выполнен настоящий
synthetic composed run395977339f1141fe89b839a4616fbe31: restricted-LOGIN SQL store,
ScannerWorker, AEAD и Windows inspector довели capture/project до committed
1/1/1/1/1. Actual1passed20.82s и normal root exit0 подтверждены; own Job6total/
0active/reaped/handlesclosed, independent RO proofs и source preservation
зафиксированы в [verification](verification.md#actual-sql-store-worker-and-windows-inspector-composition).
Structural outcome structural_ok, AV not_run/av_gate_closed, projection retry_wait;
uploads quarantined. Full inspector interpreter/extension closure не
проверена, полная runtime qualification не заявлена. Отдельная exact cleanup
затем удалила только marked DB1376256/role1380166 за7.875s в исходных45s:
fresh exact proofs, role COMMIT→plain database DROP ACK, normal closes,
ORIGINAL DEV/TEST/shared/scratch/source baseline и внешний cleanup root exit0
подтверждены отдельными report/receipt.

Эта функциональная component composition ещё не подключает scanner к штатному
startup и не применяет постоянную migration0031 к DEV/TEST0028. Для M1 остаются
permanent catalogue/bootstrap/role setup, races и product recovery, encrypted
nonempty0031 restore, допустимый реальный AV и только затем ready/private download
с current authority. M2 provider media/reply-to и live MAX/WhatsApp capability
не следуют из этого synthetic результата. Полный M1 и A–F остаются открыты.

## Исходные seams и обязательные изменения: исторический дизайн15.10

Таблица фиксирует исходное состояние при планировании. Часть upload/storage/
authority seams проверена последующими локальными срезами; current evidence и
оставшиеся ограничения приведены выше и в progress/verification. Остальные
предложения ниже не объявляют full M1 реализованным.

| Проверенный исходник | Что существует сейчас | Что требуется для media |
|---|---|---|
| `apps/api/messenger_platform_api/main.py` | `TextContent`, `SendRequest.content: TextContent`, text-only response и admission | Additive typed content только в M2; сохранить old text response/replay |
| `apps/api/messenger_platform_api/inbox.py` | `ThreadReply.text`, reply строит text request; current scoped read и `read_deadlines` | Separate M1 upload/download routes; позже attachment reply с теми же CAS/claim fences |
| `apps/api/messenger_platform_api/models.py` | `messages.text NOT NULL`, generated text search, immutable confirmed reply proof | Media не прятать в text/URL; будущая content model и scoped message links |
| `packages/common/src/messenger_common/http.py`, `main.py` | `BodyLimitMiddleware` получает весь body до downstream auth; global 65536-byte ceiling, включая chunked requests | Отдельный authenticated binary receive path; JSON ceiling оставить 64 KiB |
| `inbox_collaboration_core.py` | `reserve_resources` под subscription/Inbox usage locks считает retained private UTF-8 и metadata; `/v1/inbox-resources` явно partial | Combined cap для Inbox + reserved/retained media; обновить обе admission paths |
| `inbox_realtime.py` | `prepare_stream` до domain subscription/usage; `append_refresh` берёт feed budget последним | Private media invalidation в той же commit transaction, fixed reload flags |
| `apps/jobs/messenger_platform_jobs/worker.py`, `max_dispatch.py` | `SendTextCommand`/`SendTextCommandV2`, только text payload; текущие TTL 1h default / 24h maximum | Новый command contract в M2; scan отдельно от send, никакого provider POST в M1 |
| `apps/connector-max/src/messenger_connector_max/incoming.py`, `text_transport.py` | Attachments явно отклоняются; outbound отключает link preview | Не ослаблять эти проверки до отдельного проверенного media transport |
| `packages/contracts/src/messenger_contracts/capabilities.py` | Simulator media unsupported, real capabilities не доказаны локальным fake outcome | Upload readiness и provider media capability — разные признаки |
| `pyproject.toml` | Optional `media` extra: Pillow12.3.0 pinned/locked; base API без Pillow, S3 SDK отсутствует | Отдельный scanner deployment/runtime и S3 dependency потребуют своей реализации/проверки |

При исходном планировании в дереве не было media storage/schema/upload/download
contracts или durable scanner orchestration; последующая component composition
описана выше, ready/download по-прежнему не реализованы.
Нельзя увеличить global body limit и затем полагаться на JSON validation:
неавторизованный запрос уже занял бы память и время до проверки scope.

## M1: API, original authority и tickets

Предлагаемый M1 — cookie-only private Inbox. `developer`, `billing_viewer`, API
key, connector ingress identity и media maintenance credential не получают эти
HTTP routes. Workspace берётся из текущего authenticated context; client body
не задаёт tenant, uploader, membership generation, storage path или scanner verdict.
New upload требует current `inbox:write` и разрешённый conversation/account;
metadata/download — current `inbox:read`. Состояния `deleting`/`deleted` запрещают
доступ. Financial hold не должен скрывать уже разрешённый private read; новая
storage admission ограничена текущим cap и явной policy, отдельно от send policy.

| Предлагаемый route | Поведение |
|---|---|
| `POST /v1/media/uploads` | Маленький JSON: conversation ID, ожидаемые byte length/SHA-256, заявленный MIME и display filename; обязательный scoped Idempotency-Key, origin/CSRF; reserve, durable upload row и deadline до ответа |
| `PUT /v1/media/uploads/{id}/content` | Raw `application/octet-stream`, ticket в `X-Media-Upload-Ticket`, current cookie/workspace/CSRF; ровно заявленные bytes, digest совпадает; atomic stored quarantine + scan job, затем 202 |
| `GET /v1/media/{id}` | Scoped metadata/status, detected MIME, bounded expiry и fixed safe failure code; quarantine body и raw antivirus output не выдаются |
| `GET /v1/conversations/{id}/media` | Scoped bounded listing для reload/discovery: default50/max100, scope/order predicates до LIMIT, opaque scope-bound cursor; metadata/status, finite expiry и current allowed actions |
| `POST /v1/media/{id}/download-tickets` | Current read + CSRF/origin; короткий registered ticket только для ready, unexpired object; row/active-download budgets |
| `GET /v1/media/{id}/content` | Current cookie/workspace + `X-Media-Download-Ticket`; consume ticket и bounded authenticated proxy download; unknown/foreign object не раскрывается |
| `DELETE /v1/media/{id}` | Explicit uploader/manager policy, CAS и actor-bound receipt; mark unavailable, cancel unstarted jobs; physical deletion — отдельная bounded capability |

Display filename — private metadata, не путь: ограничить UTF-8 length, запретить
NUL/CRLF/path separators/control characters. Для headers использовать проверенное
encoding и server fallback filename. Extension и browser MIME не доказывают тип.
В M1 не принимать заявленные HTML/SVG/PDF/archives/audio/video, multipart, arbitrary URLs,
user-provided bucket/key, Range или content encoding/decompression.

TXT inspection доказывает только bounded UTF-8/control policy. ASCII markup или
PDF-подобный текст может ей соответствовать; не объявлять её semantic file-type
detector. Download всегда использует server-canonical `.txt`/`.png` extension,
verified MIME, attachment и nosniff, независимо от private display filename.
User-provided `.html`/`.svg` extension не переносится в served filename.

Listing нужен и для reserved/quarantine/terminal rows: после reload нельзя полагаться
на media IDs, оставшиеся только в памяти страницы. Он не восстанавливает File,
ticket или исходный upload intent в новой session. Lost reservation response
восстанавливается прежним frozen key/body; lost PUT сначала проверяет тот же ID,
затем допускает только явный exact-byte retry в пределах original deadline.

### Предлагаемый первый экран

В selected conversation добавить private panel **«Файлы команды / Team files»**
с пояснением «Доступны команде с доступом к аккаунту. Клиенту не отправляются».
Явный Upload переводит выбранный PNG/TXT через Uploading → Checking file →
Ready to download либо fixed unavailable/check failed/expired/deleted state.
Download/Delete показываются по current server allowed actions. В M1 нет compose
attachment/send button или inline preview; UI не обещает, что файл безопасен.

Нужен отдельный bounded binary helper: существующие Inbox.api/private command
helpers всегда сериализуют/читают JSON. Новый helper хранит File/ticket/intent
только в refs, связывает completion с workspace/account/conversation/session
epochs и отменяет его при смене context. Blob URL освобождается после использования
или purge. Browser abort не означает подтверждённое server deletion.

Обычный media404/410 очищает только этот item/его bytes/URL и запускает fresh
conversation authority check. Если conversation всё ещё доступен, reply/note
drafts сохраняются. Auth loss или потеря account scope очищает весь context;
нельзя направлять обычное media expiry в существующий blanket Inbox purge404.
Foreign/unknown/deleted media остаются неразличимы. Не выдавать raw Error.message,
URL, scan output или технические ticket/scanner details в product flow.

Каждый видимый media transition атомарно добавляет существующий shared `thread`
reload hint. Panel регистрирует собственный bounded listing на этом hint/new ready;
нынешний text thread DTO файлов не содержит. SSE не несёт file IDs/names/digests.
Expiry/degraded refresh остаётся non-touch; offline приостанавливает reads и не
повторяет PUT/POST автоматически после online. Old completion не восстанавливает
File, bytes, URLs или metadata из прежнего authorized context.

Ticket — AEAD с отдельным purpose/version/key ID либо opaque random verifier;
окончательный encoding и key rotation фиксируются до реализации. Обязательные
bindings: tenant, account, conversation, media ID/version, original user,
membership ID/access generation, original session/cookie fingerprint,
MFA/recovery generations, purpose, server nonce и finite deadline. Ticket не
заменяет cookie authority. Не передавать ticket в query, logs, SSE, customer
event/webhook, localStorage или обычный immutable command receipt.

Upload reservation receipt сохраняет только immutable IDs/hash/deadline/status.
Replay требует свежую authority и тот же payload, не расширяет deadline/reserve и
может заново выдать ticket на тот же зарегистрированный nonce с прежним expiry.
Не сохранять его plaintext ради lost-response recovery. Новая session или
membership generation требует нового явного upload intent; old ticket нельзя
перепривязать молча. Для PUT повтор тех же sealed bytes возвращает прежний
результат, другой length/hash даёт 409; concurrent PUT создаёт один blob/job.
Registered nonce означает ID ticket, не AEAD IV: каждое новое encoding получает
новый cryptographic nonce; GCM nonce нельзя повторно использовать.

Предлагаемый binary dispatch обходит pre-buffering `BodyLimitMiddleware` только
для exact `PUT /v1/media/uploads/{canonical UUID}/content`; остальные методы/routes
сохраняют 64 KiB. Это не повышенный лимит внутри прежнего pre-auth collector:
raw route сначала проверяет origin/header shape, ticket и current account/IAM/
cookie authority, **до первого receive**. FastAPI body model/multipart parsing
и обычный `Depends(authenticate)` через весь I/O здесь не используются.

Новый immutable `MediaActor` фиксирует original session/cookie digest, user,
membership/access generation, MFA/recovery generations и scoped account/object.
Existing `Auth` не содержит весь этот tuple, а `read_deadlines/current_user`
может продлевать idle timer. Предлагаются отдельные short scopes с
`stream_cookie_user(request, original)` и current scoped IAM checks; short-scope
timeout 2s включает pool/IAM/SQL waits, background rechecks не touch session.
После освобождения SQL connection и получения
bounded process slot route принимает bytes с counting/deadline. Перед commit
снова берёт account/domain/IAM locks в общем порядке и проверяет original tuple,
fresh DB clock, reservation version/deadline и digest, включая deferred waits.
Timeout/disconnect/revoke/idle/factor/scope change не оставляет принятого partial
blob; неиспользованный reserve освобождается expiry job. Ни receive, ни
Pillow/ClamAV/S3 I/O не удерживают SQL connection или locks.

Download — fetch в ограниченный buffer, fresh final authority/expiry/digest check
и выдача без SQL/IAM locks. Перед каждым chunk не больше64KiB нужна свежая
non-touch проверка original authority, включая expiry; SQL scope закрывается
до socket send/drain. Total deadline15s включает проверки и backpressure.
Проверка лишь раз в2s не обеспечивает обещанную ниже границу одного chunk.
Уже переданные
private bytes нельзя отозвать: граница доступа — последняя успешная проверка,
возможен один in-flight chunk после concurrent revoke. Это должно быть явно
проверено и документировано, а не объявлено мгновенным отзывом. Background
status polling не продлевает idle session. Download не создаёт send usage,
provider read receipt или новый customer message.

Ответы: `Cache-Control: no-store`, `Content-Disposition: attachment`, verified
`Content-Type`, `X-Content-Type-Options: nosniff`; без inline browser rendering.
Download lease не переживает deadline. Lost one-use ticket требует нового
authorized ticket; его нельзя бесконечно replay/renew. Browser читает файл через
fetch с headers; UI epochs отбрасывают stale response после account/session/scope
change, очищают preview/object URL и retained draft при потере authority.

## Данные, quotas и lock order

Предлагаемые новые сущности, точный static DDL контракт — отдельный pre-code review:

- `media_uploads`: tenant/account/conversation, uploader original IDs/generation,
  immutable declared size/digest, private filename, state/version, upload/base
  retention deadlines, final detected MIME/digest и fixed failure code.
- `media_blobs`: один immutable bounded object, scoped FK к upload, ciphertext,
  plaintext byte length/hash, envelope key ID/AAD version. Не PostgreSQL large
  objects с отдельной ACL-моделью; первый local adapter использует bounded BYTEA.
- `media_scan_jobs`: durable pending/claimed/terminal work, original object
  version/hash, lease generation/deadline, bounded retry и admission deadline.
- `media_scan_results`: append-only attestation exact served hash/length,
  inspection policy, engine/signature snapshot, scan time и fixed verdict.
- `media_tickets`/`media_pins`: finite registered nonce/lease или accepted command
  dependency; original actor/generation, purpose и hard expiry, без file bytes.
- `media_resource_usage`: reserved/retained bytes и конечные row counters;
  отдельно payload bytes, retained canonical metadata bytes и reservations.

FORCE RLS на новых tenant tables, composite tenant/account/conversation/object
FK, exact uploader/member-user FK и immutable generations. Нельзя FK-ссылкой на
текущую mutable membership generation переписать исторического actor. Scoped
indexes применяются до LIMIT. Runtime не получает произвольный UPDATE payload,
INSERT clean scan proof, trigger disable или blanket DELETE.

Для нового positive charge, кроме bounded cleanup exception ниже, admission
проверяет (это не perpetual constraint после downgrade):

`Inbox retained UTF-8/metadata + media retained plaintext/metadata + media reserved bytes + proposed charge <= current subscription.storage_bytes_limit`.

Это всё ещё **partial storage meter**: message history, profiles, backup copies,
physical PostgreSQL/WAL/index overhead и будущий S3 egress не входят автоматически.
Названия/response policy должны это прямо показывать. Ciphertext overhead и
физический capacity измеряются отдельно; encrypted payload считается по original
plaintext bytes, metadata по exact versioned canonical encoding.

Предлагаются два отдельных механизма. **Growth admission** у private Inbox
`reserve_resources` и media использует общий subscription → Inbox usage → media
usage lock order и проверяет положительный charge против current combined cap.
Нельзя net-обходом зачесть новый upload против purge в той же transaction, пока
его admission всё ещё превышает cap. Renewal не сбрасывает occupancy; downgrade
сам по себе с неизменной occupancy допустим. Conversion reserve → retained имеет
нулевой combined delta и не требует повторного admission по уже уменьшенному cap.

Upload intent резервирует declared payload и bounded envelope обязательной job/
scan-result/terminal metadata; перед DDL зафиксировать его arithmetic. Каждый
сохранённый canonical metadata byte учитывается; payload converts при blob commit,
envelope остаётся зарезервирован до обязательных terminal writes, остаток releases
один раз. Failed/unused reserve можно освободить лишь без retained blob: blocked,
deleted или expired ciphertext остаётся occupied до физического NULL/delete.
Purge releases ровно удалённые bytes; metadata/tombstones остаются occupied.

**Deferred exact-meter guards** должны отвергать uncharged blob/reservation,
повторный release и несогласованные object/version/state/counter deltas, включая
direct runtime SQL. Это не универсальный `total <= current cap` constraint:
он запретил бы downgrade, decrement cleanup и conversion ранее принятого reserve.
Каждый положительный admission подтверждается DB-validated charge при locked
subscription, а deferred guard проверяет соответствие exact retained evidence.
Точный DDL/privilege contract ещё не реализован и требует отдельной проверки.

Bounded redact/archive/delete metadata допускается over-cap только для первого
реального terminal transition: DB проверяет exact target/version/action,
immutable command receipt и canonical byte delta, отсутствие нового payload и
конечный metadata/row bound. Writable `SET app.*` не даёт bypass. Headroom для
обязательного terminal record резервируется при admission; повторный delete не
создаёт бесконечные льготные receipts. Этот узкий exception не разрешает новый
upload, произвольную metadata или повторное освобождение retained bytes.

Mutations: account mutex → scoped domain parent + sorted required IAM → prepared
RT streams → subscription/current period → Inbox usage → media usage → feed budget.
После usage/feed budget нельзя впервые брать другой account/IAM/stream/parent.
Сохранить current private command order и общий account mutex; подготовить все
нужные rows заранее. Financial policy writer использует existing late workspace
epoch и не добавляет account locks после subscription. В scan completion и purge
использовать account-first order; shared-only stream preparation допустим позднее
лишь под уже взятым exclusive account mutex, как documented worker exception.
Все новое lock acquisition после actual waits требует recheck clock/authority.

Retention candidate selection ограничена ≤100 account IDs заранее, UUID order/
SKIP LOCKED, одна bounded transaction/account; не расширять account set после
workspace usage/feed lock. Decrement-only cleanup не требует billing activation
и не возвращает удалённый ресурс пользователю. Никаких locks через network wait.

## Предлагаемые стартовые bounds

Все числа ниже — policy proposal, не достигнутая capacity или SLA.

| Ресурс | Стартовый bound |
|---|---|
| JSON / upload bytes | 64 KiB / 2 MiB; server checks actual bytes, не только Content-Length |
| Типы | PNG static и strict UTF-8 TXT; PNG width/height ≤4096 и pixels ≤4,000,000 |
| Binary I/O | ≤15s total, connect ≤1s где применимо, chunks ≤64 KiB; два active uploads и два downloads/session |
| API process buffer | ≤8 uploads + ≤8 downloads одновременно; ≤32 MiB admitted payload, общий proposed hard buffer budget128MiB учитывает copies/ciphertext/native boundary, reject до receive |
| Workspace upload admission | ≤100 pending reservations, ≤20/account, server expiry 5min |
| Registered tickets / download leases | ≤1000 retained tickets/workspace, ≤100 active downloads/workspace; download ticket 30s, lease ≤15s и не позже object expiry |
| Retained objects / jobs | ≤10,000 uploads и ≤10,000 scan jobs/workspace; до100 jobs/batch, два active native inspections/process |
| Quarantine | ≤1h после byte commit; finite retry ≤2, без вечного scanner outage backlog |
| Ready bytes / dedup metadata | Media default 7 days / idempotency metadata минимум7 days; exact tombstone compaction policy before DDL |
| Pending send pins в M2 | Default command TTL1h, maximum24h; immutable hard pin ≤original command.expires_at |

Enforce active workspace counters transactionally, retained row ceilings на insert
и counter reconstruction в backup checker. Process semaphore — дополнительный
лимит, не замена durable workspace admission; два API/jobs процесса не удваивают
workspace cap. Reject/noisy tenant, queue age и bounded fairness должны измеряться.
Конечный metadata cap означает отказ новых объектов до cleanup; retention worker
не удаляет dedup раньше обещанного replay window ради освобождения строк.

## Quarantine, реальные inspect/scan и Windows runtime

State machine: `reserved → quarantined → scanning → ready` либо
`blocked/scan_failed/expired/deleted`. Все bytes до `ready` недоступны download,
preview и send. MIME mismatch, broken structure, malware и scan incomplete имеют
разные фиксированные внутренние причины; raw detection/error output и filenames
не попадают в logs или публичный event. **Режима `fake_ready` нет.** Unit fake
scanner может проверять protocol/failure transitions; он не доказывает реальный
antivirus и не должен включать runtime ready route.

Обязательная аттестация относится к exact stored/served SHA-256. Claim scan job в
короткой transaction, commit lease, read/decrypt bounded immutable bytes и
inspect/scan вне SQL; затем fenced observed-result capture под account mutex.
Expired/replaced claim, changed object version/digest/policy, expired quarantine
или deleting tenant/account запрещают promotion. Immutable observed result
сначала commit в отдельной transaction без feed/subscription admission; затем
idempotent state/usage/feed projection в другой transaction проверяет срок,
версию, current scan policy и freshness. Feed503 откатывает projection, но не
уже сохранённый proof. Cold job восстанавливает projection после lost response,
без повторной blob/usage записи или обязательного повторного native scan.
Scanner crash не оставляет `ready`; retry имеет новый monotonic lease generation.

Pillow `Image.open(..., formats=["PNG"])` → `verify()` → reopen → full `load()`;
`LOAD_TRUNCATED_IMAGES` выключен, decompression warnings/errors превращаются в
reject. Дополнительный bounded parser проверяет PNG magic, chunk lengths/CRC,
нулевой IEND и exact EOF; отвергает APNG `acTL/fcTL/fdAT`, trailing/polyglot bytes
и unsupported chunks/metadata по явному allowlist. Pillow verify сам прекращает
цикл на IEND. TXT строго декодируется как UTF-8, NUL/disallowed controls/invalid
Unicode отклоняются; BOM policy фиксируется. Ни один тип не пропускает antivirus.
Если появится canonical re-encode, проверять original и exact resulting bytes,
аттестовать resulting digest; memory и output length остаются bounded.

Предпочтительный scanner — official Windows ClamAV `clamd`, отдельно от API,
loopback-only TCP. Protocol: `zINSTREAM\0`, four-byte big-endian chunk length,
zero terminator, bounded complete NUL reply; clean лишь exact разрешённый ответ.
`FOUND`, `ERROR`, exceeded limit, timeout, truncation и daemon unavailable
сохраняют закрытый quarantine/failure. Health PING сам не доказывает signatures.
Config files/database/temp directory имеют отдельные OS ACL; TCP не обладает
встроенной auth, нельзя публиковать daemon socket в Internet.

Начальная clamd policy для ≤2 MiB: `StreamMaxLength 2M`, `MaxFileSize 2M`,
`MaxScanSize 8M`, `MaxRecursion 4`, `MaxThreads 2`, `MaxQueue 4`,
`AlertExceedsMax yes`, command/read timeouts5s/10s; app outer timeout15s,
reply cap4KiB. Эти limits должны пройти реальные clean/EICAR/limit tests.
Current sample `MaxScanTime` ограничивает ZIP, а не каждую native operation.
Закрытие client socket или coroutine timeout не гарантирует остановку native
ClamAV/Pillow C work. Нужны bounded отдельные workers/daemon, supervisor и
измеренные CPU/RAM/temp-disk limits; parser hard timeout требует process boundary.

FreshClam поддерживает official DB. Scanner startup/readiness подтверждает
verified signed database snapshot, engine version и loaded daily DB version;
предлагаемый freshness threshold daily DB48h — наша engineering policy.
`sigtool --info` проверяет CVD и показывает build/version. Main DB может быть
значительно старше daily: не считать каждый main build stale по тому же TTL.
Offline scanning допустим с заранее проверенными official DB; freshness всё равно
конечна. Private mirror/cvdupdate имеет connected updater, не вечную offline DB.
Stale/missing/unverified DB закрывает promotion, без fallback на parser-only clean.

## Capability, storage adapters и bounded pins

M1 local PostgreSQL BYTEA adapter требует отдельного ADR: малая ограниченная
нагрузка, encrypted per-object payload с purpose-bound AEAD/AAD и отдельно
managed key, FORCE RLS, existing encrypted backup/restore. DB plaintext bytes
не выпадают в journal/exception/sql logs. At-rest encrypted archive не заменяет
object key recovery/rotation. Не объявлять BYTEA коммерческим S3 storage, полной
экономикой/retention/export или поддержкой видео.

Будущий `MediaStore` принимает только server-generated scoped object key и
immutable digest/length; bounded put/get/delete/readiness и durable reservation
не зависят от backend. Private S3 adapter: fixed region/bucket/prefix, TLS,
Block Public Access, narrow IAM, encryption, checksum/version evidence,
orphan reconciliation и bounded conditional deletion. S3 put вне SQL создаёт
непромотированный object; metadata commit/CAS после fresh fence. При crash
uploaded orphan не становится ready и удаляется bounded reconciliation.

Boto3 synchronous S3 calls допускаются только в dedicated bounded executor/
worker с explicit connect/read/pool/retry settings; cancellation thread не
гарантирует прекращения I/O. Альтернатива aiobotocore требует согласованного
botocore dependency range и async stream close. Малый initial object не требует
multipart. Ни один storage adapter не принимает пользовательский endpoint/URL.

Download остаётся authenticated proxy. S3 presigned URL — bearer capability и
после выдачи не проверяет current application membership; short expiry само не
даёт immediate revoke. Возможный будущий direct upload/download design требует
отдельной auth/privacy границы, URL logging policy и tests, а не hidden bypass.

В M2 current `content` расширяется discriminated union, attachments получают
scoped immutable media references и schema/hash version3. Legacy text/hashv1/v2
replay остаётся byte/meaning-compatible; нельзя менять historical hashes или
редактировать 0026/0027. `messages.text NOT NULL` меняется отдельной additive
migration с content-type constraints, DTO/search/transcript/export review;
пустой string или external URL не служат скрытым media payload.

Перед new send atomically проверить ready/type/length/current account capability,
assignment/CAS/manual policy, billing/send reservation и срок bytes; привязать
pin к original message/outbox/command и media digest. Effective availability —
max(base retention expiry, действующие finite pin deadlines), ни один pin не
позже original command expiry ≤admission+24h. Нельзя renew pin от технического
retry, нового billing period или бесконечного outcome_unknown. Terminal/expired/
canceled-unstarted command releases pin ровно один раз. Started ambiguous send
сохраняет proof/reservation metadata и не повторяется автоматически; после
bounded payload expiry replay показывает `media_expired`, download не обещается.

Dispatcher повторно проверяет TTL, exact bytes/proof, provider generation и
capability перед irreversible I/O. Поддержку PNG/TXT upload нельзя переносить
в MAX/WhatsApp media capability без нового adapter и разрешённого live proof.
Incoming URLs принимаются только из проверенного provider mapping и fixed host
allowlist через отдельный SSRF-safe fetch; redirects/DNS rebinding/private IP,
decompressed size и deadline проверяются. Arbitrary client URL-import остаётся
неподдержанным. Provider application/asset authorization не возникает из upload.

## Separate capabilities, cleanup и realtime

Предлагаются новые `messenger_media_scanner` и `messenger_media_maintenance`
NOLOGIN roles с отдельными позднее provisioned safe worker credentials/URLs.
Scanner имеет narrow blob read/job claim/immutable result/promotion capability;
runtime не подделывает clean attestation. Maintenance получает только bounded
sealed expire/purge function, fixed `pg_catalog` search_path, fully qualified
tables, limits≤100 и exact counter updates; никаких PUBLIC EXECUTE/table DELETE/
BYPASSRLS/inherited memberships. Нельзя молча расширить InboxRetention или
realtime compactor credentials. Role/config/bootstrap/Settings repr и child env
allowlist проверяются отдельно; API/mail/browser процессы не получают purge URL.

Physical purge исключает active bounded download leases и действующие send pins,
но expiry GET проверяет до ожидания purge. Delete/deadline отменяет unstarted scan
jobs, releases reserves/pins и скрывает bytes до физической очистки. Immutable
digest/provenance/tombstone и promised idempotency metadata переживают удаление
payload; repeated purge не уменьшает meter повторно. Restore не resurrects
deleted/expired media, replay не восстанавливает старый plaintext blob.

Новые visible metadata transitions создают fixed shared `list/thread` refresh в
той же transaction; private per-uploader progress при необходимости personal
stream original member/user/generation. В SSE нет media IDs/filename/digest/
type/body/preview/ticket/scan output. TTL требует bounded resync даже до physical
purge. Read/download/ticket issuance не меняют customer attention или send usage.
Feed backpressure не теряет durable scan proof: сохранять observed result до
отдельной idempotent projection, как у current observed MAX proof; не выдумывать
ready response при rolled-back state+feed transaction.

## Current dependency research и license facts

Версии проверены по primary sources 14.10.2026; при реализации повторно проверить
security/support status и зафиксировать lock, provenance и dependency licenses.

| Компонент | Проверенный текущий факт | Primary source |
|---|---|---|
| ClamAV | Latest 1.5.4, LTS 1.4.6; official Windows x64/ARM64/win32 MSI/ZIP и signatures | [Downloads](https://www.clamav.net/downloads) |
| ClamAV license/resources | GPLv2; running program не ограничен license, redistribution имеет source/license обязанности; Windows recommended RAM 3 GiB+ | [COPYING](https://raw.githubusercontent.com/Cisco-Talos/clamav/clamav-1.5.4/COPYING.txt), [requirements](https://docs.clamav.net/) |
| Signature integrity/update | Signed CVD, sigtool info verification, FreshClam; cvdupdate для private mirror с connected updater | [CVD](https://docs.clamav.net/manual/Signatures.html), [updates](https://docs.clamav.net/manual/Usage/SignatureManagement.html), [mirror](https://docs.clamav.net/appendix/CvdPrivateMirror.html) |
| Scan protocol/limits | INSTREAM framing/limits, PING/VERSION; AlertExceedsMax, timeouts и ZIP-only MaxScanTime caveat | [protocol](https://docs.clamav.net/manual/Usage/ClamdProtocol.html), [pinned config](https://raw.githubusercontent.com/Cisco-Talos/clamav/clamav-1.5.4/etc/clamd.conf.sample), [socket security](https://docs.clamav.net/manual/Usage/Scanning.html) |
| Pillow | 12.3.0 released 01.07.2026, CPython 3.12 Windows wheels; MIT-CMU | [release](https://pypi.org/project/pillow/), [license](https://github.com/python-pillow/Pillow/blob/12.3.0/LICENSE) |
| PNG/TXT inspection | verify не decode; reopen/load; pixel warnings; PNG verify stops at IEND; strict UTF-8 decoding | [Image API](https://pillow.readthedocs.io/en/stable/reference/Image.html), [PNG source](https://raw.githubusercontent.com/python-pillow/Pillow/12.3.0/src/PIL/PngImagePlugin.py), [Python3.12 codecs](https://docs.python.org/3.12/library/codecs.html) |
| Boto3 | Official AWS SDK 1.43.112 released 12.10.2026, Apache-2.0; botocore ≥1.43.112,<1.44.0 | [release](https://pypi.org/project/boto3/), [package/license contract](https://raw.githubusercontent.com/boto/boto3/1.43.112/setup.py), [timeouts/pool/retry](https://docs.aws.amazon.com/botocore/latest/reference/config.html) |
| aiobotocore | aio-libs async project 3.9.2 released 01.10.2026, Apache-2.0; botocore ≥1.43.101,<1.43.107 | [release](https://pypi.org/project/aiobotocore/), [dependency range](https://raw.githubusercontent.com/aio-libs/aiobotocore/3.9.2/pyproject.toml) |
| New AWS async SDK | Experimental per-service clients; current published client list не включает S3; pre1.0 breaking minors | [official reference](https://docs.aws.amazon.com/sdk-for-python/v1/reference/) |
| Private S3 | Block Public Access; presigned URL является bearer token | [private controls](https://docs.aws.amazon.com/AmazonS3/latest/userguide/access-control-block-public-access.html), [presigned contract](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-presigned-url.html) |

Latest Boto3 и current aiobotocore нельзя просто объединить: их botocore ranges
не пересекаются. Выбор — official Boto3 bounded worker либо отдельно совместимый
locked async family. Pillow wheels могут включать native libraries с отдельными
licenses. Separate ClamAV daemon — operational boundary, а не blanket юридическое
заключение об application licensing; notices/redistribution obligations должны
учитываться при packaging, без заявления о legal compliance по этому плану.

## Проверяемая поставка и external runtime gates

| Gate | Новое обязательное доказательство |
|---|---|
| Schema/preservation | Actual previous-head→new-head migration сохраняет все prior hashes/fields, legacy text/hash replay; FORCE RLS/scoped FK/immutable proof/finite bounds/grants проверяются runtime roles |
| Original authority | Two tenants/three accounts/same user in two workspaces; чужие upload/media/tickets404; revoke/scope/role/reinvite/session/MFA/idle после account/IAM/usage/receive/storage waits; no ticket-only authority |
| Body admission | Chunked/no Content-Length/false size, boundary2MiB±1, early rejection до большого receive, concurrent process budgets, disconnect/slow upload; JSON64KiB не расширен |
| Inspection | Real PNG decode, CRC/truncated/oversized/huge pixels/APNG/trailing bytes/MIME lie; UTF-8/controls; filenames/headers; parser crash/resource timeout fail closed |
| Actual antivirus | Установленный official ClamAV + verified fresh DB, clean PNG/TXT и EICAR FOUND через INSTREAM; stale/missing DB, daemon down/error/truncation/limit/timeouts; fake scanner tests не заменяют этот gate |
| Durable transitions | Concurrent PUT/replay: 1 blob / 1 job / 1 reserve; precommit rollback, crash after bytes commit, scan claim expiry/stale owner, commit-before-response; clean proof survives feed503 и idempotent projection |
| Shared cap | Note-vs-upload и два account/process races считают общий current cap; downgrade/renewal не сбрасывает occupancy; exact reserve→retained/release/purge/repeat arithmetic, metadata/row ceilings |
| Download | Ready-only exact bytes/hash, cookie+ticket binds, original auth после I/O, ticket expiry/reuse, bounded slow socket, purge race, no cached/inline/private previews after scope loss |
| Retention/pins | No pin immortality; command expiry/cancel/terminal releases один раз; outcome_unknown не resend/renew; media_expired replay; exact bytes purged, tombstones/counters retained |
| Jobs/roles | Two cold scanner/cleanup workers, lease fencing/fairness; runtime не пишет clean proof и не deletes blob; separate capability/URL/repr/child env, no old maintenance expansion |
| Console | Actual two operators/two tenants/three accounts: upload→quarantine→real scan→download/delete; unavailable/stale scanner, lost response/reload, stale epochs/revoke, RU/EN desktop390px |
| Recovery | Nonempty encrypted separate-DB restore новых blobs/jobs/proofs/reserves/tickets/pins; independent exact meter/guard/role/hash checks, no expired/deleted resurrection; source unchanged и exact cleanup |
| Capacity | RSS native scanner/Pillow/buffers, CPU/temp disk, two API/jobs DB peaks, noisy tenant/slow storage, queue deadlines/backpressure; old FAILED1000-account target остаётся открытым |
| S3/provider позже | Real private storage configuration/checksum/version/orphan/backup semantics и разрешённый live connector media; mocks/local BYTEA не подтверждают их |

Сейчас выполнены inventory/research, отдельные tracked inspection/INSTREAM
компоненты и299 focused tests. Pillow установлен только в отдельной optional
среде, official portable ClamAV проверен и распакован. Две подписанные CVD
проверены, но `main.cvd` отсутствует после official CDN429. Два updater attempts и
точная история описаны в [prerequisites](media-scanner-prerequisites.md).
Clamd/EICAR/реальный antivirus scan не запускались; S3 SDK/bucket/account/key и
новые media PG/schema/routes не созданы. Нужны complete verified database set,
реальный scan и измеренный scanner resource budget. Независимая schema/API работа
продолжается, но `ready` gate закрыт.
Cloud resources/credentials, live account/recipient/messages, merchant и production
deployment требуют соответствующего явного разрешения, когда сценарий конкретен.

Порядок: согласовать ADR/API/ticket/DDL/locks → combined meter и quarantine durable
upload → bounded inspector + real ClamAV integration → fresh authenticated download
→ actual authority/crash/retention/restore/browser gates → M2 typed attachment
message/finite pins/provider contract → M3 private S3/incoming fetch/live proof.
Audio/video/documents/reply-to, остальные connectors, teams/round-robin,
pending/snoozed/cancel, Cloud policies, contact/history/export, full capacity,
production recovery и вся приёмка1–26/A–F остаются обязательной дальнейшей работой.
