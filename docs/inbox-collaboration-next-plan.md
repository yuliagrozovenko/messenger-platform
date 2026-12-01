# Следующий вертикальный этап Inbox: совместная работа — план 13.10.2026

Исторический план перед0022. Реализация0022–0025 и текущие границы описаны в
[протоколе collaboration](inbox-collaboration.md); фактические результаты — в
[verification](verification.md). Нижележащие исходные формулировки сохранены как
план, а не заменяют отчёт о проверках. Следующий ещё не реализованный срез —
[realtime/presence/typing](inbox-realtime-next-plan.md).

Это план реализации, а не отчёт о пройденных проверках. При его подготовке прочитаны
`AGENTS.md`, [owner brief](owner-brief.ru.md), [progress](progress.md),
[действующий Inbox](inbox.md), модели, read/control API, message admission,
provider projection, worker и `Inbox.tsx`. Код, миграции, runtime и базы данных
не менялись. Результаты текущего refund-среза 0021 этот документ не подтверждает.
Предлагаемый следующий revision — **0022 после фактически завершённого 0021**;
перед реализацией проверить Alembic head и не менять уже применённые миграции.

Основание — разделы 6/8/9/10/12/14/15/17 и acceptance1/2/3/6/7/12/13/15/19/20
owner brief. Полный этап D включает также attachments, realtime/presence/typing,
pending/snoozed, команды, round-robin и реальный provider-сценарий. Они сохраняются
в полном объёме; успешная поставка ниже не закрывает D или цель A–F целиком.

## Проверенный по исходникам исходный контракт

| Есть сейчас | Что требуется добавить |
|---|---|
| Account-scoped `contacts`/`conversations`, typed destination и стабильный UUID через reconnect | Внутренние записи отдельно от message identity; никакого слияния contacts по похожему имени/номеру |
| `messages.conversation_sequence`, live preview/activity, отдельный `source=history_import` | Признаки panel-read и needs-reply с явной семантикой; import не создаёт их заново |
| Cookie controls с CAS/idempotency, append-only `conversation_changes`, manual/API fences на admission и dispatch | Отдельные версии notes/labels/saved replies; добавление заметки не меняет право отправки |
| Bounded summaries/timeline, фильтры account/queue/open/resolved | Поиск, labels, unread/needs-reply, очередь mentions; scope до LIMIT/aggregation |
| Runtime FORCE RLS, composite FK, IAM SHARE locks и повторная проверка original cookie/session/MFA после ожиданий | Те же fences на все новые reads, mutations, mention targets и budgets |
| RU/EN Inbox с epoch/abort protection и polling 5s | Полный рабочий UI для новых действий, отдельные drafts/retry и безопасный переход из mention/search |
| Billing хранит `storage_bytes_limit` | По `billing-rules.md` storage usage пока не измеряется. Нужен атомарный meter для нового содержимого и конечные бюджеты строк |
| `event_log.message_id` обязателен; normal webhook получается из message domain event | Private note нельзя помещать в этот журнал, создавая для неё фиктивное message |

Operator сейчас читает чужие assigned conversations внутри выданного account scope,
но отвечает только по действующей ownership policy. Это явно описано в `inbox.md`:
assignee управляет ответом, account membership — видимостью. Новый срез сохраняет
этот контракт и не даёт доступ к новым accounts через mention, label или saved reply.
Будущая политика скрытия чужих назначенных threads потребует отдельного изменения
всех reads/search/export/realtime; её нельзя вводить одним новым endpoint.

## Результат поставки

Два cookie-оператора в workspace с несколькими accounts обрабатывают один live
synthetic thread. Первый отмечает реально показанные входящие как прочитанные в
панели, добавляет внутреннюю заметку с mention второго и ставит label. Второй видит
mention только при действующем доступе к этому account, открывает note/thread,
находит нужный диалог поиском, выбирает saved reply, проверяет текст и отправляет
обычный operator reply по текущему claim/control_version. Подтверждённый результат
worker снимает needs-reply только для входящих, которые этот ответ действительно
покрывал при admission. Новое входящее, появившееся позже, остаётся без ответа.

После reload/restart сохраняются заметки, их история, labels, saved replies,
per-membership panel-read и mentions. Ни одна private запись, mention или отметка
панельного чтения не создаёт provider I/O, message/outbox, send usage, обычный event
или webhook. Другой tenant и неразрешённый account не раскрывают даже совпадение
поиска, количество mentions или название внутреннего ресурса. Поддерживаемый
message API/replay и старые hashes сохраняют совместимость.

## Схема 0022 и независимые версии

