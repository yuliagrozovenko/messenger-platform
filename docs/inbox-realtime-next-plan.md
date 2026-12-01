# Inbox realtime, presence и typing0026–0027: состояние поставки

**Реализованный локальный срез; его локальные verification gates закрыты.** Прежний
проект дизайна после0025 воплощён в source baseline dc52de8, current0c38df4. Актуальный wire/SQL/
authority contract находится в [inbox-realtime.md](inbox-realtime.md); этот документ
фиксирует проверенную границу и оставшуюся последовательность. Он не объявляет
готовность коммерческого D или полного A–F.

Основание остаётся прежним: owner-brief.ru.md §§8–12/15–17 и acceptance1/2/3/6/13/20.
Два cookie-оператора должны получать своевременный reload hint своего account,
читать данные через current authorized GET, видеть eligible коллегу и advisory
typing. Reconnect восстанавливает cursor либо явно требует resync. Claim/CAS и
provider/send policy обязательны независимо от advisory presence.

## Что реализовано

| Область | Текущий source contract |
|---|---|
| Transport | Один selected account на fetch SSE; cookie + X-Workspace-ID + bootstrap Origin gate; API key не получает private stream |
| Data boundary | Только fixed reload reasons и account/synthetic/protocol metadata; без private bodies, previews, actor/resource UUIDs, destination, counts, hashes или keys в SSE |
| Bootstrap/replay | ready → fresh authorized GET; encrypted actor-bound cursor; shared/personal positions и workspace policy epoch; HTTP410/typed resync вместо silent gap |
| Durable writers | Admission, result/incoming/history projection, controls, notes/catalog, personal seen/mention ACK и lifecycle интегрированы с reload hints в той же transaction; replay/no-op не создаёт новый effect |
| Fresh authority | Immutable original cookie/session/user/member/factor generations; короткие SQL scopes и проверка после ожиданий; background SSE/GET/automatic ACK не обновляют idle last_seen_at |
| Storage | Пять FORCE RLS таблиц0026; scoped FK, bounded events/streams/connections/presence и counters/floors;0027 добавляет только partial pending-result index |
| Retention | Отдельная sealed realtime compaction capability; старый private purge не расширен;24h target может сокращаться под event pressure с явным cursor floor |
| Presence/typing | Current eligible colleagues через scoped GET; finite viewing/typing TTL, original connection token и monotonic sequence/tombstone; hint не меняет ownership, messages или usage |
| Console | Transport/context epochs, refresh coalescing и ready barrier; bounded degraded polling/expiry watchdog; hidden/offline pause с сохранением cursor/drafts и одним online resume; остановка blur/idle typing; stale editor body скрывается без потери независимого draft |
| MAX backpressure | Raw receipt может остаться durable pending без ACK; observed result сначала capture, затем idempotent projection, чтобы feed503 не стёр уже полученный результат и не вызвал повторный POST |

При реализации уточнены прежние design proposals. Billing/financial change
использует coalesced workspace policy epoch без N-account lock fanout. Private
body expiry обнаруживается30s refresh watchdog/current GET, а исходный sealed
payload purge не пишет feed и не получает stream права. Late shared-only worker
preparation разрешена только под уже удерживаемым exclusive account mutex,
без новых account/IAM locks после usage. Детали и точные limits описаны в
реализованном протоколе; исторические proposals не являются альтернативным API.

## Подтверждённая граница

Frozen baseline dc52de8 прошёл **1616 Python tests,0 skipped,7 warnings,1521.72s**
(work/realtime-python-full-first.log). Selected109-check run ранее проверил
durable MAX capture/projection, background seen POST, MAX typing policy и raw
pending fairness. Эти checks синтетические и не доказывают live MAX.

После baseline ревью нашло другой fairness defect: oldest pending observed proof
заполненного account A мог блокировать free account B. Его исправление и два fresh
READ COMMITTED snapshot guards прошли **102 focused PostgreSQL checks/100.10s**.
Actual snapshot races дают candidate1/fresh follow-up0 без resend/reservation loss.
Результат1616 относится к версии до этого исправления. Current full backend прошёл
**1621 passed,7 warnings,1537.14s (25:37)** (`work/realtime-python-full-final.log`);
Python source не менялся после003dd20 и совпадает с current0c38df4.

