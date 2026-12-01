# Inbox realtime, presence и typing: реализованный локальный протокол

**Проверка продолжается.** Этот документ описывает текущие исходники backend,
console, foundation схемы 0026 и добавочного индекса 0027. Он не объявляет завершение этапа D, всего owner scope A–F,
production readiness или поддержки живого провайдера. Итоговые результаты и
границы проверенных сценариев публикуются отдельно в [verification](verification.md).
Предыдущий [дизайн](inbox-realtime-next-plan.md) остаётся историческим планом.

## Назначение и граница данных

Selected account получает SSE-сигнал «перечитать разрешённые данные». Само
сообщение, заметка, шаблон или назначение читаются обычным authorized GET с
актуальными account scope, membership, cookie session и сроками хранения.
Presence предупреждает о совместной работе. Серверные claim/CAS, idempotency,
manual policy, entitlement и provider capability продолжают определять право
отправки независимо от этой подсказки.

Сигнал содержит только выбранный `account_id`, фиксированные причины `reload`,
версию протокола и `synthetic`. В нём нет conversation/message/note/user/member
IDs, названий меток, текста, snippets, previews, destination, команд, hashes или
произвольного JSON. Отдельный authorized presence GET возвращает membership IDs
видимых коллег этого thread; это другой контракт, не содержимое SSE.
`synthetic` определяется текущим account provenance, а не query или клиентом.
Simulator/fake MAX доказательства не подтверждают live MAX или WhatsApp.

## HTTP и SSE

| Запрос | Условия и результат |
|---|---|
| `GET /v1/accounts/{account_id}/inbox-stream?cursor=...` | Cookie-only, `X-Workspace-ID`, bootstrap origin check и current `inbox:read`; ответ `text/event-stream` |
| `POST /v1/conversations/{conversation_id}/presence` | Cookie, workspace, current origin/CSRF; body содержит только state, opaque connection token и sequence |
| `GET /v1/conversations/{conversation_id}/presence` | Current scoped cookie authority; bounded список действующих коллег |

Любой `Authorization` header на этих routes отклоняется с
`cookie_session_required`. API keys, developer и billing_viewer не получают
private stream. Для owner требуется действующее MFA-состояние. Account в
`deleting`/`deleted`, исчезнувшая membership или удалённый scope прекращают доступ.

Console использует `fetch`/ReadableStream: так передаются cookie credentials,
`X-Workspace-ID`, `X-MP-Bootstrap: 1` и `X-MP-Background: 1`. Native EventSource и
WebSocket в этом срезе не используются. Reconnect cursor передаётся в query;
`Last-Event-ID` не является реализованным способом resume. Ответ имеет
`Cache-Control: no-store` и `X-Accel-Buffering: no`.

Существуют следующие frames:

| Event | Data и действие клиента |
|---|---|
| `ready` | `{schema_version:"inbox-stream-v1",account_id,synthetic,connection_token}` и opaque cursor в SSE `id`; после join обязательно выполнить fresh GET bootstrap |
| `inbox.refresh` | `{schema_version:"inbox-refresh-v1",account_id,reload,synthetic}` и новый opaque `id`; объединить причины и перечитать соответствующие разрешённые панели |
| `auth_lost` | Только `inbox-stream-v1` base fields; остановить reconnect и очистить потерявший authority контекст |
| `resync_required` | Те же base fields; сбросить cursor, заново получить `ready`, затем выполнить full authorized GET bootstrap |
| `stream_unavailable` | Те же base fields; показать degraded state и применить bounded retry/fallback |
| `: keepalive` | SSE comment каждые 15 с; не data event и не продвижение cursor |

`reload` — непустой набор из `list`, `thread`, `notes`, `catalog`, `mentions`,
`attention`, `presence`. Backend объединяет максимум 100 durable rows в один
refresh frame. Frame и client parser ограничены 64 KiB. Client принимает только
полностью разобранный frame с точной schema, selected account и allowlisted
fields. Partial/oversize/malformed data не продвигает cursor.