Новый модуль `inbox_collaboration_models.py` импортируется в агрегированную metadata.
Имена ниже — предлагаемый контракт, который нужно согласовать до параллельных edits.
Все внутренние записи получают factual `synthetic` от соответствующего account/
conversation; пользователь не задаёт происхождение через JSON.

| Таблица / изменение | Поля и обязательные связи |
|---|---|
| `inbox_notes` | UUID, tenant/account/conversation, author user/membership, immutable `note_sequence`, current revision/version, created/updated timestamps. Unique scoped UUID и `(tenant,account,conversation,note_sequence)` |
| `inbox_note_revisions` | Scoped note UUID, positive version, action `create/edit/redact`, plain-text body для create/edit, actor user/membership/session, occurred_at, original_content_bytes/content_hash, body_expires_at/body_purged_at. Redact/purged body=NULL; unique note/version; payload/history immutable для runtime |
| `inbox_note_mentions` | Tenant/account/conversation/note/revision, target membership и target user. Unique revision/target; immutable. Composite FK до точной revision и до membership/user этого tenant |
| `inbox_mention_receipts` | Scoped mention + target membership, nullable seen_at. Один receipt на mention/target; marker monotonic. Текст/subject/email не копируется |
| `inbox_labels` | Tenant/account/UUID, bounded plain-text name, normalized name key, allowlisted color, version, archived_at. Unique active name key внутри account; scoped UUID |
| `conversation_labels` | Tenant/account/conversation/label, created actor/time. Unique conversation/label; оба composite FK включают тот же account |
| `inbox_saved_replies` | Tenant/account/UUID, version/current revision, archived_at, created actor/time. Title/body читаются через revision, без второго payload cache |
| `inbox_saved_reply_revisions` | Точный scoped reply/version, plain-text title/body, create/edit/archive action, actor evidence, original_content_bytes/content_hash, body_expires_at/body_purged_at. Payload/history immutable для runtime; активный body читается через current revision |
| `inbox_read_markers` | Tenant/account/conversation/membership/user, seen incoming sequence, updated_at. Unique conversation/membership; composite membership/user FK; marker только растёт |
| `inbox_changes` | Tenant/account, private account sequence, command scope/key/hash, actor user/membership/session, action, nullable scoped conversation/note/label/reply IDs, object version, metadata-only frozen response, occurred_at, idempotency_expires_at. Append-only; unique account/private sequence и account/command scope/key |
| `inbox_resource_usage` | Одна tenant row: retained content bytes и counters notes/revisions/mention edges/markers/labels/replies/journal rows. CHECK неотрицательных значений; всё обновляется атомарно с содержимым |
| `conversations` | `next_note_sequence`, `labels_version`, `last_inbound_live_sequence`, `last_answered_inbound_sequence`, `attention_version`; отдельные counters от existing message/control sequence |
| `messenger_accounts` | `next_inbox_sequence` для внутреннего change journal. Публичный `next_sequence` не меняется от private activity |
| `messages` | Nullable `reply_covers_incoming_sequence` для нового live outbound command; старый canonical send request/hash не меняется |

Не вводить циклический notes→current revision→notes FK: current version задаётся
positive scalar, unique revision/version и deferred constraint trigger проверяют
существование текущей revision при commit. Для saved replies тот же подход.
Точная revision link в mentions включает tenant/account/conversation/note/version;
нельзя сослаться на чужой revision через один глобальный UUID. FK message coverage
не создаёт ссылку на private note и не меняет публичную message sequence.

`control_version` продолжает меняться только от assignment/mode/status. Labels
имеют collection `labels_version`, note/reply/label — собственную object version.
Append новой note не требует общей stale conversation version: параллельные разные
заметки допустимы. Edit/redact одной note, замена набора labels и изменение каталога
требуют свой `expected_version`; конфликт 409 не перезаписывает другую работу.
Attention counters могут меняться от incoming/result/read без изменения ownership.

Новые таблицы ENABLE/FORCE RLS по transaction-local tenant, runtime без ownership/
BYPASSRLS. Identity, mail, fake payment provider и ingress roles не получают их
SELECT/INSERT/UPDATE/DELETE. Append-only tables дают runtime SELECT/INSERT и guard
запрета UPDATE/DELETE; разрешённые mutable pointers/markers/counters ограничиваются
CHECK и monotonic/immutability guards. Tenant RLS не заменяет account/session checks
на API: тестировать оба рубежа. Не выдавать runtime schema CREATE или отключение
triggers ради пользовательского удаления истории.

## Private notes, история и mentions

