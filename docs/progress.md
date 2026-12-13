# Архив этапов разработки

Актуальные возможности и дальнейший план собраны в [статусе проекта](project-status.md).
Ниже приведены исторические результаты и решения для указанных ревизий.

## Проверенный backup/restore 0031 · 1 декабря 2026

Штатная команда `scripts/backup_restore_check.py --scanner-0031` прошла
на двух локальных кластерах PostgreSQL 18.6. Из сохранённого шифрованного
архива восстановлены 103 таблицы и 93 строки. Совпали отпечатки строк,
проверены 40 групп каталога сканера и четыре каталога подсистем, повторная
сверка подтвердила сохранность источника. Восстановленная база сохранила
исторический домен сканера и закрытое операционное состояние. Временные
базы и роли удалены. [Запуск и параметры](backup-restore.md)

Миграция `0031` и backup runner интегрированы в `main`. Для установки
сканера используется явная внешняя транзакция. Стандартная цель миграций
остаётся `0030`. Для дальнейшего запуска нужны восстановление рабочего
домена и приёмка AV.

## История локальных проверок · ноябрь 2026

Цель — весь `owner-brief.ru.md`, этапы A–F. Нижеприведённый локальный срез не заменяет
коммерческую платформу и не закрывает оставшиеся требования. Goal остаётся active.

Кандидат `0031` сохранён в отдельной ветке `scanner-0031-candidate`, коммит
`4202273`. Полный граф `0001`–`0031` на PostgreSQL подтвердил откат к `0030`
и отдельный `COMMIT` с исходной внешней транзакцией. Для подтверждённой схемы
проверены 40 групп каталога, сохранность 97 прежних таблиц и пять новых таблиц.
Непустой шифрованный снимок восстановлен в новую временную базу. Совпали
103 отпечатка и 93 строки, подтверждены исходная история сканера и независимый
аудит Inbox, media и ownership. После восстановления историческая привязка
домена сохранена и scanner закрыт до явного восстановления домена.

`pg_restore` изменил группировку условий в 14 из 398 ограничений `CHECK`.
Кандидат использует отдельный точный профиль восстановленного каталога.
Обе временные базы и роли удалены, общий каталог и scratch вернулись к
исходному состоянию. 236 профильных тестов, отдельный тест выбора профиля
и Ruff прошли. Доказательство восстановления сохранено в
`work/media-scan-nonempty-restore-root-exit-first.json`, SHA256
`8a87cd569aa63832decd49a58e42652326094f740220e3ccabbe6fc40ac427e6`.
Следующие части работы включают штатный маршрут backup, восстановление домена
и рабочий запуск scanner. Обычная миграция в `main` закреплена на `0030`.

Штатный `migrate --check` использует отдельное соединение PostgreSQL и сверяет
метаданные по фактической ревизии `0030` или `0031`. На PostgreSQL прошёл тест
`0030` с проверкой `REPEATABLE READ READ ONLY`, закрытия соединения и сохранения
98 отпечатков. Четыре отдельных запуска CLI на временной базе вернули `0` для
`0030`, `0` для `0031`, `1` с одним отличием после добавления контрольной колонки
и `0` после её удаления. Отпечатки 97 прежних таблиц и 40 групп каталога совпали.
Временная база и роль удалены. Отдельно прошли 152 профильных теста и Ruff.
Подробности в [описании сравнения](media-schema-comparison.md).

Подготовлены [метаданные и сравнение scanner-схемы](media-schema-comparison.md).
Отдельный registry копирует 97 прежних таблиц и добавляет пять новых. Реальное
сравнение PostgreSQL на owned clone дало `0 / 0 / 1`: чистые `0030` и `0031`
совпали с моделями, временная колонка дала ровно одно ожидаемое различие.
После удаления колонки подтверждены все 40 групп каталога, 97 прежних отпечатков
и пустота пяти новых таблиц. Роль и временная база удалены, исходные базы
сохранены, процесс проверки завершился с кодом 0. Receipt SHA256:
`6f4d60ccd93c5dbacb4cec753778af1aae7ad35d476830dc28a15352253ab4e0`.
Код `21b62a6` и `ea91218`, 38 тестов моделей, 121 проверка comparison/observer,
120 отдельных fake controls и Ruff прошли. Постоянная ревизия `0031` пока не
подключена. Обычная цель миграций закреплена на `0030`.

Настоящий supplied-connection Alembic переход0030→0031 проверен на новой marked
базе: callback rollback после фактического stamping/full40 и отдельный COMMIT с
независимым committed RO/RR40, прежними97hashes и пятью пустыми scanner tables.
Оба case сохранили original PRE connection/RootTransaction/top-level XID;
cursor observer в каждом подтвердил290dispatch/returns, Core SELECT2/UPDATE1,
pending0/unknownFalse и detach до outer transaction control. После свежего40
reproof удалены ровно8ACL/NOLOGIN role и собственная база;5raw closes,8baseline
RO COMMIT/closes,6RootReads и2SQLAlchemy close/dispose завершены. Полные исходные
sources/scratch/shared сохранены; actual normalexit0, ресурсов не осталось.
Receipt `work/media-scan-alembic-root-exit-first.json`, SHA256
`22df52f2ea066644633c2e62ee532eb1e98f87760a50457f28d1ec122bf7ff65`.
Code3563516: post-stamp guard и cursor observer;168focused passed/0skip0.93s.
Отдельные fake helper/controller42/78cases и Ruff прошли. Постоянная revision0031
не зарегистрирована; далее compatible dispatch/source audit/global role policy,
полная migration integration и nonempty0031 restore/startup. AV/ready/download
и full A–F остаются открытыми; DEV/TEST0028 и media default-off сохранены.

Новый библиотечный [RW/RC installation boundary](media-scanner-installation-boundary.md)
реализован: packaged independent SELECT layer, фиксированная pure
POST_DDL_PRE_STAMP policy с настоящим head0030 и владелец исходного transaction
object/top-level XID через PRE→fresh role→POST. Каждый запрос использует исходный
deadline и retained result; требуются21parent/head AX locks и26после DDL.
Финальный XID проверяется после всех head/lock/role reads. Ошибка, повторный/
reentrant вызов и отмена не могут возобновить исходный reader.
Combined12suite:706passed/0skip87.36s; после отдельной cancellation правки весь
boundary profile78passed/0skip0.70s, full Ruff прошёл. Это scripted/inert evidence;
отдельный actual PostgreSQL rehearsal затем прошёл4case: raw XID restart,
отказ при лишнем SELECT grant, savepoint positive и полный previous0030 recheck.
После каждого подтверждены normal rollback/close/dispose и независимые97table
hashes/head0030/no5scanner objects/no scanner name+OIDs. Временная база удалена,
полный sources/scratch/shared baseline восстановлен; actual root normalexit0.
Receipt `work/media-scan-rw-rehearsal-root-exit-first.json`, SHA256
`55498db7b4cda1a38aa88de5078a61404251ad1ff819334fab803588fe5b9e87`.
Этот прежний run не делал Alembic stamp/COMMIT0031; последующий framework run
описан выше. Совместимость dispatch/source audit/restore/startup до постоянной
регистрации revision остаётся следующим этапом.

Последний scanner gate: на отдельной marked0031 базе подтверждены все40 групп
метаданных (31local+6shared+3supplement), неизменность97 прежних таблиц и пустота
пяти scanner tables. Первый запуск28октября прошёл первое RO чтение, но завершился
неуспешно перед повторным чтением: валидатор ошибочно отвергал действительный
PostgreSQL18 virtual XID `0/4`. Этот запуск не квалифицирован целиком.
5ноября отдельный recovery profile заново проверил весь40-family snapshot,
получил COMMIT, удалил ровно8 ACL/NOLOGIN role и собственную временную базу,
получил normal exit0 и подтвердил полное исходное sources/scratch/shared состояние.
Оставшихся ресурсов этого запуска нет. Root exit evidence:
`work/media-scan-catalogue-forty-park-cleanup-root-exit-first.json`, SHA256
`520450056e15842bac1e782eb2b51b12cbecd1800c25a88a7760c2df28274c32`.

Оба текущих RO collector теперь допускают канонический proc number0, сохраняя
положительный local XID, один own-backend lock и before/after witness equality.
Focused nine-suite run:518passed/0skip33.93s; full Ruff прошёл. DEV/TEST остаются0028,
media default-off. RW/RC POST_DDL_PRE_STAMP guard с исходным общим XID и
реальным head0030 теперь прошёл actual rehearsal; затем постоянная0031,
source audit/dispatch, nonempty0031 restore и startup/races. AV/ready/download
и полный A–F scope остаются открытыми.

Последний отдельный media restore gate: saved encrypted0030 artifact
`bc3de879b44945e4a9f3b323caf500ff` восстановлен за75.734s,98tables/7651rows,
все19protected tables непусты. Это сохранение historical источников в отдельном
clone; operational domain recovery, scanner ready и production не квалифицированы.
DEV/TEST остаются0028, media default-off, full1996 повторно не запускался.

Следующий срез — ограниченный scanner worker и immutable результаты отдельных
попыток. Повторная подготовка FreshClam 23 октября остановлена до запуска по
порогу свободной RAM: 5,2 GiB при требуемых 6 GiB. Native update и сетевые запросы
не выполнялись, состояние баз сохранено. Антивирусный допуск остаётся закрыт;
очередь scanner не даёт upload статус ready.

24октября +07:00 свободная RAM прошла тот же6GiB gate. Третий actual official
FreshClam завершился44.110s/exit0, добавилmain.cvd63 и обновилdaily.cld28162;
Job2total/0active, handles reaped, cleanup без ошибок. Пять Sigtool probes
проверили metadata всех3баз и detached signatures main/bytecode. DailyCLD —
local updater derivative от ранее signed CVD; отдельную подпись CLD не заявляем.
Полный engine load/version/INSTREAM и AV admission ещё не проверены: допуск закрыт.
Подробности и provenance в [scanner prerequisites](media-scanner-prerequisites.md).

Отдельный foreground-clamd component profile24октября остановился до child:
6377914368bytes freeRAM при том же6GiB пороге6442450944.0total/0active,
1.109s, cleanup и117sources/34runtime files/readonly snapshot сохранены.
VERSION/INSTREAM/EICAR не запускались; уменьшения лимита или retry не было.

