# Private Inbox collaboration — локальный контракт0025

Реализован и проверен локальный срез notes/mentions/labels/saved replies/search и
attention на схеме 0025. Подтверждены 197 UI checks/build, все 6 actual API/PostgreSQL/
jobs/browser cases, nonempty encrypted restore и owned-process messaging smoke.
Финальный full Python прошёл:1505 passed,0 skipped,7 warnings,1245.52s.
Подробные и исторические результаты публикуются в [verification](verification.md).
Полный D и цель A–F остаются открыты: media/uploads/reply-to, authorized realtime,
presence/typing, teams/round-robin, pending/snoozed/cancel, provider policies,
contacts/history/export и реальные provider accounts сохраняются в owner scope.

## Данные и права

Одиннадцать таблиц `inbox_*`/`conversation_labels` отделены от customer messages,
outbox, usage, provider inbox и public events. Все имеют tenant FORCE RLS и
composite tenant/account/conversation/member-user FK. Runtime читает/добавляет
immutable revisions, mentions и command journal; UPDATE/DELETE этих записей ему
не выданы. Parent version и current revision проверяются deferred triggers.

Новые `inbox:read`, `inbox:write`, `inbox:manage` существуют только для cookie
session. Owner/admin/supervisor читают, пишут и управляют account catalogs;
operator читает и пишет. Developer/billing_viewer и API keys не получают private
действия, bodies/snippets, labels, attention или private filters. Existing public
message/status API сохраняется. Scoped manager не получает workspace-wide resource
counts: `/v1/inbox-resources` доступен только owner/admin с `all_accounts`.

Membership ID сохраняется существующей системой приглашений, поэтому вместо
переписывания глобальных FK введено `memberships.access_generation`. Новый участник
начинает с 1; reactivation revoked→active увеличивает его ровно на 1, даже если
caller не указал новое значение. Note author, structured mention target и personal
read/mention receipts сохраняют исходное поколение. Новый период доступа не
наследует старые private receipts и право автора; current scoped manager может
редактировать любую доступную заметку. Это поколение нового private протокола,
а не заявление о завершении всех lifecycle требований старых public commands/keys.

## Заметки и упоминания

Текст plain UTF-8: 1–4000 chars, ≤16000 bytes, non-whitespace, без NUL/surrogates.
HTML не выполняется; `@text` не создаёт mention. В запросе передаются до 10 уникальных
membership UUID. Target должен сейчас читать этот account, иметь current generation
и не быть revoked. Любой неверный target даёт scoped 404; все изменения, counters,
revision, mentions, journal и audit откатываются вместе.

Create получает независимый `note_sequence` и version1. Edit append-only создаёт
следующую revision с CAS. Operator меняет только свою заметку из текущего поколения;
manager — любую в current account scope. Redact терминален: скрывает текст всех
версий в ordinary reads, поиске и очереди mentions; edit не восстанавливает body.
Redact не освобождает retained bytes. История остаётся tombstone после expiry/purge.

Каждая note revision имеет срок 30 дней. Read проверяет свежие DB clock и original
cookie/session/MFA после query и identity waits, до построения body/preview. Mention
queue содержит только current non-redacted unexpired revision и original target
generation. Natural seen ACK монотонен и не создаёт public event/provider receipt.
Интерфейс подтверждает каждое конкретное упоминание по его UUID из receipt,
а не по note UUID: новая revision с новым mention edge требует отдельного seen.
Auto-ACK происходит только после показа authorized current note при видимой
странице без открытого dialog; ручной ACK остаётся отдельным действием.

## Labels и saved replies

Account labels: name ≤64 chars/256 bytes; uniqueness key = NFKC(trim(name)).casefold,
bounded после нормализации. Color — gray/red/orange/yellow/green/blue/purple.
Create/edit/archive manager-only, version/CAS. Assigned operator или manager меняет
до 20 labels диалога через отдельный `labels_version`; control version/send policy
от этого не меняются. Archived label сохраняет существующую связь; новый attach или
повторный attach после снятия запрещён. Catalog limit — 1000 labels/account.