Body — plain text до 4000 Unicode characters и 16000 UTF-8 bytes; NUL, невалидные
surrogates, extra fields и пустой после trim текст отклоняются. HTML/Markdown не
исполняются. Initial note получает revision1 и стабильный note_sequence; edit
добавляет revision, сохраняет прежний payload и журнал. Автор с текущим account
scope может edit свою note; manager — любую scoped note. Redact — отдельное явное
действие автора/manager с version и audit. Оно скрывает текст из обычного списка/
поиска/mention preview и всех user-facing revision history reads этой note, не
обещая немедленное физическое удаление из DB/backups. История redacted note
возвращает только metadata/tombstones, включая старые revisions; текущий manager
не восстанавливает старый текст обычным GET. Нередактированная в tombstone note
показывает retained revision history с notes permission и доступным account;
после revoke старые body нельзя получить через replay/history. Content expiry
проверяется fresh DB clock после actual query waits; тело истёкшей revision не
возвращается до physical purge. Новая note после
redact — новый явный intent, старую note не возвращать edit обратно в visible state.

Mentions передаются структурированным массивом membership UUID, максимум 10,
без дублей. `@` в произвольном тексте не является identity lookup. UI предлагает
eligible targets нового bounded endpoint; сервер проверяет каждый target:
membership того же tenant, user соответствует composite FK, не revoked,
read-role для private notes и действующий scope этого account. Отсутствующий/чужой/
недоступный target даёт одинаковый 404 `mention_target_not_found`, вся note transaction
откатывается. Self mention допустим с теми же bounds; он не создаёт email/send.
Редактирование note создаёт новые mention edges для revision, а не переписывает
старую историю. Повтор create/edit не дублирует edges или notification rows.

Mention inbox выводит только edges текущей, нередактированной в tombstone revision.
Старые removed mentions и redacted notes не появляются в current queue. Stored
receipt — признак чтения конкретного mention; он не меняет panel-read thread или
needs-reply. При просмотре/ack снова проверяются target=original actor membership,
tenant/account, note current visibility и действующая cookie/session/MFA. Historical
target evidence сохраняется, но revoke/scope loss немедленно убирает возможность
читать body и счетчики этого account. Новый membership после reinvite не наследует
чужие receipts/read markers даже при том же user.

Не использовать `messages`, `outbox_jobs`, `event_log`, `webhook_deliveries` или
`usage_ledger` для note/mention. `inbox_changes` — отдельный внутренний журнал без
text payload в audit/frozen responses. В этом срезе нет публичного opt-in webhook
типа private note; не добавлять его молча в существующий endpoint. Future internal
SSE/WS может читать этот журнал только с live account/member authorization.

## Labels и saved replies

Оба каталога account-scoped. Workspace-wide sharing нескольким inbox позже делается
явным grant/copy contract; совпадение названия не склеивает записи accounts.
Labels: name1..64 characters/256 UTF-8 bytes, normalized key по зафиксированному
Unicode normalization/casefold, color из небольшого allowlist. Saved reply:
title1..120 characters/480 bytes, body1..4000 characters/16000 bytes. Unicode
normalization применяется к ключу названия, но не переписывает customer текст.
Archive сохраняет историю и не освобождает retained bytes до retention purge.
Archived label не предлагается для нового attach; existing link показывается с
архивным состоянием. Renaming не меняет stable label UUID и link filters.

Manager создаёт/редактирует/архивирует catalog; operator читает доступный catalog
и может менять labels своего assigned thread, manager — любого scoped thread.
Полная замена набора до 20 labels выполняется под `labels_version`: один commit,
один metadata-only change, audit actor, без тихого last-write-wins. Упоминание
label чужого account или tenant даёт 404 и не меняет ни одной связи.

Saved reply только вставляет plaintext в operator draft с явным preview; не
отправляет автоматически, не меняет attribution и не получает отдельное usage.
После вставки изменяемый draft отправляется существующим thread reply route с
актуальным ownership/control_version и стабильным send key. Выбор snippet не
обходит assignment/manual policy, subscription/financial block, TTL или connector
capabilities. Saved replies и Meta approved templates — разные сущности; вне
Cloud service window нельзя превратить snippet в платный template без отдельного
явного выбора и будущего provider policy layer.

## Три состояния внимания

1. **Panel-read** — индивидуальная отметка original membership о показанном live
   incoming. `last_inbound_live_sequence > seen_inbound_sequence` означает unread.
   Notes, imports, outbound drafts/statuses не превращаются в unread customer
   message. GET не имеет побочного read effect. UI вызывает отдельный command
   только для реально загруженной/показанной incoming sequence, а не для summary,
   невидимой фоновой вкладки или ещё не загруженной страницы. Тело передаёт sequence,
   но сервер проверяет существующий live inbound в этой conversation и предел
   текущего counter. Concurrent incoming выше marker остаётся unread; stale retry
   никогда не уменьшает marker. Для «прочитать всё до N» это highest seen bound,
   а не утверждение, что пользователь открыл каждую старую страницу.
