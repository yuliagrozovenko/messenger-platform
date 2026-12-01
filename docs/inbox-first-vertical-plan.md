# Первый durable shared-inbox vertical — план 11.10.2026

Это исходный план среза D, сохранённый как история проектирования. Реализация
первого среза описана в [текущем контракте](inbox.md), результаты — в
[verification](verification.md). План не означает закрытие всего этапа D.
Основание: [owner brief, разделы 6/12/18](owner-brief.ru.md), текущие модели/API,
console и synthetic MAX vertical. Текущий общий набор 680 Python проверок, restore
39 таблиц/28 FORCE RLS и локальные browser/HTTP проверки подтверждают существующее
ядро C/B/F. Они не проверяют shared inbox, contacts, assignment или takeover.
Реальные MAX/WhatsApp capabilities и разрешение на live messages остаются отдельными
условиями. При подготовке этого плана код и миграции не менялись.

## Результат первого среза

Два оператора в одном workspace видят conversations только в разрешённых accounts.
Аутентифицированный synthetic incoming создаёт/обновляет один thread с явным
user/chat destination. Оператор открывает thread, атомарно назначает его себе,
включает manual takeover только этой conversation и отправляет текст через текущие
durable admission/outbox/worker. Конкурентное назначение возвращает 409. Integration
получает `automation_paused` и не отправляет новый текст в manual conversation.
После reload/restart сохраняются история, назначение, mode и состояние сообщения.

Первая поставка включает account filter, unassigned/mine/all-in-scope queues,
thread, минимальную contact identity, claim/release/назначение, manual takeover,
явный resume automation и open/resolved. Pending/snoozed, команды операторов,
round-robin, notes/mentions/labels, unread/read cursors, presence/typing, SSE/WS,
search, uploads/media, saved replies и templates — последующие проверяемые срезы.
Неподдержанные действия не показываются как работающие кнопки.

## Что уже можно использовать

| Есть в исходниках | Ограничение для inbox |
|---|---|
| `messages`: tenant/account, explicit destination kind/ID, optional observed chat ID, direction/source/actor/synthetic | Нет conversation/contact FK, thread sequence, operator ownership |
| Admission idempotency/hash versions, outbox/usage, C connection/generation/dispatch fences | Нет conversation automation policy на admission и перед dispatch |
| MAX raw receipt/dedup/projector и simulator inbox | MAX всё ещё synthetic; chat-only legacy incoming не доказывает личность контакта |
| `/messages`, `/events`, memberships/account scopes | Нет `/conversations`, contact API и scoped assignee contract |
| Cookie/CSRF/session reload; API keys; revoke races | Нужны новые role actions и повторные проверки ownership после waits |
| Console message lab RU/EN, epoch/stale-response protection | Сейчас editable chat ID, account history с 5s polling; thread/assignment отсутствуют |

`message_view` уже возвращает destination, observed provider chat, direction/source
и factual synthetic. UI-модель использует лишь часть этих полей, а ряд истории
безусловно помечает synthetic. `/auth/session` уже возвращает стабильный user `id`,
но `UserSession` его не сохраняет. `/workspaces` даёт role. Это исправляется в новом
Inbox view без передачи actor ID из формы как основания авторизации.

## Identity и минимальная модель

Conversation key: `(tenant_id, account_id, destination_kind, destination_id)`.
Все provider IDs — opaque strings, с provider-specific validation при отправке;
никаких JS Number, phone inference и объединения по имени. `user:123` и `chat:123`
различны; одинаковый ID в двух accounts/tenants различен. Generation/connection ID
не входят в conversation key: reconnect не начинает новую историю. Смена provider
identity или connector namespace одного logical account требует отдельной явной
миграции mapping; этот срез её не разрешает.

MAX dialog с user reply destination остаётся user thread, даже если позднее
появился observed provider chat ID. Этот chat ID — evidence, не новый ключ thread.
Нет подтверждённого alias — нет автоматического слияния user/chat threads.

Предложенные новые tenant tables и изменения:

