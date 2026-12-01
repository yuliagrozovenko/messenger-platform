# Первый durable inbox — локальный текстовый срез

Диалог хранится в PostgreSQL и определяется `(tenant, account, destination.kind,
destination.id)`. ID пользователя и чата остаются строками и имеют разные namespaces.
Connection generation не входит в ключ: reconnect не создаёт другую историю.
Наблюдаемый provider chat ID остаётся отдельным evidence, не alias и не основание
для автоматического слияния. User destination получает reference contact без
придуманного имени/телефона; authenticated synthetic incoming повышает evidence.
Chat destination не выдаётся за человека. Реальные каналы остаются выключенными.

Все публичные отправки, simulator ingress и MAX mock raw projector используют
один linker. Новое сообщение получает последовательность диалога в той же
транзакции, что message/outbox/usage или receipt/event/webhook intent. Replay,
duplicate receipt и смена delivery status не занимают новую позицию. Provider time
сохраняется отдельно; порядок и activity задаёт база. History import получает
явную маркировку и позицию, но не меняет live preview/activity и не создаёт callback,
списание или назначение. History-only threads исключены из unassigned live queue.

## API и полномочия

| Маршрут | Результат |
|---|---|
| `GET /v1/conversations?account_id=&queue=unassigned\|mine\|all&status=&cursor=` | До 100 scoped summaries; opaque keyset cursor по activity + UUID |
| `GET /v1/conversations/{id}` | Identity, mode/status/assignment/control_version, разрешённые действия, последний live message и минимальный contact |
| `GET /v1/conversations/{id}/messages?before_sequence=&limit=` | Обратная pagination по уникальной sequence, до 100 сообщений |
| `GET /v1/contacts/{id}` | Только reference identity доступного account |
| `GET /v1/accounts/{id}/inbox-assignees` | Cookie manager: максимум 200 eligible memberships, `has_more`; без email/identity-role чтения |
| `POST /v1/conversations/{id}/messages` | Cookie reply `{text,expected_control_version}` + `Idempotency-Key`; destination берётся из thread; 202 после commit |
| `POST .../claim`, `/release`, `/assign`, `/takeover`, `/resume-automation` | Cookie + CSRF, `expected_control_version`, `Idempotency-Key`; durable CAS/replay |
| `PATCH .../status` | Те же fences; `status=open\|resolved` |

Read routes совместимы с существующим scoped `messages:read` key. Key не управляет
assignment/mode/status и не использует cookie reply route; integration отправляет
через `/v1/messages`. Developer и billing_viewer не получают transcript из-за
прав на keys/billing. Assignment не расширяет account scope. Operator видит чужой
assigned thread внутри своего account read-only; self claim/release и manual takeover
требуют допустимого текущего назначения. Owner/admin/supervisor могут явно назначить
eligible member. Отзыв scope/role/member проверяется повторно после lock waits.

Каждый control intent фиксирует append-only `conversation_changes` и audit.
Одновременный claim одной версии даёт один commit и один `409 ownership_conflict`.
Повтор того же intent после потери ответа возвращает сохранённый snapshot; иной
payload/actor с тем же ключом даёт `idempotency_conflict`. Snapshot показывает
принятое действие, текущий state читается отдельно. Session ID — evidence;
повтор из новой действующей cookie session той же membership разрешён. Idle/presence
не отнимает assignment автоматически.

## Reply и ручной режим

Legacy cookie send в shared/unassigned thread сохраняется для owner/admin/supervisor
без неявного claim; operator сначала явно берёт thread. В assigned/manual thread
любой cookie sender должен быть текущим assignee. Override осуществляется отдельной
audited assignment, а не другим маршрутом отправки. Новый cookie command сохраняет
membership/control snapshot. Stale version или смена назначения до dispatch дают
безопасный failure до внешнего эффекта и освобождают reservation.

Takeover меняет только выбранную conversation. Новый integration send получает
`409 automation_paused` до reserve/outbox; прежний idempotent replay остаётся
replay. Worker повторно проверяет mode/ownership до simulator effect и до MAX
prepared→started commit. Queued/prepared blocked work завершается failed с release.
После started возможен внешний эффект: takeover не объявляет его canceled,
validated result сохраняется, outcome_unknown и reserve/owner fences C не обходятся.
Другая conversation продолжает automation. Resume требует отдельного intent.

Resolved thread не принимает новую отправку до явного reopen. Incoming сохраняется
в истории и обновляет live activity, но **в этом срезе не переоткрывает** resolved
thread автоматически. Assignment и mode сохраняются. Claim/release не включает
automation обратно; unassigned/manual требует явного claim/resume.

Account mutex сериализует writers одного account. Conversation/contact locks берутся
до dispatch outbox/message/IAM/quota. MAX route authentication дополнительно держит
immutable route/connection scope под тем же account mutex. HTTP провайдера остаётся
вне SQL. Этот порядок не доказывает целевой throughput 1000 accounts.

## Console и локальная проверка