Mock UI завершился **219 passed,2.8min**; TypeScript/production build прошли.
Первый focused run20/22 и первый full216/219 не считались успешными: уточнены
test-only timing barriers и три неоднозначных status selectors. Focused repeat
22/22 прошёл20.5s. После actual offline failure добавлен network pause/resume:
**24 focused UI checks passed/20.1s**. Final current console прошла **222 mock UI
checks/3.0min** (`work/realtime-ui-full-current.log`), включая stranded-stream/45s
watchdog case. TypeScript/build PASS:205ms/65 modules, JS500.21KB/gzip144.07KB с
>500KB chunk warning (`work/realtime-console-build-final.log`). Actual feed/restart
подтверждён отдельным третьим browser run ниже.

TEST обновлён до0027. Actual0025→0026 сохранил74 tables/39797 prior rows и hashes
прежних fields; пять новых таблиц были пустыми до fixtures. Actual0026→0027
сохранил79 tables/40868 prior rows и hashes прежних fields, добавив только index.
Исключение comparison — alembic revision. DEV тоже обновлён0025→0027:74 prior tables/
4421 rows/counts/fields и old financial/collaboration definitions сохранены, пять
новых таблиц пустые до actual fixtures. Schema drift check прошёл. Защищённый
preupgrade same-revision checkpoint подтвердил74 tables/4421 rows/61 FORCE RLS;
ни upgrade, ни старый checkpoint не заменяют новый restore0027.

Новый encrypted nonempty restore0027 **8e5cc11472954b96bc16034151b7cdd8** прошёл:
**79 tables/7381 rows/66 FORCE RLS**, все пять realtime tables nonempty
(streams66/events278/budgets33/connections8/presence5), migration replay, sealed
roles/meters/floors/rollback probes и exact pending-result index catalog.
Encrypted roundtrip/source all hashes unchanged/clone removed подтверждены в
`work/realtime-backup-restore-final.log` и `work/realtime-restore-index-report.json`.
Это локальный restore, не production/off-site rollout.

OpenAPI экспортирован с явным200 text/event-stream после исправления первой
declaration-only ошибки export. Self-check нового owned-process controller
подтвердил Job Object membership двух Python и двух hidden conhost children
и zero active после cleanup; это была проверка OS ownership. Первый actual run
дал **6PASS/1FAIL/2.7min**: native offline не убрал connected indicator за strict5s,
поэтому API2 cold restart ещё не выполнялся. Исправление проверено focused24 UI.
Controller этого run подтвердил all7 Job trees→0,
PIDs reaped/ports8000/8001/5173 free; sampled client peak45 включает1sampler,TEST0.
Это ограниченное observation failed run, без capacity/graceful-drain claim.

Второй actual run дал **6PASS/1FAIL**: offline прошёл, owned cold API2 restart
выполнен, но новая note не появилась за15s. Старый connected indicator позволял
пройти barrier до нового ready, half-open Vite proxy задерживал EOF. Scoped proxy
fix распространяет premature upstream close на downstream; actual barrier ждёт
нового ready, отдельный mock case проверяет stranded-stream/45s watchdog.
Failures не объявлены PASS; durable data loss не установлен.

Третий actual run — **7/7 PASS/2.7min**, realtime case **32.0s**
(`work/realtime-real-e2e.log`). Controller подтвердил old API2 tree0/new health,
все8 owned role trees→0/direct handles reaped, cleanup_errors empty и свободные
8000/8001/5173; client peak45 включает1sampler,TEST0. EN screenshots1440px/390px
просмотрены без geometric overflow; RU функционально проверен до EN screenshots.
Это local functional evidence, не capacity/SLA/graceful-drain proof.

Final standalone Node regression **7PASS/348.6ms** проверила удаление query fields
и normal/premature SSE completion (`work/realtime-vite-proxy-check-final.log`),
сохраняя Error identity/обычные diagnostics; ранние2logger checks сохранены. Source audit
нашёл потенциальный вывод query, фактической утечки первого actual run не установлено
(root inspection count0). Command: npm run test:config.

## Проверенные gates и оставшиеся границы