Новый join без cursor начинается с текущих shared/personal heads. Поэтому `ready`
сам по себе не доказывает, что уже загруженный Inbox свежий: изменения между
первоначальным GET и join закрываются повторным GET после `ready`. Повторное
соединение с валидным cursor читает сохранённый хвост обоих потоков. Клиент
обновляет cursor после целого корректного frame; при повторе GET получает
текущее состояние, а не воспроизводит команды пользователя.

До начала SSE expired/missing stream или position ниже floor дают HTTP 410
`cursor_expired`; неправильный cursor, чужое binding или position выше head —
HTTP 422 `invalid_inbox_cursor`. После начала ответа соответствующая ситуация
становится `resync_required` и закрытием. Это явный resync, а не молчаливый jump
через пропущенную историю. HTTP 401/403/404 прекращают текущий authority context;
429/503 используют ограниченный retry, обычно `Retry-After: 5`.

## Cursor и актуальное разрешение

Cursor имеет namespace `ir1`, key identifier и Fernet ciphertext с проверкой
целостности. В зашифрованном payload находятся original tenant/account/user/
session/membership IDs, membership `access_generation`, MFA/recovery generations,
digest исходной cookie, shared/personal stream IDs и positions, workspace policy
position и expiry. Открытых numeric high-water marks клиент не получает. Cookie,
CSRF, фактор MFA и draft text в payload не записываются.

Размер cursor/token ограничен 1024 ASCII characters, decoded cursor payload —
640 bytes, TTL cursor — 1 ч. `INBOX_STREAM_CURSOR_KEYS` задаёт отдельный ring до трёх
различных ключей: первый активный, остальные только для overlap decode. Без
отдельного ring применяется HMAC domain separation от `APP_ENCRYPTION_KEY` с
namespace `messenger-platform/inbox-cursor/v1`. Удаление старого ключа требует
resync; cursor не переносится на другой actor/cookie/factor generation. Console
держит cursor и connection token в памяти текущего контекста.

`stream_cookie_user` проверяет original cookie digest и session, email verification,
logout/revocation, absolute/idle expiry и текущие MFA/recovery generations без
обновления `last_seen_at`. После tenant-side ожиданий final gate вновь проверяет
исходную identity и свежие DB deadlines. Membership generation остаётся scalar
evidence исходного доступа; FK не ссылается на изменяемую current generation.
Reinvite со стабильным membership ID создаёт новый access lifecycle и personal
stream, не оживляя прежний cursor или presence.

Каждая short scope включает timeout 2 с, ожидание pool/IAM/SQL и PostgreSQL
`statement_timeout='2s'`. Poll выполняется каждые 3 с. При исправной сети и healthy
DB это даёт целевую границу обнаружения revoke до 5 с; это не обещание мгновенно
изъять уже записанные TCP bytes. Authority проверяется для bounded batch после
SQL waits, затем transactions/locks освобождаются до network write. Последующий
GET снова проверяет current authority. Перегрузка или зависшее хранилище ведут
к закрытию/degraded state, а не к бесконечному retention старого разрешения.

Network write ограничен 2 с. Ни PostgreSQL transaction, ни account/IAM/stream lock
не удерживаются во время сетевого ожидания или 3 с sleep. Background SSE,
presence heartbeat/GET и автоматические GET с `X-MP-Background: 1` не продлевают
login idle timer. Автоматический background POST panel-seen также не обновляет
`last_seen_at`; current cookie/origin/CSRF/scope checks сохраняются. Heartbeat не
продлевает connection hard deadline. Явные foreground действия пользователя
остаются отдельным сценарием.

Каждые 30 с stream выдаёт coalesced expiry refresh всех панелей без новой durable
event row: body retention и права по времени могут измениться без writer.
Console при hidden page или native `navigator.onLine===false` отменяет stream/retry
и ставит `paused`, сохраняя cursor и независимые drafts. Background refresh/presence
не стартуют offline. Возврат visible+online открывает одно соединение за новым
`ready` barrier; дубли online events не создают параллельных reconnects. Timeout
начала15с, inactivity watchdog45с и hard watchdog310с сохраняются: native online
является hint и не обнаруживает все сетевые разрывы. Reconnect использует backoff с jitter до30с.
Degraded fallback и background watchdog остаются bounded и non-touch; они не
превращают недоступный stream в подтверждение свежести.