2. **Needs-reply** — conversation-level `last_inbound_live_sequence >
   last_answered_inbound_sequence`. Admission нового live outbound сохраняет
   coverage incoming counter под account/conversation lock. Только подтверждённый
   provider acceptance либо более сильное подтверждённое delivery evidence
   атомарно продвигает answered counter до сохранённого coverage. queued/sending,
   failed/canceled/expired/outcome_unknown не снимают признак. Новое incoming после
   admission не покрывается поздним результатом старого ответа. Поздний success
   прежней отправки использует именно её coverage, duplicate/replay не увеличивает
   его снова. Автоматический integration reply также может покрывать запрос;
   доказанное external-device outgoing получает coverage только из authenticated
   projector с явной policy, неизвестное происхождение ничего не снимает.
3. **Provider read** остаётся message delivery evidence существующего контракта.
   Panel-read, mention seen и needs-reply не создают receipt провайдера и не меняют
   customer `read`. Отдельная операция отправки provider read не входит в этот
   срез и требует capability/provider-specific проверки в дальнейшем.

Incoming в resolved thread сохраняется с существующей policy без автоматического
reopen. Он может сделать `needs_reply=true`; фильтр status показывает resolved
отдельно, UI объясняет наличие нового входящего и предлагает разрешённый явный
reopen. Resolved, label, note, чтение и self mention не считаются customer ответом.
Можно решить thread без внешнего ответа, но это не подменяет данный factual needs-
reply meter; отдельный будущий audited «ответ не требуется» должен иметь собственную
семантику, а не менять delivery evidence.

Задействовать все writers/result paths: public/thread admission, simulator inbound,
MAX normalized projector, Worker.finish, verified delivery/late-result projection.
Для нового command coverage неизменяем после admission. Ни один путь не вычисляет
coverage из нового текущего counter во время позднего результата.

## Бюджеты хранения и ресурсов

Новый meter называется `inbox_retained_content_bytes`: логический UTF-8 размер
retained note/reply revision bodies и titles, label names и bounded metadata
snapshots. Formula фиксируется в коде/документации одинаково; structured metadata
считается по canonical UTF-8 JSON без текста-дубликатов в journal. Revisions и
archived/redacted bodies продолжают занимать meter до фактической разрешённой
очистки. Meter — текущее retained occupancy workspace, он **не обнуляется** при
renewal/change billing period. Это не физические PostgreSQL/WAL/index bytes и не
заявление об уже измеренном media/profile/message storage; общий storage meter
для остальных объектов остаётся отдельным обязательным результатом E/F.

Условие нового увеличения: `retained_content_bytes + delta <= current
subscription.storage_bytes_limit`, плюс конечные operational row budgets.
Использовать общую tenant row как guard после subscription/IAM locks; два разных
accounts не могут оба занять последний byte/row. Синхронная SQL операция сразу
commit либо rollback: не создавать бессрочную resource reservation. Zero delta
replay не учитывается снова; edit добавляет размер новой revision, archive/redact
не выдаёт ложный release старого payload. Только реальный retention delete даёт
отрицательный delta с exact affected rows в той же transaction.

Начальные dev/test **операционные**, версионируемые bounds: 1000 labels/account,
1000 saved replies/account, 20 labels/conversation, 10 mentions/revision,
100000 notes/workspace, 500000 revisions/workspace, 1000000 mention edges/workspace,
200000 read/mention markers/workspace и 1000000 internal journal rows/workspace.
Это не утверждённые коммерческие пакеты или capacity guarantee: ниже storage cap
обычно сработает раньше. Менять defaults только после измерения и явного versioned
config; API пишет фиксированные resource-limit codes и не обещает unlimited.
Query limits100, target dropdown100+has_more, maximum page/cursor sizes и request
body limits действуют независимо от этих totals. Repeated no-op mark-seen не
создаёт новые marker/journal rows каждые 5s.

В любой retained subscription state доступные текущие members могут читать историю,
менять внутренние labels/read marks и писать bounded private notes при наличии
storage/resource capacity. Финансовый suspend останавливает новые **внешние** sends
через существующий backend fence; internal note не становится способом send.
Нельзя обходить cap новым note mode, archived reply, другой account или старым
period. При уменьшении cap ниже occupancy сохранять содержимое и показывать
over_limit; запрещать новое положительное увеличение, разрешать replay/read и
metadata-only archive/redact. Policy долговременного unpaid incoming/storage и
полный export/retention workspace сохраняются отдельными будущими gates.