| Объект | Минимальные поля/constraints |
|---|---|
| `contacts` | UUID, tenant/account, provider user ID string, identity evidence (`requested_destination`/`authenticated_incoming`), created_at; unique tenant/account/provider user ID и scope UUID |
| `conversations` | UUID, tenant/account, destination kind/ID, nullable primary_contact_id, open/resolved, nullable assignee_membership_id, shared/manual control_mode, control_version, next_message_sequence, last_live_message_sequence, last_activity_at; unique conversation key и scope UUID |
| `conversation_changes` | Immutable UUID/tenant/account/conversation, control_version, actor user/membership, event kind, old/new assignee/mode/status, occurred_at; unique conversation/version |
| `messages` extension | conversation_id, conversation_sequence, ownership_version nullable for integrations, nullable authenticated provider_occurred_at; unique tenant/account/conversation/sequence, scoped conversation FK |

Contact для direct user destination создаётся как reference, без придуманного имени,
номера или признака verified person. Подтверждённый incoming может повысить evidence.
Legacy/chat/group thread имеет `primary_contact_id=NULL`: chat — не человек. Если
incoming chat имеет подтверждённого sender user, его contact можно сохранить отдельно,
но не назначать единственным владельцем group thread; participant UI отложен.
Слияние contacts между accounts/channels и редактируемый профиль не входят в срез.

Все новые tables входят в tenant metadata, получают ENABLE/FORCE RLS и runtime
grants без identity grants; composite FK связывают tenant/account/conversation/
contact. Assignment ссылается на membership этого tenant, а применимость к account
проверяется сервером под shared lock: ARRAY account_ids не заменяет эту проверку.
Не добавлять FK в независимую identity session metadata.

Не хранить cyclic `conversations.last_message_id -> messages -> conversations`.
Последний live message summary выводится по last_live_message_sequence; unique FK
message→conversation достаточно. `next_message_sequence` увеличивается только для
нового durable message под account/conversation lock. Duplicate incoming, replay,
изменение send status и assignment не создают новую timeline position.
`last_live_message_sequence` и `last_activity_at=GREATEST(old, DB clock)` растут при
новом live message/admission; history_import не заменяет live preview или activity.
History-only thread помечается явно и не входит в live unassigned queue; fallback
list timestamp — created_at, с документированной маркировкой, без fake live activity.
provider timestamp не переупорядочивает thread/list и хранится отдельно как evidence.
`control_version` меняется при assignment/mode/status, независимо от incoming activity.

## Ownership и takeover policy

Account scope определяет видимость: operator читает conversations внутри явно
назначенных ему accounts/inbox scopes; assignee — право вести ответ, не скрытый
tenant scope. В первой версии другие назначенные threads внутри того же доступного
account видны read-only. Developer/billing_viewer не получают transcript/contact
из-за управления keys/billing. Owner/admin/supervisor ограничены собственными
account scopes и могут назначать eligible operator; operator — только self claim
unassigned thread и release собственного назначения.

Любое изменение ownership/mode/status требует `expected_control_version` и durable
idempotency key. CAS + row lock: один из двух claim выигрывает, второй получает
`409 ownership_conflict` с актуальным разрешённым summary. Повтор той же committed
операции возвращает тот же результат, другой payload/key conflict — 409. Кто
назначается, выводится из Auth/membership, а не произвольного tenant/user из JSON.
Нет таймера автоматической кражи assignment: idle/presence не доказывает уход оператора.

Reply оператора требует актуального assignee/допустимого явного override и control
version. Supervisor reassignment/override — отдельная audited операция, не обход
проверки через иной endpoint. Для совместимости legacy API body/hash не получают
новых default ownership полей: conversation выводится из tenant/account/destination.
Общая admission policy применяется и к `/messages`, и к новому thread reply route;
прямой POST не обходит существующее manual/assignment restriction. Поведение legacy
owner/admin send в shared/unassigned thread нужно определить и закрепить отдельно
до реализации: предлагаем сохранить его без неявного assignment, а для operator
role требовать явный claim. В manual/assigned thread все cookie replies проверяют
назначение, в том числе owner/admin; изменение ownership — явная операция.