## Durable state и порядок блокировок

В 0026 добавлены пять tenant-scoped таблиц:

| Таблица | Что сохраняет |
|---|---|
| `inbox_refresh_streams` | Один shared stream/account и personal stream/original member+user+generation, monotonic head/floor, retained counts и counted marker |
| `inbox_refresh_events` | Append-only scoped sequence, fixed reload bitmask 1..127, synthetic/time metadata; без body/actor/resource payload |
| `inbox_realtime_budgets` | Workspace counters, policy version 1 и monotonic coalesced `policy_sequence` |
| `inbox_stream_connections` | Original session/member/user/generation и MFA/recovery generations, stream references, finite lease/version/process evidence |
| `inbox_presence` | Одна строка на connection, текущий thread, last heartbeat sequence, viewing/typing state и expiry |

Все пять имеют FORCE RLS, transaction-local tenant policy и scoped FKs. Runtime
получает SELECT/INSERT и нужный UPDATE; events разрешают только SELECT/INSERT.
Runtime не получает blanket DELETE/TRUNCATE/TRIGGER. Identity, fake provider,
ingress и обе maintenance роли не получают чтение этих таблиц.

Миграция 0027 добавляет только partial B-tree index
`ix_max_result_projection_pending` на
`message_attempts(tenant_id,account_id,created_at,id)` с predicate
`result_evidence @> '{"proof_version": 1,"projection_pending": true}'::jsonb`.
Она не меняет строки, functions, grants или пять таблиц0026. Recovery выбирает
только сохранённые observed proofs, ожидающие projection, с таким же fixed
predicate; завершённая история не входит в этот индекс. Проверка фактического
плана и сохранности после применения выполняется root отдельно.

Обычный domain writer использует account mutex, затем нужные conversation/resource
locks, sorted IAM rows и prepared stream rows; subscription/period/domain usage
и private resource meter идут после stream preparation, а realtime budget —
последним новым workspace mutex. `prepare_stream` не берёт budget lock. Новая
строка stream сначала `is_counted=false`; late charge резервирует capacity один
раз, а deferred guard запрещает commit uncounted stream и отсутствующий append
slot. `append_refresh` использует уже prepared stream и не делает commit.
Domain change и его reload hint фиксируются одной SQL transaction.

Разрешено узкое исключение shared-only worker: stream можно подготовить поздно,
даже после domain usage, если worker уже держит **exclusive account
`FOR NO KEY UPDATE` mutex**. Все stream mutators и compactor начинают с этого
account; другой владелец того же account не может держать конфликтующий stream,
а streams другого account не пересекаются. Исключение не позволяет получить
новый account/IAM lock или global creation mutex после usage. Personal/private
HTTP mutations готовят streams заранее. Redis/HTTP/provider I/O внутри этих
transactions нет.

Финансовые writers сохраняют существующий workspace/subscription→allocation/
account порядок. Они поздно увеличивают только `budgets.policy_sequence`, без
N-account fanout и новых account/IAM/stream locks. Cursor хранит этот epoch;
следующий authorized batch синтезирует `list/thread/attention` invalidation и
продвигает policy position. Это coalescible policy hint, не финансовый журнал и
не расход event-row budget. Time-based policy дополнительно проверяется GET/
admission/dispatch, даже если expiry job ещё не материализовал переход.

Под account mutex sequence соответствует порядку commit этого account.
Timestamp не используется как cursor: равные timestamps не теряют изменения.
Shared и personal positions независимы; личный seen/mention ACK другого member
не продвигает чужой personal stream. Public customer event sequence, private
command receipts и financial journals сохраняют свою прежнюю семантику.

## Writer inventory и случаи без отдельной записи