Минимальная retention интеграция этого среза: private revision content default30d
для note и 30d после archive для saved reply; current active saved reply сохраняется
до явного archive/изменения policy. Гарантированный idempotency response/hash window
не меньше 7d, audit metadata180d. В replay snapshot нет body, поэтому redact/expiry
не раскрывает текст через old201. Expired но ещё retained command key даёт явный
`idempotency_expired`, не создаёт новую note; за пределами documented retention
нет обещания вечного dedup. Body purge не удаляет note UUID/version tombstone,
нужный для replay/FK/history. Maintenance purge устанавливает body=NULL и
body_purged_at (для archived reply также очищает expired title), сохраняет
original_content_bytes/hash/actor/version и одновременно
снимает только фактически retained bytes с meter. Runtime не получает право
обнулить body либо content counter напрямую. Deferred/current revision checks
учитывают content_expired состояние. Отдельная narrow maintenance-role операция
может удалить ненужные expired edges/receipts/journal metadata только после их
FK/replay/audit retention windows; exact row counters уменьшаются атомарно.
Проверить role grants и failure rollback. Backup recovery tombstones и глобальная
deletion policy не объявляются закрытыми одним soft redact.

## Права и транзакции

Все новые collaboration методы — cookie-only, original user/membership/session,
CSRF для mutation, MFA owner по действующей identity policy. Новые role actions
не входят в `KEY_ACTIONS`. Не расширять право `messages:read` key до private
notes/labels/mentions/saved replies или до поиска по их содержимому.

| Действие | Owner/admin/supervisor | Operator | Developer/billing_viewer/API key |
|---|---|---|---|
| Private read/search, catalog read, panel-read | Только собственные account scopes | Только собственные account scopes | Нет |
| Create note/mention | Любой доступный thread | Любой доступный thread, без получения права customer reply | Нет |
| Edit/redact note | Любая доступная note | Своя note с текущим scope | Нет |
| Set thread labels | Любой доступный thread | Свой assigned thread | Нет |
| Create/edit/archive label/reply catalog | Да, scoped | Нет | Нет |
| Read/ack mentions | Только targeted original membership | Только targeted original membership | Нет |
| Customer reply из saved draft | Существующая ownership/send policy | Существующая ownership/send policy | Snippet не даёт нового права |

Workspace/account/actor не берутся из body как authority. UUID из note/mention/
catalog/cursor остаётся locator; недоступный tenant/account/resource —404 без
различия «существует, но запрещён». Target picker возвращает membership ID, role и
разрешённый локальный display label; если такого поля нет, UUID fallback. Не
открывать `/memberships` или identity users/email ради операторского dropdown.

Порядок mutation locks: account → conversation (если относится к thread) → текущий
note/catalog/link/marker row → actor и все target memberships по UUID в стабильном
порядке → subscription/current period по существующему guard → resource usage.
После resource/FK/journal waits повторить original identity/session/MFA/deadline
check до commit. Revalidate live membership role/scope под IAM SHARE, а не stale
`Auth.actions`. У markers собственный monotonic update вместо слепого upsert.
Seen endpoints естественно идемпотентны через MAX/current seen state, не требуют
Idempotency-Key и не создают command journal на каждую отметку: повтор возвращает
текущий monotonic marker после свежей authority проверки. Для остальных mutations
сначала revalidate authority, затем существующий replay, затем NEW action policy/
CAS/limits. Account deletion/deleting state не обходится через private endpoint.
Нельзя брать account/conversation lock после resource/subscription guard; никакой
provider/email/network I/O внутри SQL. Expiry берётся через fresh DB clock после
фактических ожиданий.

Command key ASCII1..128, hash canonical action/resource IDs/body/user/membership
(session ID хранится как evidence, новый действующий session того же membership
может восстановить потерянный response). Unique scope — tenant/account/command
family/key; hash включает exact note/conversation/catalog locator. Чужой actor
не получает другой actor frozen result. Replay после смены label/version/limit
возвращает прежние accepted IDs/version metadata при текущем разрешении; текущее
authorized GET показывает current/redacted/expired state. Не возвращать private
body в generic conflict response, журнале или audit. После revoked membership/
scope/session replay прекращается. Response подтверждает действие только после
atomic note/revision/mention/change/audit/resource commit.