Локальные scanner components теперь реализованы отдельно: immutable claims и
результаты с закрытым AV, bounded canonical codec, расчёт prepaid metadata и
связка настоящего AEAD с существующим Windows inspector. Прошли242pure checks
(165types/50budget/27bridge) и4actual Windows сценария TXT/PNG: valid/rejected,
с reaped handles и0active processes после каждого. Полный durable scanner ещё
не подключён: новая SQL authority0031, миграция, startup, PostgreSQL races
и restore для0031 не квалифицированы.

Следующий срез реализовал worker orchestration с явно передаваемым store:
исходный deadline, singleton admission, immutable pending capture, lookup-only
после потери claim ACK, recovery capture/project без повторного сканирования,
физическая settlement при отмене и постоянная блокировка при неизвестном исходе.
Пройдено270combined pure checks и2actual Windows проверки worker: настоящий
структурный child и отмена собственного sleep probe, оба с0active/reaped handle.
Store в этих проверках scripted; PostgreSQL adapter, authority0031 и startup
ещё не подключены. Ни антивирусный verdict, ни ready/download не разрешены.

Следующий [SQL preflight и rollback prototype](media-scanner-sql-preflight.md)
добавлен в API package: независимый frozen0030 validator с каталогами доступен
без scripts/, RW/RC collector проверяет все31actual группы,20cutover locks и
реальный PG XID до/после callback. Прошли125pure/0skip и4actual PG/0skip29.15s:
rollback схемы31, genuine savepoint, два COMMIT/BEGIN+relock с тем же Python
RootTransaction и изменённым PGXID, а также отсутствующий domain lock. Схема31,
роль и scanner факты откатились; все98old fingerprints/31catalogue groups
сохранились. DEV/TEST0028 и scratch inventory неизменны. Это ещё не постоянная
миграция31, не adapter/startup, не committed ACK/race/restore qualification.

Независимый [collector0031](media-scanner-catalogue-capture.md) теперь отдельно
снимает31catalogue families и6shared families без appSQL/model imports. Прошли
277scripted checks/0skip/1.49s и1actual committed-prototype capture11.43s:
same-snapshot pg_dump, настоящий COMMIT/BEGIN с тем же snapshot и другимVXID,
SAVEPOINT,97old data fingerprints и5empty scanner tables. Уникально marked
NOLOGIN role и собственный clone удалены; DEV/TEST и весь shared baseline
сохранены. Pins/постоянная migration31/adapter/ACK/races/restore31 ещё открыты.

Независимая schema-origin сверка90function bodies и остальных заявленных
локальных объектов/явных grants не нашла расхождения с dump. Ограничения NOT
NULL names, index operational state и shared/effective privileges зафиксированы;
literal draft получен только из actual metadata, остаётся неутверждённым.

Следующий [receipt decoder](media-scanner-receipts.md) добавляет строгую границу
всех7scannerRPC без I/O или подключения store.407handcrafted cases/0skip/0.87s
и1actualPG/0skip/10.85s прошли: настоящий SQL::text, UUID subtype драйвера,
исторический claim, nested projection и повторы, AEAD декодированного объекта.
Rollback восстановил98fingerprints/31families; DEV/TEST и shared inventory exact.
Декодирование не доказывает COMMIT/settlement: adapter/startup/ACK/races/restore31
остаётся открытым. AV/ready/download по-прежнему закрыты.

Следующий [SQL store](media-scanner-sql-store.md) реализует семь отдельных
транзакций с фактическим restricted LOGIN, исходным deadline, SQL≤2s/lock≤1s,
явной подготовкой RPC и COMMIT+close перед выдачей receipt. Отмена не отменяет
driver task; единый4s cleanup и неизвестный COMMIT сохраняют постоянный poison.
Прошли186scripted cases/0skip/5.72s, включая root fixture failure-retention:
неизвестная очистка роли удерживает marked clone вместо безусловного DROP.
Все119предыдущих источников сохранены. DB/credentials/native/network в этом
профиле не использовались. Store не подключён к приложению, AV остаётся закрыт.

Последующий actual direct-LOGIN base прошёл1case/0skip/0warnings/14.37s,
root19.078s:19отдельных COMMIT всех7RPC,2настоящих AEAD объекта, replay/history/
busy и15actual42501 отказов вместе с ACL audit.34intent/34backend witnesses
связаны как19store+15denial; каждый backend независимо подтверждён отсутствующим.
Все4client Job процесса завершились,0active/reaped handles; temporary marked
роль удалена перед clone, их отсутствие подтверждено отдельно. DEV/TEST0028
catalogues/counts/hashes, shared/scratch inventories и130guarded inputs совпали;
83tables/7433rows и83tables/60315rows сохранены.97old fingerprints в clone
неизменны, jobs pending/uploads quarantined, AV not_run/av_gate_closed.
До actual запуска отдельно прошли83launcher/11RO-task/24LOGIN-helper pure checks.
Подробности в [SQL store](media-scanner-sql-store.md).

Следующий реальный отрицательный профиль подтвердил deferred COMMIT refusal:
actual23503 на точном временном FK,0новых scanner rows,97old fingerprints exact,
нет DTO, постоянный poison и отказ до второго connector. Child PARK/точный
client Job reap4total/0active, reader EOF0bytes, root13.188s; pytest pass не
заявлен. После сохранения retained-stage evidence отдельная очистка27октября
прошла103pure/0skip/0warnings/1.69s и actual exact role COMMIT→plain database DROP
с обоими ACK, штатными close и полным исходным DEV/TEST/shared/scratch/code
baseline. Удалены только marked clone/роль с проверенными OID,8ACL dependencies
и двумя штатными database limits. До очистки собственный остановившийся PG был
запущен из существующего data directory без init/migrate; внутри очистки нет
service actions/PG signals/FORCE/CASCADE. DEV/TEST0028 прежние83/7433 и83/60315.
Отдельный actual Windows/Proactor forwarding component прошёл27октября:
1case/0skip/0warnings/1.07s, root9.563s. Через три собственных ephemeral gates
проверены pending accept→stop, SELECT1/BEGIN READ ONLY/ROLLBACK→normal close
и stop при двух ожидающих socket recv. Использовался только TEST0028/postgres
с default read-only, без DDL или scanner LOGIN. Все gate tasks/sockets и оба
driver close завершены в исходных бюджетах. Ledger13records/2native witnesses;
Job4normal/0active/reaped handles, reader EOF без warnings/async diagnostics.
Root независимо проверил отсутствие обоих backend identities и0application
backends, завершил все7RO owners; DEV/TEST/shared/scratch/code и runtime source
сохранились. Отдельные pure profiles111gate/23child-owner/96root-boundaries
прошли без skips/warnings. Это physical forwarding prerequisite; выбранный
COMMIT и потеря ACK в нём не выполнялись. [Доказательства](media-scanner-sql-store.md).

28октября отдельный run98942bd8… квалифицировал original-claim selected COMMIT
ACK loss: root17.609s/normal exit0, held C(COMMIT)/Z(idle),0forwarded ACK/no DTO,
cut authorization sample1.453s внутри исходных30s. Настоящий driver отказ
ConnectionDoesNotExistError→ScanStoreUnsettled сохранил commit_unknown/poison;
повторный discovery отказал до второго connector. Child PARK/exit1 является
ожидаемым отрицательным результатом, не обычным pytest pass. Job4/0/reaped,
9RO+3Oracle owners settled, after-witness absence и исходные данные сохранены.
Предыдущие25f3/952 остаются unqualified с прежними unknown; исправлены точный
postgres fixture-control contract и host(inet) вместо inet::text с /32.