| Writer в исходниках | Durable invalidation |
|---|---|
| `main.py` message admission | Shared `list/thread/attention` вместе с новым принятым message/outbox; replay не повторяет admission |
| `worker.py` result projection/recovery | Shared `list/thread/attention` с status/attention/event projection; observed MAX proof сначала сохраняется отдельной capture transaction |
| `provider_inbox.py`, `max_raw_ingress.py` | Shared `list/thread/attention` с новым incoming/status projection; duplicate/no-op не создаёт новый domain effect |
| `inbox_control.py` assignment/claim/manual/status | Shared `list/thread/attention/presence` с принятым CAS change |
| `inbox_notes.py`, `inbox_catalog.py` через collaboration core | Shared `list/thread/notes/catalog/mentions/attention` с private command commit; metadata receipt/body не копируются в stream |
| `inbox_attention.py` panel-seen | Personal `list/attention` только при продвижении original member marker |
| `inbox_search.py` mention-seen | Personal `mentions` при первом ACK original target generation |
| Presence heartbeat/stop | Shared `presence` при visible state/expiry change; initial stopped tombstone может не создавать signal |
| `management.py`, `max_connections.py` lifecycle | Shared `list/thread/attention/presence` при account/connection transition |
| `billing.py`, payment/refund apply/routes и worker billing expiry | Workspace policy epoch в той же domain transaction |

IAM/session/logout/MFA/account-scope revoke не требуют широкого public event или
fanout к каждому connection: следующий short scope/current presence GET проверяет
current authority и исключает потерявшие доступ исходные sessions.

Private body expiry и sealed private purge не добавляют private payload в новый
журнал. GET скрывает expired/redacted body по действующим правилам, а 30 с expiry
refresh заставляет открытые панели перечитать его. Compaction/lease expiry тоже
не становятся customer message/webhook. Natural ACK по-прежнему не создаёт
публичный domain event. Replay/no-op не должен считаться новой командой или send
usage. Периодический metadata hint может coalesce несколько фактических изменений;
это feed обновления состояния, не архив каждого пользовательского действия.

## Budgets, floors и sealed compaction

| Ограничение | Значение |
|---|---:|
| Retained events/account, shared+personal вместе | 100000 |
| Retained events/workspace | 1000000 |
| Metadata capacity/workspace | 128 MiB |
| Retained streams/workspace | 10000 |
| Retained connections/workspace | 1000 |
| Retained presence rows/workspace | 1000 |
| Active connections/original session | 2 |
| Active connections/member generation | 6 |
| Active connections/workspace | 200 |
| Open connections/backend process | 1000 |

Каждый retained event стоит **128 logical metadata budget units** при policy
version 1. Это versioned engineering accounting, а не измеренный размер строки
PostgreSQL, диска или private UTF-8 content. `retained_bytes=event_rows*128`;
stream rows соответствуют `next_sequence-retained_floor`. Старый Inbox storage
meter и оплаченные send/account/operator allocations этим счётчиком не заменены.
Retained lease/presence INSERT guards дополнительно считают реальные scoped rows
под late budget lock, даже если helper counter ошибочно занижен.

Переполнение capacity или sequence даёт 503 `inbox_stream_unavailable` с rollback
ещё не принятого domain change. Active-connection/rate limits дают 429. Worker
обрабатывает storage backpressure bounded retry; это не разрешение повторить
неопределённый внешний provider effect.

Целевой event retention — 24 ч. При account/workspace event pressure compactor
может удалить более молодой **старейший непрерывный префикс**, атомарно увеличить
floor и уменьшить точные counters. Head не уменьшается. Cursor ниже нового
floor требует410/resync. Поэтому24ч — target, не безусловная replay guarantee.
Empty personal streams собираются лишь после 24 ч idle и без connection references;
stream-row pressure может оставаться 503 до появления eligible idle rows.

Отдельная роль `messenger_inbox_realtime_maintenance` создаётся safe NOLOGIN;
для local jobs допускается отдельно provisioned safe LOGIN без наследования,
superuser/BYPASSRLS, CREATE-role/DB или table privileges. Её credential передаётся
jobs через `INBOX_REALTIME_MAINTENANCE_DATABASE_URL`, не API, console или mail.
Единственная новая capability — `public.inbox_realtime_compact(uuid,integer)`;
PUBLIC/runtime EXECUTE отозван. Исходная `messenger_inbox_maintenance` сохраняет
только прежний `inbox_purge_expired`, не получает compaction; новая роль не
получает private purge.