Read paths используют существующий `revalidate_read` pattern с новыми явными
permissions: исходное member/session, account intersection, SHARE и final
`read_deadlines` после реального search/query/FK/lock wait. IAM predicates применяются
до join/aggregate/LIMIT. Backing stored mention не авторизует recipient после revoke.
Перед отдачей cursor/snippet/count проверять final session/MFA, включая body
deserialization/runtime wait; raw SQL/parameters/stacktrace не выходят наружу.

## API и поиск

| Предлагаемый контракт | Поведение |
|---|---|
| `GET /v1/conversations?...&q=&label_id=&unread=&needs_reply=` | Existing scoped keyset list; новые private filters cookie-only. Messages search допускается existing key только по доступному message content |
| `GET /v1/conversations/{id}/notes?before_note_sequence=&limit=` | Scoped latest note revisions/tombstones, до 100; отдельная private timeline |
| `POST .../{id}/notes` | Plain text + structured mentions, Idempotency-Key;201 с note ID/version metadata |
| `PATCH /v1/inbox-notes/{id}` и `POST .../{id}/redact` | Своя/manager note, expected_version, durable key; append revision, безопасный conflict |
| `GET /v1/inbox-notes/{id}/revisions?before_version=&limit=` | Explicit scoped history; retained body либо content_expired tombstone |
| `GET /v1/accounts/{id}/inbox-mention-targets?cursor=&limit=` | Eligible read members, до 100+has_more, без identity secrets/email |
| `GET /v1/inbox-mentions?account_id=&unseen=&cursor=&limit=` | Только original membership; account scope до LIMIT/count; source note/revision locator |
| `POST /v1/inbox-mentions/{id}/seen` | Self receipt monotonic, cookie/CSRF, без command key/journal; нет provider/thread side effect |
| `POST /v1/conversations/{id}/seen` | Highest actually displayed incoming sequence; monotonic self marker, cookie/CSRF, без command key/journal |
| `GET/POST /v1/accounts/{id}/inbox-labels` | Scoped read/manager create; filters archived, bounded cursor |
| `PATCH /v1/inbox-labels/{id}`; `POST .../{id}/archive` | Catalog expected_version/key; immutable change history |
| `PUT /v1/conversations/{id}/labels` | Полный набор до 20 label IDs, expected_labels_version/key |
| `GET/POST /v1/accounts/{id}/saved-replies` | Scoped read/manager create; bounded search/list |
| `PATCH /v1/saved-replies/{id}`; `POST .../{id}/archive` | expected_version/key; append revisions; no automatic send |
| `GET /v1/inbox-search?account_id=&scope=messages\|notes\|all&q=&cursor=&limit=` | Cookie search с typed hits, до 50/page; snippets plain text, только current non-redacted private content |
| `GET /v1/inbox-resources` | Cookie manager: измеренный collaboration meter/bounds; без заявления общего media/profile usage |

Не менять старый body/hash `/v1/messages`; OpenAPI additions не делают private body
частью message response. Existing key list не получает private counters/previews
даже если service account владеет всем message account scope. Private filters
под key отвергаются явным `cookie_session_required`; key message search никогда
не матчится только по note или label. Cookies получают own unread/mention state.

Поиск реализуется в PostgreSQL с индексируемым `tsvector`/`plainto_tsquery` fixed
`simple` configuration для RU/EN literal token matching; stemming/typo/fuzzy не
обещаются. Exact typed destination/UUID lookup — отдельная разрешённая ветвь.
`q`1..160 characters/640 bytes, до 16 terms, no raw SQL/regex/client tsquery syntax;
quoted punctuation не превращается в произвольное server expression. Notes index
читает только current visible revision; note history не попадает в обычный search.
Sources всегда scoped по tenant/account/member и joined с current visibility до
LIMIT. Backend statement timeout, response bytes и page limit конечны. Не заменять
search скачиванием всей истории в браузер или фильтрацией первых 100 conversations.
GIN/index requirements фиксируются static migration; не устанавливать extension
только ради substring без отдельной необходимости/проверки.

Pagination имеет `(created_at,id,hit_kind)` tie-breaker и bounded opaque cursor,
который привязан к query/scope/filter fingerprint, но не даёт authority. Для
conversation list сохраняется existing activity/id policy; live reorder допускает
refresh/upsert по UUID, не обещает snapshot без отдельного snapshot contract.
Количество результатов/mentions вычисляется только по доступным rows; абсолютный
total не нужен для v1, `has_more/next_cursor` достаточно. Одинаковые слова и IDs
в разных tenant/accounts — обязательный отрицательный case, включая snippets.

## Console RU/EN