Saved reply title ≤120 chars/480 bytes, body ≤4000 chars/16000 bytes. Manager catalog
mutations append immutable revisions с отдельным CAS; limit1000/account. Archive
скрывает snippet, но сохраняет revisions/bytes. Active revisions не истекают;
после archive payload purge возможен через 30 дней. Это операторский plain-text
snippet: preview → append/replace/cancel в draft → отдельное manual send. Он не
подтверждает WhatsApp Cloud template approval и сам не вызывает provider или usage.

## Три разных состояния attention

Panel read хранится для membership+generation. POST seen принимает конкретный
existing live inbound sequence, реально показанный интерфейсом. GET, polling,
history import, заметка, outbound status и mention seen не отмечают panel read.
Маркер — max(old, requested), поэтому более новое incoming не исчезает при late ACK.
UI использует видимость страницы и сообщения; background summary не маркируется.

`needs_reply` = last live inbound > last answered inbound. Новый live outbound
сохраняет `reply_covers_incoming_sequence` под account/conversation mutex в момент
admission. Queued/failed/expired/canceled/outcome_unknown не очищают needs-reply.
Только verified provider_accepted/delivered/read advances max сохранённого coverage.
Новый incoming после admission остаётся pending. Подтверждение сохраняется с
message identity в immutable `reply_confirmed_at`: late failed receipt не отменяет
уже подтверждённый ответ и не зависит от будущей event-log retention. Provider read
сохраняет прежнюю delivery-evidence семантику и не равен panel/mention read.

Resolved conversation не открывается автоматически от incoming. Needs-reply может
быть true при resolved; UI предлагает явное reopen перед новым customer reply.

## Command receipts и lock waits

Порядок private writes: account → conversation → mutable object/marker → actor и
targets membership UUID ascending → subscription/current period → workspace resource
usage. Immutable snapshots читаются без FOR UPDATE: PostgreSQL row-lock требует
UPDATE privilege, а account mutex плюс immutable guard сохраняют их identity.

Hash включает exact body, action/resource IDs, actor user/member/current generation.
Session ID сохраняется как evidence, но не меняет intent: новый cookie session того
же участника может восстановить lost response. Scope+key уникален по account и
command family. Replay проверяется после current authorization, до нового CAS,
mutation policy и budget. Frozen response содержит только IDs/version/synthetic и
никогда private text. Expired retained key после minimum7days даёт
`idempotency_expired`, а не новый эффект. Audit также хранит только metadata.

Перед ACK `SET CONSTRAINTS ALL IMMEDIATE` проходит deferred FK/revision/proof waits,
затем повторяется original identity и при необходимости content deadline; commit
происходит до HTTP receipt. Signed synthetic internal intake дополнительно проверяет
current connector credential под SHARE и свежие DB clock после projection/FK/deferred
waits, в том числе перед duplicate ACK.

## Meter policy1 и bounded retention

Это частичный **logical retained Inbox UTF-8 meter**, не physical PostgreSQL/WAL,
media/profile/message-global usage. Workspace byte cap берётся из действующей
subscription, но occupancy не сбрасывается на периоде. Internal notes/catalog reads
и writes сохраняются при financial suspension, если хватает storage/row budgets;
customer send остаётся под прежними billing/ownership fences.
Billing `storage_bytes_limit` ограничивает эту измеренную часть; она не означает,
что media, profiles и весь message/event storage уже включены в общий meter.
Resource aggregate доступен только current cookie owner/admin с `all_accounts`;
scoped manager/operator не получает totals других account scopes.

Точная формула: сумма `original_content_bytes` всех не purged note/reply payloads
(note body; reply title+body UTF-8) плюс сумма `retained_metadata_bytes` immutable
changes. Последняя величина — bytes canonical JSON с sort_keys, separators `,`/`:`,
ensure_ascii=false: change/tenant/account IDs, sequence, command_scope/key/hash/action,
object_version, actor user/member/session IDs, resource IDs, frozen response_snapshot
и resource_metadata. Timestamp/synthetic и дублирующие parent/index representations
не входят. Каждая принятая label name/color version хранится один раз в
resource_metadata; короткий rename не выдаёт фиктивное освобождение старого имени.
Backup verifier независимо реконструирует bytes/counters и canonical metadata.