Sealed function имеет fixed search path, qualified tables, exact tenant и
`batch_limit` 1..100. Она выбирает ограниченный набор candidates, берёт ordered
account `NO KEY UPDATE SKIP LOCKED`, affected stream и exact lease/presence locks,
затем budget; после budget новые lower locks не берутся. Суммарно удаляется
не более 100 rows за вызов. Возвращаются только deletion counters и released
metadata units; функция не принимает resource body или arbitrary SQL.
Jobs wrapper использует pool 2/no overflow, SQL timeout 2 с, outer timeout 2.5 с,
5 с per-tenant due interval и bounded local due cache 1000 entries.

## Presence и защита от задержанных heartbeat

Connection имеет soft lease 30 с, renew на authorized stream batch и hard lifetime
5 мин; закрытое/истёкшее соединение не может ожить. Actor/session/factor generations,
stream references, process и hard deadline immutable. После hard expiry нужен
новый join/token.

Heartbeat body: `{viewing:boolean,typing:"none"|"reply"|"note",
connection_token:string,sequence:integer}` без draft text. Sequence 1..2^53−1
монотонна **на connection через все выбранные thread paths**. Повтор/задержанный
меньший sequence возвращает current receipt, не применяя stale state. Обычное
продвижение ограничено одним heartbeat за 5 с; stop viewing/typing допускается
раньше. Reply typing требует текущего права send/ownership/manual policy и
entitlement/capability; note typing требует текущего `inbox:write`. Это проверяется
повторно после ожиданий перед commit.

View TTL≤30 с, typing TTL≤8 с. Строка с остановленным/expired presence остаётся
tombstone, пока connection live: удаление её last sequence позволило бы старому
запросу создать новую строку и воскресить typing. Compactor удаляет presence
только после closed/soft-expired/hard-expired connection. Это также ограничивает
время сохранения tombstone и retained row count.

Presence GET оценивает bounded candidate sessions (до 1000 authority snapshots)
до final cap 20 items, фильтрует original user/member/generation/session, current
MFA/recovery, cookie-session deadlines, scope, role, view/connection expiry и
current typing policy. Свои membership rows исключаются; несколько sessions
коллеги coalesce по membership. Возвращаются `server_time`, TTLs и `has_more`;
contact names, factors и draft text не возвращаются. Console вычисляет local
remaining TTL от server time и убирает истёкшие подсказки. У скрытой вкладки,
потерянного focus, открытого dialog или отсутствия activity 60 с viewing прекращается.

## Текущий статус проверки и незакрытая работа

Ранний выбранный локальный subset прошёл: **109 selected passed за 112.15 с** в
`work/realtime-max-proof-second.log`. В него входят background POST seen без idle
touch, актуальная MAX typing policy и fair обработка pending raw receipts.
Следующие full/focused результаты перечислены ниже; это не production acceptance.

**P1 observed MAX proof при feed503 исправлен и проверен в этом subset.** Ранее
после POST синтетического MAX adapter `provider_accepted result_evidence`
откатывался вместе с поздней feed projection. Теперь first observed proof
фиксируется отдельной capture transaction, переживает feed503 и затем
обрабатывается idempotent projection. Cold default и injected recovery paths
не повторяют POST; rotation до/после capture не отменяет границы original claim
и не превращается в разрешение нового send. Это исправление external-result
capture, не изменение семантики `reply_confirmed_at`. Оно вошло в baseline1616 и
current full1621. Synthetic checks не подтверждают live MAX.

TEST находится на 0027. Контроль 0026→0027 сохранил 79 прежних tables / 40868 rows,
все counts и hashes прежних полей; единственное исключение — migration revision.
Добавлен только индекс, новых таблиц нет. Owned scratch migration target удалён;
точные результаты находятся в `work/realtime-test-0027-upgrade-report.json`.
Предыдущий0025→0026 preservation был отдельной проверкой. DEV обновлён0025→0027:
**74 prior tables/4421 rows**, counts/hashes всех прежних fields и old financial/
collaboration definitions сохранены; исключена только revision, пять новых таблиц
были пустыми до actual fixtures. Evidence: `work/realtime-development-upgrade-report.json`.
Schema drift check: **No new upgrade operations detected**
(`work/realtime-schema-drift-check.log`). Это отдельное upgrade preservation evidence.