Сохранить existing Inbox, synthetic lab и независимые epoch/context/operation
guards. Добавить search/filter bar, unread и needs-reply как разные badges,
labels picker, bounded mentions queue с переходом в доступный thread. Thread
показывает отдельную вкладку/зону «Внутренние заметки / Internal notes» с отличным
оформлением, author/time/revision, mentions и history/redact действиями. Она не
имеет customer send status и не маскируется incoming/outgoing пузырём.

Customer reply и private note имеют отдельные формы, draft, submission type и
кнопки «Отправить ответ / Send reply», «Добавить заметку / Add note». Enter в note
форме не вызывает reply. Переключение формы не отправляет текст. Snippet picker
вставляет в customer draft; перед заменой непустого draft — понятный выбор
добавить/заменить/отменить, затем ручная отправка. Manager catalog editor даёт
полный create/edit/archive UI; operator не видит кнопки, backend всё равно
проверяет роль. Archive/redact объясняют сохранение history/retention, а не
заявляют немедленное уничтожение backups.

Unknown response сохраняет original body/version/key для конкретного действия;
не «retry current draft» с новой note/edit/send identity. 409 предлагает перечитать
current object и выполнить новый явный intent, не перебазирует note edit/label
set автоматически. Workspace/account/thread/session/CSRF change,401/403/404 и
scope loss очищают old transcript/private notes/search hits/mention previews/
catalog/drafts/retries; поздний response не возвращает их. URL/deep-link не
авторизует note. Candidate picker не хранит user/email из другого workspace.

Unread POST выполняется после видимого rendered thread и только для показанного
incoming bound; list polling и загруженная background page не читают thread за
пользователя. Needs-reply и provider read описаны понятными отдельными labels.
Финансовое ограничение запрещает customer send server action, но private note
с собственным budget остаётся явной internal operation. Text escapes, long words,
RU/EN, клавиатура/focus,1440px и 390px проверяются визуально. Polling5s остаётся
bounded polling; presence/typing/realtime этот UI не объявляет работающими.

Сохранить `locale/timezone`, уже возвращаемые `/auth/session`, в UserSession и
передавать formatter явно выбранный IANA timezone пользователя; нынешний Inbox
показывает browser-local time. RU/EN меняют labels/locale formatting, но не регион
хранения или timezone скрыто. Если timezone preference пока нельзя редактировать,
показать действующий timezone и оставить отдельный profile-settings результат
открытым, не выдавая browser default за сохранённый выбор пользователя.

## Реальная миграция и gates поставки

0022 — static forward migration, не импорт runtime metadata в историю migrations.
Первый локальный переход с остановленными **собственными** writers, без обещания
zero-downtime. Добавить tables/grants/checks/indexes, counters и nullable message
coverage, затем deterministic backfill из существующей durable истории.
Ничьи panel-read markers не выдумывать: initial marker0, доступные existing live
incoming остаются unread. History_import не создаёт attention. Для старых outbound
coverage вывести только максимальный предшествующий live inbound sequence этой
conversation по persisted admission order; confirmed statuses/evidence могут
продвинуть answered counter, unknown/failed/import — нет. Это документированный
migration-derived coverage, не новый provider receipt или факт человеческого
прочтения. Старые IDs/hash versions/bodies/sequence/paid facts/usage/attempts/claims/
raw bytes остаются прежними. Backfill не создаёт sends, webhook delivery или usage.