Manual takeover ставит `control_mode=manual` только выбранной conversation. API-key
messages имеют `actor_origin=integration` даже если key принадлежит оператору и
возвращают `409 automation_paused` до нового reserve/outbox. Уже принятый integration
command проверяет policy снова перед переходом prepared→started: если I/O ещё не
начато, он завершается failed/automation_paused с release существующего reserve.
Operator command после reassignment не отправляется от прошлого assignee; stale
ownership snapshot даёт безопасный pre-dispatch failure. Idempotent replay ранее
accepted command остаётся replay, но не создаёт новое действие.

Committed started phase означает возможный внешний эффект. Takeover не обещает
отмены такой отправки, не меняет её на canceled и не стирает validated receipt.
Неоднозначный результат остаётся outcome_unknown с текущими C quarantine/reserve/
owner fences; takeover не является их recovery. Другие conversations/весь account
не переключаются в manual. Resume automation требует явного права, expected version
и audit. Resolved не включает automation обратно автоматически; новый live incoming
может открыть thread по документированной policy, сохраняя mode/assignment.

## Transactions и API

Все message writers вызывают общий ensure/link helper: public admission, simulator
incoming, MAX raw projector. Dedup/replay выполняются до увеличения conversation
sequence. Conversation/contact/message link, usage/outbox и audit фиксируются
атомарно; receipt ACK не опережает commit projection. Assignment changes атомарно
фиксируют conversation row + conversation_changes + audit. Эти internal events не
выдаются за provider messages и не попадают в обычные message webhooks.

Сохранить account-first порядок C: account → conversation/contact → connection/
owner → outbox → message → key/member locks → quota. Применять единый порядок во
всех ingress/admission/worker/ownership paths; не добавлять workspace lock после
account. Eligible actor/target membership rows блокируются в стабильном порядке,
и session/expiry/TTL проверяются после последнего wait, включая quota. Worker берёт
conversation и проверяет control/assignee перед started commit; HTTP остаётся вне
SQL transactions. Account lock продолжает сериализовать операции одного account;
этот срез не заявляет независимую throughput гарантию всех conversations.

| Предлагаемый endpoint | Назначение |
|---|---|
| `GET /v1/conversations?account_id=&queue=unassigned|mine|all&status=&cursor=` | Scope-filtered summaries, deterministic keyset pagination |
| `GET /v1/conversations/{id}` | Summary, factual destination/provenance, current control_version и разрешённые actions |
| `GET /v1/conversations/{id}/messages?before_sequence=&limit=` | Timeline по conversation sequence; bounded pagination |
| `POST /v1/conversations/{id}/messages` | Текст, idempotency + expected control version; destination берётся из thread |
| `POST .../{id}/claim`, `/release`, `/assign`, `/takeover`, `/resume-automation` | Cookie/CSRF control mutations, expected version, durable replay |
| `PATCH .../{id}/status` | open/resolved, expected version |
| `GET /v1/contacts/{id}` | Минимальная identity только в разрешённом account |
| `GET /v1/accounts/{id}/inbox-assignees` | Только eligible scoped membership summaries для назначающего actor |

Для новых actions нужна role matrix: conversations read/reply, self-claim, assign,
takeover, resume, contacts read. API keys получают только разрешённые read/send
actions; keys не управляют assignment/manual mode. Не расширять административный
`/memberships` доступ ради dropdown оператора. Tenant/account всегда из проверенного
контекста/row; чужой UUID возвращает 404. Cursor включает стабильный tie-breaker:
thread `(sequence)`, conversation list `(last_activity_at,id)`; old timestamp-only
`/messages?before=` не использовать как thread cursor. Изменение activity может
переупорядочить live список между pages: refresh первой страницы/upsert по UUID,
не обещать snapshot списка без отдельного snapshot token.

## Миграция существующей истории