Новый encrypted nonempty restore0027 **8e5cc11472954b96bc16034151b7cdd8** проверил
**79 tables/7381 rows/66 FORCE RLS** и все пять realtime таблиц:
streams66/events278/budgets33/connections8/presence5. Подтверждены encrypted
roundtrip/snapshot/canonical hashes, migration replay, sealed roles, meters/floors,
rollback probes и exact0027 pending-result index columns/predicate/valid/ready.
Source/all row hashes unchanged, clone удалён. Evidence:
`work/realtime-backup-restore-final.log`, `work/realtime-restore-index-report.json`.
Это local stopped-writer restore, не off-site/production recovery.

Неудачные попытки сохранены отдельно. Первый широкий backend запуск имел 80
passed и 17 fixture errors из-за `.raw` ASGI header casing; fixture исправлен
через `name.lower()`, production authentication этим исправлением не менялся.
Предварительный auto-head 0027 до freeze остановился на SQLAlchemy JSON-colon
bind parameters: transactional DDL откатился, TEST остался 0026, тесты в этой
попытке не запускались и DB changes не применились. Literal исправлен; compile
regression проверяет точное совпадение модели/static DDL и отсутствие bind
parameters. Ни одна из этих остановленных попыток не объявлена PASS.

Focused UI запуск из 22 проверок завершился **20 passed / 2 failed за 20.6 с**
(`work/realtime-ui-focused-first.log`). Исправлены test-only timing barriers:
startup activation завершён до измерения polling, а410 barrier начинается после
фактического410, не предшествующего EOF. Повтор **22 passed за20.5с**. Первый
full UI дал216passed/3failed из-за неоднозначного старого selector `role=status`:
он находил одновременно success и новый feed indicator. После уточнения трёх
selectors full UI прошёл **219 passed за2.8min**, build/TypeScript passed;
production поведение отправки этими test fixes не менялось. После actual offline
failure ниже изменено runtime network handling; focused repeat с двумя новыми
offline cases прошёл **24 passed/20.1s** (`work/realtime-ui-offline-focused.log`).
Он проверяет initialoffline zero-feed/reads, pause queued reads/presence, cursor/
draft preservation, новый ready и duplicate-online coalescing. Final current console
`0c38df4` прошла **222 mock UI checks/3.0min** (`work/realtime-ui-full-current.log`),
включая stranded-stream/45s watchdog case. TypeScript/build PASS:
**205ms/65 modules**, JS500.21KB/gzip144.07KB с >500KB chunk warning
(`work/realtime-console-build-final.log`).

Первый full Python для этой замороженной версии прошёл **1616 passed,0 skipped,
7 warnings,1521.72с** (`work/realtime-python-full-first.log`). Это результат до
следующего исправления fairness, не его доказательство: ревью нашло, что oldest
pending observed MAX proof у заполненного account A может блокировать free B
в том же workspace. Выбор доLIMIT и fresh recovery guards исправлены. Последний
focused PostgreSQL run — **102 passed/100.10s**
(`work/realtime-fairness-focused-final.log`), включая две actual READ COMMITTED
snapshot races: candidate query возвращает1account, fresh follow-up0 при concurrent
capture/projection, без повторного send/reservation loss. Current full Python прошёл
**1621 passed,7 warnings,1537.14s (25:37)** (`work/realtime-python-full-final.log`).
Python source unchanged since `003dd20` и совпадает с current `0c38df4`;
предупреждения остаются existing deprecations.