Workspace limits: notes100000, revisions500000, mentions1000000, personal read+
mention receipt markers200000, changes1000000. Counters сохраняют tombstone rows.
Archive/redact не освобождают bytes; bounded безопасный tombstone command разрешён
при over-cap и учитывает новые metadata bytes, при этом row budgets продолжают
действовать. Новые положительные content/catalog additions over-cap запрещены.

`messenger_inbox_maintenance` — отдельная capability. Миграция создаёт NOLOGIN role;
локальный launcher явно provisions safe LOGIN без superuser/BYPASSRLS/role membership,
schema CREATE или table privileges. Только jobs получает её отдельный URL; API,
mail workers, browser/console и load API children его не получают. Worker startup
проверяет exact role/capability, turn вызывает только sealed
`public.inbox_purge_expired(tenant_uuid,limit≤100)` с фиксированными search_path и
qualified tables. PUBLIC/runtime/identity/fake/ingress EXEC отозван.

Purge выбирает ≤100 eligible revisions/accounts, берёт account mutex UUID ascending
с SKIP LOCKED, затем общий meter. Просроченные body/title физически становятся NULL;
сохраняются hash, original byte count, actor/version/timestamps и tombstones. Только
реально очищенные bytes атомарно уменьшают meter; повтор не освобождает их снова.
Один scheduled turn ограничен 100 revisions и 2s statement timeout, следующий
продолжает durable работу. Metadata deletion/backup lifetime/off-site recovery и
полный production retention runbook остаются отдельной незавершённой F работой.

## Bounded search и UI

Generated stored `simple` tsvectors/GIN для messages, note bodies и saved reply
title+body. Plain query ≤160chars/640bytes/16terms, без raw tsquery/regex. Search
выдаёт typed message/note hits (≤50/page); scopes, current revision, redaction и
expiry фильтруются до LIMIT. Cursor — navigation, не authority; fingerprint включает
query/account/scope/current membership generation. Private conversation filters
также привязаны к effective account IDs; прежние API-key cursors совместимы.

Cookie conversation reads берут scoped account SHARE перед IAM, page decoration
выполняется тремя bounded queries вместо N+1. Note-only match expiry проверяется
после final identity; при истечении первая page один раз перечитывается и stale
matches не попадают в items/cursor. Строго ограниченный read не превращается в
неограниченный loop по истории.

RU/EN UI разделяет customer draft, private note draft, catalog actions и frozen
retry keys. Workspace/account/thread/session/CSRF context changes, current401/403/404
очищают private bodies/drafts; поздний старый ответ не восстанавливает их. Conflict
feedback сохраняется после automatic reload до явного нового действия. Saved IANA
timezone берётся из cookie bootstrap, используется явно; отсутствующее/неверное
значение отображает stated UTC fallback независимо от browser timezone.

Public customer message view принимает existing legacy `destination.chat_id` и
нормализует его в typed chat address без преобразования opaque string в Number.
Typed и legacy поля одновременно, числовой legacy ID или malformed UTC остаются
unconfirmed; совместимость не расширяет private API-key permissions.

Panel read flights имеют собственные AbortController/generation. StrictMode
cleanup отменяет и отсоединяет предыдущий flight: remount сразу получает новый
initial read, вместо ожидания polling5s. Read lifecycle отделён от frozen mutation:
unknown response сохраняет original body/key/version до подтверждённого replay.

Fresh notes refresh заменяет уже загруженное окно свежими server pages, не оставляя
old off-page plaintext в union cache после чужой redaction/expiry. Current focused
note читается отдельно. Открытая history перечитывает loaded revisions даже при
fresh current revision: истечение v1 не оставляет её body на экране, когда v2 жива.
Оба окна ограничены 500 items; один refresh использует до 5 pages с limit≤100 и
общий 15 s read deadline. Next cursors и descending sequences/versions проверяются.
Read failure/context denial скрывают старые bodies, а не возвращают stale cache.