| Gate | Полученное evidence | Что требуется до закрытия среза |
|---|---|---|
| Schema/roles | TEST/DEV preservation, metadata drift и новый restore0027/79tables/7381rows/66FORCE RLS/roles/index PASS | Production/off-site recovery отдельно |
| Writer/rollback | Atomic hints/personal ACK/replay/full-feed rollback/durable proof и late fairness/snapshot входят в full1621 PASS | Live provider boundary отдельно |
| Commit/restart | Actual API1 mutation→API2 stream, root-owned cold API2 restart/replay/fresh bootstrap прошли в third7/7 | Full process/provider/storage fault scope отдельно |
| Authority/privacy | PostgreSQL original actor/revoke/idle/MFA/scope/SQL-wait, mock context loss и actual current scope revoke/UI cleanup PASS | Full live account/production audit отдельно |
| Cursor/retention | PostgreSQL floors/compaction/pressure, mock410/ready и actual reconnect/restart PASS | Mock410 не является actual DB compaction browser case |
| Budget/fairness | Full1621 с fairness/snapshot; third actual peak45 с1sampler/TEST0, app ceiling50 | Reconnect/noisy-account/slow-reader нагрузка и capacity отдельно |
| Presence/typing | PostgreSQL/mock policies и actual colleague typing/stop/no customer side effect PASS | Полный live scenario отдельно |
| Actual browser | Third7/7/2.7min, realtime32.0s; первые два6/1 сохранены; EN1440/390 screenshots reviewed, RU functional PASS | Capacity/SLA из этого не следуют |
| Recovery/cleanup | Restore0027 encrypted roundtrip/roles/meters/floors/probes/source unchanged/clone removed PASS; all79 post-smoke counts/hashes7381rows и protection definitions unchanged | Production/off-site/rekey recovery отдельно |
| Process smoke | Clean31ff0e9/schema0027 owned2API+2jobs smoke30/30 PASS, exact fixtures removed, all4 direct PID reaped/independently absent; historical0025 evidence сохранено | Forced exit1 не доказывает graceful drain; capacity отдельно |
| Regression/artifacts | Current1621Python/222UI/7Node/build, public OpenAPI/schema drift, actual7/7, restore и clean smoke/post-smoke PASS | Следующий код — M1 strict inspection promotion; весь A–F остаётся active |

Smoke `3cda710c58c14d5392764f4694f25b2d`:4 logical accounts,10.0/s за3s,15/15 perAPI,
0errors/lost/duplicates/HMAC failures;30 unique signed webhooks/provider_accepted/
committed usage, period/quota30committed/0reserved. APIp95/p99 154.706/158.222ms,
webhook creation-to-sink upper-boundp95/p99 122.282/127.551ms; точное определение
и boundaries — [verification](verification.md). Queue peaks4send/1webhook,
oldest0.469539s, drain0.504s. Shared host и параллельный scanner dependency download
не позволяют считать этот small smoke isolated capacity evidence.

Двухпроцессные atomic caps и bounded SQL проверки не подтверждают1000 одновременно
активных browser streams, reconnect storm или production latency. Их нагрузочные
доказательства остаются отдельными от прошедших7 функциональных browser cases.
Три исторических1000-account messaging targets остаются FAILED/open.

## Следующая последовательность

1. Full1621 Python/222 UI/7 Node/build, third actual7/7 и restore0027 выполнены;
   промежуточные failures, commands/durations и historical0025 evidence сохранены.
2. На clean31ff0e9/schema0027 owned2API+2jobs smoke30/30 завершён; exact cleanup
   сохранила79table counts/hashes7381rows и все protection definitions против
   encrypted backup8e5cc114… (`work/realtime-post-smoke-preservation.json`).
3. Продолжить M1 strict inspection promotion из reviewed ignored prototype по
   media plan; ready gate требует отдельной actual antivirus verification.
   Оставшиеся owner требования вести по полному A–F; realtime не завершает платформу.

Следующий [media/upload/reply-to plan](inbox-media-next-plan.md) — дизайн и ignored
Pillow prototype под review; M1 и antivirus-ready gate не implemented.
Обязательными остаются private upload/quarantine/scanning и основные media/reply
capabilities; teams/round-robin, pending/snoozed с durable timers, cancel до
irreversible effect; Cloud templates/window/opt-in/opt-out/routing; contact editing,
audited merge, scoped history/import/export; реальные MAX/WhatsApp accounts и
операционные approvals. Commercial billing/provider policy/admin, production/
off-site recovery, soak/fault/release/canary/rollback и economics также открыты.