Отдельный Inbox доступен cookie owner/admin/supervisor/operator; synthetic message
lab сохранён. UI выбирает server conversation UUID и показывает direction/origin,
source, factual synthetic, typed destination и подтверждённый send status.
Provider_accepted не означает delivered/read. Обновление — bounded polling каждые
5 секунд; realtime/presence не заявляются. Открытие thread не отправляет provider read
receipt. Context/session/account change и 401/403/404 очищают старый transcript,
draft/retry; поздний ответ прежнего контекста не возвращает их. Потерянный response
повторяется с прежними text/version/key; 409 требует нового явного действия.

Migration0018 выполняется с остановленными owned writers. Она блокирует messages
на время deterministic backfill `(created_at,id)` и NOT NULL/FK validation. Это
локальный контролируемый переход, без обещания online rolling migration. Старые
hash/version/operation/provider IDs, outbox/usage и evidence остаются прежними.
Legacy actor/control/provider evidence не выдумывается. Новые tables FORCE RLS;
identity role их не читает, runtime journal может только SELECT/INSERT.

Этот документ сохраняет первый текстовый срез0018/0019. Notes, labels/mentions,
saved replies, search и unread/needs-reply добавлены в
[collaboration0025](inbox-collaboration.md). Attachments, presence/typing, SSE/WS
и provider policy/media остаются следующими результатами D.
Первый inbox не закрывает этап D или весь owner brief. Команды и результаты
проверок публикуются в [verification](verification.md); исходный scope и gates —
в [плане среза](inbox-first-vertical-plan.md).

### Порядок диалогов

`GET /v1/conversations` по умолчанию возвращает недавнюю активность первой
(`sort=newest`). Для обратного порядка передайте `sort=oldest`. Если
активности ещё не было, используется время создания диалога. При одинаковом
времени порядок определяется ID. При запросе следующей страницы сохраняйте
тот же порядок и фильтры.

### Сохранённые представления

В Inbox откройте **Сохранённые представления**, выберите нужные фильтры и
порядок, введите название и сохраните. Представление можно применить
после повторного входа. Личное доступно участнику, который его сохранил.
Командное доступно участникам с правом чтения выбранного аккаунта. Создавать
и удалять командные представления могут владелец, администратор и руководитель
с доступом к аккаунту. В представлении хранятся настройки выдачи.

Клиент использует `GET`, `POST` и `DELETE` под
`/v1/accounts/{account_id}/inbox-views`. Для сохранения передаётся UUID
запроса, повтор того же запроса возвращает прежнее представление. Для
изменения фильтров можно сохранить новую конфигурацию и удалить прежнюю.

В **Избранном** можно отметить открытый диалог и позже перейти к нему из
списка. Отметки личные и привязаны к текущему аккаунту. API использует
`GET /v1/accounts/{account_id}/inbox-favorites` и идемпотентные
`PUT` и `DELETE` с идентификатором диалога в конце пути.

### Уведомления об упоминаниях

Кнопка **Уведомления** показывает 10 последних непросмотренных упоминаний
в выбранном аккаунте. После первого открытия счётчик обновляется при
сигнале Inbox, в том числе когда панель свёрнута. Полный список доступен
в разделе **Совместная работа**. Упоминание отмечается просмотренным
после появления связанной заметки в видимой области страницы.

### Профиль клиента

В карточке контакта откройте **Профиль клиента**. Имя и организацию видят
операторы с доступом к аккаунту. Владелец, администратор и руководитель
могут редактировать профиль. При одновременном редактировании одно
изменение сохраняется, а второму оператору предлагается загрузить
текущую версию. Имя и организация хранятся отдельно от идентичности,
подтверждённой провайдером.

В профиль можно добавить до восьми полей с собственными названиями,
например регион или сегмент. Названия должны быть уникальны без учёта
регистра. При запросе `PUT` массив `attributes` заменяет поля целиком.
Пустой массив очищает их. Запрос без `attributes` сохраняет прежние поля.

### История обращений контакта

Откройте **История обращений** в карточке контакта. Список включает прямой
диалог с пользователем и вручную связанные чаты выбранного аккаунта.
Он отсортирован от недавних обращений, показывает статус и позволяет
перейти в диалог с обычной проверкой доступа.

В чате владелец, администратор или руководитель может нажать
**Связать с контактом**, найти существующий контакт по имени или ID
пользователя и сохранить связь. Связь можно изменить или снять. При этом
сохраняются исходные ID, переписка, назначения и подтверждения провайдера.
Связь фиксирует контекст обращения, а источник идентификации остаётся
свойством контакта.

API использует `GET /v1/accounts/{account_id}/inbox-contact-history/{contact_id}`
с постраничной выдачей, `GET /v1/accounts/{account_id}/inbox-contact-directory?q=…`
для поиска контакта и `PUT /v1/accounts/{account_id}/inbox-contact-links/{conversation_id}`
с полями `contact_id` и `expected_version`. Для снятия связи передаётся
`contact_id: null`.

### Приоритет диалога