Затем отдельная exact cleanup удалила только marked DB1368276/role1372186:
fresh97/private322a/8True claim proof, role COMMIT/plain database DROP ACK,
3normal closes/1Task/6RO и полный ORIGINAL DEV/TEST/shared/scratch/source baseline.
Publication sample7.032s в исходных45s, REPORT+matching status+actual root exit0;
product poison/recovery не сброшены. Focused pure551(31/68/452), отдельные124host
и375cleanup не суммируются с историческим full1996. [Проверка и hashes](verification.md#actual-selected-commit-ack-loss-and-exact-cleanup).

Следующий отдельный synthetic run395977339f1141fe89b839a4616fbe31 проверил
реальную связку SQL store→ScannerWorker→AEAD→Windows inspector→capture/project:
**1case/0skip/0warnings/20.82s**, actual root normal exit0. Шесть restricted-LOGIN
операций завершились; независимый RO observer подтвердил до native committed
1/1/0/0/0 и4scanner witnesses absent, после capture/project —1/1/1/1/1,
все6witnesses absent, original97/catalogue/private scope и canonical facts.
Structural outcome structural_ok, AV not_run/av_gate_closed; projection retry_wait,
uploads quarantined. Job6total/0active/0terminated/reaped/handlesclosed, quiet EOF,
9root reads complete и3Oracle normal-close ACK/pending0. Внешняя exit attestation
квалифицирует только этот измеренный closed-AV component. Полная interpreter/
extension dependency closure inspector не pinned/verified: runtime guard покрывал
четыре root runtime файла и frozen source chain.

Отдельная exact cleanup затем удалила только own DB1376256/role1380166 за7.875s
в исходных45s: fresh1/1/1/1/1,9True result proofs, original97/catalogue/private
digests, untouched sibling,2quarantined uploads/prepaid bounds и exact8role ACL.
Role COMMIT ACK→plain database DROP ACK,3owner normal closes и8reader COMMIT/close,
6complete root reads/7activity snapshot clear ACK и полный ORIGINAL DEV/TEST/
sources/shared/scratch baseline подтверждены. Root cleanup normal exit0 recorded
отдельно. Activity evidence ограничено указанными snapshots и поддерживаемой
root quiescence; observed338 dependency overlay не объявлен golden authority.
Нет FORCE/CASCADE/DROP OWNED/backend signals/service actions внутри cleanup.
[Evidence и hashes](verification.md#actual-sql-store-worker-and-windows-inspector-composition).

Перед actual run прошли44bounded controls2.22s. Commit
`34f880104f25198ac8b7cd73ee82b99b7ad8b34d` ранее добавил2scripted composition
cases: targeted2passed1.11s и final combined118passed6.64s — отдельные проверки.
Первый combined дал117pass/1failure existing30ms deadline test; isolated и
selected-group reruns прошли, причина failure не установлена. Cleanup controls
27/3/4passed в отдельных3.31/1.02/2.65s используют fakes, не actual SQL.
Эти профили не увеличивают historical full1996; full suite не повторялся.

Races, product recovery/integration, migration/bootstrap/catalogue31, restore31
и startup ещё открыты. INTEGRATION_APPROVED=False, AV/ready/download закрыты;
full1996 не повторялся, A–F/acceptance26 не завершены, goal остаётся active.

| Этап | Реализовано | Проверено | Осталось |
|---|---|---|---|
| A | Новый monorepo, read-only audit source/licensing, dated capability research, ADR/risk register, contracts/simulator, MAX identity и WA QR prototypes, live procedure | 38 Python, 9 Node mock/HTTP tests, установленный SDK импортируется без browser | Live owner account; engine advisory; MAX Web stable identity/feasibility; Open Client architectural gate; полные доступные Meta docs |
| B | User registration/verification/reset/MFA/cookie sessions and reload bootstrap, recovery codes/secure factor replacement, workspaces, roles/account scopes, keys, invitations; encrypted identity+invitation mail outboxes, separate DB-role workers, atomic local sink, bounded default-off TLS SMTP; durable send/outbox/result/events/HMAC webhook, RLS/composite FK, audit, console; HTTPS backend/UI default-off | Real PostgreSQL role separation and email races/rollback/lease fencing; 21 invitation tests; actual owned mail worker processes0/0, two local files and exact fixture cleanup; actual browser signup→MFA→workspace/account→reload→send→jobs→recovery login→MFA replacement→send; 66 UI checks; 15 send admission/replay races including advisory/account/quota waits, revocation/key expiry/TTL and reservation rollback | Authorized external SMTP/mailbox delivery and sender operations; recovery after loss of all factors/compromised device; external endpoint test |
| C | Durable synthetic MAX Bot vertical: typed destinations/hash compatibility, protected encrypted onboarding/global ownership, connection snapshots, outside-SQL dispatch, claims/owner/rate fencing, authenticated encrypted raw intake/projection/customer webhook; raw pending при feed backpressure и observed first result до projection | Current full1996 Python/7warnings/1668.45s включает result fairness и два fresh-snapshot guards; отдельный focused102PG/100.10s сохраняется. All synthetic; default runtime disabled | Live grants/rotation/token UI, subscription reconciliation, physical owner recovery, ingress TLS/retention/live text/media, остальные connectors/profile lifecycle/restore и approvals |
| D | Durable текстовый shared inbox, scoped contacts/assignment/takeover; private notes/mentions/catalog/search/attention/retention; metadata-only SSE/replay, presence/typing и offline RU/EN UI;0028 sealed storage meter/receipt authority; default-off local0029 encrypted upload/quarantine | Current1996Python PASS. Отдельный realtime baseline:222mockUI/7Node/build и третий actual7/7 two-API cold restart/revoke. TEST/DEV preservation и nonempty0028 restore83tables/7433rows/70FORCE RLS PASS; local scratch0029 restore95tables/7588rows,5ASGI/PG,TCP2+1+3+1+1+1 отдельными профилями и16SQL adversarial subcases PASS; optional media299focused | Extended TCP/process/resource/reaper gates, scanner proof/download/UI/reply-to и весь M1; teams/round-robin, pending/snoozed/cancel, Cloud template/window/opt-out/routing, contact editing/merge/history/export и полный live scenario |
| E | Foundation/payment0020 плюс локальный0021: independent fake refunds/disputes, durable actor/CAS reservations/unknown recovery, signed financial-v2 intake, immutable facts/invoice holds, period-scoped suspension и queued/prepared fences; RU/EN owner confirmation UI, retained read-only history при fake-off | Full1251 Python/0skipped/986.12s; final restore-checker58 и checker+harness84/0skipped/9.12s. UI168/168/build; actual refund repeat1/1/51.5s + existing4 browser passed. Nonempty0021 restore63tables/2421rows/50FORCE RLS; clean e02afa6 owned2API+2jobs smoke30/30 и все63source hashes after cleanup matched | Full commercial chargeback/provider policy, proration/scheduled downgrade/provider costs; merchant operations/admin, sandbox/live adapters и external approvals |
| F | Dev health/safe errors, isolated roles, encrypted snapshot backup/restore, bounded scheduler/load harness; financial/private/storage guards, separate purge/compaction capabilities, exact fixture cleanup и bounded local pools | TEST/DEV0028 preservation/schema drift и nonempty restore83tables/7433rows/70FORCE RLS PASS; exact catalogs/meters/probes/source hashes unchanged/clone removed. Historical0027 actual process cleanup и clean31ff0e9 smoke30/30/all79post-smoke hashes сохранены отдельно | Throughput/bounded backlog, full acceptance26, production/off-site recovery, soak/fault, capacity/economics, release/rollback/canary/production gates |

## Storage authority0028: локальная граница завершена

[Sealed storage authority](inbox-storage-authority.md) установлена в TEST и DEV.
Runtime больше не пишет Inbox meter напрямую: scoped prepare/charge RPC и source
hooks сверяют текущий cache с защищённым shadow; fresh paid receipt и первый
terminal transition связаны с server top-level transaction. Cleanup bounded,
однократный; старый physical purge не получил новых прав. Четыре media поля пока0.

Полная регрессия прошла **1996 tests,0 skipped,7 warnings,1668.45s** на неизменном
24-file freeze. DEV0027→0028 сохранила79prior tables/7381rows; TEST —79/53344.
После нового явно synthetic SQL-only tenant все4authority tables непустые.
Encrypted restore **5f7ed61c33924cd78196e682335f1ced** проверил83tables/7433rows/
70FORCE RLS, exact roles/ownership/catalog, source/cache/shadow/paid cleanup,
runtime rejection probes и physical purge ровно один раз. Source hashes unchanged,
temporary clone removed. Ruff/schema drift PASS; независимый source review без
concrete findings. [Verification](verification.md) сохраняет точные logs и failures.
Clean163f977/schema0028 owned2API+2jobs smoke прошёл30/30 без потерь/дублей;
APIp95269.944ms, webhook upper-boundp95176.101ms. Все4owned PID reaped и отсутствуют,
listeners закрыты. После exact cleanup все83counts/hashes/7433rows и5catalogs
совпали с encrypted5f7ed61c…; independent meters проверены. Capacity/soak ещё открыты.
Это локальная storage-граница, upload/scanner/download и весь M1 остаются открыты.

Следующий необходимый component `media_upload_body.py` реализован отдельно:
exact raw length/hash/EOF, bounded framing/header/event/deadline, fail-fast process
buffers и удержание slot до физического завершения cancellation-resistant receive.
Global user/session limits не умножаются между workspace. Final **125passed,
0skipped,0.58s**, Ruff и independent review PASS. Первые121PASS/1FAIL draft и
исправления timers/counters сохранены в [verification](verification.md).
Raw route/middleware и durable upload reservation/lease/encrypted BYTEA/job
теперь проходят отдельную интеграцию; scanner proof/download/UI ещё открыты.
Full1996 предшествует этому
изолированному component; его125checks не прибавляются к full result.

Отдельно проверены [шифрование, upload tickets и конфигурация ключей](media-encryption.md):
**197passed/0.44s**, **172passed/0.44s** и **92passed/0.24s** соответственно.
Реальные AESGCM/HKDF, независимый AAD oracle, tamper/rewrap/retirement,
canonical bounded tickets и строгий private keyring parser; без автоматического
чтения env/диска. Первые oversized pytest IDs вызвали Windows setup/teardown
errors; сокращены только IDs, crypto source не менялся. Эти отдельные результаты
не расширяют full1996 и не подтверждают HTTP/SQL/scanner/download readiness.
Кандидаты0029 и API orchestration проходят отдельную scratch qualification;
DEV/TEST остаются0028. Feature подключена как local opt-in и выключена по умолчанию;
ключ и флаг в локальном окружении не включались.

[API orchestration](media-upload-api.md) прошла **119passed/2.21s**
на synthetic SQL/authority seams с real intake/AEAD/cancellation. Общий исходный
monotonic deadline теперь охватывает claim/final authority/commit; неоднозначный
commit ACK восстанавливается immutable replay. Отдельный optional raw callback
в body middleware прошёл **24 ASGI checks/1.32s**, default64KiB сохранён;
local opt-in main регистрирует routes и callback вместе. Combined wiring/
orchestration/middleware — **169passed/3.97s**, включая полный ASGI2.3 отказ
до чтения тела и SQL. Subsequent genuine cookie/MFA ASGI/PG proof описан ниже;
Расширенный TCP/server scope и physical process recovery требуют дальнейшей интеграции.

На exact-marked restored PostgreSQL clone0029 прошли migration preservation
**83prior tables/7433rows/12old functions unchanged**, затем **44 SQL/AEAD
checks/2.00s** и **29 global held/revocation checks/17.157s**. Последний профиль
дождался реального истечения15s lease, проверил общий предел2 для одной user/session
в двух tenant, terminal без освобождения physical hold, exact release после
revoke и stale generation no-op. Это SQL-only synthetic evidence. Первые
generic-trigger42703 и silent purge alias defect исправлены; каждый retry начат
с заново восстановленной собственной копии. DEV/TEST не менялись; full migration
qualification продолжается. Финальная миграция с узким `SELECT(version_num)`
и startup guard прошли **26 PostgreSQL tests/131.34s** на свежих marked clones:
8 storage checks и18 runtime/catalog checks. Все clones удалены; DEV83tables/
7433rows и TEST83tables/60315rows, прежние hashes и строгий0028catalog неизменны.
Отдельный actual runtime guard прошёл0.844s без изменения95table hashes.

Root сверил все7групп literal pins и8legacy function bodies/interfaces с actual
PostgreSQL перед approval. Независимый0029checker прошёл1.047s:16protected tables,
43functions и7media objects, отдельный old Inbox audit, все95hashes неизменны.
Первоначальный positive profile сохранён отдельно. Финальная версия с paid
Inbox receipt/first-cleanup bindings прошла1.110s; checker/dispatcher —
**40passed/18.95s**, включая38schema-copy и22safe-source-copy defects, реальные
paid Inbox/AEAD sources и read-only snapshot guards. Это не actual forged-row
DDL proof. Новая зашифрованная копия0028 `c4a34ac48eb34521a32ed26bf142627c`
прошла все прежние restore checks11.937s с replay точно0028 при source head0029.

Encrypted roundtrip0029 **`28885bec592b49d99e21aba3eac1c490`** прошёл13.578s:
95tables/7588rows, все12new tables непустые, exact catalogs/hashes/source audits,
actual80-byte decrypt из сохранённого encrypted artifact, два старых purged blobs
не воскресли; exact full commit replay до/после rollback delete/purge, ровно одно
освобождение bytes и repeat no-op. Own restore clone удалён, источник0029 и
DEV/TEST0028 не изменились. Этот ограниченный roundtrip предшествует полному
restore profile ниже. В marked source сохранён один
настоящий encrypted80-byte synthetic object; scanner job pending, ready не выдан.
Его отдельный media key сохранён только в ignored encrypted test escrow.
Actual SQLAlchemy probe выявил native UUID subclass на границе authority→strict
ticket/crypto. MediaActor нормализует уже валидированные IDs с сохранением integer
identity; strict crypto/tickets неизменны. Combined64UUID+169APIchecks прошли
**233passed/4.10s** (pure/ASGI seam profile).

Финальная strict0028/0029 backup dispatch прошла **119pure checks/1.18s**.
Full encrypted0028 checkpoint **`4528a323d7a842c195d2bfaf009bb305`** прошёл14.125s:
83tables/7433rows/70FORCE RLS и все прежние probes, replay строго0028. Затем
полный0029 restore **`44633985f4874a1a938f290eaeb74781`** прошёл20.579s:
95tables/7588rows, все12новых tables непустые, все пять прежних payment/financial/
Inbox/storage/realtime restore callbacks, decrypt/replay/purge и rollback
preservation. Дополнительный old Inbox paid-note/purge scenario сохранил
80retained media bytes того же tenant. Первый полный attempt упал23514 из-за
double-encoded JSON в root controller; сброшен только его custom codec перед
legacy callbacks, product code не менялся. Failure сохранён. Источники0029 и
DEV/TEST0028 неизменны; собственные restore clones удалены.

Настоящие register→verify→login→MFA cookie/CSRF flows и restricted PostgreSQL
прошли **3ASGI upload cases/18.81s**: >64KiB encrypted upload, lost ACK/replay,
scoped metadata/delete, raw denial до receive и combined-cap admission. Отдельная
пара параллельных metadata/list запросов воспроизвела deadlock/503:
оба держали parent SHARE и повышали lock внутри sealed RPC. Python scope теперь
берёт нужный parent write lock до IAM; read permissions и frozen SQL не менялись.
Actual overlap/blocking witness подтвердил исправление: финальные
**5ASGI/PG cases/28.63s**, focused seam profile **239passed/4.56s**.
DEV83tables/7433rows и TEST83tables/60315rows остаются0028 с exact hashes/catalogs;
все test clones удалены. Это in-process HTTPX/full ASGI2.3, не uvicorn/TCP,
RSS/backpressure, native antivirus или dead-process reaper proof. Feature по
умолчанию выключена; scanner/ready/download не включены. Эти focused counts не
прибавляются к full1996.

Следующий actual [Uvicorn/h11/TCP profile](media-upload-tcp-plan.md) прошёл
**2cases/17.78s** на отдельных owned clones: genuine network cookie/MFA,
`100 Continue` до >64KiB bytes, actual AEAD decrypt, headers-only committed replay
и authority denials с полным final response без100/отправки тела. Оба direct API
child штатно завершили lifespan/drain, подтвердили stopped marker и были reaped;
own listener handles закрыты. Этот исходный узкий transport profile не проверял
disconnect, in-flight shutdown, расширенный framing, RSS/backpressure и
dead-process reaper; последующие EOF/framing profiles описаны ниже.

Отдельные actual SQL adversaries прошли **2cases/16subcases/17.77s**: source,
allocation/measurement, matching tenant/account counters, missing-both meters,
global held source/cache и старые paid receipt/first-cleanup bindings. Каждый
fixed UPDATE/DELETE реально изменял одну строку; origin восстановлен перед
same-transaction READ ONLY audit. Засчитывалась только точная ошибка публичного
checker. Все изменения откатились; после каждого subcase совпали95table hashes/
counts и5catalogs, оба independent source audits приняли baseline. Это дополняет
прежние Python-copy probes и не доказывает все catalog DDL adversaries.
Оба новых профиля сохранили DEV/TEST0028 и удалили все свои clones; focused
counts не расширяют full1996. Feature всё ещё default-off, scanner/ready не выдан.

Следующие отдельные TCP profiles тоже прошли: **1EOF/retry case/10.40s** и
**3framing cases/12wire variants/25.42s**. В первом actual100 и открытый socket
предшествовали SQL witness exact held lease/gen1; после клиентского EOF тот же
lease стал idle до DB deadline, все receive counters0, payload reservation
сохранён. Original ticket завершил ровно одну generation2 blob/job/decrypt.
Во втором исходные header bytes переданы напрямую:6API422/413 refusals,
4parser400 и2identical-CL normalization/replay controls; все headers-only final
ответы без100/отправки тела и без изменений строк. Эти новые profiles явно
проверяют95tables включая revision; старые ASGI/первые2TCP helper hashes
охватывали94application tables, startup отдельно проверял head0029.
DEV/TEST0028 и все owned clones сохранены/удалены соответственно. Другие
wire/proxy cases, RSS/backpressure,
verified dead-process reaper, scanner/ready/download ещё открыты.

Normal host stop при активном zero-body upload прошёл **1case/13.48s**. После
actual100 и exact held lease/gen1 клиентский socket оставался открыт; отдельный
stdin stop привёл к полному application408/upload_receive_timeout и serverEOF.
После physical child reap тот же lease/gen/deadline idle, counters0 до deadline,
резерв D сохранён, blob/job нет. Public RORR audits охватывают95tables/revision,
только три history/meter tables менялись. DEV83/7433 и TEST83/60315 strict0028
неизменны, clone удалён. Изначальный запуск не дошёл до pytest: собственный PG
был остановлен; запущен только существующий local work/pgdata без init/migrate.
Этот результат проверяет idle2s policy при host grace3s, не forced-cancel
shutdown/no-task.cancel proof. Отдельная forced-cancel проверка описана ниже;
весь M1 ещё открыт.

Actual forced-cancel profile сначала воспроизвёл дефект: **1failed/1error,
13.79s**. Uvicorn отменил outer request после grace3s; к возврату shutdown
inner handler уже завершился, но late cleanup ещё держал permit и durable lease,
при этом health ошибочно был True. Теперь каждая content attempt регистрируется
до первого await; shutdown синхронно закрывает новое admission этой service и
наблюдает active owners плюс поздние cleanup tasks под одним deadline2.1s.
Незавершённая работа сохраняет runtime/identity engines и завершает lifespan
ошибкой. Startup health остаётся False до всех guards, включая failure path.

Тот же неизменный TCP test/observer прошёл **1passed/0skipped/13.55s**:
correct partial-body drip пережил idle2s, actual grace cancellation и net outer
cancelling delta1 подтверждены отдельно от inner owner. Непосредственно после
real server shutdown все request/permit/cleanup counters0, healthyTrue; после
physical child reap exact lease/gen/deadline idle до исходного deadline, резерв
D/metadata65536 цел, blob/job нет. Полный500/EOM/serverEOF получен до client close.
Public RORR audits проверили95tables/revision и прежнюю three-table whitelist.
DEV/TEST strict0028 неизменны, clone удалён. Focused component/seam regression
прошла **842passed/8.64s**, включая17новых lifecycle cases; Ruff и независимый
source review CLEAR. Эти результаты не расширяют full1996 и не проверяют
dead-process repair, partial-body client disconnect, RSS или scanner/download.
На той же исправленной версии прежние HTTP/TCP profiles повторены вместе:
**12passed/0skipped/90.77s** —5ASGI/PG,2TCP,1EOF/retry,3framing и1idle408.
DEV/TEST strict0028 снова exact, все owned clones удалены.

Actual partial-body client EOF прошёл **1passed/0skipped/12.28s**. После100
клиент передал только4096правильных bytes из106496, без EOM. Прозрачный ASGI
observer подтвердил возврат prefix и новую pending intake task, совпавшую с
permit.pending, до закрытия клиентом socket. SQL held witness и observer marker
должны совпасть в одном1.25s budget. После EOF та же physical receive task/epoch
вернула настоящий http.disconnect и завершилась без отмены. Exact lease/gen1
стал idle/counters0 до исходного deadline, резерв D/metadata65536 цел/no blob+job.
Original ticket завершил generation2/newlease/один blob+job с actual decrypt.
Public RORR audits охватили95tables/revision и прежнюю three-table whitelist;
DEV83/7433 и TEST83/60315 strict0028 exact, clone удалён, child штатно reaped и
независимо absent. **20pure observer checks/2.55s** проверили negative/fault
oracles и сохранение исходных event/exception при ошибке observer. Draft P2
в inspection guard исправлен до первого запуска; старые qualified/product/SQL
файлы не менялись. Это отдельный proper-prefix EOF case, не все TCP faults,
RSS/backpressure, scanner/ready/download или весь M1.

Следующий lifecycle vertical — [process ownership/recovery](media-process-recovery-plan.md).
План требует атомарной durable привязки lease к supervisor-owned incarnation и
доказанной физической гибели, а не TTL/PID lookup. Предложена отдельная forward0030;
SQL миграция/reaper существуют как отдельный0030 candidate; API/startup подключены
в отдельном локальном профиле ниже. Supervisor/restore integration ещё открыты.
Existing revision и backup support сохранены.

Первая standalone Windows foundation уже проверена: retained exact-Popen-handle
adapter, без PID search/kill или SQL wiring. **31passed/0skipped/0.22s** включает
30native API fault seams и один настоящий hidden isolated child: live timeout
не стал death proof, duplicate close сохранил original handle, kernel signal+
native PID/birth/exit code+exact reap дали typed local exit259. Ошибки/closed
handle не дают proof. Caller-exclusive lifetime и serialized wait/close обязательны;
неопределённый FFI output не закрывается. Это trusted-controller observation,
не SQL capability. Native source review и Ruff PASS. Docker не найден в PATH;
WSL не установлен; Linux gate не квалифицирован. DB ownership, forward0030 и
reaper не подтверждаются этим native-профилем. Host/boot и supervisor restart
остаются отдельными непроверенными gates.

Следующий private capability component прошёл **35passed/0skipped/0.55s**:
строгие canonical nonnil UUID/256-bit secret, отсутствие fallback при частичных
настройках, immutable value без автоматической сериализации/вывода секрета и
фиксированные SQL helper/binding seams. Prelude использует исходную транзакцию
до parent locks и не обновляет timeout. Все52 прежних qualified sources и2новых
остались точными; local credentials/DB operations отсутствовали. Independent
source review и Ruff PASS. Это был отдельный unwired client contract; SQL регистрация,
reaper и восстановление процесса этим прогоном не подтверждаются.

Отдельный0030 SQL candidate затем прошёл **9passed/0skipped/50.77s** и
**5adversaries/0skipped/25.92s** на свежих marked scratch DB. Проверены43old bodies,
effective ACL/actual denials, real owner helpers, global session2/per-owner8,
exact binding/release/retry-generation/dead-owner SQL reap, actual AEAD/replay,
cutover refusal при old held/live backend и READ COMMITTED-only mutators.
Три committed catalog defects отклоняются; две privileged old-body simulations
достигают обеих сторон deferred held⇔binding guard и откатывают все98table hashes.
Это не actual queued race/runtime bypass или физическое доказательство смерти.
Первые три failed профиля и RO diagnoses сохранены; fixed char[] projection,
два известных full240-constraint spellings и CASE sequence check описаны в
[verification](verification.md). DEV83/7433 и TEST83/60315 strict0028 exact;
все own clones удалены. Candidate остаётся WIP: supervisor,0030 restore dispatch/
full catalogue adversaries и real process recovery ещё открыты. DEV/TEST не
мигрировались; media flag по-прежнему off.

Следующий API-срез подключил private owner в config/main/service и same-session
scope до identity/account locks, сохранив исходные2s/10s budgets. Три receive
mutator используют bound RPC без fallback; отсутствующая capability оставляет
строгий0029 путь. **215seam checks/0skipped/8.83s**, **37actual PostgreSQL startup/
catalogue checks/0skipped/201.00s**, **4cookie/MFA ASGI+PG cases/0skipped/27.77s**
и **5legacy0029 ASGI/concurrency cases/0skipped/29.63s** прошли отдельно.
Ещё **2actual ASGI/PG fencing cases/0skipped/14.51s** после synthetic SQL mark-dead
проверили503 до первого receive, metadata/new-intent без ownerless fallback,
все98hashes без изменений и отказ реального lifespan после успешного0030 guard.
Отметка dead ставилась только при quiescent intake/no held; это не native proof.
Профиль5legacy0029 сохраняет прежний путь. Actual0030 upload проверяет committed
binding до первого receive, неверный digest→точное освобождение и исходный ticket
с новой generation, AEAD decrypt, lost ACK/replay и denials до body. Первый HTTP
attempt3passed/1failed сохранён: loop affinity общего admission между независимыми
pytest loops исправлена только в0030 test fixture. Product admission не менялся.
Все DEV/TEST0028 hashes/catalogues сохранены, own clones удалены. Это не native
supervisor/death, TCP/RSS/scanner или новый полный1996-run.

Source review restore-path также выявил явное ограничение0030: копия сохраняет
исходные database OID/name; owner auth/reap в другой базе отвергаются, а domain
activation запрещена при любых owner/binding/held rows. Это полезный fence,
но operational recovery непустого registry пока не реализован. Нужен отдельный
явный протокол fencing/retirement старого deployment; SQL identity не переписывается
автоматически. Independent0030 catalogue/source audit и nonempty encrypted restore
с legacy callbacks остаются следующими gates. Metadata registration и отдельный
read-only comparison теперь проверены в следующем срезе ниже.

2026-10-23: [retained Windows supervisor](media-process-supervisor-contract.md)
теперь соединяет captured exact-Popen identity, COMMIT-ack registration, private
bootstrap до listen и exact native death→отдельные SQL reap transactions.
**329component/seam checks/0skipped/8.89s**, **13ASGI/PG/TCP compatibility cases/
0skipped/81.82s** и **1actual three-API Windows/TCP/PG case/0skipped/17.16s** PASS.
Два tenant с одной настоящей cookie/MFA session держат2BODY; native гибельA не
освобождает SQL-capacity до reconciliation. Исходный ticket проходит через заранее
готовый C сgeneration2; B1+C1 всё ещё ограничены SQL global2. Три429 probes черезC
не маскируются локальным process cap. Exact bodies202/decrypt/one blob-job;
B/C штатно STOPPED/native0/reaped, registry/bindings пусты и receive counters0;
payload/metadata/job accounting сохраняется. Own clones
удалены; DEV83/7433 и TEST83/60315 strict0028 exact. Это непрерывно живущий trusted
parent с сохранёнными handles, не supervisor restart/adoption, fresh-spawn during
fault, Linux/host boot, production credential или operational restore. Feature
остаётся off; полный1996-run не повторялся. Последующие independent0030 checker/
source profiles описаны ниже; restore и остальные fault/race gates остаются
открыты, вся цель A–F ещё не завершена.

2026-10-23: `schema.py` теперь явно регистрирует три process ownership sidecars.
Отдельные **2pure checks/0skipped/2.34s** импортируют schema в новом namespace,
проверяют97metadata tables, полный `users`, все FK и ссылку binding на настоящую
identity session. **1actual exact-node check/0skipped/6.73s** на owned clone0030
прошёл настоящий `migrate.main --check`/Alembic autogenerate без upgrade operations.
Comparison connection использует server-enforced READ ONLY, NullPool и SQL limits;
worker завершён до cleanup. Все98table hashes, включая revision, и catalogue
fingerprints совпали до/после check; переход0029→0030 сохранил все94старых data tables.

Первый metadata controller запустил `-k actual`: это выбрало actual case и pure
case с `actual_identity` в имени. Pytest прошёл **2cases/7.40s, exit0**, но ожидалось1,
поэтому сохранённый root report имеет `qualified:false`. Это selector/count failure
контроллера, не product failure; повтор с точным node ID выше прошёл без изменения
product/test source. Collection3cases/1.82s и все исходные logs сохранены отдельно.
Оба actual профиля сохранили DEV83/7433 и TEST83/60315 на strict0028 и удалили own clones.

Metadata comparison не заменяет полный catalogue/ACL/source accounting и не означает
готовность0030 к DEV/TEST или deploy. Последующая независимая catalogue qualification
записана ниже; source audit и restore остаются отдельными gates.

2026-10-23: independent0030 catalogue теперь имеет одобренные literal pins.
Отдельный schema-only capture прошёл **1case/0skipped/7.08s**:31raw groups и
`pg_dump --schema-only` из одного exported READ ONLY snapshot с сохранением owners/ACL.
Фактический protected catalogue: **19tables/59functions/65triggers/34policies/
279constraints/41indexes/217columns**. Root и второй reviewer независимо сверили
старые43functions/retained catalogue, новые16interfaces,5triggers/3policies и
effective/raw permission matrices. Approval сохраняет origin raw SHA256
`a97d85b5a569adb309bfcf78f299fb455ad2cc2ef18f10176a1331ec92b6e851`;
approved catalogue SHA256
`7ea7bc38e603c788cb5f9c39db10cb3a73bc3c13cab73210a55c40bb8103744b`.

Публичный checker затем прошёл **24pure cases/0skipped/2.14s** и
**1actual owned-clone case/0skipped/67.87s** с31groups и сохранением всех98table
hashes/catalogue fingerprints. В actual case выполнены **213named Python-copy
catalogue defects**: body/header всех59functions,83focused и12historical cases.
Это проверка отклонения изменённых копий catalogue; actual committed DDL и
ownership-source corruption adversaries ещё не квалифицированы. Оба DB-профиля
сохранили DEV83/7433 и TEST83/60315 на strict0028 и удалили own clones.

Независимый0030 source audit затем прошёл **46pure cases/0skipped/2.01s** и
**1actual case/0skipped/22.61s**. Owned clone содержит paid Inbox create/archive,
настоящий bound AEAD commit и непустые три ownership sidecars. Отдельный synthetic
SQL-only owner остаётся dead с held lease после реального истечения15s и revoke
membership/session: historical source допустим без освобождения lease. Full
head-free Inbox reconstruction и новый audit проходят в READ ONLY RR; все98hashes/
catalogue fingerprints совпадают до/после. Ещё22изменённых sanitized media projections
отклоняются через public callback; это copied-source evidence, не фактическая
ownership-row corruption. Все81frozen sources, DEV/TEST0028 и cleanup сохранены.

На этом source profile actual ownership SQL predicate corruption, restore dispatch и
nonempty encrypted/operational restore ещё оставались открыты. Media default-off;
полный1996-run не повторялся, вся цель A–F остаётся active.

Следующий actual catalogue profile прошёл **13cases/0skipped/74.65s**. Каждый case
создаёт новый marked clone0029→0030, проверяет valid baseline и COMMIT одного
DB-local DDL defect: RLS/durability/trigger/CHECK/policy/function или лишние права
supervisor/runtime/owner/default ACL. Новая READ ONLY RR connection видит изменение;
публичный checker отклоняет точный defect. Все98data hashes сохраняются, checker
не исправляет повреждённый catalogue. Global roles/memberships/parameter ACL не
менялись. Все82frozen sources, DEV83/7433 и TEST83/60315 strict0028 сохранены;
13owned clones удалены. На этом срезе ownership-row corruption и restore ещё не
квалифицировались; следующие результаты описаны ниже.

Actual source corruption теперь прошла **8cases/0skipped/169.12s**: COMMIT
неверной domain shape, verifier/driver/fractional birth, lease mismatch,
missing/duplicate binding и257owners/host. Каждый case сначала проверяет настоящий
paid Inbox/AEAD/historical source, затем меняет ровно одну ownership sidecar в
своём clone. Public source audit отвергает повреждение в новой RO RR snapshot,
остальные97table hashes сохраняются, данные не исправляются. Нужные schema guards
ослаблялись только в own clone; повреждённый catalogue не объявляется валидным.
Первый run:7passed/1fixture StatementError/170.04s — SQLAlchemy разобрал quoted
`:source-host:` как bind. Изменён только salt тестовых ID на `-source-host-`;
исходные bytes/log/report сохранены, auditor не менялся. Final83sources unchanged,
DEV/TEST strict0028 exact и все8own clones удалены.

Новый explicit0030 READ ONLY restore helper прошёл **80pure/0skipped/2.70s** и
**1actual/0skipped/24.13s**. Direct catalogue+full Inbox+media/ownership аудит в одной
snapshot принимает nested savepoints; настоящий rollback→new transaction внутри
callback отвергается по backend/virtual-xid witness. Оба nonempty flags явные,
выход содержит только counts; все98hashes/catalogues,84sources и DEV/TEST сохранены,
clone удалён. На этом срезе RW paid-purge rollback probe, dispatcher и encrypted0030
restore ещё не квалифицировались; последующий paid probe описан ниже.

Отдельный0030 paid cleanup/physical purge rollback probe прошёл
**65pure/0skipped/2.51s** и **1actual/0skipped/24.20s**; collection66cases/1.99s.
Pure seams проверяют один исходный proof budget до60s, отдельный cleanup-only timer
до5s, interrupted BEGIN ACK, fixed private errors и завершение shielded rollback
при timeout и повторной cancellation, без новой попытки proof. Actual owned clone
содержит настоящий retained paid note/receipt, AEAD и historical dead+held+elapsed+
revoked state. Для новой note добавлена отдельная synthetic session; прежняя
revoked session и её binding не изменялись. Direct0030 RO audit выполняется до и
после временной RW phase; runtime purge/read capabilities отвергаются, свежая
оплаченная note физически purged, повтор возвращает0/0. Полный rollback сохраняет
все98table hashes/catalogues; все4ненулевых media dimensions и hashes3ownership
sidecars совпадают на промежуточных checkpoints. Все87frozen sources и DEV/TEST
strict0028 сохранены, own clone удалён. Это actual PG normal-rollback gate;
timeout/cancellation отдельно проверены async seams.

На срезе87sources routing patch `4327f239…` был подготовлен и ещё не применялся.
Следующая интеграция добавила exact0030 dispatch и отдельный paid probe после
подтверждённого rollback обычной Inbox phase. Cleanup0030 использует settled
rollback, включая uncertain BEGIN ACK; исходные timeout/cancellation сохраняются,
cleanup failure закрывает переход к paid probe. Ветви0028/0029 сохранены.
**159pure/0skipped/1.41s**, отдельный isolated **51pure/0skipped/0.90s** и
**2actual/0skipped/55.91s** PASS: настоящий snapshot/manifest со всеми98hashes и
пятью catalogue families, порядок ordinary rollback ACK→paid RW phase,
первый physical purge и repeat0/0. Injected cancellation/rollback faults проверены
28async seams, не actual DB fault profile. Все91frozen sources, DEV/TEST strict0028
и own-clone cleanup сохранены. Seal `media-process-routing-qualified-first.json`:
`d766ca71b20dee8668d622cf4391344709354e7592e1307d2b8a89f44e5e784e`.

На историческом routing91 срезе legacy regressions восстановили исходные encrypted checkpoints0028/0029:
**83tables/7433rows/20.328s/16direct denials** и
**95tables/7588rows/28.937s/64direct denials**. Все пять настоящих restore callbacks,
independent source audits, все row hashes/catalogues и exact saved-revision
migration replay прошли; оба own clones удалены, DEV/TEST0028 сохранены.
Первый0028 attempt и diagnostic оставлены failed: controller принудительно включал
UTC, а архивные row fingerprints были сериализованы в `Asia/Novosibirsk`.
Повторы используют исходную timezone и неизменные encrypted artifacts;
cross-timezone fingerprint portability не квалифицирована.

Полные0030 attempts `0c81aad3…` и `18879…` также остаются failed: открытая admin
connection попала в cutover writer fence, затем strict literal catalogue не принял
восстановленную форму CHECK. Перед удалением двух fresh source clones проверены
все95saved0029 hashes и пять catalogue groups. Исходная retained0029 база не
подключалась и не удалялась; cleanup записан отдельно.

После actual READ ONLY capture и двух независимых сравнений одобрен только один
дополнительный whole240-CHECK digest
`69cbb89c13413b938f332d44fba24c8ac3fe19424e6623f992c4be886b7df3b6`.
Семь различий — группировка AND; keys/nondefinition fields и четыре других
catalogue groups совпали. Старые два digests сохранены; произвольный parser/per-row
fallback не добавлен. Изменилась только0030 migration pin branch: SHA256 теперь
`79fdabed72937007246a082223ab37191ff3b3eaa68d1986b09a1eb8641d0d6a`;
прежние bytes `19974999…` сохранены. Runtime SQL/interfaces/roles и approved0030
catalogue pins не менялись. **18pure/0skipped/0.90s** и
**4actual/0skipped/19.82s** PASS: fresh metadata preservation и три committed drift
rejections. Seal92sources `media-process-restored-catalogue-qualified-first.json`:
`eecf28f4b48cd94cc423462e7942b179cbc5fe1dd51045ed6a670e444ce2c0f5`;
Точный source delta:90из прежних91исходников неизменны, изменена одна миграция,
добавлен один test file; DEV/TEST0028 сохранены, own clones удалены.

Полный local encrypted0030 restore затем прошёл **75.734s**: artifact
`bc3de879b44945e4a9f3b323caf500ff`, **98tables/7651rows**, все19protected tables
непусты. После reload encrypted artifact и отдельного encrypted media-key escrow
расшифрованы исходный80-byte и новый AEAD samples; два старых purged blobs не
воскресли. Все пять настоящих legacy callbacks, independent source audits,
all98hashes/пять catalogue families и exact saved0030 migration replay прошли.
Paid first purge/repeat0/0 и отдельный media full replay→delete→purge-once→repeat
полностью rollback; metadata/payload accounting и historical foreign-domain,
dead+held+revoked+elapsed process state сохранены. Эти process facts synthetic SQL,
не native death proof. Root controller сверил298frozen files, включая current92;
DEV/TEST strict0028 exact, restore clone удалён. Только новый OWNNEW qualified0030
source намеренно сохранён в owned inventory; исходная retained0029 база не
подключалась. Report SHA256
`8420e201a5ecc6ca122bd8d446385a0939e2c05df595ed08fa61ae38fbfd7b5d`.

Финальный legacy28/29 повтор на current92 после нового migration pin также PASS:
**0028:83tables/7433rows/20.797s/16direct denials**;
**0029:95tables/7588rows/29.344s/64direct denials**. Exact исходные archives,
все пять callbacks, saved-revision replay, all298frozen files и DEV/TEST strict0028
сохранены; оба own restore clones удалены. Предыдущие20.328s/28.937s остаются
историческим91-source результатом.
Финальная READ ONLY инвентаризация после всех трёх full profiles ещё раз сверила
98tables/7651rows, каждый hash и пять exact catalogue families retained OWNNEW
source. Все9остальных own profile clones отсутствуют; DEV/TEST0028 и298files
неизменны. Общий `ruff check .` и `git diff --check` PASS.
Operational domain retirement, cross-timezone portability, scanner readiness,
native supervisor restart, actual DB cancellation faults и production gates
остаются открыты. Media default-off, full1996 не повторялся; цель A–F active.

## Следующий M1: проверенные отдельные компоненты

Tracked [structural inspection и ClamAV INSTREAM](media-components.md) реализованы
отдельно от API/worker orchestration. Current Windows/Python3.12 optional profile:
**299 passed,0 skipped,29.83s** —201 core и98 native. Base без Pillow:
**201 passed,2.93s**. Optional Pillow12.3.0 закреплён в lock без изменения прежних
package versions; offline lock check и Ruff прошли. AV module зафиксирован в
`d22951b`; raw protocol tests не являются actual ClamAV scan.

Исправлены cancellation/cleanup ownership, atomic creation-time Windows Job
enrollment, bounded nonblocking IPC и Windows timer spin. Исторические failed
attempts сохранены в verification. Linux selector остаётся disabled/unverified;
Job ограничивает ресурсы/lifetime, но не является filesystem/network sandbox.
Local opt-in upload/quarantine/storage описаны выше; scanner proof/download/UI,
physical process recovery и M1 целиком ещё не завершены.
Standalone component checkpoint был на0027; текущая schema0028 описана выше.
Native DB bootstrap неполон из-за official CDN429 на main;
clamd/scan/ready не проверены. Эти focused results не расширяют старый full1621
на новую end-to-end интеграцию.

Отдельный `media_auth.py` добавляет immutable original actor и action-aware bounded
SQL scopes для existing conversation, без request-long Auth/session и idle touch.
Final **57 focused checks/69.58s** включают реальные PostgreSQL waits/revocation/
factor generations/deadlines/rollback/cancellation и raw-header/Referer guards.
Первый50-check pass сохранён отдельно. Route/body/storage wiring пока нет.

Для [следующей storage authority границы](inbox-storage-authority-next-plan.md)
подготовлен отдельный bounded SQL codec:58 actual PG checks/10.35s и точная SQL/
Python parity всех61 current DEV receipts прошли. Temporary function DDL откатился;
все79 table counts/hashes/7381 rows и прежние protection definitions совпали с
encrypted0027 checkpoint. Frozen codec теперь установлен в0028 вместе с sealed
meter/grants и cap expression с hard-zero будущими media fields. Первый codec
run53PASS/3FAIL исправлял только test assumptions; исторические результаты сохранены.

## Текущий кандидат realtime/presence/typing0026–0027

[Реализованный протокол](inbox-realtime.md) использует durable shared/personal reload
hints без private bodies/actor/resource IDs в SSE. После `ready` console выполняет
fresh authorized GET; encrypted cursor привязан к исходным cookie/session/member/
factor generations. Short SQL scopes, non-touch background reads/ACK и finite
presence/typing leases не продлевают idle login и не подменяют claim/CAS/send policy.
Отдельная sealed compaction capability ограничивает retention; старый private purge
не получил новых прав. Переполнение feed откатывает новый HTTP intent, сохраняет
полученный MAX raw receipt pending и не стирает уже captured observed MAX result.

Код baseline зафиксирован в `dc52de8`. Его первый full run прошёл **1616 passed,
0 skipped,7 warnings,1521.72s**; final mock UI — **219 passed,2.8min**, build/TypeScript
прошли. Ревью после baseline обнаружило starvation: pending observed MAX proof у
заполненного account A мог закрыть очередь свободного B. Поздний fairness fix и два
READ COMMITTED snapshot guards прошли **102 focused PostgreSQL checks/100.10s**
(`work/realtime-fairness-focused-final.log`). Обе actual lock/snapshot races получили
candidate1/fresh follow-up0 без повторного POST или потери reserve. Это новое focused
evidence. Current full backend прошёл **1621 passed,7 warnings,1537.14s (25:37)**
(`work/realtime-python-full-final.log`): Python source не менялся после `003dd20`
и совпадает с current `0c38df4`. Final console на `0c38df4` прошла **222 mock UI
checks/3.0min**, **7 Node proxy checks/348.6ms** и build **205ms/65 modules**.
JS chunk500.21KB/gzip144.07KB вызывает existing >500KB build warning.
OpenAPI экспортирован с явным `200 text/event-stream`; ошибка первой попытки export
исправлена декларативным status200 и не считается successful export.

TEST находится на0027: actual0025→0026 сохранил **74 tables/39797 prior rows**,
actual0026→0027 — **79 tables/40868 prior rows**; counts и canonical hashes прежних
fields совпали, исключена только migration revision. Пять новых таблиц0026 были пустыми
до fixtures. DEV также обновлён **0025→0027** после encrypted checkpoint:
**74 prior tables/4421 rows**, все counts/fields и прежние financial/collaboration
definitions сохранены, кроме migration revision; пять новых таблиц были пустыми
до actual fixtures. `work/realtime-development-upgrade-report.json` и schema drift
check подтверждают upgrade. Предварительный encrypted same-revision checkpoint
`d850521c5a274a46bf4e1360b8193c77` проверил **74 tables/4421 rows/61 FORCE RLS**
без replay будущей миграции. Отдельный новый encrypted nonempty restore0027
`8e5cc11472954b96bc16034151b7cdd8` проверил **79 tables/7381 rows/66 FORCE RLS**,
все пять realtime таблиц (streams66/events278/budgets33/connections8/presence5),
migration replay, sealed roles/meters/floors/rollback probes и exact pending-result
index catalog. Source hashes unchanged, clone удалён; evidence:
`work/realtime-backup-restore-final.log`, `work/realtime-restore-index-report.json`.

Первый actual7-case run дал **6 passed/1 failed,2.7min**: realtime case после
native offline оставлял indicator connected в пределах strict5s и остановился
**до cold API2 restart**. Добавлен offline/online transport pause/resume с сохранением
cursor/drafts, остановкой background reads/presence и новым ready barrier. Focused
**24 UI checks прошли20.1s**. Второй actual run тоже дал **6 passed/1 failed**:
offline прошёл и API2 cold restart состоялся, но старый connected indicator был
принят за новое ready, а half-open Vite proxy задержал EOF; свежая note не появилась
за15s. Добавлены downstream destroy при premature upstream close, новый ready
barrier и mock case stranded-stream/45s watchdog. Ни один failed run не заявлен PASS;
потери durable данных этими failures не установлено.

Третий actual run прошёл **7/7 за2.7min**, realtime case **32.0s**
(`work/realtime-real-e2e.log`). Controller подтвердил exact old API2 tree→0 и
health нового процесса, все8 owned role trees→0/direct handles reaped,
ports8000/8001/5173 free, cleanup_errors empty. Sampled client peak45 включает
1sampler, TEST0. EN screenshots1440px/390px просмотрены без geometric overflow;
RU функционально проверен до переключения на EN. Это local functional evidence,
не capacity/SLA/graceful-drain proof.

Standalone Node `npm run test:config` прошёл **7 checks/348.6ms** для redaction всех
query fields и normal/premature stream completion (`work/realtime-vite-proxy-check-final.log`).
Обычные diagnostics/Error identity сохранены.
Source review нашёл потенциальное logging query, фактической утечки первого actual
run не установлено (root inspection count0).

Clean `31ff0e9`/schema0027 owned2API+2jobs smoke
`3cda710c58c14d5392764f4694f25b2d` прошёл **30/30** на4 logical accounts,
10.0/s за3s,15/15 perAPI:0errors/lost/duplicates/HMAC failures,30 unique signed
webhooks/provider_accepted/committed usage, quota/period30committed/0reserved.
API p95/p99 **154.706/158.222ms**, webhook creation-to-sink conservative upper-bound
p95/p99 **122.282/127.551ms**; это не exact commit/send-start timer.
Queue peaks4send/1webhook, oldest0.469539s, drain0.504s. Все4 direct owned PID
reaped и независимо отсутствуют, listeners59164/59165 отсутствуют;
termination exit1 не доказывает graceful drain.
После exact fixture cleanup все79 table counts/hashes7381rows и payment/financial/
collaboration/realtime protection definitions совпали с encrypted backup8e5cc114…
(`work/realtime-post-smoke-preservation.json`). Локальные realtime gates закрыты.
Это small messaging regression на shared host (параллельный scanner dependency
download), не1000-account capacity. [Delivery plan](inbox-realtime-next-plan.md)
сохраняет границы evidence.

Следующий [media/upload/reply-to план](inbox-media-next-plan.md) — дизайн и ignored
Pillow prototype под review, M1/antivirus-ready gate не реализованы.
Teams/round-robin, pending/snoozed/cancel, Cloud policies,
contact/history/export, live accounts и полный A–F остаются в scope.

## Исторический локальный collaboration срез0025

[Контракт](inbox-collaboration.md) реализует notes/revisions/mentions, labels/saved
replies, search/filters и независимые panel-read/needs-reply/provider-read состояния.
Private действия доступны только current cookie session с соответствующими
account scope, действующим состоянием MFA и membership generation; API key их не получает. Metadata-only
frozen command receipts восстанавливают неизвестный ответ без нового эффекта,
customer message/event/webhook или send usage. Retention и ресурсы проверяются
после настоящих SQL/identity waits; partial Inbox byte meter использует текущий
storage cap подписки и не обнуляется при смене оплаченного периода.

Исторический первый Inbox срез0018/0019 сохраняет свои доказательства: включён
в904 full Python,55 control checks,28 actual read/query-wait races и2 actual
0017→0018 preservation/RLS tests; build/124 UI checks с billing, повторённый
two-operator/two-tenant/three-account browser и nonempty encrypted restore0019.
Они относятся к прежнему текстовому срезу и не заменяют новые0025 результаты.

Подтверждено: **197 UI checks и build**, **все 6 actual browser cases за 2.2 min**,
включая новый multi-operator collaboration case 23.5 s. Он проверяет actual lost
receipt/replay, заметки и mentions, историю версий, labels/search, saved reply
preview и отдельную ручную отправку, внимание/ownership и смену account/role/scope.
Console принимает прежний public `destination.chat_id` без потери opaque string ID,
заменяет отменённый StrictMode read сразу, перечитывает загруженные note/history
окна до 500 items не более чем 5 pages по 100 с 15 s deadline. ACK привязан к UUID
конкретного упоминания из receipt; catalog label action находит диалог вне текущей page/queue/status.
Замена read не уничтожает frozen command при неизвестном ответе.

DEV upgrade 0021→0025 сохранил 63 tables / 2421 previous rows и прежние поля.
Отдельный encrypted nonempty restore 0025 проверил 74 tables / 4421 rows / 61 FORCE RLS,
24 collaboration triggers, 25 scoped FK и 11 непустых private tables, canonical hashes,
byte/counter meter и sealed purge capability. Source не изменился; exact marked
restore target удалён. Это локальная stopped-writer проверка, не production rollout.

Clean e38741f/schema0025 smoke
`7667d811217a48c9bc7bbdd2ed66a09b` с 2 API / 2 jobs: 30/30 accepted/stored/
provider_accepted/usage committed/signed webhooks, 15 per API, 10.0/s,
0 errors/loss/duplicates/reservations; API p95 114.328 ms, webhook creation-to-sink
upper-bound p95 127.277 ms, drain 0.538 s. Own 4 PID отсутствуют после reap, exact fixtures
удалены; все 74 source hashes совпали с pre-smoke snapshot
`5e4a6bed96e444769b54f70fb0325f1d`. Это малая synthetic regression, не capacity/live proof.

Предыдущий actual full browser run дал 5 PASS / 1 refund503: local cluster исчерпал
connection slots при прежних default 10+10 pools. Launcher того среза0025 получил
API/jobs 6+0; его role/mail pool ceiling был34, observed30 own DEV connections.
Это исторический budget; первый новый observation45client приведён выше и требует
окончательной проверки после successful actual repeat.
После исправления все 6 actual cases прошли. Все старые 5 и bounded 5 launcher
children отсутствуют, listeners 8000/5173 свободны; Windows terminate/reap не
подтверждает graceful provider drain. Historical failure остаётся в verification.

**Финальный full Python прошёл:1505 passed,0 skipped,7 warnings,1245.52s.**
Окончательные результаты фиксируются в [verification](verification.md).
Следующий realtime/presence/typing кандидат описан выше и в
[протоколе](inbox-realtime.md); эти1505/197/6/restore/smoke результаты не служат его
доказательством. Media/uploads, teams/round-robin,
pending/snoozed/cancel, Cloud policies, contact/history/export и live accounts
остаются обязательными; полный D, acceptance1–26 и A–F не закрыты.

## Исторический локальный refund/dispute срез0021

[Протокол](billing-refunds.md) описывает отдельную provider truth, actor-bound
reservation, strict signed event и immutable monetary fact. Partial refund оставляет
доступ и usage; cumulative full refund и любой подтверждённый dispute создают hold
исходного invoice.target_period_id. Current funded period становится suspended
один раз. Old-period событие не меняет отдельно оплаченный P2/caps/quota/version.
Queued/prepared работа отменяется без внешнего вызова; started/outcome_unknown
сохраняет original reservation и завершается по late proof ровно один раз.

Financial receipt перед paid projection сохраняет durable pending fence до
обработки всех protected parent raw receipts; payment provision не снимает его.
Committed fake confirmation/open/resolve commands восстанавливаются холодными jobs
без повторного journal effect; terminal independent facts исключают повтор/конфликт.
Owner mutations требуют current cookie/MFA/CSRF; bounded reads доступны owner/admin/
billing_viewer без account scope, в том числе UI history при fake effects off.

Проверено: **1251full Python/0skipped/986.12s**, **168UI/build**, actual refund
browser/API/jobs repeat1/1/51.5s и четыре существующих browser cases; encrypted
restore63tables/2421rows/50FORCE RLS. Последний checker после baseline отдельно
прошёл58cases и actual restore; final checker+harness84cases/0skipped/9.12s.
Clean e02afa6/schema0021 owned2API+2jobs smoke прошёл30/30; all4PID absent,
all63source hashes unchanged после exact cleanup. Все5launcher children отсутствуют,
ports8000/5173 свободны. Подробности и промежуточные failures сохранены в
[verification](verification.md). Полный E и A–F не завершены.

[План collaboration](inbox-collaboration-next-plan.md) выполнен локальным0025
срезом выше. Исторические0021 результаты не подменяют его финальные проверки или
проверки нового realtime кандидата; media и реальные provider accounts остаются в scope.

## Исторический локальный payment срез0020

[Payment protocol](billing-payments.md) описывает invoice → independent fake object →
signed encrypted intake → immutable paid fact → guarded activation. Обычный launcher
оставляет fake billing выключенным; стенд включается явно через `up --fake-billing`.
Frozen checkout response и return navigation не подтверждают оплату. Invoice сохраняет
server amount, currency, price snapshot, target period и deadline; клиентские metadata
не дают tenant/payment authority. Owner mutations требуют актуальных cookie/MFA/CSRF,
financial reads доступны owner/admin/billing_viewer без account scope.

Предоплаченное renewal ждёт границы периода; при превышении target caps оплаченный
invoice ждёт освобождения capacity. Отмена, новый intent, смена predecessor или
нарушенный deadline сохраняют paid fact как `paid_unapplied`, без активации старого
тарифа. Failed provider payment не создаёт paid fact. Старые usage/reserves и поздний
settlement сохраняют исходный billing period. Current intent получает приоритет,
остальные attempts вращаются по updated_at; tenant mapping фильтрует receipts до
LIMIT. Два холодных jobs процесса восстанавливают lost-response mapping без второго
payment/application.

Полный baseline — **1013 passed,0 skipped,2 warnings,687.14s**; он включает0020
migration/authority/recovery и cleanup с непустыми invoice rows. Этот run завершён
до последних worker fault tests и actual SQL schema regression. Поздний guard
отделяет ожидаемые payment/storage/transport failures с retry не чаще5 секунд от
SQL schema/data/constraint/internal failures: последние fatal с безопасным fixed
code и без SQL/parameters, включая provision. Финальный focused subset прошёл47
cases63.32s; actual SQL traceback assertion отдельно1case3.67s. Baseline
не является подтверждением этих поздних изменений.

UI mock baseline **144/144,1.7min**; после notice-only RU/EN fix final Billing
**61/61,39.2s** и build прошли. Actual4 browser прошли51.5s, затем final payment
повтор8.1s; RU desktop и390px EN screenshots просмотрены. Nonempty encrypted
restore0020 прошёл:57tables/1769rows/44FORCE RLS, source unchanged и temp DB removed.
Все5 own launcher app children reaped, порты свободны. Новый default-off process
smoke прошёл30/30 на clean0ec0a67: APIp95121.477ms, webhook upper-boundp9588.795ms,
drain0.541s, period/quota30committed/0reserved. Четыре own PID отсутствуют; после
exact cleanup все57source fingerprints совпали с pre-smoke backup. Исторические
0019 результаты сохранены; capacity gate не закрыт.
Все payment данные синтетические. Этот0020 checkpoint предшествует локальному
refund/dispute срезу0021 выше; sandbox/live и полный goal A–F остаются открыты.

## Следующая последовательность

1. Продолжить B: outbox/worker/SMTP transport реализованы и проверены локально;
   внешняя SMTP/mailbox delivery, sender infrastructure и оставшиеся recovery условия
   остаются открыты. Реальные email/endpoint проверяются с разрешением владельца.
2. Capacity gate остаётся открытым. Третий прогон с4 API на отдельных listeners
   и2 jobs обработал все24,000 сообщений без ошибок и потерь; нагрузка распределена
   поровну. API p95 во всплеске125ms, webhook upper-bound p95 531ms. Burst206/с
   вместо300/с и drain203s требуют дальнейшей оптимизации и отдельного измерения
   генератора/worker. Все три неуспешных target сохранены в capacity report.
3. C и D: один проверяемый канал целиком с защищённым onboarding и inbox, затем остальные;
   accounts владельца запрашиваются только когда конкретный live сценарий готов.
   [MAX vertical](max-durable-integration-plan.md) уже проверен synthetic: destination/hash compatibility,
   verified ownership/connection, HTTP outside SQL locks, fenced dispatch и authenticated
   raw receipt commit-before-ACK. Следующие C gates перечислены в протоколе;
   затем [первый durable shared inbox](inbox-first-vertical-plan.md) с
   conversation/contact identity, operator assignment и manual takeover уже
   реализован локально. [Collaboration0025](inbox-collaboration.md) добавляет private
   notes/mentions/catalogs/search/attention. Для реализованного
   [realtime/presence/typing](inbox-realtime.md) локальные gates завершены;
   [план проверок](inbox-realtime-next-plan.md) сохраняет evidence и remaining scope.
   Далее durable M1 integration проверенных inspection/INSTREAM components по [media/reply-to](inbox-media-next-plan.md),
   команды/round-robin, pending/snoozed/cancel,
   provider templates/policies и live D требования остаются открыты.
4. E: [первый fake billing vertical](billing-first-vertical-plan.md). Foundation и
   immutable invoice/checkout/independent fake-provider/signed intake/renewal/reconcile
   реализованы и проверены локально: final focused, actual browser, nonempty0020
   restore и owned-process smoke прошли. Refund/dispute и period-scoped suspension0021 тоже реализованы и проверены
   локально; [контракт и gates](billing-refunds-first-vertical-plan.md).
   Далее commercial provider policy, proration/scheduled downgrade, costs и merchant/admin operations.
   Sandbox adapters и реальные merchant credentials остаются
   отдельным gate.

Foundation и load report исправление зафиксированы в78f89bb/42bfafd. Post-billing
actual process smoke710ed6870c584f3da6eccf3fd679a1c8 на clean42bfafd/schema0019
прошёл30/30,0errors/loss/duplicates, period/quota committed30/reserved0;
owned processes и exact fixtures удалены. Actual JSON aggregate regression входит
в26 passed harness checks. Первый31dc… smoke упал на Decimal serialization и
не считается pass; подробности сохранены в verification/capacity reports.
5. F: репрезентативные benchmarks/recovery/backup/security и полный release audit.

## Acceptance 1–26

| № | Текущие доказательства / пробел |
|---|---|
|1|API account/message/event/usage + QR model, private notes/mentions/labels/replies/search/attention scopes и UI stale response tested; realtime metadata-only SSE/replay/resync прошёл current1621Python/222mockUI и actual two-API cold restart в third7/7; media/export ещё нет|
|2|Pooled tenant context и один user в двух workspace tested|
|3|API key/membership/session revoke и key expiry после admission/replay waits tested; private cookie/MFA/member-generation fences и connector expiry/revoke после projection/FK/deferred waits tested; worker pre-send recheck. Realtime original actor/non-touch/background/idle/SQL-wait checks входят в current1621; actual two-API scope revoke/restart прошёл в third7/7|
|4|8 concurrent duplicate sends →1 message/outbox/usage; conflicting payload409; old hash survives real migration and replay|
|5|Durable commit/outbox; synthetic MAX prepared recovery vs started loss→unknown/reserve/no resend tested. Current1996 включает captured first MAX result/feed503/cold recovery и subsequent result fairness/fresh-snapshot guards (отдельно102focusedPG). Third actual7/7 проверил two-API cold restart/replay; полный process/provider/storage fault scope ещё нет|
|6|Webhook retry/replay, duplicate raw/semantic/cross-generation incoming и late result не повторяют usage/message; concurrent replay creates onecycle|
|7|Simulator sends не создают delivered/read; synthetic test-only evidence проверяет monotonic status; real provider receipts ещё нет|
|8|Synthetic MAX connection/generation/claim/owner/rate fencing and reconnect-during-POST tested; real browser distributed leases/fencing ещё нет|
|9|Simulator offline/busy и MAX uncertain/foreign-owner/cooldown fairness tested; reconnect storm/load ещё нет|
|10|QR TTL/ownership/generation/cancel/no-store model+Node tests; real QR ещё нет|
|11|HMAC500→204, rotation/replay/deadletter/disable, HTTPS DNS/IP/SNI/TLS/rebinding и durable ownership challenge tested; pending не получает сообщения, stale proof не активирует endpoint; внешний live endpoint ещё не проверен|
|12|Non-text customer send rejected; private notes/mentions не создают customer message/event/webhook/usage, redaction/retention/byte+row budgets tested. Default-off local0029 private encrypted upload/quarantine проверен ASGI/PG и restore; scanner proof/ready/download/reply-to ещё нет|
|13|Durable CAS assignment/takeover, scoped eligible members и universal API/manual policy tested; prepared-vs-started MAX boundary synthetic. Historical0025 actual browser collaboration verifies two operators/two tenants/three accounts, receipt replay, notes/history/mentions, labels/catalog filters/search/saved replies, attention/reload/scope changes. Current presence/typing finite advisory policy проверен PostgreSQL/mock UI и actual third7/7; teams/snooze/round-robin/media/full live scenario ещё нет|
|14|Runtime lab cancel не равен logout; production lifecycle/deletion/restore ещё нет|
|15|Send reservation and original-period settlement atomic; concurrent finite account slots, seat invitation transfer and simulator/verified mock MAX reconnect allocations checked. Immutable invoices и paid-period rollover сохраняют old-period usage; retained Inbox meter атомарно ограничен current subscription storage cap и сохраняет occupancy между periods. Local scratch0029 проверяет общий Inbox/media cap и admitted over-cap conversion; полный media/profile/message lifecycle ещё нет|
|16|Local fake: independent payment/refund/dispute objects/events, protected mapping и immutable invoice определяют facts; unknown reserve, partial/full, contradictory signed data, before-paid ordering, cumulative hold and current/old period checks verified. Sandbox/live ещё нет|
|17|Frozen201 не даёт entitlement; stable-key/cold jobs recovery подтверждены для payment и committed financial commands. Partial refund сохраняет доступ, full/dispute ограничивает свой период; won не auto-resume. Full commercial chargeback/provider policy и sandbox/live ещё нет|
|18|Real connector capability disabled; unsupported API media422; unified capability error refinement требуется|
|19|Internal history_import receipt/projection tested: no live domain event/webhook/usage; explicit user-facing bounded import operation ещё нет|
|20|Historical0025/0027 restore и clean31ff0e9 smoke сохранены отдельно. Current TEST/DEV0028 preservation/schema drift и nonempty restore83tables/7433rows/70FORCE RLS PASS; clean163f977 owned-process smoke30/30 и все83source hashes после cleanup совпали. Isolated0029 full encrypted restore95tables/7588rows/12new nonempty tables/all5legacy callbacks+80retained media bytes PASS; DEV/TEST не мигрировались. Off-site/rekey/production media/profile recovery ещё нет|
|21|API работает без browser deps; Docker images ещё не собраны|
|22|External reseller adapter отсутствует/disabled; unknown resend запрещён|
|23|Meta batch routing ещё нет|
|24|TTL before dispatch tested; Cloud policy layer ещё нет|
|25|Typed user/chat string IDs>2^53/negativeint64, distinct observed chat and legacy/business IDs tested; full account/business mapping ещё нет|
|26|Destructive shared-asset operations отсутствуют; provider routing ещё нет|

Старые recruiter исходники прочитаны только для audit. Их .env, keys, cookies, profiles,
runtime sessions, DB не читались и не копировались. Старые repos не изменены.