В account label catalog есть отдельное read-only действие «Фильтровать диалоги»
для current authorized label, включая архивную метку с retained thread links.
Оно работает для operator без manager mutation privileges, сохраняет scoped
label option и начинает новый conversation query без старого cursor, queue/status/
unread/needs-reply ограничений. Это позволяет найти labelled thread вне текущей
page/queue/status; смена account/workspace/session удаляет прежний scoped option.
Действие недоступно при unresolved catalog command, чтобы сохранить его frozen intent.

## Forward migrations

0022 добавляет private schema и deterministic attention/coverage backfill без
переписывания message IDs/public hashes/statuses/outbox/payment/refund facts.
0023 сохраняет confirmed reply proof после поздней ошибки доставки. 0024 исправляет
recursive JSONPath receipt CHECK (keyvalue применяется только к objects).
0025 не сканирует message history при private counter/label update с неизменным
incoming/answered, сохраняя полную проверку message/attention writes.
Применённые 0018–0021 не переписываются. Это stopped-writer local rehearsal;
zero-downtime/production compatibility не объявлена доказанной.

## Подтверждённые локальные результаты и оставшийся D

Final UI: **197 passed и build**. Actual **6/6 cases за 2.2 min**, включая новый
collaboration case 23.5 s: два operators, два tenants и три accounts, lost note
receipt после actual commit и same-key replay, revisions/structured mention,
labels/search/saved reply preview, отдельный manual send, attention и account/
role/scope revoke. Safe RU desktop и narrow EN flow относятся к synthetic данным;
никаких live MAX/WhatsApp сообщений этот результат не подтверждает.

Stopped-writer DEV upgrade 0021→0025 сохранил 63 tables / 2421 prior rows/fields.
Отдельный nonempty encrypted 0025 restore проверил 74 tables / 4421 rows / 61 FORCE RLS,
24 collaboration triggers, 25 scoped FK и 11 непустых новых tables, immutable provenance,
role/capability boundaries, exact byte/counter meter, sealed purge и canonical
hashes. Source unchanged; exact marked temporary restore database удалена.

Clean e38741f/schema0025 owned 2 API + 2 jobs smoke
`7667d811217a48c9bc7bbdd2ed66a09b` прошёл 30/30 на четырёх synthetic accounts:
15 requests per API, 10.0/s, 0 errors/loss/duplicates/reservations, 30 stored/
provider_accepted/committed usage/signed webhooks. API p95 114.328 ms, webhook
event-creation-to-sink upper-bound p95 127.277 ms, drain 0.538 s. Own 4 PID absent после
reap и exact fixture cleanup; все 74 source hashes совпали с snapshot
`5e4a6bed96e444769b54f70fb0325f1d`. Это messaging regression, не private collaboration
load, 1000-account capacity или live-provider proof.

Предыдущий actual 6-case run имел 5 PASS / 1 refund503 из-за исчерпания local PostgreSQL
slots при default 10+10 pools. Локальный `up` ограничен API/jobs 6+0: runtime 16,
identity 8, fake 4, ingress 4, maintenance 2, total 34 с mail pools; observed 30 own DEV
connections. Production defaults не изменены. Final 6 cases прошли после restart;
все старые 5 и bounded 5 launcher children отсутствуют, ports 8000/5173 свободны.
Windows terminate/reap не является доказательством graceful provider drain;
исходный failure и исторические проверки остаются в verification.

Финальный full Python остаётся pending до завершения root run. Следующий
[realtime/replay план](inbox-realtime-next-plan.md) — только дизайн, его SSE/WS
ещё нет в runtime. Media quarantine/scanning/uploads/private download/reply-to,
presence/typing, teams/round-robin, pending/snoozed/cancel, Cloud policies,
contact/history/export, production/off-site retention и разрешённый live scenario
не закрываются polling, новыми notes или synthetic delivery. Полный acceptance1–26
и A–F требуют дальнейшей реализации и отдельного доказательства.