| Gate | Требуемое новое доказательство |
|---|---|
| Schema preservation | Actual 0021→0022 на непустом previous-head fixture; canonical hashes всех прежних retained tables/columns и immutable guards сохраняются, attention backfill проверен по rows; drift check без новых операций |
| RLS/grants/FK | Реальные runtime/identity/mail/provider/ingress roles, FORCED tenant context и pooled reset; cross-tenant/account/revision/member inserts отклоняются; append-only UPDATE/DELETE нельзя; maintenance capability не дана runtime |
| Private isolation | Notes/edit/redact/mentions/seen/labels/snippet actions не меняют message/outbox/event/public account sequence/delivery/send-ledger; capture всех normal raw webhooks/events/messages и поиск secret marker там отсутствует |
| Note/CAS/idempotency | Concurrent duplicate→одна note/revision/edges/change; conflicting body/actor/key409; две разные append notes обе сохраняются; concurrent edit same version→один commit/один 409; no-op/replay budgets не растут |
| Mention target fences | Same user в двух workspace, чужой/revoked/wrong-scope target404; target scope/member revoke в настоящем lock/FK wait→полный rollback; notification GET/ack после revoke не возвращает preview/count; reinvite не наследует receipts |
| Actor authority races | Cookie/session/member/role/account/MFA/expiry после actual account, note, membership, resource, search и journal waits; replay тоже; original identity не заменяется новым cookie actor, safe SQL errors без parameters |
| Storage/resource concurrency | Два accounts одновременно занимают последний byte/row→один commit; rollback всех counters/edges/journal; edit/archive/redact/period renewal не освобождают retained payload; over-cap downgrade сохраняет rows; actual purge releases exact bytes atomically |
| Labels/catalog | Cross-account IDs404; archive/rename/replay сохраняют stable UUID/history; same normalized name conflict; assigned operator versus manager policy; parallel label replacement stale version409; snippet не отправляется автоматически |
| Unread | Mark shownN + incomingN+1 после actual wait→N+1 unread; stale marker monotonic; no GET/import/note/status side effect; member/account switches не переносят cursor; duplicate receipt не увеличивает attention |
| Needs-reply | Queued/failed/canceled/unknown не очищают; confirmed reply covers original inbound only; incoming между admission/result остаётся needs-reply; late result после новой activity использует old coverage; duplicate statuses не регрессируют; resolved behavior явен |
| Search | RU/EN token matches на истории вне первой page; two tenants/accounts same words/IDs; private note-only hit недоступен key/developer; archived/redacted/history revisions не утекли; query bounds, index plan/statement timeout, fingerprint cursor conflict и scoped has_more |
| Existing control/send | Existing claim/takeover/reassignment/started-versus-prepared/MAX fences и финансовые blocks не обходятся note/snippet endpoint; no additional send usage; compatible canonical hashes/replay |
| Actual browser | Два operators/two tenants/three accounts: incoming→read→note+mention→labels→mention open→search→snippet draft→claim/reply/result→reload; чужой account и revoke очищают private content; note never customer message; RU/EN desktop/narrow screenshots просмотрены |
| Recovery/retention | Precommit fault не оставляет note/revision/mention/resources; commit-before-response restart/replay восстанавливает once; redact/history/content-expired/replay согласованы; terminal expired keys не создают новый side effect |
| Backup/cleanup | Nonempty encrypted separate-DB0022 restore со всеми new tables/history/markers/budgets, canonical fingerprints/role/trigger/FK проверки, fresh runtime scoped reads; source unchanged/temp DB удалена; exact fixture cleanup учитывает все new immutable guards и dependency порядок |
| Full regression/build | Все Python/console checks и existing actual browser verticals после code freeze; итоговые commands/counts/duration/limitations опубликованы отдельно, прошлый baseline не выдаётся за проверку 0022 |

Test fixtures, `load_simulator` cleanup и backup verifier меняются вместе с новой
schema: tenant rows exact IDs, catalog/provider/global users отдельно, выключение
guard только в собственном admin fixture transaction и восстановление тех же guards
до commit. Никакого blanket purge чужих tenant/merchant data. Root координирует
PG/process/browser/restore, чтобы параллельные authors не меняли базу/fixtures
во время migration/full baseline. All synthetic; live message разрешение не
появляется из успешного browser mock.

## Порядок реализации и оставшийся полный D

1. Согласовать field/table/API names и attention/storage formula; static 0022,
   real previous-head preservation/roles/FK tests и common private authority helper.
2. Notes/revisions/mentions и journal/resource guard; API/current/retained history,
   actual concurrency/revoke/rollback/leak tests до UI.
3. Labels/saved replies, catalog/editor permissions и independent CAS; существующая
   reply policy остаётся единственным customer send path.
4. Attention в каждом admission/projector/result writer, read markers и bounded
   search/filters; проверить late-result/incoming races и index/budget limits.
5. Полный RU/EN UI, actual multi-operator/multi-tenant browser, restart и nonempty
   restore; затем final regression/build и честные verified reports.

Следующие D результаты сохраняются как обязательная работа: pending/snoozed с
durable timer/reopen policy; teams и bounded round-robin доступных operators;
authorized SSE/WS replay/cursor expiry/revoke; presence/typing collision warning,
который не заменяет серверный claim/CAS; quarantine/scanning/private uploads и
capability-specific media/reply-to; explicit cancel до irreversible effect;
provider template/window/opt-out/routing policy; contact editing/explicit audited
merge и scoped history/export; реальный разрешённый MAX/WhatsApp multi-operator
сценарий. Ни polling, ни новые notes, ни synthetic delivery не закрывают эти gates.
После каждого подтверждённого результата обновить `inbox.md`, OpenAPI, verification,
progress и owner outputs с явной границей implemented/tested locally/live/remaining.