Следующий revision выбирается от фактического frozen C head; номер здесь не
резервируется. Сначала additive tables/nullable message links, затем backfill и
проверка, затем NOT NULL/unique/FK contract. Для первого локального перехода остановить
только owned API/jobs writers и выполнить контролируемый migration/backfill: zero
downtime rolling deployment здесь не обещается. До включения новых writers все
существующие messages получают связь; live backfill требует отдельной схемы dual
write/cutover и не должен конкурировать за sequence без протокола.

Каждый distinct destination key создаёт один conversation, `shared`, unassigned,
open. User destinations получают reference contact; legacy chats — без contact.
Legacy sequence присваивается детерминированно `(created_at,id)` внутри conversation:
это migration order, не подтверждение provider chronology. Счётчик и summary берутся
из сохранённого максимума; новые messages продолжают его. History_import отображается
в thread с маркировкой, но backfill/import не запускают новые live webhook/usage,
assignment, reopen, automation или unread notification. Старые message/operation/
provider IDs, hashes/hash versions, outbox, usage и delivery evidence не меняются.
После restart/reconnect conversation UUID и incoming dedup остаются прежними.

## Console и проверяемые условия поставки

Отдельный Inbox view сохраняет message lab как явно synthetic инструмент. Thread
выбирается по server UUID, не по editable provider ID. UI показывает direction,
actor_origin, source/history-import, factual synthetic, known send state и отдельный
observed chat evidence; provider_accepted не превращается в delivered/read.
Draft/retry state привязан к workspace/account/conversation/session; переключение,
logout/revoke очищают старые данные. URL hints не авторизуют thread. Epoch/abort
guards покрывают list, thread, claim, reply и restore. 409 показывает актуальное
назначение и требует явного действия; stale response не возвращает старое ownership.
Для первой поставки достаточно bounded polling, с 401/403/404 purge; это не realtime
acceptance. Открытие thread не посылает provider read receipt и не означает ответ.
Unread/needs-reply/provider-read остаются разными будущими backend состояниями.

| Gate | Обязательное новое доказательство |
|---|---|
| Durable identity/linkage | Два tenants, два accounts с одинаковыми IDs; user/chat одинаковые ID; user >2^53, negative chat; optional observed chat; reconnect сохраняет UUID; duplicate/conflicting receipt не двигает sequence |
| Ordering/backfill | Поздний provider timestamp не откатывает activity; status/replay не дублируют timeline; equal legacy created_at имеет tie-breaker; real previous-head migration/restore сохраняет hashes/jobs/usage и links |
| Ownership | Два cookie operators одновременно claim одной version → один commit/один409; retry lost response; reassignment/release/resume races; immutable change journal/audit и restart |
| Scope/revoke | FORCE RLS/composite FK real runtime; чужой account/contact/conversation UUID404; developer/billing без transcript; creator key/member/cookie revoke и quota waits; target assignee scope revoke до/после assignment |
| Takeover/send | Manual blocks new API reserve; queued/prepared integration не вызывает POST; started не объявляется canceled; другая conversation продолжает automation; old operator reply после reassignment не dispatch; no extra usage |
| Browser vertical | Incoming→unassigned thread→claim→takeover→operator reply→worker result→reload; второй operator409; tenant/account/session switch не возвращает старый thread/draft; RU/EN и узкий viewport |
| Recovery | Commit-before-ACK/message response; precommit rollback linkage/assignment/reserve; no provider I/O under SQL; raw duplicate/replay после restart; new tables in real backup/restore и dependency cleanup |

Порядок реализации: (1) schema/backfill + shared linker/projectors + read API;
(2) ownership/CAS/idempotency/audit и universal admission/worker policy;
(3) отдельный console Inbox и synthetic end-to-end проверка;
(4) полный regression/RLS/migration/restore/browser checkpoint. До прохождения
каждого gate фиксировать непроведённые проверки. Закрывать только этот срез: весь D,
live channel readiness, presence/media/templates, retention/export и acceptance
12/13/18/19/25/26 целиком остаются открытыми там, где нет отдельного доказательства.