Первый actual7-case browser run — **6 passed/1 failed/2.7min**
(`work/realtime-real-e2e-first.log`). Realtime case при native offline оставлял connected
indicator до strict5s failure; до root-owned cold API2 restart он не дошёл. Это
неуспешный whole-suite run. Offline fix имеет focused24 UI evidence выше. Controller report
`work/realtime-real-e2e-controller-first-report.json` подтверждает all7 Job trees
active0, PIDs reaped и ports8000/8001/5173 free. Peak client connections45 включает
один transient admin sampler, TEST0; это observation первого failed functional run,
не capacity/SLA/graceful-drain proof.

Второй actual run тоже дал **6 passed/1 failed**
(`work/realtime-real-e2e-second.log`): offline assertion прошёл, exact owned API2
cold restart состоялся, но новая note не появилась за15s. Stale connected indicator
пропускал barrier до нового ready, half-open Vite proxy задерживал downstream EOF.
Scoped proxy fix закрывает downstream при premature upstream abort/error/close,
сохраняя normal end; actual test ждёт новое ready. Добавлен отдельный stranded-stream/
45s watchdog mock case. Durable data loss этими failures не установлен.

Третий actual run прошёл **7/7 за2.7min**, realtime case **32.0s**
(`work/realtime-real-e2e.log`). API1 mutation→API2 stream, typing, offline/reconnect,
cold cursor replay/fresh ready bootstrap, draft retention и scope revoke проверены.
`work/realtime-real-e2e-controller-report.json` подтверждает old API2 tree0/new health,
все8 owned role trees→0/direct handles reaped, cleanup_errors empty и свободные
8000/8001/5173. Sampled client peak45 включает1sampler,TEST0, app pool ceiling50.
EN screenshots1440px/390px просмотрены без geometric overflow; RU functionality
проверена до EN screenshots. Local functional result не заменяет capacity/SLA или
graceful-drain proof.

Clean `31ff0e9`/schema0027 owned2API+2jobs smoke
`3cda710c58c14d5392764f4694f25b2d` прошёл **30/30**:4 logical accounts,10.0/s за3s,
15/15 perAPI,0errors/lost/duplicates/HMAC failures,30 unique signed webhook events,
outbox done/provider_accepted/committed usage, period/quota30committed/0reserved.
API p95/p99 **154.706/158.222ms**, webhook creation-to-sink conservative upper-bound
p95/p99 **122.282/127.551ms**; definition/limits — [verification](verification.md).
Queue peaks4send/1webhook, oldest0.469539s, drain0.504s. Все4 direct owned PID reaped
и независимо отсутствуют, listeners59164/59165 отсутствуют;
exit1 — forced termination, не graceful-drain proof.
После exact fixture cleanup все79 table counts/hashes7381rows и payment/financial/
collaboration/realtime protection definitions совпали с encrypted backup8e5cc114…
(`work/realtime-post-smoke-preservation.json`). Локальные gates этого realtime-среза
закрыты. Shared-host smoke с параллельным dependency download не подтверждает capacity.

Source audit Vite logger нашёл потенциальный вывод URL query в proxy errors;
фактической утечки первого actual run не установлено (root inspection count0).
Redaction удаляет все query fields, сохраняя Error identity/остальные diagnostics.
`npm run test:config` прошёл **7 standalone Node checks/348.6ms**
(`work/realtime-vite-proxy-check-final.log`): redaction, normal SSE piping и premature
close/error/aborted handling. Ранние2 logger checks/648.7ms сохранены отдельно;
third actual unavailable-API2 retry дал4redacted proxy error lines и0lines с
stream+cursor. Это scoped actual check и config evidence, не полный production log audit.

Прежние 0025 acceptance numbers относятся к предыдущему срезу и не перенесены
автоматически на 0027.

Остаётся полный owner scope A–F: live onboarding/операционные approvals и другие
connectors; private media/upload/scanning/reply-to (M1 design + ignored Pillow
prototype review, feature и antivirus-ready gate не implemented); teams/round-robin, pending/
snoozed, cancel и остальные Inbox flows; commercial/provider billing operations;
production/off-site restore, soak/fault, release/canary/rollback и capacity economics.
Старые три FAILED 1000-account capacity targets остаются FAILED/open. Bounded
realtime budgets, synthetic tests и локальные HTTP-сценарии не подтверждают эти
targets, реальные provider accounts или завершение коммерческой платформы.