Приоритет общий для команды и виден в открытом диалоге. Низкий, высокий
и срочный приоритеты также отмечены в списке. Владелец, администратор и
руководитель с доступом к аккаунту могут менять приоритет. По умолчанию
приоритет обычный.

Для изменения используется `PUT /v1/accounts/{account_id}/inbox-priorities/{conversation_id}`
с полями `priority` и `expected_version`. Список и карточка диалога возвращают
текущую версию. При конфликте версий Inbox обновляет данные. После успешной
записи команда получает сигнал обновления списка и карточки через SSE.

### Отложенные диалоги

В открытом диалоге укажите дату и время в UTC и нажмите **Отложить диалог**.
Откладывать и возвращать диалоги могут назначенный оператор, владелец,
администратор и руководитель с доступом к аккаунту.

Диалог переходит в очередь **Отложенные** для всей команды. Он возвращается
в обычные очереди по сроку, при новом входящем сообщении или по кнопке
**Вернуть сейчас**. Импорт старых сообщений не прерывает отсрочку. Решение
диалога снимает отсрочку. При наступлении срока открытый Inbox обновляется
при следующей фоновой проверке, обычно в течение 30 секунд.

Клиент использует `PUT /v1/accounts/{account_id}/inbox-snoozes/{conversation_id}`
с полями `until`, `expected_version` и `expected_inbound_sequence`. Значение
`until: null` возвращает диалог в работу. Для списка отложенных диалогов
в пользовательской сессии передайте `snoozed=true` в `GET /v1/conversations`.
Этот фильтр можно сохранить в личном или командном представлении.

### Объединение диалогов

В исходном диалоге владелец, администратор или руководитель может нажать
**Объединить с диалогом**, выбрать открытый основной диалог того же аккаунта
и подтвердить. Исходный диалог переходит в решённые. В основном диалоге
появляется раздел **Присоединённые диалоги** со ссылками на исходную историю.
Каждая переписка сохраняет исходные ID, адрес доставки и журнал.
Ответ из основного диалога отправляется по его собственному адресу.

Новое входящее сообщение в присоединённом диалоге или команда **Открыть
снова** возвращают его в рабочую очередь. История объединения сохраняется
с участником, временем, обоими ID и причиной завершения связи. Один основной
диалог может содержать несколько присоединённых диалогов.

Поиск основного диалога использует `GET /v1/accounts/{account_id}/inbox-merge-targets/{source_id}`.
Для объединения передайте UUID команды `id`, `target_id`, версии двух
диалогов и последовательность последнего входящего в
`POST /v1/accounts/{account_id}/inbox-merges/{source_id}`. Повтор той же
команды возвращает прежнюю квитанцию. Список активных присоединений выдаёт
`GET /v1/accounts/{account_id}/inbox-merges/{conversation_id}/sources`.

### Передача между аккаунтами

В открытом диалоге нажмите **Передать в другой аккаунт**, выберите аккаунт
и открытый целевой диалог. Подтвердить передачу может владелец,
администратор или руководитель с правом управления обоими аккаунтами.

Исходный диалог переходит в решённые. В целевом аккаунте появляется
отметка о передаче, а отложенный целевой диалог возвращается в рабочую
очередь. Сообщения, заметки и адрес доставки сохраняются в исходном
диалоге. Ссылку на него видят участники с доступом к исходному аккаунту.
Новое входящее или команда **Открыть снова** возвращают исходный диалог
в рабочую очередь с его адресом.

Целевые диалоги выдаёт `GET /v1/accounts/{account_id}/inbox-transfer-targets/{source_id}`
с параметром `target_account_id`. Для передачи используется
`POST /v1/accounts/{account_id}/inbox-transfers/{source_id}`. Команда
проверяет обе версии диалогов и последовательность последнего входящего
в источнике. Повтор с тем же UUID возвращает прежнюю квитанцию.
`GET /v1/accounts/{account_id}/inbox-transfers/{conversation_id}/sources`
выдаёт доступные участнику исходные ссылки с постраничной загрузкой.

### Команды маршрутизации

Откройте **Команды маршрутизации** в Inbox. Владелец, администратор или
руководитель может создать команду, изменить состав и поместить команду
в архив. В состав входят действующие участники с правом ответа в аккаунте.
Команда использует уже выданные права участников на аккаунт.

В открытом диалоге выберите **Команда диалога**. Назначение команды
сохраняет персонального исполнителя. **Фильтр по команде** показывает
соответствующие диалоги выбранного аккаунта и отмечает команды, в которых
состоит оператор. Фильтр можно сохранить в представлении. Архивная команда
остаётся видна в старых назначениях и доступна для фильтрации.

`GET /v1/accounts/{account_id}/inbox-teams` выдаёт каталог, а
`PUT /v1/accounts/{account_id}/inbox-teams/{team_id}` сохраняет имя,
состав и состояние архива с проверкой версии. Для назначения используется
`PUT /v1/accounts/{account_id}/inbox-team-assignments/{conversation_id}`.
Для списка диалогов команды передайте `team_id` в
`GET /v1/conversations` с пользовательской сессией.
