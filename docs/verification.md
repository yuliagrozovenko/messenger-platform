# Архив локальных проверок

Каждый результат относится к конкретной ревизии и среде. Для нового запуска
используйте [команды проверки](../CONTRIBUTING.md) и [статус проекта](project-status.md).

## Actual PostgreSQL metadata comparison and drift detection

Run `376083dc98494d6c8484909d62ec8ef4` на clean `ea91218` завершился нормально:
один запуск `da2ab8`, session31588, exit0 того же процесса `1dcf25`. На новой
marked базе/OID1401619 с двумя synthetic AEAD uploads настоящий отдельный граф
Alembic имел head `0031` ещё до сравнения физической схемы `0030`. Первое
RO/RR сравнение через публичный `compare_metadata` вернуло 0 различий.
Затем настоящий upgrade и внешний COMMIT установили `0031`; запись COMMIT
сохранена до последующих проверок. Второе сравнение вернуло 0 различий.

Отдельный RW/RC сеанс добавил одну колонку `metadata_probe integer NULL`
в пустую `media_scan_controls` и подтвердил COMMIT. Новое RO/RR сравнение
вернуло ровно один `remove_column` с ожидаемым именем, типом и nullable без
default. Второй RW/RC сеанс удалил только эту колонку и подтвердил COMMIT.
Observer зафиксировал 19/18/18 нормальных SQL dispatch/returns, в том числе
13/12/12 Core SELECT; Core UPDATE/OTHER и pending равны 0. Все три observer
отсоединены до внешнего COMMIT. Private framework Result.close не заявлен.

После удаления колонки независимый RO/RR collector подтвердил полные 40 групп,
97 прежних отпечатков и пять пустых таблиц. Свежая повторная проверка перед
cleanup совпала по digest. Подтверждены точные 8 REVOKE, DROP ROLE/COMMIT и
отдельный plain DROP DATABASE. Роль/OID1405529 и база удалены. Получены четыре
raw close, восемь baseline RO COMMIT/close, шесть RootReads и шесть SQLAlchemy
COMMIT/close/dispose. Полные sources/scratch/shared секции совпали с исходными.
Failure, PARK и retry не было. Это семантическое восстановление метаданных,
а не доказательство физической побайтовой идентичности временного клона.

Root повторно сверил 724 входа, четыре runtime pins и 11 связанных артефактов,
пересчитал сохранённый old97 digest и заново применил pure40 policy без DB I/O
(`97e694`). Равенство pre-install и послеоперационных 97 отпечатков проверил
исходный владелец capture; отдельного сохранённого pre-install map нет.

| Evidence | SHA256 |
|---|---|
| `work/media-scan-metadata-candidate-first.json` | `59f59f73363e84b5d602ccca6b782e40e1e56ced17e68845b552763fc55f2489` |
| `work/media-scan-metadata-root-exit-first.json` | `6f4d60ccd93c5dbacb4cec753778af1aae7ad35d476830dc28a15352253ab4e0` |

Модели: 38 passed/0skip, 6.25s (`9d06b0`). Comparison/observer: 121 passed/0skip,
1.08s (`22367d`), полный Ruff прошёл. Отдельные helper/controller fake controls:
120 passed/0skip, 1.35s (`f2436e`). Первый scripted comparator пропускал внутренний
driver dispatch после пойманного повторного вызова (`3419f3`); исправление
останавливает исходный observer до этого запроса и сохраняет поздние ACK.
Первый helper отвергал реальный SQLAlchemy `quoted_name`; до DB запуска исправлен
конечный допуск точных типов `str`/`quoted_name` для фиксированных имён. Первые
неудачные проверки не входят в итоговый проход. Cold imports: 0 DB attempts.

Штатный `migrate --check`, постоянная `0031`, nonempty restore, LOGIN/startup и
AV/ready/download не квалифицированы этим прогоном. DEV/TEST сохранены на `0028`.

## Actual supplied-connection Alembic stamp, rollback and COMMIT

Run `0a2b89accab5408fa61918d3e4c18507` на clean3563516 завершился normalexit0:
single launch81f726/session76725, same-handle exit311b4a. Root заранее проверил
текущий owned listener7704/55432/image/birth,647guarded inputs,4current external
runtime files и отдельный3-source graph. Public command.upgrade использовал
исходное supplied connection/external transaction;0030graph stub не исполнялся,
ручного version UPDATE не было. PRE witness установлен до первого framework
head read. Одна исходная120s граница не обновлялась.

Callback после настоящего Core head UPDATE проверил single migration0030→0031,
heads0031 и original PRE transaction/XID, затем выполнил полный40-family
post-stamp guard. Первый case вызвал exact retained expected exception после
этой проверки; command unwind/physical31+sameXID были подтверждены до outer
rollback/normalclose/dispose. Отдельный rawRO/RR oracle подтвердил0030/97hashes/
no5relations/no role name+OID. Второй case заново выполнил full0030 PRE, получил
normal command return и outer COMMIT/normalclose/dispose; positive journal записан
до независимого rawRO/RR full40/97old/fiveempty proof.

В каждом case cursor observer зарегистрировал290normal dispatch/returns:
2Core SELECT,1Core UPDATE,287driver; pending0/stoppedFalse/unknownFalse, затем
detach до native transaction control. Framework-private Result.close ACK не
заявляются. Native COMMIT/ROLLBACK имеют отдельные owner ACK. Legacy fixture
setup и2synthetic AEAD uploads остаются retained aggregates, external global
quiescence — условием caller. ACK-loss fault injection не проводилась.

Fresh RO/RR40 digests совпали перед cleanup. Exact8ACL revoke, NOLOGIN role
DROP/COMMIT/close и отдельный plain own DB DROP/absence/close завершены. Clone
OID1397128 удалён; role1401041 откатился, role1401330 после COMMIT удалён.5raw
normal closes,8baseline RO COMMIT/closes,6RootReads и2SQLAlchemy close/dispose
подтверждены. Полные исходные sources/scratch/shared секции совпадают; ресурсов
не осталось. Failure/PARK/retry не было.

Root после normalexit заново сверил647inputs+4runtime,7linked artifacts, exact
baseline envelopes и полный raw40 policy без DB I/O (fb5ca8). Первый offline
verifier ошибочно сравнил весь initial/final envelope: final дополнительно
содержит run_id. Это ошибка проверки отчёта, не actualrun; ed4597 подтвердил
единственную разницу служебных ключей, а сохранённый verifier проверяет точные
наборы ключей, run_id и все полные baseline sections. Actual artifacts не менялись.

| Evidence | SHA256 |
|---|---|
| `work/media-scan-alembic-candidate-first.json` | `4e26b08ece44482bea1878380689f50fc3846d48d47da95903a17f1dce474354` |
| `work/media-scan-alembic-root-exit-first.json` | `22df52f2ea066644633c2e62ee532eb1e98f87760a50457f28d1ec122bf7ff65` |

Code3563516 добавил фиксированный post-stamp API и cursor observer.168focused
cases/0skip0.93s (df8e7b) включают78old boundary+55poststamp+35observer; full1996
не повторялся. Отдельные helper42passed/0.60s/d6c5e4 и controller78passed/0.63s/
12e741 проверяют default-off/retention/strict DTO/ACKs на fake states. Ruff прошёл;
cold imports/graph compile дали0DB attempts. Independent source review frozen
helper+graph+controller: work/media_scan_alembic_step_review_first.md,
SHA256 `433176b89d77c9da61c06eea321e562c9c130be46b39371872392de913adf975`.
Selected framework/runtime pins не выданы за полную interpreter dependency closure.

Это qualification одного owned genuine Alembic step/rollback/COMMIT/RO40/exact
cleanup, а не постоянной migration chain, nonempty0031 restore, global role reuse,
LOGIN/startup/AV/ready/download или commercial release. DEV/TEST остаются0028.

## RW/RC installation components: scripted and inert verification

Новые packaged `catalog_queries`, `phase_policy` и `installation_boundary`
реализуют realhead0030 POST_DDL_PRE_STAMP для target0031 structure. Полное AST
сравнение сохраняет independent SELECT/binds/constants; удалены только4RO/head
prefix statements. Pure policy проверяет остальные30local pins и те же ACL,
shared roles, bound dependencies/index/settings crosslinks без изменения input.
Committed public APIs продолжают требовать0031. Original transaction/XID guard
охватывает PRE, bind fresh NOLOGIN OID и POST,21→26AX locks, per-SQL deadline и
retained result ownership. [Контракт и remaining gates](media-scanner-installation-boundary.md).

Первый query/phase run113passed/0skip52.67s (session12742, output8ac9a9).
Boundary run75passed/0skip0.71s; исходный lint выявил2E731 в новом тесте, исправлены
через functools.partial. Full12suite706passed/0skip87.36s, session83525 drained
normalexit0/output492112. После этого добавлена narrow cancellation правка:
BaseException из pure validator останавливает reader перед finally SQL;
обычный Exception сохраняет финальный XID check. Полный boundary profile с тремя
новыми cancellation cases78passed/0skip0.70s/output99ac47, final full Ruff прошёл.
706combined и78final boundary — отдельные runs; full1996 не повторялся.

Boundary tests используют fake driver/role/savepoint и stub collectors/policies
с намеренно неполными metadata. Они проверяют witness/phase/deadline/retention и
отсутствие transaction control, но не SQL/DDL/CREATE/COMMIT/rollback/quiescence.
Pure phase tests используют captured local fixture плюс synthetic shared и
operational rows. Этот scripted/inert срез не изменял PostgreSQL; последующий
actual rehearsal описан отдельно ниже. Revision0031 не добавлена, startup/LOGIN
не включались. Последующая real Alembic stamping/commit/rollback квалификация
и независимый committed RO40 proof описаны выше.

### Actual RW/RC pre-stamp and known-rollback rehearsal

Run `34cdd3071d1048ee8c2a6de48790086e` на clean1334233 завершился normal exit0,
session42942 drained/outputb2f65e. Root до запуска сверил594 parent sources,
четыре runtime files и текущий owned listener7704/55432 с тем же birth FILETIME;
после запуска заново проверил599 guarded inputs и4runtime, artifact links и
полные initial/final baselines. Одна исходная120s граница не обновлялась.

Fresh marked clone/OID1392640 получил2synthetic quarantined AEAD uploads и97old
fingerprints до тестов. Raw COMMIT/BEGIN negative до CREATE сохранил Python
transaction objects, после reset LOCAL limits и21relocks изменился только
actual top XID; guard отказал. Policy negative установил target DDL и fresh
NOLOGIN role с realhead0030, добавил лишний table SELECT grant и получил exact
phase-policy exception при неизменном witness/закрытых buffers. Savepoint
positive сохранил original XID и прошёл полную31+6+3phase policy с realhead0030.
Последний case заново проверил полный original0030 catalogue после DDL rollback.

Все4cases получили explicit normal rollback/connection-close/adminpool-dispose.
После каждого отдельный RO/RR oracle подтвердил head0030,97old hashes, отсутствие
5scanner objects и scanner name+всех созданных OIDs. Ephemeral role OIDs1396550 и
1396839 откатились; clone удалён одним plain DROP с подтверждённым отсутствием.
6raw normal closes,8baseline RO COMMIT/closes и6RootReads завершены. Полные
sources/scratch/shared совпали с исходным состоянием; новых ресурсов не осталось.

| Evidence | SHA256 |
|---|---|
| `work/media-scan-rw-rehearsal-candidate-first.json` | `5e18fe4b4f6953f863616a3515e686744b1c6513dc8753b2eca41ee7afbac577` |
| `work/media-scan-rw-rehearsal-root-exit-first.json` | `55498db7b4cda1a38aa88de5078a61404251ad1ff819334fab803588fe5b9e87` |

До actual run прошли7fake controls/0skip0.88s/output18ddf2 и Ruff. Они включают
native-Record value-iteration protocol/UTF8 length-prefix vector, default-off
zero-I/O и late connection/role-row retention. Cold project import при запрещённом
asyncpg.connect дал0attempts. FIRST controller не исполнялся: найденная до запуска
ошибка set(asyncpg.Record) исправлена в SECOND через dict(row). Только SECOND
был однократно approved и исполнен; setup/upload legacy aggregates не выданы за
per-internal-SQL deadline proof. Shared quiescence оставалась внешним условием.

Этот прежний run не делал0031 stamp или installation COMMIT. Последующий actual
framework stamping/commit/rollback описан выше; permanent migration integration,
restore/startup и AV/ready/download остаются открытыми. DEV/TEST остались0028.

## Actual40 catalogue observation and exact recovery

5ноября отдельный recovery-only profile на clean parent
`b2fc668fdccd850a7492e876bc03a47132a613bb` завершился normal exit0 за6.42s
(root output `f1e13a`). На прежней собственной marked базе/OID1380458 и
NOLOGIN scanner/OID1384368 он заново проверил31local+6shared+3supplement families,
все97 прежних row fingerprints и5empty scanner tables. Fresh digests совпали
с первым сохранённым RO наблюдением. Сначала получен RO COMMIT; отдельная RW/RC
фаза перепроверила identity, quiescence, zero memberships/settings и ровно8
dependencies, отозвала7RPC EXECUTE+schema USAGE и получила DROP ROLE/COMMIT.
Затем отдельное postgres control connection получило plain DROP DATABASE ACK
и подтвердило отсутствие базы по имени/OID. Signals/FORCE/CASCADE/DROP OWNED
не использовались. Два raw connection normal-close и4baseline RO COMMIT/close
ACK получены,3RootReads завершены; полные sources/scratch/shared совпали с
исходным baseline. Ресурсы этого synthetic run удалены.

| Evidence | SHA256 |
|---|---|
| `work/media-scan-catalogue-forty-park-cleanup-candidate-first.json` | `40a4c1b79d45725ebdd32a26f96c7d03d28b95a29230a86471479ceb195c71de` |
| `work/media-scan-catalogue-forty-park-cleanup-root-exit-first.json` | `520450056e15842bac1e782eb2b51b12cbecd1800c25a88a7760c2df28274c32` |
| `work/media-scan-catalogue-forty-recovery-checkpoint-first.json` | `6afc2b5942717f3827758201ce199e14fa88bf6be36a3483b42763df3b015b75` |

Первый run `7ce6e298ebed46dd8e7493c35f6229cc`28октября не прошёл весь lifecycle:
после первого успешного40-family RO COMMIT/close повторный scope read встретил
валидный virtual XID `0/4`, отвергнутый positive-proc regex. Собственный failed
Python owner был завершён после RO проверки idle/read-only состояния, сверки
точного process handle/image/birth и independent source review; original exec
получил exit1. Его private exception не извлекался. Последующие RO наблюдения
подтвердили отсутствие backend и сохранность marked pair. Recovery имеет
собственный явно выделенный120s бюджет; исходный failed run не стал success.

Перед recovery все548 прежних source pins совпали. Два external binary runtime
файла отличались от October pins, при той же версии Python3.12.14; новый root
review явно связал4 текущих runtime hashes. Исторические receipts не менялись.
Полная interpreter dependency closure не квалифицирована. На5ноября собственный
локальный PostgreSQL был остановлен; запущен существующий work/pgdata без init/
migrate. Fresh marked identities/8dependencies и отсутствие других клиентов
перепроверены после его штатного crash recovery до cleanup. Это не production
recovery qualification.

Текущие collector sources исправлены единственной semantic правкой: proc0
допускается, local XID остаётся положительным, malformed/leading-zero values
и transaction restarts отвергаются. Старые исходные bytes сохранены в
`work/media_scan_zero_procnumber_archive_first/`; checkpoint восстанавливает
исторические pins через явные aliases. Focused9suite run518passed/0skip33.93s
(session24897 drained exit0, output8aa6d7), full Ruff прошёл. Отдельные41 fake
boundary cases на текущем runtime прошли1.36s; они не заменяют actual RO proof.
Новая постоянная migration0031, LOGIN/startup, AV/ready/download и полный owner
scope остаются открытыми; historical full1996 повторно не запускался.

Latest completed media restore gate: saved encrypted0030 restore passed98tables/7651rows,
all19protected tables nonempty,75.734s; evidence and limits are recorded below.
DEV/TEST remain0028, media is default-off and full1996 was not rerun. This local
historical-source restore is not operational recovery or scanner readiness.

## Actual SQL store, worker and Windows inspector composition

28октября отдельный synthetic run395977339f1141fe89b839a4616fbe31 на parent
`34f880104f25198ac8b7cd73ee82b99b7ad8b34d` прошёл1case/0skip/0warnings20.82s.
Настоящий restricted-LOGIN SQL store, ScannerWorker, AEAD и Windows inspector
выполнили discover_project, discover_claim, claim, read, capture и project.
Независимый root RO/RR proof до native получил1/1/0/0/0 и4witnesses absent;
после native —1/1/1/1/1,6witnesses absent, original97/catalogue/private scope
и все9result Booleans. Четыре typed fact envelopes и request digest
реконструированы независимо от возвращённого DTO. Outcome structural_ok,
AV not_run/av_gate_closed; projection retry_wait, uploads quarantined.

Actual root command завершился нормально exit0/session67359 drained/chunkc6cd29.
Job6total/0active/0terminated/reaped/exact handlesclosed, reader1passed/quiet EOF,
9created root reads complete и3Oracle normal-close ACK/pending0/unknownFalse.
Root повторно сверил419guarded inputs и31ownership records, обе baseline и
byte-identical pytest duplicate. Source fingerprints DEV/TEST0028 совпали;
initial/post сохранили все прежние shared rows с наблюдённым own DB/role overlay.
Observed338 dependency rows — preservation evidence, не independent semantic
golden и не самостоятельное разрешение на cleanup.

| Evidence | SHA256 |
|---|---|
| `work/media-scan-store-worker-composed-root-review-first.json` | `ea0989418fc6bd1cca8433e9abbdf1d921d47875ae7f1825f5714d5d37a0e473` |
| `work/media-scan-store-worker-composed-395977339f1141fe89b839a4616fbe31/controller-report.json` | `9b7851b5a9b09a666aeb44a3392b43e84e20617008cdccb55ae9fa957cf02149` |
| `work/media-scan-store-worker-composed-root-exit-first.json` | `6b97446597d9e364f7a73da40ad7f54e590082b8602af35c0cf9a2b2d96323fc` |
| `work/media-scan-store-worker-composed-395977339f1141fe89b839a4616fbe31/initial-baseline.json` | `5f866062607d5ea09c768333c43d1081210650a261d2f789756c7a8b74d72f48` |
| `work/media-scan-store-worker-composed-395977339f1141fe89b839a4616fbe31/post-baseline.json` | `fdf75af4f9030cc73c3323bfff735658b861d7c2bda9cb67cac276c685422df2` |
| `work/media-scan-store-worker-composed-395977339f1141fe89b839a4616fbe31/ownership/composed-result.json` | `fbd59f7a5597f079714f143d023ad7b82b9d9a3b67d73db11b96197868b6f722` |

Controller report — candidate requiring external exit; child/sidecar qualified
flags остаютсяFalse. Отдельная root exit attestation квалифицирует измеренную
functional closed-AV composition и прямо не делает нового server observation.
Полная inspector runtime dependency closure не pinned/verified: guard покрывает
четыре root runtime файла и frozen source chain. Reproducible full-runtime,
AV/ready/download, product integration и full-goal qualification не заявлены.

Focused root boundary controls:44passed/0skip/0warnings2.22s, chunk162e0a.
Три файла: `work/test_media_scan_composed_observer_boundaries_first.py`,
`work/test_media_scan_composed_child_barrier_second.py` и
`work/test_media_scan_composed_root_boundaries_first.py`. Предыдущие scripted
composition2passed1.11s и combined118passed6.64s/chunk7fe5ef — отдельный профиль;
первый combined117pass/1failure existing30ms deadline test сохранён как failure
с неустановленной причиной, последующие isolated/selected reruns прошли.
Full repo Ruff прошёл перед commit34f880; historical full1996 не повторялся.

### Separate exact composed cleanup

Исходный actual run намеренно retained DB
`mp_media_quarantine_b2fddd6d722b4e4e93b9938734c02919`/OID1376256 и
role`messenger_media_scanner`/OID1380166 с уникальными synthetic markers.
Отдельная cleanup перепроверила fresh marked identities/settings,1/1/1/1/1,
все9result proof Booleans,97old fingerprints/catalogue/private baseline digests,
selected first job/untouched sibling,2quarantined uploads/prepaid bounds и
exact8role ACL без ownership/other-database dependencies. Activity snapshot
clear ACK получен7раз; absence evidence ограничено первым activity query
после clear и зависимыми от транзакции последующими reads. Root сохранял
external quiescence через cutover; непрерывное отсутствие любых клиентов не
выводится из снимков.

Preflight COMMIT ACK и role COMMIT ACK→plain database DROP ACK,3owner normal-close
ACK,1done helper Task,8reader COMMIT/normal-close ACK и6complete root reads
подтвердили удаление только указанной пары. Полный ORIGINAL source/DEV/TEST/
shared/scratch baseline восстановлен; DEV/TEST0028 прежние83tables/7433rows и
83tables/60315rows. Actual7.875s уложились в исходные45s, publication ACK записан,
root session67199 drained normal exit0/chunkda4b7e подтверждён внешней receipt.
Нет FORCE/CASCADE/DROP OWNED/backend signals/native scanner/service operations
в cleanup. Runtime closure, product recovery/integration и AV не квалифицируются.

| Separate cleanup evidence | SHA256 |
|---|---|
| `work/media-scan-composed-exact-cleanup-report-first.json` | `266b0cb14dfb557d2827ffd364a065ec0916aa654c541d43f79a74a7885ffa08` |
| `work/media-scan-composed-exact-cleanup-root-exit-first.json` | `d8585b22345fe3bac7a0361e43f93d3d2f558e995397221d4a391dac9568ab0e` |
| `work/media_scan_composed_cleanup_evidence_review_first.md` | `5e058d9d9073c2ddf60be44e252f14a37fd9af216870f84783038e34d10a4b2f` |

Root review receipt records separate27/3/4passed fake controls3.31/1.02/2.65s
for owner faults, deadline readers and saved actual bundle binding. They do not
perform SQL or replace the actual cleanup. Final report requires external exit;
its candidate and nested owner qualified flags intentionally remainFalse. The independent
source/artifact review recomputed399safe inputs and12source/execution/test pins,
excluding31configuration/environment/venv/runtime/other entries. It checked
saved links/digests, not live DB/process state or fresh raw snapshot rows;
root's actual full-baseline comparison and process completion remain explicit
root observations. External receipt records430guarded inputs, removal confirmed,
full original baseline restored, and no new server observation by its recorder.

Permanent0031 migration/catalogue/bootstrap, races, nonempty encrypted0031
restore, startup/product recovery/integration и AV/ready/download остаются
открыты. Полный A–F/acceptance26 не завершён, goal остаётся active.

## Actual selected COMMIT ACK loss and exact cleanup

On28October distinct run98942bd8d7854f01b2e4d8ec8331c171 qualified the owned
plaintext PostgreSQL original-claim selected COMMIT-reply-loss component.
Root17.609s, actual normal exit0/exec74031 drained. The child deliberately
PARKed and was contained with exit1; ordinary pytest success is not claimed.
Actual gate HELD has complete C(COMMIT)/Z(idle),0selected ACK frames forwarded
and the same pending original product/public owner. Root's independent RO
committed proof established1/1/0/0/0, original97/catalogue/private baseline and
exact live routed PID/birth/OIDs/app/upstream port/idle state before cut.
Original_start19690.828/deadline19720.828 give one30s interval; root cut
authorization sample19692.281 is1.453s after start. No deadline renewal/retry.

Actual driver ConnectionDoesNotExistError/public ScanStoreUnsettled, no DTO,
commit_sent/no ACK/no rollback, commit_unknown/permanent poison and retained
operation/request/prepared/connection/admission lock are recorded. A distinct
valid discovery refused before a second connector entry. The22-record ledger
and byte-identical terminal/pytest duplicate preserve this expected negative.
Job4total/0active/reaped/exact handlesclosed and quiet reader EOF accompany all
9created root RO reads complete and3Oracle normal-close ACKs/pending0/unknownFalse.
After proof rechecks both exact fixture/scanner witnesses absent, scanner/wire
backends0, retained committed shape and source/preexisting shared/scratch equality.

Earlier25f3 stopped before positive LOGIN. A subsequent fixture-factory contract
check identified a TEST-database assumption where the actual control uses postgres.
Attempt952 reached original COMMIT HELD, then stopped at its pre-cut observer
with read_unknown. Separate post-containment DQL and source-producer comparison
found the inet::text /32 versus host(inet) bare127.0.0.1 mismatch; the later
one-line projection correction retains every strict
native-route/type/state/count condition. Both old reports/STARTED records stay
failed/unqualified with historical uncertainty; original private exceptions were
not reproduced or causally proved. Current cleanup does not repair
their missing proof or retroactively authorize a cut.

| Evidence | SHA256 |
|---|---|
| `work/media-scan-store-wire-ack-loss-98942bd8d7854f01b2e4d8ec8331c171/controller-report.json` | `e09651ed603bbd2a0cb6032e82e59f65d9364f04b3542cd7ecf701a58161c0ae` |
| `work/media-scan-store-wire-ack-loss-qualified-first.json` | `0cf9297f3124b90dac0d51c8624633bde5a140f25dd3c6b71726784c457402f7` |
| `work/media-scan-store-wire-ack-loss-root-exit-third.json` | `70edc4e9cc00624897d4d92729af1ad2eac8559d93a14785ffa0a41a159e7430` |
| `work/media_scan_store_wire_ack_loss_actual_evidence_review_first.md` | `ceec56689c09770da2346236addfa81c98933d181f8bfb1bf984e8e06d865883` |

The run intentionally retained marked database1368276 and scanner role1372186.
A separate reviewed exact cleanup then revalidated their OIDs/comments/settings,
global client zero/both witnesses absent, pristine0031/public103/no extra FK,
actual97fingerprints and all8canonical claim BooleansTrue. Reconstructed original
private baseline digest is322a18501c2b0c24709e63e9639decf89adcf95b5aad79f08b055329bcfd3b58.
Role COMMIT and plain database DROP ACKs,3normal-close ACKs/1done helper Task/
6complete root RO reads precede complete ORIGINAL source/DEV/TEST/shared/scratch
restoration. Exact DB1368276/role1372186 are removed. Accepted REPORT fsync/hash/
source publication sample21636.750 is7.032s into the same original45s budget;
matching publication and externally observed cleanup root exit0/chunkdba181
complete the acceptance. No FORCE/CASCADE/DROP OWNED/backend signal/service
action or product poison/recovery reset. DEV/TEST0028 remain83tables/7433rows
and83tables/60315rows. Prior qualified fault and product uncertainty remain history.

| Separate cleanup evidence | SHA256 |
|---|---|
| `work/media-scan-store-wire-qualified-ack-loss-exact-cleanup-first.json` | `94ca9124f5e6952bf3d3b43bd891aebc2d9ab5989bc4a1d9f06ad36921543f66` |
| `work/media-scan-store-wire-qualified-ack-loss-exact-cleanup-publication-status-first.json` | `f3bb74bb0953ab236ba8655c9fbbf5b841e193dcacc79b4d07d6659977c8b77c` |
| `work/media-scan-store-wire-qualified-ack-loss-cleanup-root-exit-first.json` | `c3539208e6bd05352afb09cc981c0b44c71f8d7294674c1b576f95778c9312e9` |
| `work/media_scan_store_wire_qualified_ack_loss_cleanup_evidence_review_first.md` | `3a33a8baf386f9c9d2ea7b92c2b5ac887d5dcb0b74fc6c8d182de8a628bc72dc` |

Final focused pure sources passed31launcher/0.71s,68child/1.12s and452root-helper/
35.28s (551 in that source chain), separately124host controls/0.99s and375cleanup
actual-method/root-producer controls/26.61s; all0skip/0warnings. Their artifacts
are `work/media-scan-store-wire-ack-loss-{launcher-pure-fourth,child-pure-third,root-helpers-pure-third}.json`,
`work/media-scan-store-wire-root-host-pure-first.json` and
`work/media-scan-store-wire-qualified-ack-loss-exact-cleanup-pure-first.json`.
The last receipt SHA is1bbc3cf367783e8271dc6ad18460250d0ff92f383682ad22d207ee74dc00c228.
These separate profiles do not enlarge full1996 or turn the intended negative
into ordinary pytest success; pure checks provide no actual DB/native evidence.
Reviewed sources are `work/run_media_scan_store_actual_wire_ack_loss_fifth_draft.py`,
`work/test_media_scan_store_actual_wire_ack_loss_fourth_draft.py`,
`work/media_scan_store_wire_root_protocol_fourth_draft.py` and
`work/media_scan_store_wire_root_observer_third_draft.py`; the executed root is
`work/run_media_scan_store_actual_wire_ack_loss_third.py`.
Cleanup uses `work/media_scan_store_wire_qualified_ack_loss_exact_cleanup_draft.py`
and `work/run_media_scan_store_wire_qualified_ack_loss_cleanup_draft.py` through
their separately approved `_first.py` copies. Full source/current121/actual176/
closure/runtime rehashes are root attestations; independent artifact review
states its source/runtime/executable exclusions.

INTEGRATION_APPROVED=False; permanent0031/catalogue/bootstrap, competing workers,
encrypted nonempty0031 restore, startup/product recovery/integration, AV and
ready/download remain closed or unqualified. Full1996 was not rerun; full A–F
and acceptance26 remain incomplete and the owner goal remains active.

## Actual Windows wire forwarding prerequisite

On27October the distinct owned Windows/Proactor component passed **1case,
0skip/0warnings/1.07s**, root9.563s. Three ephemeral loopback gates to the own
PG127.0.0.1:55432 covered observed pending accept before stop, actual read-only
SELECT1/BEGIN/ROLLBACK forwarding and normal driver close, then stop with both
pumps awaiting real socket receives. Only TEST0028/postgres/default-read-only
was used. No DDL/resource creation, scanner LOGIN or selected COMMIT ran.

All local gate tasks/sockets and both driver closes settled within their
original budgets. The13-record ownership ledger binds two native PG PID/birth
witnesses; child receipt copies are byte-identical. Client Job4total/0active,
all normal exits, exact retained handles reaped; reader EOF,0warnings/async
diagnostics. All7 retained root RO operations completed, including independent
absence of both exact backends and0component-application backends. Live app-name/
client-port re-observation is explicitly not claimed after those sessions ended.
The whole ORIGINAL DEV/TEST/source/shared/scratch baseline and pinned Proactor
runtime source matched. No PG signal/service action ran inside the component.

Separate final pure profiles: gate111/1.10s, child owner23/0.73s and root new
protocol/deadlines96/5.33s, all0skip/0warnings. Reviews caught and corrected late
child close and root observer/final-hash acceptance beyond original budgets.
Historical drafts/failures remain; the approval-builder string-count refusal
occurred before execution copies/admission/I/O. These focused checks are not
added to historical full1996. Physical forwarding qualifies only its stated
prerequisite; it did not exercise the later separately qualified selected fault.

Root report `work/media-scan-store-wire-component-b9e2696873214091b4886caa0a5e080c/controller-report.json`,
SHA256 `f892e4a06b3edb61788920215b91bb2fe05d9e1a7d17fea09e4340b60d87219b`;
child receipt `fcf8311efae34a439736a96916a075272f6aad366d76d51ebe1d99c1528fca0e`.

## Scanner SQL store and root failure retention

The real deferred server-COMMIT refusal is now qualified as an expected negative
component: actual23503/exact clone-only FK, one original claim, no public DTO,
permanent store poison and no second connector call. Independent root reads
confirm five scanner tables0,97old fingerprints exact, jobs pending/uploads
quarantined and original backend absent. Root13.188s, client Job4total/0active,
exact handles reaped, reader EOF0bytes/0warnings/0async diagnostics. The child
deliberately PARKed; no pytest success is claimed. Its source/launcher control
checks passed separately12cases/0.33s and115cases/3.83s.

The original negative report retained its exact role/database. On27October,
separate cleanup passed103pure cases/0skip/0warnings/1.69s, then real exact
cleanup with role COMMIT ACK and plain database DROP ACK, two normal connection
closes, all owned tasks done and the entire ORIGINAL DEV/TEST/shared/scratch/
135-input code baseline restored. Preflight rechecked OIDs/markers/role flags,
all97 old fingerprints,103tables/five scanner zeros, deferred FK, exact8ACL
dependencies and the sealed two database limits. Exclusive fsynced admission
blocks automatic replay after a crash; unexpected local errors retain unknown
ownership, while exact ACK facts are preserved before postchecks. No FORCE,
CASCADE, DROP OWNED or PG signal was used. Product poison was not reset.

Before this cleanup, root started the own portable PostgreSQL from its existing
data directory after verifying the former process and listener absent. There
was no init/migration, and no service operation inside the cleanup. DEV/TEST
remain0028/83tables/7433rows and0028/83tables/60315rows. This environment start
must not be confused with the earlier negative run's no-service-action scope.
Cleanup report SHA256
`139d40dcb78fcb3d9b0ea31ff2530799a92ce4c91c156d4eae6aae28d917a582`;
retained-stage capsule
`201b81ec7bfa93449c4c32d72e575cb3924962217c84df704474dc4b488089da`.
The [store record](media-scanner-sql-store.md) gives the distinct artifact scopes.

The separate actual direct-LOGIN base profile passed **1case/0skip/0warnings,
14.37s**, root19.078s. Its19 independently visible committed store calls cover
all7RPC kinds,2real AEAD objects and historical/replay/busy behavior. A broad
privilege audit and15actual42501 probes verify restricted authority. Final
scanner counts are2/2/2/1/1;97old non-revision fingerprints remain equal,
jobs pending/uploads quarantined and AV not_run/av_gate_closed.

Wrong-password authentication proves28P01; first store discovery proves actual
restricted LOGIN. The role password is synthetic and private; its SCRAM verifier
is deliberately stored in PG catalogue/WAL, without forensic erasure claims.
The34intents/34backend witnesses bind19store+15denial purposes. Root checks
every original backend identity absent. All4client Job processes exited
normally,0active/exact handles reaped; reader EOF,0warnings/async diagnostics.
The exact marked role was removed before its database, independently confirmed
absent with0related backends. DEV/TEST catalogues/counts/hashes, scratch and shared
inventories match, as do all130 guarded inputs. DEV/TEST remain0028 with
83tables/7433rows and83tables/60315rows. No PG signals/service/emergency DDL ran.

The preceding independent launcher profile passed83cases/0skip/10.90s; root RO
task-ownership11/0skip/0.31s; temporary LOGIN helper24/0skip/0.78s. Each is a
separate focused profile with121 prior sources unchanged, not a full rerun.
Static and independent reviews preceded the root execution copy. Historical
unapproved drafts are preserved. Root review receipt SHA256
`8e5e2b5c9f26f5c3605a8c87f6d4f6966f3b68ed5b7c6486f337c05ffd88ced6`;
strict actual child receipt
`2c829149bd497c40bbad98a7514f72f63728bc334f12e1fa73af52bd751af72a`.

The [store record](media-scanner-sql-store.md) adds186 independent scripted
cases/0skip/5.72s for seven literal bindings, exact COMMIT+close publication,
restricted direct identity, fresh asyncpg ownership, original deadlines,
non-cancelling await/prepare barriers, a real4second shared cleanup interval,
permanent unknown-COMMIT poison, late private errors and task-creation faults.
The same profile checks explicit fixture failure-retention, role/OID/marker/
backend refusals before DROP and repeated caller cancellation. Reinitialization
cannot replace active or retained ownership. SQL statement cap2s/lock cap1s
matches the frozen authority contract.

Second focused profile passed with all119 prior sources and four declared
product/work inputs unchanged; no DB/configuration credentials/native child or
network was used. First profile is retained:183passed/1failed because the test
observed CancelledError through shield, which drops its message. The corrected
boundary waits without cancelling and observes the original task result; the
message assertion remains strict. A preceding static Ruff failure caught the
missing parameter in a parameterized test before collection; the first source
draft remains preserved. Full backend1996 was not rerun.

Product store SHA256
`e3d3e848f099769df524c86026b18d43ebfab959661f5fde528d00035855f991`;
product test `8dbb4357236d4dd9c9f289303af14d30e4cfa09a171eac39f6d78d9c8c2de514`;
root retained fixture `816707dd66f9d4fecab01693df2c2efc0a9bcdb252bf6125c0e186792cb20592`.
The scripted186-case profile preceded the actual base above. Current SQL
ROLE_SQL remains NOLOGIN, INTEGRATION_APPROVED false and no startup wiring.
Selected wire ACK loss is covered only by the distinct9894 component above.
Competing workers,0031 restore, permanent authority/bootstrap, product recovery,
AV/startup/ready/download remain open. Scripted
results alone do not establish a real committed adapter transaction.

## Scanner receipt codec

The [receipt boundary record](media-scanner-receipts.md) adds407 handcrafted
transport cases/0skip/0.87s and1actualPG/0skip/10.85s. All seven decoder methods
read actual scanner responses; scalar JSON reaches them directly from PG::text,
and the real encrypted row contains the supported asyncpg UUID subtype. Decoded
envelope AEAD authenticates; original-request history, nested projection and
capture/project/finish replay pass. New scanner DDL/role/facts roll back, all98
prior fingerprints/31catalogue groups match; DEV/TEST0028 exact and shared/scratch
inventory restored. All117 old sources and two new sources unchanged. Ruff PASS.

Product codec SHA256 `b5b4e2271b45b72a6dade3deee52f12c2b77f48cf9c04cced1e9dd5bb26a3ad3`;
actual report `bdb5417cba1307502c65f21375148ab10deba40cfdc2513f724a6fb79ab0f7c2`;
diagnostic `b26277c83c70ebedd56f88f1f6988a5d67b9d4d6b6c9757c0e19a548f83fa09f`.
The unchanged types source's LF-normalized unit guard matches its Git bytes/AST.
First codec draft and prelaunch corrections remain retained; a source-builder
assertion stopped before any new test file or DB operation. Actual profile ran
once. No per-RPC committed adapter, COMMIT-ACK loss, races, restore31, AV readiness
or ready/download authority is qualified. Full1996 was not rerun.

## Independent scanner0031 actual capture

Subsequent source/data-only origin review found no mismatch in its stated local
comparisons and recorded narrower coverage for NOT NULL names, index validity,
effective privileges and shared setting contents. Review SHA256
`579117e6251e3309cfb9ecc890d602f5ef20862b99df42acb0541f32eaf1f3c6`.
The unapproved literal draft is generated from actual metadata only; no validator
or permanent-migration approval follows from this review.

The [independent collector record](media-scanner-catalogue-capture.md) adds277
scripted cases/0skip/1.49s and one real committed-prototype capture/0skip/11.43s.
The source copied into scripts is byte-identical to the actual-profile collector.
Real0031 RO/RR capture and schema-only pg_dump used the same exported snapshot;
the six shared metadata families have separate scope, not pg_dump proof.
Actual SAVEPOINT kept the witness; COMMIT/BEGIN retained backend/settings and
the same snapshot string but changed virtual-XID, and was rejected.

The24 protected tables/90functions/75triggers/39policies/398constraints/56indexes/
293columns are captured observations, not approved pins. All97 old nonrevision
data fingerprints survived installation; five new scanner tables stayed empty.
Exact marked-role cleanup preceded marked-clone teardown. DEV/TEST0028 retain
83tables/7433rows and83tables/60315rows with all catalogues/counts/hashes equal.
Shared pre/post inventory is equal:26roles/3memberships/0settings/901dependencies/
0parameterACLs/7databases. All115 prior sources unchanged; full1996 not rerun.

Capture SHA256 `329da06a0a6fc2c0031f308d45eac38d8a103f6b3b41a74131329093b99ac0af`,
schema dump SHA256 `49d0b7d8408f287c8cc9cfc99b8aa1b2338eb0b491129ebc304e972699f0b523`.
Four lifecycle source drafts and independent reviews are retained privately;
only the corrected fourth draft executed against PostgreSQL. Ruff passed.
No literal pins, permanent migration, adapter/startup, ACK/races, encrypted0031
restore or AV/ready/download authority is approved by these results.

## Official scanner update and resulting databases,24October +07:00

A later separate foreground-clamd component profile refused prelaunch on RAM:
6377914368available versus6442450944required,1.109s,0total/0active children.
Root rechecked117sources/34runtime files/frozen readonly snapshot. The empty
Job was closed, all guarded inputs preserved and cleanup errors empty. VERSION,
EICAR and INSTREAM did not run; no retry, relaxed limit, updater or app flag change.
Report SHA256 `a3c71522026535da76535175d588ce0df1678efeb89d842574ef683c48e0efbd`;
root review SHA256 `a925c148aa4418073f6ecfe467e03377776da93abe619b58bc5a94e62e3ef89d`.
The scanner readiness/AV gate remains false.

The [prerequisite record](media-scanner-prerequisites.md) now includes the third
actual FreshClam run:44.110s/native exit0, main.cvd63 and daily.cld28162 tested by
the updater. All115 qualified sources,75 static evidence files and198 package
files were rechecked under a new root review; resource and cooldown limits were
unchanged. Start free RAM6554546176bytes, observed minimum5791387648bytes, native
peak job commit690466816bytes; CPU7.671875user/1.890625kernel seconds. Two total
processes ended with0active, direct handle reaped and no cleanup errors.

Five bounded Sigtool jobs with FIPS limits passed: metadata for main/daily/
bytecode, detached signatures for main and bytecode. All ended job0 with no
cleanup errors. DailyCLD has no direct detached-signature claim; its origin is
the previously verified signed dailyCVD and the reviewed native official updater
transition. Daily build2026-10-23T06:24:08Z was within48hours. Metadata/signature
probe report SHA256 `aaf243f8584a2342d2f3f148d4e27cc5e5654935c49c425e7a3503f398104792`;
updater process report `1ff66bd254945faa321af907042e05c576c51684d45b99c2a71543ff96e722b4`.
Both are ignored under the original owned bootstrap directory, alongside the
new review, controller, logs and five native probe reports. Application/source
and resulting database bytes were unchanged by verification. No daemon, scan,
loaded-engine identity, INSTREAM or M1 readiness was qualified; AV remains closed.
The prior two native attempts and23October no-launch resource refusal remain
unchanged historical evidence. No database/application test ran during this update.

## Scanner packaged preflight and rollback SQL prototype

The [scope and evidence](media-scanner-sql-preflight.md) now cover a packaged
RW/RC0030 collector and fixed frozen validator, plus prospective0031 SQL. All17
pure validator functions/constants/class match the old checker except three
relative catalogue imports. Three independent literal catalogues and the two
Boolean-parser functions are preserved; the runtime import closure stays inside
apps/api. The existing exact-head0028/0029/0030 guards remain unchanged.

Final **125 pure /0 skipped /0.67s** and **4 actual PostgreSQL /0 skipped /29.15s**
passed. The real tests use only fresh owned marked0030 clones. The rollback
prototype installs five tables/31 functions/10 triggers and an uncommitted actual
head0031, exercises all seven narrow scanner RPCs with encrypted synthetic
uploads, and drains deferred checks.97 old nonrevision row fingerprints stay
unchanged during the transaction; after rollback all98 fingerprints and31 old
catalogue groups match, and the new scanner role/DDL disappear. Two genuine raw
COMMIT/BEGIN/relock callbacks preserve the Python RootTransaction but change the
PG xid8; the collector rejects both validator-success and validator-failure
branches. A missing domain AccessExclusive lock is rejected separately.

The first unintegrated prototype failed at asyncpg's UUID subclass boundary;
the test now converts the driver UUID to the strict standard UUID. Subsequent
diagnostic attempts exposed the new request-digest helper's omitted TEXT return
type, which PostgreSQL otherwise coerced to JSONB (`22P02`). The corrected
unintegrated seventh attempt passed11.38s before the final packaged four tests.
These attempts, source bytes and sanitized logs are retained, not combined into
the final passed count. A later unit-only source guard change pins LF bytes for
the existing mixed-line-ending0029 catalogue; product policy/SQL and actual-PG
test sources were unchanged, and the final125 pure checks passed again.

DEV/TEST pre/post0028 catalogues, counts and all fingerprints match
(83/7433 and83/60315); owned scratch inventory is restored on every attempt.
No retained qualified source database was mutated. No native decoder/AV or external network,
committed0031 migration, SQL worker adapter, startup, ACK/concurrency fault,
independent31 catalogue approval or encrypted31 restore is qualified here.
The full1996 backend suite was not rerun; media remains default-off.

## Scanner worker protocol and owned cancellation

`media_scan_worker.py` now coordinates a fixed account through an explicit
seven-method store protocol. Claim ACK precedes envelope read; each store method
must close its SQL scope before returning. Real AEAD/inspection follows; an
immutable pending observation is retained before capture. Unknown claim ACK uses
the same request with lookup_only=true. Capture/project recovery does not rescan;
after the original proof deadline an absent capture allows only the physically
settled owner's no-verdict finish. Admission remains held for unresolved context;
unknown task/connection settlement permanently poisons the process admission.
Copy/pickle of the worker is forbidden to prevent duplicate permit ownership.

**28 isolated pure checks / 0 skipped / 0.66s** and final
**270 combined pure checks / 0 skipped / 1.30s** passed with scripted store phases,
real AEAD and a patched nonnative inspector. The combined count includes the
earlier242 component checks. Recovery covers lost ACKs, original deadlines,
projection failure, repeated cancellation and retained unsettled tasks. A late
exception consumer prevents private adapter errors from reaching asyncio's
unretrieved-task logger; a GC/loop-handler regression confirms this without
releasing poison, the owned task or its permit.

The first combined attempt failed one test's assumption that an asyncio timeout
already passed its monotonic deadline. Windows Proactor timers may fire early;
the final test explicitly waits for that original deadline before asserting the
post-deadline branch. Product deadline/worker code was unchanged. The failed
report/log and original test are retained; the final270 passed under the new
test hash.

**2 actual Windows checks / 0 skipped / 0.52s** passed through the real worker:
one real structural TXT inspection captured/projected closed-AV metadata; one
controlled owned Python sleep probe was cancelled and physically settled before
no-verdict finish. The latter is process-cancellation evidence, not a decoder
verdict. Both used scripted storage, real encryption and real retained Windows
Jobs; each recorded2total/0active processes and a reaped direct handle. No database,
environment credentials, AV daemon or network was used. This is not PostgreSQL
authority, durable SQL integration, operational recovery or antivirus readiness.

Whole-repository Ruff and diff checks passed. Of the previous100 pinned files,
99 code/tests are unchanged; the sole approved overlay is contract v2→v3's
NOWAIT domain-lock correction. Existing exact28/29/30 SQL/checkers remain intact.
Ignored evidence: `work/media-scan-worker-pure-first.json`,
`work/media-scan-worker-components-first.json` (failed),
`work/media-scan-worker-components-second.json` and
`work/media-scan-worker-actual-first.json`. SQL/models/preflight drafts for0031
remain unintegrated; full1996 backend was not rerun and A–F remains active.

## Scanner metadata and AEAD inspection components

The new jobs components implement immutable private request/claim/envelope/result
shapes, closed versioned canonical requests, conservative prepaid accounting,
and exact AEAD→existing owned structural inspection. They perform no SQL,
environment/key loading, AV connection, ready/download transition or provider
send. A caller still owns claim COMMIT, a closed SQL scope, the original deadline
and durable result capture. These components are not the durable scanner worker.

Root isolated qualification passed **242 pure checks / 0 skipped / 0.61s**:
165 types,50 prepaid budget,27 bridge. The budget invariant covers3328 combinations
of old-cell subsets and scanner materialization prefixes. Tampered ciphertext,
wrappers/nonces and foreign AAD never reach inspection; stale deadlines, bad
decoder bindings/attestations, cancellation, late results and containment failure
cannot produce a successful observation. Automatic private-context serialization
and AV-clean assertions are rejected.

**Four actual Windows scenarios / 0 skipped / 1.31s** used synthetic claims,
real AEAD and the real retained inspector: valid UTF-8, rejected bidi text, valid
PNG and rejected PNG CRC. Every owned Job ended with0active processes and its
direct handle reaped. Each Job recorded2total processes, including the Windows
venv launcher/interpreter. Results retain only structural facts and AVnot_run;
neither a ClamAV daemon nor an AV scan ran. Whole-repository Ruff and diff checks
passed. The prior92 qualified source files are unchanged; full1996 was not rerun.

The first actual attempt failed a test-only assumption of exactly one native
process after proving cleanup0. Its report/log and original test bytes remain
preserved. The final test accepts the existing bounded Job process cohort and
records each actual cleanup. No product code or native containment limit changed.

Ignored reports: `work/media-scan-components-pure-first.json`,
`work/media-scan-components-actual-first.json` (failed),
`work/media-scan-components-actual-second.json` (passed). The new0031 contract is
a specification: SQL/models drafts remain unintegrated pending review,
actual PostgreSQL authority/startup/catalogue/source/restore and recovery checks.

## Scanner prerequisite review, 23 October

One further official FreshClam run was reviewed after its 15 October native
cooldown expired. Before launch, root verified the current 92-source receipt,
72 prior evidence/configuration files, and all 198 extracted package files
(939657665 bytes) against the pinned signed archive. The controller refused
startup at 5586698240 available physical bytes, below its unchanged 6 GiB gate.
No native child, network operation, update or scan ran; the job ended with zero
processes and no cleanup errors. The new attempt reservation remains absent.
Package, previous evidence, updater state and databases are unchanged. This is
neither an update success nor an antivirus qualification; AV stays closed.

Ignored evidence under the original owned scanner bootstrap directory:

- `freshclam-root-review-20261023-first.json`:
  `caf5ec380e7332c308acf619c29e8d24fa018d28871e0d0ac762b4f781a4dbfd`.
- `run_freshclam_root_reviewed_20261023.py`:
  `4b98a092713ce465cadb303cffe90f7f85553b423aabdd62bd39e0c5a6c101b2`.
- `freshclam-root-reviewed-20261023.process.json`:
  `64cd046109b8143755d2de07d13c3db2ae1b57e162737a71fb59018c1dc40964`.

## Inbox storage authority0028: local qualification

[Implemented boundary](inbox-storage-authority.md): existing policy1 wire meter,
sealed prepare/charge entry points, protected source-derived shadow, exact fresh
paid receipts and bounded first-terminal cleanup. All four future media byte
fields remain hard zero. No upload/blob/scanner/download vertical is implied.

| Проверка | Evidence | Результат и граница |
|---|---|---|
| Full backend | `work/storage-python-full-first.log` | **1996 passed,0 skipped,7 warnings,1668.45s (27:48)**. Includes final0028 tests/callers and base media components; optional native `tests_media` is separate. The24-file freeze stayed byte-identical; manifest SHA256 `8382efc90bb8ca5116df255b91da11134d5b73fa9af8560eb7a86658e0b768c9`, log SHA256 `6608ef957fc011fa09f6b7ba8ff087a8113bf3f06fc477adcf834b3a674041dd` |
| Scratch migration | `work/storage-migration-fifth.log` | **2 passed,9.71s**. Nonempty0027 source preservation, malformed metadata/counters rejected atomically, over-cap/suspended upgrade, role/codecs and two physical-purge passes while billing locked |
| Additional scratch guards | `work/storage-guards-scratch-first.log` | **7 passed,9 deselected,27.02s**. Creator defaults, role/column grants, receipt/version binding and same-top-xid admission; these are overlapping focused results |
| Head profile and repaired race barrier | `work/storage-head-focused-first.log`; `work/storage-cap-race-second.log` | First **102passed/1failed,90.26s**: second waiter may be soft-blocked by an earlier waiter, not directly by the original lock holder. Test now observes the bounded owned blocking chain; **1passed,5.00s**, then included in full1996. Application SQL unchanged by this repair |
| Checker and legacy fixtures | `work/storage-backup-focused-second.log`; `work/storage-fixture-compatibility-first.log` | **21passed,5.94s** and **9passed,41.67s** separately. Exact function body bytes (including comment newlines), interfaces/namespaces, trigger/FK/ACL/default privileges, missing-both-meters audit and legitimate legacy time fixtures. Included in full1996 |
| TEST upgrade preservation | `work/storage-test-upgrade.json` | Encrypted0027 checkpoint `c1f7f0cd697f4a29a95bd30ba5118dc3`: **79prior tables/53344rows** preserved; only revision hash changes. Old payment/financial/realtime catalogs exact; collaboration changes limited to reviewed13constraint triggers/3indexes/10owner policies and meter grant cutover |
| DEV upgrade preservation | `work/storage-development-upgrade.json` | Encrypted checkpoint `1460c29cb13145b0a8cad82b0b7b5053`: **79prior tables/7381rows** preserved with the same catalog checks. New shadow30rows reconstructs existing occupancy; other proofs initially empty. Initial `storage_catalog_validation_pending` records capture-time state; actual validation subsequently passed during seed/restore |
| Nonempty new authority evidence | `work/storage-development-restore-evidence.json` | One new explicitly marked synthetic SQL-only simulator tenant creates/archives a label in distinct top-level transactions. Prior **83tables/7411rows** unchanged; added22rows. New birth1/charged receipts2/bound terminal1, shadow now31rows. Archive while only this new tenant is suspended with cap0; no media bytes or HTTP/MFA readiness claim |
| Encrypted restore0028 | `work/storage-backup-restore-first.log`; `work/media-pre0029-last-backup-restore-report.json` | Backup **`5f7ed61c33924cd78196e682335f1ced`**, **83tables/7433rows/70FORCE RLS**. Snapshot/all row hashes, migration replay, retained function ownership, exact definitions/ACLs/roles, source/cache/shadow/canonical receipts, paid first-terminal bindings, runtime direct-meter/unpaired-charge denials and two-pass unchanged physical purge verified. All old private/financial/realtime checks pass. Source hashes unchanged; marked clone removed. Saved historical report; current general report points to the later4528a323… checkpoint below |
| Static/schema/review | `work/storage-ruff-final.log`; `work/storage-schema-drift-check.log`; `work/storage-final-independent-review.md` | Ruff PASS; **No new upgrade operations detected**. Independent read-only source review found no concrete defect; review is separate from root runtime evidence |
| Owned process smoke0028 | `work/storage-owned-process-smoke-first.log`; `work/load/3f8c2ba089c54e289bc878d190c783e9.json` | Clean **163f977/schema0028**,2API+2jobs, **30/30 PASS**,4logical accounts,15requests/API,10accepted/s.0errors/loss/duplicates/HMAC failures,30unique signed webhook events; quota/period30committed/0reserved. API p95/p99 **269.944/300.501ms**, webhook conservative upper-bound p95/p99 **176.101/241.501ms**, drain0.514s. Queue peaks5send/1webhook, oldest0.558527s. Four owned direct PIDs10060/19500/2520/4664 reaped and independently absent; listeners54379/54380 absent. Cleanup exit1 means forced termination, not production graceful-drain proof |
| Exact post-smoke preservation0028 | `work/storage-post-smoke-preservation.json` | After exact fixture cleanup all **83table counts/7433rows/all row hashes** equal encrypted artifact5f7ed61c…; payment/financial/collaboration/realtime/storage protection catalogs exact, independent source meters verified and restore clone absent. This small smoke does not close the three historical failed1000-account targets or soak/production gates |

Failed attempts remain recorded. Scratch attempts1–4 failed on missing synthetic
mention authority, composite coercion42846 (attempts2/3), then PL/pgSQL CASE42601;
the source/seed were repaired before the successful scratch and TEST migration.
The first DEV invocation on18Oct failed at pre-snapshot connection because the
owned PostgreSQL cluster was stopped; after starting that existing cluster,
the second invocation passed. No migration was attempted by the failed first call.
Historical0027 restore/report is preserved as
`work/storage-preupgrade-backup-restore-report.json`; it is not replaced by a
new claim. Production/offsite recovery, capacity targets and full A–F remain open.

## M1 standalone raw upload intake

The [component and integration contract](media-upload-body.md) implement bounded
raw ASGI intake only. Local default-off application wiring and isolated0029 SQL
qualification are recorded separately below. Scanner proof, download and real
server/TCP qualification remain required; subsequent authenticated ASGI/PG
coverage is recorded below. No SQL/network/native operation is
performed by its tests.

| Проверка | Evidence | Результат и граница |
|---|---|---|
| Final raw intake component | `uv run --frozen --no-sync ... python -m pytest tests/test_media_upload_body.py -q`; `work/media-upload-body-focused-first.log` | **125passed,0skipped,0.58s**. Header/framing-before-receive, exact1..2MiB/EOF/hash, short/extra/disconnect/malformed/flood, strict deadlines/errors, global user/session and workspace/process budgets, one task/use, retained post-read permit, cancellation-resistant receive quarantine and both deterministic early-timer causes |
| Initial ignored draft | `work/media-upload-body-draft-first.log` | **121passed/1failed,0.68s**. Windows wait fired before monotonic deadline, returning idle instead of total timeout. Fixed by selecting limiting budget before wait, without retry/busy spin; both causes now have deterministic regressions |
| Source review and integrity | `work/media-upload-body-source-freeze.json`; `work/media-upload-body-ruff.log` | Ruff PASS, independent source review CLEAR after global user/session counter and monotonic integration formula repairs. Code SHA256 `040c33b10e14a4d62c54f1057ab7aa1185e17f98a142f4b641f6c3f69a561531`; tests `f800cbc76b6a18315ff9d5878155633347e8edcda0f4473bf3291e0f8b3b29da`; freeze `37243ae11951111b6e9674a2e1fb60eaa65671e614633e757e4b6b6460a3681e` |

This125profile is separate from the preceding full1996. The helper slices its
own copy/hash work into64KiB pieces; ASGI supplies already allocated frames.
Server/proxy framing, pre-auth transport allocation, actual HTTP backpressure/
abort/shutdown, cross-process durable limits and combined128MiB/RSS require
future integration evidence. Logical process permits are not authorization,
durable storage reservations or a hard memory sandbox.

## M1 standalone encrypted blobs, tickets and key configuration

[Encryption contract](media-encryption.md) is a pure bounded component. Later
local default-off settings/routes wiring is qualified separately below; worker
credentials and scanner remain open. The
candidate0029 migration and API orchestration have separate qualification gates;
DEV/TEST remain0028. No full backend rerun is implied by these focused profiles.

| Проверка | Evidence | Результат и граница |
|---|---|---|
| Blob envelope | `work/media-blob-crypto-focused-second.log` | **197passed,0.44s**. Real AESGCM independent binary AAD/golden/decrypt oracle, scope/envelope tampering, valid-AEAD wrong-digest rejection,2MiB bounds, rewrap/retirement and complete-old-envelope semantics; no implicit I/O |
| Purpose-bound upload tickets | `work/media-upload-tickets-focused-first.log` | **172passed,0.44s**. Independent HKDF/AAD/wire oracle, exact21 canonical fields, fresh AEAD nonce on stable registered-ticket replay, bounded token/payload, expiry/schema/key retirement and privacy |
| Explicit media key configuration | `work/media-upload-configuration-focused-first.log` | **92passed,0.24s**. Early2048char/UTF8byte bounds, duplicate/object schema, canonical padded base64url32-byte keys, maximum8 immutable keys and fixed private errors |
| Static/source integrity | `work/media-pure-components-ruff-second.log`; `work/media-crypto-components-qualified.json` | Ruff PASS; all6 qualified crypto/ticket/config source/test hashes recorded. Manifest SHA256 `a1ade3afe23bba74d4140c846b8b2393a3b175252322ffb77e053d891ebf119b`; prior committed baseline `e3b687d`. Separate source reviews found no retained defect in these pure components |

First blob profile: **195passed,4 setup/teardown errors,2.20s** for two oversized
automatic parameter IDs exceeding Windows'32767-character environment-value
limit (`work/media-blob-crypto-focused-first.log`). Root shortened only those IDs;
the blob implementation did not change. The first broader selected Ruff run
found one unused `func` import in the unintegrated API draft; removing it produced
the second PASS. Failed logs are retained. These results do not prove stored
blob recovery, current cookie authority, process recovery, rotation operations or
native scan/download readiness. Old complete envelopes remain decryptable while
their key is retained; durable CAS/version policy must prevent rollback.

## M1 local opt-in API and isolated0029 rehearsal

[API candidate](media-upload-api.md) is wired only through explicit local
`MEDIA_UPLOADS_ENABLED=1`, disabled by default and not enabled in own environment.
The middleware callback and routes are registered together. PostgreSQL0029
is installed only in the exact-marked disposable root rehearsal clone; DEV and
TEST stay0028. No scanner/download/physical process-recovery readiness is implied.

| Проверка | Evidence | Результат и граница |
|---|---|---|
| Final API seam profile | `work/media-upload-orchestration-second.log` | **119passed,2.21s**, following initial110PASS/1.95s. Mock SQL/authority with real intake/AEAD/cancellation, bounded cleanup and encrypted cursors; final claim/commit original monotonic deadline, fresh server-clock projection and lost-ACK replay. No real PG/HTTP authority assertion |
| Raw middleware component | `work/media-raw-middleware-second.log`; `work/media-raw-middleware-ruff-first.log` | **24passed,1.32s**, Ruff PASS. Trusted callable/identityTrue exception, exact raw route before first receive, real65537-byte intake, default/alias413 and JSON coalescing. Initial23PASS/1FAIL was missing octet-stream header in test fixture, repaired without implementation change |
| Source review/static | `work/media-0029-api-static-second.log`; `work/media-0029-static-third.log`; `work/media-0029-static-ruff-third.log` | Ruff/AST/PG model DDL compilation/zero accidental SQLAlchemy binds PASS; independent source review CLEAR on final SQL48b45d3e… and APIb2d768… after root-discovered trigger/purge and reviewer-discovered deadline repairs |
| Restored baseline | `work/media-0029-baseline-qualified.json`; `work/media-0029-rehearsal-reset-first.json`; `work/media-0029-rehearsal-reset-second.json` | Encrypted0028 artifact5f7ed61c… restored retaining owners,83tables/7433rows/all original hashes. Initial raw CHECK text comparison failed due equivalent pg_restore grouping; existing CHECK-tree comparator verified all old catalogues. Both later resets targeted only the exact root-created marker, with no clients before DROP; restored baseline hashes and old storage boundary matched |
| Final0029 migration rehearsal | `work/media-0029-rehearsal-upgrade-third.json`; `work/media-0029-source-freeze-third.json` | **1.813s**.83prior tables/7433rows/counts/all hashes unchanged except revision; all12old function definitions/interfaces exact.12new empty admin-owned FORCE RLS tables,31new functions,11runtime/2maintenance entrypoints; no direct caller table/column rights or PUBLIC function execute. Owner total43functions; owner and maintenance remain NOLOGIN |
| Final SQL/encrypted-byte vertical | `work/media-0029-vertical-fourth.json` | **44checks,2.00s**. Real restricted-role intent/replay/claim/encrypted commit, decrypt stored BYTEA, suspended-over-cap conversion, one job, exact metadata budget, foreign scope/stale generation/direct ciphertext denial, timezone invariance, delete retaining charge and exact first purge/repeat response/state/hash invariance. All prior rows unchanged; SQL-only synthetic fixture |
| Global strict held control | `work/media-0029-leases-first.json` | **29checks,17.157s**. Actual15s lease-clock passage across two owned tenants sharing one user/session: global2 held, third denied before/after expiry, delete retains hold, exact historical release after revoke, stale generation cannot release later hold, regained current uploader may delete but cannot reuse old ticket. All unrelated prior rows unchanged; no actual server receive or dead-process reaper proof |
| Local application wiring | `work/media-application-wiring-second.log` | **169passed,3.97s**:26wiring+119orchestration+24middleware. Default-off/private config/child key filtering, early configuration rejection, correct OpenAPI, startup guard/drain ordering; full ASGI2.3 denial with zero body receive and zero SQL. Initial160PASS/9FAIL was a33-byte test key; fixture alone corrected to32bytes. No actual authenticated HTTP/PG upload claim |
| Final fresh migration and runtime authority | `work/media-quarantine-pg-third.log`; `work/media-quarantine-pg-third-preservation.json` | **26passed,131.34s**, final migration d4abe8b9… and guard6656216d…:8storage+18runtime cases. Actual login positive, admin/plainSETROLE negative; rollback ACL/function/role/default/membership/revision grant/shape/RLS/old-UNLOGGED adversaries. DEV83tables/7433rows and TEST83tables/60315rows remain0028 with exact hashes/strict catalogs; all owned test clones removed. Log SHA256 d50c41d4cedd4480b022220424d8adc3bca5b3e5236f90924ce1605fd9e26acb |
| Restricted startup on retained clone | `work/media-0029-runtime-guard-sixth.json` | **0.844s**, real messenger_runtime login, old and new guards passed, all95row hashes unchanged. Narrow version-column SELECT only; all16protected relations ordinary permanent; exact revision shape/noRLS. Earlier failures exposed missing version privilege, asyncpg internal-char bytes, pg_database_owner schema grantor and planner-reordered privilege calls; repaired explicitly, failed logs retained |
| Independent literal review and initial positive checker | `work/media-0029-pins-root-review-second.json`; `work/media-0029-checker-first.json` | Root matched7literal groups to b720ea63… origin and8legacy trigger bodies/interfaces to actual PostgreSQL, then explicitly approved pins. Checker0b0050cb… passed **1.047s**: exact16tables/43functions/60triggers/31policies/240constraints/33indexes/184columns;7source objects independently reconstructed plus separate old Inbox audit; all95hashes unchanged. Subsequent negative/binding changes require their own proof; restore remains pending |
| Nonempty encrypted restore fixture | `work/media-0029-encrypted-restore-seed.json` | **1.453s**,95tables/7588rows, all12new tables nonempty; one actual80-byte synthetic TXT AESGCM object stored/decrypted with a fresh dedicated media key, only ignored encrypted test escrow retained. Prior rows unchanged. Pending quarantine job is not scan/ready evidence; this seed is not backup/restore proof |
| Final checker/bindings and strict dispatch | `work/media-0029-checker-second.json`; `work/media-quarantine-pg-fourth.log`; `work/media-quarantine-pg-fourth-preservation.json` | Checkerb7fa1f2f… passed **1.110s** on7objects including old canonical/paidreceipt/first-cleanup binding queries. Separate **40passed,18.95s**:2owned PG cases with38catalog-copy/22safe-source-copy defects,7mock snapshot/error cases and31pure exact0028/0029 routing cases. Real paid Inbox receipt and both nonzero payload reserved/retained audited. Copies/mock evidence do not prove actual forged SQL-row rejection. DEV/TEST and frozen sources exact; clones removed. Log SHA256 f9483642b4626acc9f897d78a1a4e98124db63e65e00edcd642855e4f1f566a7 |
| Exact saved-revision replay and fresh0028 checkpoint | `work/media-migrate-cli-first.log`; `work/media-0029-preupgrade-checkpoint-first.json` | **17passed,0.78s** CLI validation/forwarding, then full encrypted0028 restore **11.937s**, backupc4a34ac48eb34521a32ed26bf142627c,83tables/7433rows/70FORCE RLS/all old strict restore probes. Explicit replay0028 preserves that backup even with source head0029. DEV/TEST unchanged; clone removed. Committed48f5ca7 |
| Saved nonempty encrypted0029 roundtrip | `work/media-0029-encrypted-roundtrip-third.json` | Backup **28885bec592b49d99e21aba3eac1c490**, **13.578s**,95tables/7588rows, all12new tables nonempty. Restored saved encrypted artifact, exact new storage+old payment/financial/collaboration/realtime catalogs, independent Inbox/media/binding audits; actual80-byte sample decrypt with reloaded encrypted test escrow;2old purged blobs stay purged. Exact0029 no-op replay, actual runtime16direct-table denials, full independent commit-snapshot equality before/after rollback delete/purge, exact80-byte release and repeat no-op. All95rows/catalogs restored after rollback, marked clone removed; source0029+DEV/TEST0028 unchanged. Full legacy rollback restore probes explicitly NOT covered |
| Raw driver UUID boundary and authority adaptation | `work/media-uuid-driver-first.json`; `work/media-application-wiring-uuid-third.log` | Actual SQLAlchemy metadata selects return asyncpg.pgproto.pgproto.UUID (isinstanceUUID=True, exacttypeUUID=False). This explains the first roundtrip helper failure before pg_dump; root normalized helper IDs to standard UUID without changing crypto. Second roundtrip13.766s passed; third adds full frozen JSON replay oracle. MediaActor now normalizes6already-validated UUID fields by integer identity; strict tickets/crypto unchanged. **233passed,4.10s** combines64stdlib/native/custom UUID, invalid-input/frozen/privacy/strict-consumer checks with169API/wiring/raw seam checks. Subsequent authenticated ASGI/PG proof is recorded below |
| Final backup routing/boundaries | `work/media-backup-dispatch-second.log` | **119passed,1.18s**:22new0029 restore-boundary cases,49backup dispatch cases,31strict schema dispatch cases and17CLI cases. Exact saved revision required before callbacks; nonempty realtime catalog validated unconditionally. No unsupported-head fallback; read-only source audits are outside rolled-back legacy mutation probes |
| Final encrypted0028 regression | `work/media-0029-preupgrade-checkpoint-third.json` | Backup **4528a323d7a842c195d2bfaf009bb305**, **14.125s**,83tables/7433rows/70FORCE RLS. Final backup source e50342d6… and helper3acac861… preserve all old strict catalogs/payment/financial/Inbox/realtime/storage/paid-cleanup/purge-once/repeat probes and exact0028 replay. DEV/TEST hashes/catalogs unchanged; marked target removed |
| Full encrypted0029 restore | `work/media-0029-full-restore-second.json`; `work/media-0029-full-restore-second.log` | Backup **44633985f4874a1a938f290eaeb74781**, **20.579s**,95tables/7588rows/all12new tables nonempty. All five official payment/financial/collaboration/storage/realtime restore callbacks plus a paid-note/purge scenario on the tenant retaining80media bytes. Saved ciphertext actually decrypted;2purged blobs stay NULL; exact replay/runtime16table denials/independent source audits/first physical purge/repeat/rollback preservation pass. Exact source catalogs and approved CHECK-normalized restored catalogs; source0029+DEV/TEST0028 unchanged, marked target removed. Initial23514 was root helper double-encoding legacy JSON text; only its custom JSON codec was reset before callbacks. Failure retained; no scanner/server-process readiness claim |
| Genuine authenticated ASGI/PG upload | `work/media-quarantine-pg-fifth.log`; `work/media-quarantine-pg-fifth-preservation.json` | **3passed,18.81s**: actual register/email verification/login/MFA cookie+CSRF rotation and app lifespan/restricted guards on owned0029 clones. >64KiB raw upload/real AESGCM/decrypt, lost reserve+commit ACK/replay without receive, safe scoped metadata/list/delete, exact audit identity, raw cookie/CSRF/origin/revoke denials before receive, atomic cap rejection and admitted over-cap conversion. HTTPX/full ASGI2.3; no uvicorn/TCP claim |
| Concurrent media read regression and repair | `work/media-quarantine-pg-sixth.log`; `work/media-quarantine-pg-seventh.log`; `work/media-quarantine-pg-seventh-preservation.json` | Old implementation: **2failed/14.46s**, actual concurrent metadata/list SHARE-to-write upgrade deadlock yielded503. Parent write mutex is now taken before IAM for these read RPCs; permission remains inbox:read, frozen SQL unchanged. Real request/PID overlap or pg_blocking_pids witness, both200/same scoped metadata/all94application-table hashes unchanged; exact0029 checked at startup. Final **5passed,28.63s** includes the3HTTP cases; log SHA256 f5d852cdc234afa2c3270026c77d1ae80817f17b0e5b7751a147183351d9fef4. DEV83/7433 and TEST83/60315 strict0028 preserved; all clones removed |
| Final parent-lock seam checks | `work/media-application-parent-write-first.log` | **239passed,4.56s**:64UUID+26wiring+119orchestration+24raw+6new strict parent_write input cases. Independent source review CLEAR and selected Ruff PASS. Focused counts overlap earlier runs and do not extend full1996 |
| Genuine Uvicorn/h11/TCP upload and bodyless decisions | `work/media-tcp-pg-first.log`; `work/media-tcp-pg-first-preservation.json` | **2passed,0skipped,17.78s**. Exact owned inherited loopback listeners, direct hidden Windows Python children, real main.app/lifespan/restricted guards, fresh fixture-only keys and genuine network registration/verification/cookie/MFA. Positive100→>64KiB→202/decrypt calibrates headers-only committed202 replay and401/403/404 decisions without100/body. All94application-table hashes/accounting stable on replay/denial; exact0029 checked at startup. Both normal stop markers require serve return, all three Uvicorn lifespan failure flagsFalse, healthy drain and control-thread completion; exact child wait/reap and closed parent handles. DEV83/7433+TEST83/60315 strict0028 exact; all clones removed. Log SHA256 70778022428c01fe9343f6b6617be246d829c5a2728e3b278498a173dd69dd51. No disconnect/in-flight shutdown/RSS/reaper claim |
| Same-transaction corruption-audit preflight | `work/media-readonly-transition-first.json` | A new marked empty database exercised persistent UPDATE→sameRR transaction READ ONLY, own changed row visible, then rollback restored original. Target removed; DEV/TEST strict0028 unchanged. This qualifies the mechanism, not the checker |
| Actual SQL source/aggregate/receipt corruption | `work/media-sql-adversaries-pg-first.log`; `work/media-sql-adversaries-pg-first-preservation.json` | **2passed,0skipped,17.77s**,16SQLsubcases:11media source/allocation/measurement/matching tenant/account meters/missing-both/global-held consistency and5old Inbox canonical/paidcharge/first-terminal/missing-both cases. Fixed actual DML rowcount1 under LOCALreplica; origin restored before sameRR→RO; only exact public StorageValidationError counts. DML/trigger/FK errors cannot qualify. Each finally rollback restores all95counts/hashes/revision and5catalog hashes, then both public source audits pass. DEV/TEST strict0028 unchanged; clones removed. Log SHA256 cae2421b6fd044a0ae138651050941be36e68ade87048a3dcbb41acc1e6b4da8. Three-held forged case proves source3-vs-cache2 consistency, not isolated physical cap/reaper behavior. Checker/runtime/SQL unchanged |
| Actual TCP EOF, exact release and original-ticket retry | `work/media-disconnect-pg-first.log`; `work/media-disconnect-pg-first-preservation.json` | **1passed,0skipped,10.40s**, source536d51e6…. Actual100, then open zero-body socket and exact generation1 held lease/scope/global+source counters1 witness. Only that socket closes; same lease/gen/deadline idle and all counters0 observed before DB deadline, original D reservation intact/no blob/job. Same original ticket commits generation2/newlease/oneblob+job and decrypts. Three fresh RORR public old/media source audits and explicit95table/revision hashes; failed-attempt changes confined to3history/meter tables plus source invariants, not a field-only claim. DEV83/7433+TEST83/60315 strict0028 exact; clone removed/normal child reaped. Log SHA256 5e2f69c912782d6a020f20e7971ce59a97a9d9cc7f79b1939fb03b9c4312adcd |
| Actual raw TCP framing boundaries | `work/media-framing-pg-first.log`; `work/media-framing-pg-first-preservation.json` | **3passed,0skipped,25.42s**, source81f64b77…,12variants:6API422/413,4h11parser400,2identical repeated/comma CL committed202 replays. Actual original header bytes written/drained; separate response-parser priming bytes discarded. Complete EOM/no100/zero sent body, all95table+revision fingerprints/accounting/noheld state unchanged after each negative/replay. Positive100/>64KiB/decrypt calibrates normalization case. Parser plaintext distinct from API safeJSON; matching CL is normalized before ASGI. No zero-auth-SQL-read/proxy-smuggling claim. DEV/TEST strict0028 exact; clones removed/normal children reaped. Log SHA256 4d4bc6c857ec8874d48e6d8f7b857d754ffa6efd3672ac10bb76d862cb940fc3 |
| Normal host stop with held idle upload | `work/media-shutdown-idle-pg-first.log`; `work/media-shutdown-idle-pg-first-preservation.json` | **1passed,0skipped,13.48s**, source992961e4…. Genuine100, zero body and open client TCP socket through exactheld1 witness, manual separate-stdin host stop, full application408/upload_receive_timeout/EOM/serverEOF. After child reap samelease/gen/deadline idle/allreceive0 before stored deadline; reservationD/metadata65536 intact/no blob+job. Fresh RORR public old/media audits and95table/revision hashes, three-table history whitelist. DEV83/7433+TEST83/60315 strict0028 exact; clone removed. Idle2s precedes UVgrace3s: no forced-cancel/no-task.cancel claim. Initial controller could not connect to stopped ownPG, before pytest/clone creation; existing work/pgdata restarted without init/migrate. Log SHA256 4e2900e5396c686395a0cfda3dc0005c78d87eef3be8e75492095e09e5dd119d |

The following lifecycle qualification supersedes the old API lifecycle source
without changing sealed SQL, intake, tickets or encryption. Historical profiles
above retain their original freezes and counts.

| Проверка | Evidence | Результат и граница |
|---|---|---|
| Actual grace cancellation, original product | `work/media-cancel-pg-first.log`; `work/media-cancel-pg-first-preservation.json`; safe observer JSON | **1failed,1teardown error,13.79s**. Native grace waiter cancelled once, outer net cancelling delta1/inner owner distinct. After base shutdown outer/inner pending0 but active/permit/cleanup1 and healthTrue; exact durable lease still held after child reap. No OS fallback or manual release repairs the evidence. DEV/TEST strict0028 unchanged, scratch clone removed. Log SHA256 c5c6dcc664545baf47f92cb7e1fdec4e32ebe5ffb884006c925f1d14aefd9fbc |
| Fixed actual grace cancellation | `work/media-cancel-fixed-pg-first.log`; `work/media-cancel-fixed-pg-first-preservation.json`; safe bounded observer JSON | **1passed,0skipped,13.55s** with identical test9007c5fa… and observer1fd830ea…. Correct partial prefix drip0.20s/gaps<=0.25s keeps real request alive beyond3s grace; native cancellation/net outer delta1 required separately from complete500/EOM/serverEOF. Immediate post-base-shutdown request/permit/receive/cleanup counters0, healthTrue/failures0; exact normal child reap before client close. Same durable lease/gen/deadline idle and all counters0 before original deadline, reserveD/metadata65536 intact/no blob/job. Public RORR audits/all95tables/revision/three-table whitelist; DEV83/7433+TEST83/60315 strict0028 exact; clone removed. Log SHA256 044194a8dd639798593ed01b25cb8d37b3cdfb039761fdd707bc57a8215407e7 |
| Lifecycle/component/seam regression | `work/media-shutdown-seams-first.log`; `work/media-shutdown-seams-first.json` | **842passed,0skipped,8.64s** on unchanged source freeze: raw intake/AEAD/tickets/config/UUID/orchestration/wiring/raw middleware/strict parent_write inputs plus17new lifecycle cases. Dynamic owner→late cleanup handoff shares one original2.1s budget; unique same-upload attempts, stopping after authority waits, exact lease release, cancellation-resistant receive/no extra cancel, service isolation, startup health and active-engine preservation. No local credentials loaded. Log SHA256 038dc4a6458b3e784865e2240bbc114d416270231ddcf76b97ba26b4fde0ef75 |
| Prior authenticated HTTP/TCP regression after lifecycle fix | `work/media-shutdown-regression-pg-first.log`; `work/media-shutdown-regression-pg-first-preservation.json` | **12passed,0skipped,90.77s**:5HTTPX/PG upload/concurrency,2originalTCP,1EOF/retry,3framing/12variants and1idle408 host stop. Exact same fixed main706532d8…/servicea02d606e…, original qualified child9255afb7… unchanged. Historical94-vs95 fingerprint scopes remain as documented. DEV83/7433+TEST83/60315 strict0028 data/catalogues unchanged; all marked clones removed, owned children normally reaped. Log SHA256 55e5ee1b215fa0c3d20da69f21729fe4d4ee421f019a4255b6265b7657a98b05 |

The fix tracks each content attempt before its first await and atomically hands
ownership to cleanup. Service-local stopping precedes shutdown awaits; fresh
owner/cleanup snapshots consume one2.1s drain budget. Unfinished owners protect
runtime/identity engines and fail lifespan instead of reporting success; empty
registries with historical SQL failure allow disposal but remain unhealthy.
Independent-resource1s disposal timeouts assume cooperative cancellation of the
current stack, not arbitrary cancellation-resistant injected disposers. Ruff and
independent source review CLEAR; no full backend rerun, dead-process repair,
partial-body client EOF, RSS, scanner/download or production claim.

## Proper partial-body TCP EOF: separate qualification

| Проверка | Evidence | Результат и граница |
|---|---|---|
| Transparent receive observer seams | `work/media-partial-observer-first.log`; `work/media-partial-observer-first-preservation.json` | **20passed,0skipped,1deselected,2.55s**. Exact original event/app-result/exception identity, nonmatching-scope passthrough, proper/wrong prefix, absent permit, final body, synchronous disconnect/cancel, cancellation after witness and inspection/witness/report I/O faults. Instrumentation cannot manufacture the required pending receive or replace the original outcome. Draft scheduling-inspection guard P2 corrected before execution; completed-task references released. No local credentials loaded. Log SHA256 a1afbdc6e0d3c2f43a08e227768b12cc0e87515f534900a028967d72bd51a8c3 |
| Actual partial-prefix EOF, exact release and retry | `work/media-partial-pg-first.log`; `work/media-partial-pg-first-preservation.json`; safe copied observer JSON | **1passed,0skipped,12.28s**. Real main.app/h11/cookie/MFA on owned0029 clone. After100,4096 proper bytes out of106496 are actually returned through ASGI, followed by a distinct pending physical intake task matching the sole permit.pending. Safe marker+exact held generation1 SQL witness required within1.25s before client close/no EOM. Same task/epoch then returns actual http.disconnect, done/uncancelled/cancelling0. Same lease/gen/deadline idle/counters0 before original deadline, reserveD/metadata65536 intact/no blob/job; original ticket commits generation2/newlease/one blob+job with actual decrypt. Parsed first-attempt reports unchanged on retry. Public RORR audits cover95tables/revision with three-table history whitelist. DEV83/7433+TEST83/60315 strict0028 exact; clone removed; normal lifespan/reap and independently absent PID24848. Log SHA256 0b181c751a3d17cdd66896018bd8259b7bb4c24d8df7d5afa31a0761a43b2cbe; safe observation SHA256 f3b316e95f169376f90d613c7e2677b33cbdb21812d81358c18ca34bcf545e4d |

Frozen new child4a2df58a…/test5206ead0… and additional Starlette requests8691b01a…
were independently source-reviewed CLEAR. All47prior qualified source hashes
remain unchanged; product706532d8…/a02d606e…, SQL and original child9255afb7… are
untouched. This is one proper-prefix EOF profile; it does not add to full1996
or qualify other transport faults, RSS, scanner/ready/download or production.
The [process ownership/recovery plan](media-process-recovery-plan.md) is a proposed
forward boundary only; no durable reaper capability is established by this test.

## Standalone Windows retained-handle foundation

`work/process-ownership-windows-first.json` and its log record **31passed,
0skipped,0.22s** on Windows11 build26300/Python3.12.14. Thirty native-API seam
cases cover exact handle duplication, noninheritance, native identity mismatch,
failed signal/exit/reap, timeout, close/busy serialization, original deadline,
fixed errors and confirmed-duplicate cleanup on interruption. One actual hidden
isolated base-Python child proves live timeout, duplicate close/recapture while
the original remains usable, actual kernel signal plus exact reap and exit259.
Closing/reaping only the owned child is mandatory; forced cleanup fails the test.

Adapter1ff05029… and tests88d9060a… were independently source-reviewed CLEAR.
Draft cleanup of unverified failed DuplicateHandle output was rejected before
execution; only confirmed-success duplicate ownership permits close. Known
duplicate cleanup handles later interruption; an ambiguous FFI-return window
does not provide a hard no-leak guarantee or permission to close an unknown
handle. The caller must exclusively control the original Popen lifetime.
Official contracts and the trust boundary are linked in the
[recovery plan](media-process-recovery-plan.md).

Log SHA256 `5212c4684900db896ea0066a6d11399b856dc4f4b63b5d433b1c9f397d467e8c`.
No local credentials or DB operations were used; the prior50source freeze stayed
unchanged. This private adapter is unwired and supplies only a typed local fact,
not durable registration, SQL death authorization, reaper/API recovery or a
Linux/supervisor-restart/host-boot proof. Docker is absent from PATH and the WSL
status command reports the subsystem is not installed; nothing was installed.
No full backend rerun or M1/full-goal completion is implied.

## Private API incarnation capability: separate qualification

The new `media_process_owner.py` and its35synthetic cases passed **35/0skipped,
0.55s**. Strict all-absent-or-canonical configuration, nil/coercion/oversize denial,
native UUID normalization, immutable private bytes, fixed repr and refused automatic
serialization are covered. Fixed verify/lock SQL seams require an existing caller
transaction; invalid result/SQL failure is sanitized, original timeout/cancellation
is preserved, and owner bindings cannot override the three prefix arguments.
The proposed domain SHARE→owner NO KEY UPDATE prelude must use the same session
before parent authority locks. No actual PostgreSQL RPC was called in this profile.

Root controller: `work/run_media_process_owner.py`; report/log:
`work/media-process-owner-first.json` / `.log`, log SHA256
`eaed3939a5657860745bdadb7a8c0a44bb9f620198b385dbe93dd1f1ccb7ebd6`.
All52 prior frozen sources plus the two new sources remained exact. No local
credentials, database operations, API wiring or supervisor activity; independent
source review and Ruff PASS. This separate result does not expand full1996 or
qualify registration, process death, SQL reaping, restore or restart recovery.

## Forward0030 SQL candidate: isolated qualification, not runtime recovery

Root executed unchanged `test_media_process_storage.py`: **9passed,0skipped,
50.77s**, `work/media-process-pg-fourth-preservation.json` / `.log`, log SHA256
`528d006a40212b80eb9d5d1415c9bb30b4cd6983d30ffed6179119861c4067bf`.
This covers43old body preservation, actual effective grants/denied calls and
private owner helpers, binding release/retry, global session2 across owners and
tenants, per-owner8/released capacity, dead-owner SQL discovery/exact reap,
reservation/deadline preservation, AEAD commit/immutable replay, old held and
checked-out runtime-backend cutover refusal, and nine actual REPEATABLE READ
mutator refusals with read-only controls. Supervisor is only admin SET ROLE to
the narrow NOLOGIN capability; there is no physical receiver or OS-death proof.

Separate `test_media_process_cutover_adversaries.py`: **5passed,0skipped,25.92s**,
`work/media-process-adversaries-pg-first-preservation.json` / `.log`, log SHA256
`9132154ca37d017869ec576776ef0029fba602c69559d1a2ca26c3006f1583c6`.
Committed old trigger WHEN(false), changed walker OUT bigint and runtime SELECT
on the old sealed meter each reject migration while retaining all95row hashes,
revision and the exact injected catalogue. Two privileged SET ROLE storage-owner
old claim/release simulations return success and expose the intermediate gap,
then exact23514/media_process_binding_integrity at SET CONSTRAINTS rolls back
all98table fingerprints. These are not actual queued-call races or runtime bypasses.

Failed profiles remain separate: first **1passed/1failed/7setup errors,40.68s**,
second **1passed/1failed/7setup errors,39.52s**, third **2passed/7setup errors,
42.46s**. First failure was the driver's bytes-valued internal char[] modes;
explicit `::text[]` preserves exact interface checking. Read-only retained/fresh
catalogue diagnosis found only two equivalent CHECK spellings among240constraints;
the migration accepts exactly the two complete reviewed catalogue digests,
with no general normalizer or per-row alternatives. The third failure was planner
evaluation of has_sequence_privilege on a table; CASE now guards the function call.
Logs/hashes and diagnostics are retained, never overwritten by successful runs.

All runs preserve DEV83tables/7433rows and TEST83tables/60315rows, their strict0028
catalogues and every row hash; all owned scratch clones are removed. The final
baseline freezes59sources and adversaries60sources, including the54prior sources.
Independent source review and Ruff pass. This does not expand full1996 or qualify
registry4096/host256 races, all DDL adversaries, API/supervisor registration,
physical-death reconciliation, restart/restore, Linux, scanner or full M1.
The0030 migration is a local WIP candidate; do not use head deployment/DEV/TEST
migration until independent catalogue/source audit, supervision and backup dispatch
are integrated. The later local API/startup profile is recorded below.

After testing, only the contract's execution-status prose was updated. Its exact
tested version is preserved in `work/media-process-0030-contract-tested-first.md`;
the final evidence bundle keeps all60 test-time hashes,59 unchanged current
source hashes and the explicit documentation-only delta.

## Forward0030 private API binding and strict startup guard

The API now accepts the exact private typed owner only with the existing explicit
development/test media opt-in. Invalid or partial values fail before engine
creation; settings/service/OpenAPI do not expose the capability. A supplied owner
selects only0030 startup validation and same-connection owner verification within
the original10s budget. No owner selects the unchanged strict0029 guard. The
request prelude locks domain then owner on the same configured session before
identity/account locks, under the unchanged2s authority budget. All three receive
mutations bind the owner prefix, including delayed cleanup after physical receive
completion. Failure has no unbound fallback. Non-API local children strip all
three private settings case-insensitively.

| Separate root profile | Evidence | Result and scope |
|---|---|---|
| Synthetic/component regression | `work/media-process-api-pure-first.json` / `.log` | **215passed,0skipped,8.83s**: new43application and10guard seam cases plus unchanged wiring/orchestration/shutdown cases. No project credentials loaded or database operations. Log SHA256 `3731fcad2fe81e9a1860ba2fec1acc4b358713ef83990375ba6d4d423aedb3a8` |
| Actual startup role/catalogue guard | `work/media-process-api-guard-first.json` / `.log` | **37passed,0skipped,201.00s**: real restricted login positive, admin/SET ROLE negatives and36 actual rollback catalogue mutations. Strict19protected tables/59owner functions, exact runtime/maintenance/supervisor capabilities and fixed failures; no repair. This is not the full independent DDL/source checker. Log SHA256 `800eef72a93b2f2631dc944310029d2f526f686f5ca9dce901fc6e2e68b37444` |
| Actual0030 cookie/MFA upload | `work/media-process-api-http-second.json` / `.log` | **4passed,0skipped,27.77s**: actual signup/local verification/cookie/TOTP/workspace/account and strict lifespan, large AEAD upload/lost ACK/replay/delete, authority/cap/raw alias denials. Deliberate first-receive RO query witnesses committed exact owner binding; bad hash requires422/upload_digest_mismatch, exact cleanup/no blob-job, reservation/deadline preservation, same original ticket generation2/newlease and actual decrypt. Log SHA256 `ab1512895078da721cf84de363468b41051095b18d62ff84932d17275adebe4b` |
| Actual dead-owner API fencing | `work/media-process-api-fencing-first.json` / `.log` | **2passed,0skipped,14.51s**: synthetic admin SET ROLE mark-dead only with quiescent intake/no-held. Valid ticket503 before any body read; old-granted metadata/new-intent also503 without ownerless fallback and all98hashes unchanged after attestation. Separate real lifespan passes genuine0030 guard then ownerverify fails privately/no yield/no0029fallback; independent real pools disposed/idle. No native death observation. Log SHA256 `db64c86584cc4ef7d6dcc744e77ddf60b3dfcf78f27ace516f06ac92584b74fb` |
| Retained0029 actual regression | `work/media-process-api-legacy-first.json` / `.log` | **5passed,0skipped,29.63s**: unchanged cookie/MFA upload3cases plus actual metadata/list overlap2cases through the owner-absent branch and strict0029 guard. Log SHA256 `61d2243f35f350a1ad4efdbe0964b90e963a5cb60c22858dc651c601acf6d31a` |

The first0030 HTTP profile is retained as **3passed/1failed,28.38s**, log SHA256
`6cbdee646e66f87a1f916d23dd8d9b237809ee8935f495f997cf291994a80741`.
Its fourth independent pytest event loop encountered `upload_admission_loop_invalid`
before claim. The test fixture now installs a fresh genuine process admission
before creating its applications; every application within that test still shares
it. Production admission/loop enforcement did not change. The exact first-tested
HTTP source is retained in `work/media-process-api-http-first-tested.py`; the
whole4-case profile was repeated, preserving the failed run separately.

Every actual profile preserves DEV83tables/7433rows and TEST83tables/60315rows,
their strict0028 catalogues and every row hash, and removes all owned scratch
clones. Reviewed source hashes remain frozen per profile; current evidence keeps
the explicit test-only fixture delta. Ruff and independent source reviews pass.
These focused counts do not change the historical full1996 result. Media remains
default-off; DEV/TEST do not migrate. This is in-process ASGI/PG qualification,
not TCP/native supervisor death/reaper, RSS, scanner/ready/download or full M1.

Source review found a remaining operational restore gap: copied0030 domain rows
retain the source database OID/name, so authentication, mark-dead/discovery/reap/
retirement reject a different database. Domain activation refuses any owner,
binding or held row. Thus nonempty registry restore is fenced but cannot yet be
made operational through these RPCs. Independent0030 catalogue/source audit,
encrypted nonempty restore with all legacy callbacks and
an explicit deployment/restore-domain retirement protocol remain required.
Metadata registration and its separate read-only comparison are qualified below.
No automatic identity rewrite or source-death inference is introduced.

## Retained Windows controller and real spare recovery — 2026-10-23

The [private controller/child contract](media-process-supervisor-contract.md)
records the supported continuously retained-parent boundary. Main's locked lazy
`app` compatibility path permits explicit factory bootstrap with no hidden default
app allocation. The private child receives its exact bounded frame only after
registration COMMIT acknowledgment, and its non-listening socket reaches Uvicorn
only after real startup guards. Source review found and closed a delivered-stop
gap in Uvicorn's startup sequence before execution: the child now checkpoints
the full lifespan-startup await and cleans up before any listener on that path.

| Separate root profile | Evidence | Result |
|---|---|---|
| Controller/bootstrap/factory and API regressions | `work/media-supervised-api-pure-first.json` / `.log` | **329passed,0skipped,8.89s**, after exact329-case collection. Includes50synthetic controller cases,57bootstrap/child boundary cases,7factory cases and215previous API regressions. No credentials or DB operations. Log SHA256 `7b24774ef4a54b999b997cc0c23b34994091a4eaf1c326048314be720edcc6af` |
| Retained entry compatibility | `work/media-supervised-api-compat-first.json` / `.log` | **13passed,0skipped,81.82s**: genuine legacy0029 ASGI/upload/concurrency and direct Uvicorn/h11/TCP, plus0030 cookie/MFA upload and dead-owner fencing. Log SHA256 `5ab3f801204c1cd5435dde17d0112574af2c3c8084919b9e2cc89730544656d0` |
| Actual retained-parent recovery | `work/media-supervised-api-recovery-first.json` / `.log` | **1passed,0skipped,17.16s**: three direct hidden Windows API children, real retained native facts, genuine cookie/MFA session across two tenants, exact SQL recovery and AEAD completion. Log SHA256 `cfcf7012f46ac924d2e13e5ae000190dfd75f842940ad35c15d115834b03e692` |

All three API children are READY before BODY intake. A/B hold proper-prefix
uploads; C starts with zero local receives. The first headers-only429 is the SQL
`media_receive_limit`, not a process-local cap. A is forcibly terminated and its
exact retained handle supplies kernel signal, matching native birth/PID/code and
Popen reap. No STOPPED is observed for A. Before SQL reconciliation its row is
still alive, exact lease remains held with unchanged deadline and C still rejects
the third claim. Physical death alone does not free durable occupancy.

The controller marks A dead, discovers/reaps its exact tuple in separate committed
transactions and retires it. A's old reservation/deadline persist and its original
ticket starts through ready spare C with generation2/new lease. B remains held
at generation1; C has only one local receive, so the third429 again proves the
SQL global2 limit. Stale/repeated/wrong-owner-current-tuple reap calls returnfalse
and leave the replacement intact. Repeated completed controller recovery returns0
without SQL; late registration fails without a transaction. Real bodies commit202,
both AEAD plaintexts match, each has one blob/job, third intent remains idle0 with
no blob/job, and canonical media arithmetic passes. B/C stop normally with STOPPED
and native exit0/reap/reconciliation; registry/bindings become empty and receive
counters0. Retained/reserved payload/metadata and job accounting remain intact.

Correct64-byte proper-prefix drips under one12s critical deadline keep actual
BODY reads alive without changing the product's2s idle/15s lease policies; SQL
witnesses require the original deadline still in the future. All authentication,
reservations and three child startups precede that critical section. This is an
already READY spare, not post-fault fresh spawn. Review caught the original two-
child oracle being masked by the surviving child's local cap; the test was
strengthened to three children before its first execution. No failed actual run
is reclassified or repaired with manual release.

The root controller freezes72sources for component/compatibility and73for native
recovery. All remain exact. DEV83tables/7433rows and TEST83tables/60315rows retain
their strict0028 catalogues and every pre/post row hash, all owned scratch clones
are removed, and an additional OS inventory finds no new child-script processes.
The own portable PostgreSQL service was absent on23October and was restarted from
its existing `work/pgdata`; no init or migration of either source database ran.

This is local Windows retained-parent spare recovery with explicit trusted admin
SET LOCAL ROLE transactions. Broad controller qualification flags remain false:
production credentials, controller loss/restart/live-orphan adoption, host boot,
Linux, actual SQL ACK faults/concurrent commits/revocation/terminal races, full
registry cap races, full0030 restore dispatch and
operational restore-domain retirement remain open. The feature is still off in
DEV/TEST; full1996 was not repeated and neither M1 nor the full A–F goal is complete.

## Complete0030 metadata and actual read-only comparison — 2026-10-23

The schema entry point now explicitly imports `media_process_models`, registering
all three process sidecars. The fresh-package tests load independent model
registries, forbid engine construction at import, and check97combined metadata
tables, the full tenant `users`, every copied FK and the original binding FK to
`identity.sessions`. Numeric birth precision includes the full UINT64 range.
The qualified schema source SHA256 is
`dabd5b0f518e85f6f20b85a42053dbb432f33457ae0305aa521940274d19130e`;
test source SHA256 is
`119747766b5cf061b48ca1a656bb12a86fbd344c4c6226b91597e43634f2a70b`.

| Separate root profile | Result and report SHA256 | Log SHA256 |
|---|---|---|
| `work/media-process-meta_collect-first.json` / `.log` | **3collected/1.82s**, exit0, no credentials/DB operations; report `2bea071dc4802d6b329a17802335f72ad39042fc2a58e779dbc9c465f3f6a4c1` | `a1d66e924a03f5c655a23ee8c6e8c7d1eb8a4ac0aca247cfed12211e6b2c0f1e` |
| `work/media-process-meta_pure-first.json` / `.log` | **2passed,0skipped,2.34s**, no credentials/DB operations; report `ae414dd834598418c70ebc9b95a31f5f214629010cbc9147ed50983c577f3376` | `858b278c7c3a0672c0d0e1ec42e5851f77d057c64fabbf2d24437eb9ffafd074` |
| `work/media-process-metadata-first.json` / `.log` | **2passed,0skipped,7.40s**, pytest exit0; root selector/count qualification **false**; report `78255851348907e999f2b0bc094f183d624cc975b8ea2747de0c57d5834e5d89` | `4c34f23d5d753853a90ae1405c430801d05f73272223764f4623ab1e7eb52f1f` |
| `work/media-process-metadata-second.json` / `.log` | **1passed,0skipped,6.73s**, exact actual node, qualification **true**; report `397f8cf413ebd8840037c8259d385d3c9495074eb76b77ddb65807a90ada4f05` | `e43000c1455f310922c8dd993e1f9dd2433b166f05272e693f33d48526549e11` |

The first root controller used `-k actual`, which also matched the pure test name
containing `actual_identity`; two tests passed where its count gate expected one.
The original report remains `qualified:false`. This was a controller selection
failure, with no pytest/product failure. The second controller selected only
`tests/test_media_process_metadata.py::test_actual_owned_0030_real_migrate_check_is_read_only_has_no_upgrade_ops_and_preserves_all_rows`.
Product/test sources stayed unchanged between attempts; the original failed
qualification and logs were preserved.

The actual test upgrades only a newly owned marked0029 clone to0030, preserving
all94prior data-table counts/hashes. It then calls the real `migrate.main --check`,
Alembic `command.check` and unchanged `env.py` comparison. The test-only engine
factory validates the exact clone URL and adds NullPool, server default READ ONLY
and statement/lock limits. A connection event witnesses the real read-only
setting; the migration worker is shielded/settled before hooks are restored or the
clone can be removed. No upgrade operations were detected. All98table hashes,
including revision, and the catalogue fingerprints remain exact after comparison.
Both actual profiles preserve DEV83tables/7433rows and TEST83tables/60315rows at
strict0028 with all hashes/catalogues unchanged; their own clones are removed.

The local metadata qualification report `media-process-metadata-qualified-first.json`
preserves75source hashes,84evidence files and2raw source snapshots. Its SHA256 is
`90a163e2902acff059b654dac72985fbfc381f89a367b981c77015546c5cd139`.
The seal retains the first controller's failed qualification alongside the exact-node
success. At that seal the new checker pins were still unapproved; later catalogue
qualification below is separate evidence. Autogenerate comparison does not replace
full catalogue/ACL/function/trigger/source-accounting checks or establish readiness.

## Independent0030 catalogue capture and public checker — 2026-10-23

The schema-only collector captures31raw groups in a stable READ ONLY0030 snapshot.
The actual root-owned capture also runs the fixed own `pg_dump --schema-only`
against the same exported snapshot, retaining owners/ACLs. It uses bounded SQL and
subprocess timeouts, settles the dump worker before cleanup, and refuses external
credential-bearing catalogue objects. Capture does not approve its own literals.
Root and an independent second reviewer then checked all43previous full function
definitions/headers and retained catalogue rows, the new16interfaces,5triggers/
3policies, all59bodies against the schema dump, and raw/effective capability matrices.
The seven approved literal groups have actual counts **19tables/59functions/
65triggers/34policies/279constraints/41indexes/217columns**.

| Separate root profile | Result and report SHA256 | Log SHA256 |
|---|---|---|
| `work/media-process-catalog-capture-first.json` / `.log` | **1passed,0skipped,7.08s**, schema-only origin capture; report `7969eebbd544519be3e2e76965e18540d49dea00f7da872d3cc3ae1e1a4fd209` | `f76a2d0d3c5937c703ebd7deaaf0cb3661a62e005a5e397c8f59ddd0de5b65bc` |
| `work/media-process-checker_pure-first.json` / `.log` | **24passed,0skipped,2.14s**, snapshot/head/approval/error guards; report `6bf64a8dc52385086f826c98da4c591abe4f6bd56605490fd78bbc8a92d05991` | `37623dc72ce35864526127a440c9d69f92337d42dc6a49aec92c445fe857edee` |
| `work/media-process-checker_actual-first.json` / `.log` | **1passed,0skipped,67.87s**, actual31-group collection/public validation and213named Python-copy defects; report `1d13e3afc720a20cc337bf7b3c4be153dc3d6c7444ed4d6419b94d1051242d35` | `fed10aed1a78b85d3b37e0fa216af1623d086bfb317daa55ecb03c3e22a0587e` |

The raw origin `work/media-process-catalog-capture-first-raw.json` has SHA256
`a97d85b5a569adb309bfcf78f299fb455ad2cc2ef18f10176a1331ec92b6e851`;
the corresponding schema dump SHA256 is
`559a7621ed3a52b651d35c7b9bd96ecdfc43af9fcbf1ec1b8cff81507dadd646`.
The root-approved literal module `scripts/media_process_0030_catalog.py`, with
`PINS_APPROVED=True`, has SHA256
`7ea7bc38e603c788cb5f9c39db10cb3a73bc3c13cab73210a55c40bb8103744b`.
Approval evidence `work/media-process-catalog-pin-approval-first.json` has SHA256
`99b572d3ac84d9d434af2a458e66bb3575fec03bc973d7177c11d9505e925cdb`;
the original unapproved module remains separately preserved. Tests never patch
approval True. The one-time producer is now `tests/media_process_catalog_capture.py`,
outside default pytest collection; its executed original bytes are preserved.

The public checker actual test collects the live catalogue in READ ONLY RR, then
mutates only Python deep copies: body/header defects for each59functions (118),
83focused boundary cases and12retained0028/0029 catalogue cases. All213named
defects return the expected fixed first error. No DDL or private rows are forged
by those subcases. All98table hashes and catalogue fingerprints stay exact, the
frozen sources remain unchanged, DEV83tables/7433rows and TEST83tables/60315rows
retain strict0028, and both DB profiles remove their own clones. These results
qualify this independent catalogue boundary, not actual committed DDL adversaries
or source-ownership corruption predicates.

## Independent0030 historical source audit — 2026-10-23

The separate auditor checks exact0030 approved-catalogue/snapshot guards, bounded
domain/owner/binding structure, and held-control/ownership equality. It deliberately
accepts historical dead owners, elapsed receive deadlines and revoked actors while
their exact retained binding still exists. It grants no death or release authority.
Only the frozen legacy sanitized media projection, pure object reconstruction and
head-free aggregate checks are reused; old0029 public/head wrappers are forbidden.
The three Inbox receipt/first-cleanup checks are explicit0030 queries. Full head-free
Inbox reconstruction remains an additional caller responsibility.

| Separate root profile | Result and report SHA256 | Log SHA256 |
|---|---|---|
| `work/media-process-source_collect-first.json` / `.log` | **47collected/2.02s**, exit0; report `15e9ac9ea348484ce234868991d7f9bc23c954a0d864ffa1dbfb2e1c1fd94206` | `725aee39cc0c81c8a0d4591779979a6129b30f9ce817c7698fe3496ba81971c8` |
| `work/media-process-source_pure-first.json` / `.log` | **46passed,0skipped,2.01s**, strict error/result channels, snapshot/head/approval and bounded pagination; report `885ebce3589cdce5de499c42e179d4d281888fc5cdbc4ba8510c834a4a0af5dd` | `826497e76c647d191b7ec1fc720c9e49d5f0cd9e70be975549ad143e3fefaa27` |
| `work/media-process-source_actual-first.json` / `.log` | **1passed,0skipped,22.61s**, nonempty paid Inbox/AEAD/historical ownership and22copied sanitized media defects; report `8548154d714cd04fc29609a7c4972a563c5f9981c34fd5a71d929e7f5bc5bac6` | `52b318cc6f9032e675903a4f73ba063ebd4ce33caa09b21e0b0890cbf112603f` |

The actual owned clone creates and archives a paid Inbox label in separate top-level
transactions, commits real encrypted media through bound0030 RPCs and independently
decrypts stored BYTEA. A second upload remains held by a synthetic SQL-attested dead
owner after membership/session revocation and real lease-clock passage. No lease timestamp,
trigger or ownership binding is rewritten to obtain that historical state; no physical
receiver/native death proof is claimed by this SQL fixture. All three ownership
sidecars plus births, charged receipts and first-cleanup transitions are nonempty.
Full head-free Inbox reconstruction, the public source auditor and the new Inbox
bindings callback pass in READ ONLY RR. Every retained98table hash and catalogue
fingerprint remains exact; no lease is reaped or source repaired.

The22negative media subcases mutate only copied sanitized projections and matching
metadata slots. Live ownership predicates and aggregate SQL stay unchanged; the
public callback rejects each copy with the fixed legacy-source error. The46pure
cases exercise scripted result/error channels, including literal booleans, bounded
counts, private conversion errors and original timeout/cancellation preservation.
Those scripted answers do not qualify the underlying ownership SQL predicates
against actual corrupted rows. Source auditor SHA256 is
`bf45b38b4689cbd8fe12daf9d158de9b66dd7f62edf50f249fbe88d5f8661631`;
test SHA256 is
`577a2df996bac7fb9c03a9c31987b23d5ca5d05ed0f853a8204b1afef2c8ed0f`.
All81frozen sources remain unchanged. DEV83tables/7433rows and TEST83tables/60315rows
retain strict0028 with exact hashes/catalogues; the owned clone is removed.

At that source profile, actual ownership-row corruption/DDL adversaries, restore dispatch, a full read-only
restore qualification helper and nonempty encrypted/operational0030 restore remain
unqualified. Media remains default-off, DEV/TEST are not migrated, full1996 was not
rerun and the full A–F goal stays open.

## Committed0030 catalogue DDL adversaries — 2026-10-23

Root ran `work/run_media_process_checker_ddl_qualification.py` against13fresh owned
marked quarantine databases, each explicitly upgraded0029→0030. Collection passed
13cases/1.79s. Actual result: **13passed,0skipped,74.65s**. Report
`work/media-process-ddl_actual-first.json` SHA256
`21d4bd1f79d89429e8a5d2a23229f3a5fb0323e06a629fc0d99da07f9c9c64b3`;
log SHA256 `f143ce2bdf01ae6205e51f41435f7f4c51effca7675745e0e1baee0f1a928952`.

Each actual case first validates the baseline, then commits one own-database
defect: NO FORCE RLS; UNLOGGED binding; disabled deferred equality trigger;
weakened owner CHECK; PUBLIC ownership policy; owner-verify INVOKER/body forgery;
supervisor ciphertext-column SELECT/old-RPC EXECUTE; runtime unbound-RPC EXECUTE;
owner extra-schema/sequence capability; supervisor default-table ACL. Neutral
schema/sequence prerequisites pass baseline validation before their GRANT defect.
No global role, membership or parameter ACL changes occur.

A separate READ ONLY RR snapshot observes the committed catalogue defect and
the public checker rejects its exact fixed error. All98data/revision table
counts/hashes remain equal; the intended catalogue damage persists after
validation. All82frozen sources and strict0028 DEV83/7433/TEST83/60315 full hashes/
catalogues remain unchanged; every owned clone is removed. These13specific actual
DDL cases extend the earlier213Python-copy cases; they do not qualify corrupted
ownership rows, encrypted restoration, operational recovery or a full backend rerun.

The prior local checker/source report `media-process-checker-source-qualified-first.json`
preserves81sources,111evidence files and11raw code/document snapshots, SHA256
`f6355541a3dae8e17a9d74209f1ec94923ae6ca3c50f8019a50c8a25f44cb71f`.

## Actual0030 ownership corruption and read-only restore helper — 2026-10-23

The source adversaries commit one bounded ownership-sidecar corruption in each
fresh marked clone after a genuine paid Inbox/AEAD/dead-held-elapsed-revoked
positive audit. Necessary local guards are weakened only on that disposable
database; the damaged catalogue is never represented as valid. Named user
triggers are reenabled before COMMIT after draining valid deferred FK events.
An independent READ ONLY RR snapshot witnesses each defect and the public source
auditor rejects its exact error. Exactly one named sidecar changes; all97other
table counts/hashes remain exact, and auditing preserves the damaged state.

| Root profile | Result and report SHA256 | Log SHA256 |
|---|---|---|
| `work/media-process-corruption_actual-first.json` | **7passed,1failed,170.04s**, failed qualification; report `3ed873e1e1c5bded8cece5a296755c941d9d7ac1f2fd49fbcb2d029415ec3636` | `278e56a326fe6d7a7e1ae55303c57e84be0dd0b5364e8043d2851bbcbd909143` |
| `work/media-process-corruption_actual-second.json` | **8passed,0skipped,169.12s**; report `0582f4b1196388a3aa801578b5b3fc2e8f8307f5bdca247e6f32d5dcb412a094` | `640e200560202f55f499e1217d2c9d7b08ac0d93ebaf3c316590514733855c31` |
| `work/media-process-restore_pure-first.json` | **80passed,0skipped,2.70s**; report `062aac824e9477a4799760c1908fd30abda94fe159941e9c95a3316eaf95ea24` | `ddbaf82f71f557199f83e75068fd06aefee467ecf71751704a8f9ba2ca35e29a` |
| `work/media-process-restore_actual-first.json` | **1passed,0skipped,24.13s**; report `cd5e466c7e81e08f32fe81ee6eb66eb11e6552e20c321db9d845d3bfe61957b4` | `40cc649db9f6d990c289532357cff6b5f407cf3ea0bed21cbfd582108c1b2594` |

All8actual corruption cases now reject: inactive domain with active fields;
bad verifier length; invalid driver; genuinely fractional stored numeric birth;
wrong binding lease; absent held binding; duplicate binding;257valid owners on
one host. The first run stopped in the eighth fixture before its audit: SQLAlchemy
`text()` interpreted quoted `:source-host:` as a bind named `source`. Only that
synthetic UUID salt changed to `-source-host-`. Root independently compiled both
SQL texts and confirmed old binds owner/scope/source versus final owner/scope.
The executed first bytes remain `work/media-process-source-corruption-tested-first.py`
at SHA256 `61b45104b811c0a42978b95ef10765f17ad11512495c42b4e03647bfb030bdb6`;
the final test is `f3596233dcfbd49539cec951dd7ae95fbea47f4377aa96ec834736379c916e96`.
The auditor stayed `bf45b38b…`; the failed report/log were not rewritten or counted
as a passed profile. All83sources and DEV/TEST0028 preservation/clone cleanup pass
for the final run; both attempts preserve DEV83/7433 and TEST83/60315 exact.

The separate restore helper requires explicit saved0030, genuine catalogue pins,
stable READ ONLY snapshot and actual-bool media/ownership nonempty flags. It
directly checks the catalogue, full head-free Inbox callback and media/ownership;
no older public wrapper or dispatcher is called. Pure80cases cover private error
channels, cancellation/timeouts, typed source results and inherited caller deadline.
The actual case uses its own raw asyncpg connection on the marked clone, accepts
genuine nested savepoints, then rejects a callback that rolls back the original
transaction and opens another RO RR transaction. Backend/virtual-xid identity
detects replacement even with unchanged head/isolation/administrator. All98data
hashes/head/catalogues and84sources stay exact; the raw driver is settled/closed
before clone cleanup. Helper SHA256 is
`246d3637f2d725b7525aa4db80be45259d4c9a2ceb3e4351cf611831a1814225`,
test SHA256 `880dcdcd67d421accc47702f4524dc70f10bfcb5390355698c48b46c71bb8095`.
Collection81/2.03s and the pure run used sanitized environments without DB access;
only the actual helper/corruption profiles opened owned databases. DB profiles
were serialized. At this slice RW paid-purge rollback, routing, encrypted full0030
restoration, operational domain retirement and shared-head migration were still
unqualified. The later paid probe is recorded separately below.

## Actual0030 paid cleanup and physical purge rollback — 2026-10-23

The new explicit probe requires an idle administrator connection, genuine approved
catalogue pins and exact0030 manifest. It owns separate pre-RO, temporary RW and
post-RO transactions under one original proof budget of at most60seconds. Both RO
audits call the direct0030 snapshot helper with both nonempty flags True and the
full head-free Inbox reconstructor. Each phase rolls back through a shielded,
settled task with its own at-most5-second cleanup-only timer; cleanup cannot start
a new proof or renew the original deadline. Interrupted BEGIN ACK, timeout during
rollback and repeated parent cancellation have explicit async seam coverage.

| Root profile | Result and report SHA256 | Log SHA256 |
|---|---|---|
| `work/media-process-probe_collect-first.json` / `.log` | **66collected/1.99s**, exit0; report `95a345298fe41c242510ce542d0aeb074bf0528da359f50b153f2657e7e94482` | `2e413864fec7ffe1010440e8899636c30c1fb1c571316db1850edbb1dbf2ff25` |
| `work/media-process-probe_pure-first.json` / `.log` | **65passed,0skipped,2.51s**, transaction/budget/idle/argument/privacy/rollback seams; report `abd726bb5251a16747f5b9e43607ec33f9b6f83df3683b848967def9bbd13772` | `9bd7db70c145a737063c89b8f2cae4cd2b2c275f9ce159b87d490f3cf2595b11` |
| `work/media-process-probe_actual-first.json` / `.log` | **1passed,0skipped,24.20s**, paid note/first physical purge/repeat zero/full rollback; report `b3a7816a244fdf710f6fe406773da1dcc0a9194ea8d8cd696959967228c27bc3` | `aa26df7f6d135eb621ed2c9523382e429ba899e111453c8fc890648abc434989` |

The actual fresh marked clone first proves paid Inbox/AEAD and dead-held-elapsed-
revoked historical source integrity. It then seeds a retained paid note/body/receipt
through normal runtime source/charge hooks and a separate new synthetic identity
session. The original revoked session, member, lease, generation and dead owner
remain unchanged. This is SQL-only fixture history, not native death evidence or
HTTP identity/onboarding qualification. The owned raw admin connection defaults to
READ WRITE for the temporary phase; the pre/post audits explicitly use READ ONLY RR.

The live probe rejects runtime direct-meter writes, foreign prepare, unpaired
charge, physical purge and direct reads of all19protected tables. It admits a new
temporary expired note only with matching source birth, canonical paid receipt
and server top-level xid. Actual maintenance purge clears its body and releases
the exact charged bytes; the second purge returns **0revisions/0bytes** and retains
the original length/hash/purge fact. A forwarding connection observes the real SQL
results without replacing the checker, reconstructor or probe queries.

All four original media dimensions are nonzero in aggregate. Their complete
tenant row counts/digests/totals and every row count/digest of all three process
sidecars match at the pre/write/denial/paid-source/first-purge/repeat/post checkpoints.
After rollback all98table hashes, head and catalogue fingerprints are exact,
including the retained note and historical held binding. All87frozen sources remain
unchanged; DEV83tables/7433rows and TEST83tables/60315rows retain strict0028 with exact
hashes/catalogues, and the own connection settles/closes before clone removal.
Probe SHA256 is
`db356282e007d3e7497696abeccd4bd72c20da2b2ba05febf59a47ac0ba72c65`;
test SHA256 is
`8d2f1a041e34f1862ce86eb5294fdc18380e7dd1a2545c1926a49b5ef3ac4226`.
Collection/pure profiles load no credentials and perform no DB operations. Actual
PG normal rollback is qualified; injected timeout/cancellation settlement is async
seam evidence, not an actual database-fault profile.

At this87-source checkpoint the source-reviewed routing artifact `work/media-process-restore-routing.patch`,
SHA256 `4327f2394fcebbb2d5ce2dcc1d5867542c9b54851402abae43df1fe2cedd159e`, is not
yet applied. Its subsequent integration and legacy regressions are recorded below.

## Exact0030 restore routing and ordinary rollback settlement — 2026-10-23

The applied dispatcher selects exact0030 with genuine approved pins, its own
catalogue/source auditor and all19protected tables. The backup path requires the
saved manifest revision, all98table hashes and all five catalogue families in a
stable READ ONLY snapshot. The ordinary Inbox write probe rolls back before the
separate paid0030 probe starts;0030 cannot enter the old0028 zero-media purge path.
The legacy0028/0029 branches retain their behavior.

The0030 ordinary phase now settles uncertain BEGIN and rollback under the frozen
probe's bounded shielded cleanup. Original timeout/cancellation identity survives
cleanup; a cleanup failure produces a fixed error and prevents the paid phase.
Twenty-eight scripted async cases cover these control boundaries, including
repeated cancellation. They are not actual live database-fault evidence.

| Root profile | Result / report SHA256 | Log SHA256 |
|---|---|---|
| `work/media-process-routing_final_pure-first.json` / `.log` | **159passed,0skipped,1.41s**; `4329a1661afe788fa1829092a938fa51e6d88b9da576275d65018617c73e9c42` | `acbe8edb76b3cffe30071970ee8a25ad1362f5767d4e8e93cf728bf3870c1a90` |
| `work/media-process-routing_isolated_pure-first.json` / `.log` | **51passed,0skipped,0.90s**, standalone import/fixture boundary; `9a1f101c73d6872e699bf3ae31c7669d206eb358b18f4cc9f56ce9e54a111cd0` | `15495919bbe77369c5c3addb8eccfaac592c20b57d4f09617591877da733c5ef` |
| `work/media-process-routing_actual-first.json` / `.log` | **2passed,0skipped,55.91s**, real snapshot/manifest and ordered ordinary→paid rollback; `2f3d8cf7e14e5a9ec66c98db28edd59eaf92baa762c503c5854f30663450b690` | `40a503bc069f3b6e719882157d53e4ff75532c330651ba3071f31552fa2629cd` |

The159-case collection0.66s report is explicitly discovery-only with
`qualified:false`; it is not a failed test run. The actual cases use genuine paid
note/mention and canonical realtime budget sources, real SQL queries and transaction
ACKs, first physical purge/repeat zero, all four media dimensions and all three
ownership sidecars. All98hashes/catalogues,91frozen sources and DEV/TEST strict0028
are preserved, owned connections settle and both scratch clones are removed.
Seal `work/media-process-routing-qualified-first.json`, SHA256
`d766ca71b20dee8668d622cf4391344709354e7592e1307d2b8a89f44e5e784e`, records
91sources,176evidence files and five source snapshots. A full backend rerun and
actual DB cancellation during writes are not included.

## Saved0028/0029 encrypted restore under current routing — 2026-10-23

At the historical91-source checkpoint, root controller
`work/qualify_media_legacy_restore_routing_root_second.py`, SHA256
`926a2f9b3ab5cd174fcb2626c2dbef5155ef23d10207de479cf2670eede0fb62`, restores
the original encrypted artifacts into fresh marked clones without creating new
source archives or connecting to the original retained0029 database.

| Saved profile | Result | Report / SHA256 |
|---|---|---|
|0028 artifact `4528a323d7a842c195d2bfaf009bb305` | **83tables/7433rows,20.328s,16direct role/table denials** | `work/media-legacy-routing-full-0028-5dc8cbc81c05430fb2044c4e6f0c4100.json`; `4fa281a9e959c4a3d8e3489ac264d7e38819292be8aed7e898e85243ccb81aa3` |
|0029 artifact `44633985f4874a1a938f290eaeb74781` | **95tables/7588rows,28.937s,64direct role/table denials** | `work/media-legacy-routing-full-0029-002a190df118470191586ca40fa62403.json`; `ba726e815c74d84b6c234b0af63315af3f8f0a026d29e48eec77aa488931f050` |

Both profiles pass all five real payment/financial/Inbox/storage/realtime callbacks,
independent exact-revision source audits, saved row hashes/five catalogue comparisons
before and after each callback and exact saved-revision migration replay. Native
asyncpg JSON behavior is retained. Owned workers/connections settle before clone
removal; strict DEV/TEST0028 preservation and frozen checks run after proof and
cleanup failures as well as success.

The first0028 attempt and its diagnostic remain failed: the controller forced UTC,
whereas the archived `to_jsonb(row)::text` fingerprints used `Asia/Novosibirsk`.
This changed serialized timestamp bytes (the mismatch surfaced at line1149), not
the source data. `work/media-legacy-routing-failure-first.json` preserves the initial
failure. Successful repeats use the original session timezone and unchanged archives.
Cross-timezone fingerprint portability remains explicitly unqualified.

## Restored0029 catalogue spelling at the0030 cutover — 2026-10-23

The full0030 controller attempts `0c81aad3…` and `18879…` remain failed. The first
kept an admin connection open while migration's other-writer fence ran; the next
encountered a strict literal CHECK catalogue mismatch after pg_restore. Neither is
recorded as a successful full0030 restore. Before removing both failed fresh source
clones, root independently verified all95saved0029 row hashes and five catalogue
groups. The original retained0029 database was never connected or removed.
Cleanup report `work/media-process-failed-clone-cleanup-first.json`, SHA256
`c351ff617ba2782ee7a5e2d375adeacfacf43352c7b8149b80dd27186394012f`, also verifies
the failed legacy clones are absent and DEV/TEST strict0028 is preserved.

Actual read-only capture `work/media-process-restored0029-literal-catalogue-first.json`,
SHA256 `88a5e7505dc9f3263d6cce7f3a50a03ab94dd232724076fb2a06a8bbe06ff825`, was
reviewed by root and independently diffed. All240constraint identities and
nondefinition fields are exact; seven definitions differ only in AND parenthesis
grouping, with the same Boolean tree, and all four other captured groups are exact.
The resulting whole240-CHECK digest is
`69cbb89c13413b938f332d44fba24c8ac3fe19424e6623f992c4be886b7df3b6`.
Approval `work/media-process-restored-check-pin-approval-first.json`, SHA256
`2cdc95a9426ee2d1140e8992a75ff714941765167f759320f5c5dc48437882e3`, permits only
that additional full digest. Both older full digests remain accepted; no arbitrary
parser normalization or per-row fallback was added to the migration.

Only the migration's cutover pin branch changed. Its SHA256 is now
`79fdabed72937007246a082223ab37191ff3b3eaa68d1986b09a1eb8641d0d6a`; the prior
`19974999817efe1aa6a9c97abbb827da7deaaa8bdda13bf446b8761b4a7dd4fd` bytes are
preserved as `work/media-process-migration-before-restored-check-approval.py`.
Runtime SQL, function interfaces, roles/ACLs and approved0030 catalogue pins are
unchanged. This does not turn raw row fingerprints into timezone-independent hashes.

| Root profile | Result / report SHA256 | Log SHA256 |
|---|---|---|
| `work/media-process-restored_catalog_pure-first.json` / `.log` | **18passed,0skipped,0.90s**; `1df8e15ec91faeda60b36aa7858f514a64e83abb83ca6a92b256d4dd1d4c5c5c` | `7ec8b97414b477a4540a0fb1c8eb245356d9c2ee6f002bd255def60acaf7988c` |
| `work/media-process-restored_catalog_actual-first.json` / `.log` | **4passed,0skipped,19.82s**, fresh metadata preservation plus three committed drift rejections; `49b0b0cf8097520907219c587909c305d7ceea65c1a42c9e76b6d6c7c5f1c10f` | `2b56d9ecde6e1b0c2e08584214416c8abce5afcc007463c90700413332c8ae9d` |

Seal `work/media-process-restored-catalogue-qualified-first.json`, SHA256
`eecf28f4b48cd94cc423462e7942b179cbc5fe1dd51045ed6a670e444ce2c0f5`, records92sources,
the approved narrow change:90of the previous91sources unchanged, one migration
changed and one new test file added; exact DEV/TEST0028 preservation
and owned clone removal. The subsequent full0030 result is recorded next.

## Full local encrypted0030 restore — 2026-10-23

Root controller `work/qualify_media_0030_full_restore_root_fourth.py`, SHA256
`350aaeafca9adafdfa86cf4a24a6c737fe6001a40998b09b7f75c739ee381d6c`, passed in
**75.734s**. Backup `bc3de879b44945e4a9f3b323caf500ff` contains
**98tables/7651rows**, with all19protected tables nonempty. The encrypted artifact
was reloaded before restore; its SHA256 is
`72a810fa63d96719d1573e6dadd866e0993642a4cb8fc58fdf9df89b975d61a2`.
Report `work/media-process-0030-full-restore-bc3de879b44945e4a9f3b323caf500ff.json`,
SHA256 `8420e201a5ecc6ca122bd8d446385a0939e2c05df595ed08fa61ae38fbfd7b5d`, records:

- All98row hashes, all five catalogue families and independent exact source audits
  before/after all five real legacy restore callbacks and exact saved0030 migration
  replay. The narrow restored-CHECK pin approval above precedes migration.
- Original80-byte and fresh AEAD samples decrypted using separately reloaded
  encrypted media-key escrow. Two legacy purged blobs stay purged.
- Real paid birth/receipt, first physical purge and repeat0/0 under rollback, plus
  a separate full media replay/delete/purge-once/repeat rollback gate. Payload,
  metadata, canonical receipts and source meters remain exact.
- Historical foreign database domain identity and dead-held-revoked-elapsed owner
  state preserved, with authorization/activation still fenced in the restored
  database. These process facts are synthetic SQL history, not native death proof.
- All298frozen files, including current92sources, unchanged; strict DEV/TEST0028
  hashes/catalogues exact; owned workers/connections settled and restore clone
  removed. The original retained0029 database was never connected or removed.

The controller deliberately retains its OWNNEW qualified0030 source. Its inventory
is `work/media-process-0030-source-56d5f82ad32647028a52fa5c5e8d7cad.json`, SHA256
`aaf5856e61c216db11c2505df8fe0c5f0473fea769baab1ebf8ae042e42e682b`.
This is distinct from the removed restore clone and from the original retained0029
database. The two failed preliminary sources were independently verified and removed
as recorded above; failed runs are not converted into passes.

Final legacy regressions use
`work/qualify_media_legacy_restore_routing_root_third.py`, SHA256
`5f28760c44e24c946d52e8792348a96870d74325324f8c920a2a0cde5a26a557`, and the
same298frozen files/current92 as the successful0030 profile. Both reports explicitly
pin restored-catalogue capsule `eecf28f4…` after the narrow migration change.

| Final saved profile on current92 | Result | Report / SHA256 |
|---|---|---|
|0028 unchanged original archive | **83tables/7433rows,20.797s,16direct denials**, all5callbacks | `work/media-legacy-routing-full-0028-c325516a9eb448f6bc194070879d76f7.json`; `dfe6c1ca6d354b1a519e0081754f50cff9e910429cd5e4f1c30232bfff083e15` |
|0029 unchanged original archive | **95tables/7588rows,29.344s,64direct denials**, all5callbacks | `work/media-legacy-routing-full-0029-b1bddd8022404dbba8455ab626981a66.json`; `f2034e053f8fea1d5961579e28ad32d84bd06c685218313b859088a08b2d4f3b` |

Both preserve all saved hashes/catalogue families and exact saved-revision migration
replay, strict DEV/TEST0028 and the298-file freeze, and remove their own restore
clones after workers settle. The earlier20.328s/28.937s reports remain historical
91-source results. All three successful full profiles use `Asia/Novosibirsk`, the
archived row-fingerprint timezone; cross-timezone portability remains unqualified.
Historical-source restore does not retire the old deployment or authorize live
recovery in another database.
Final READ ONLY inventory `work/media-process-full-restore-final-inventory-first.json`,
SHA256 `8941972a9e8f4558a4276ff7201b8cdad8cd9475c7b72e67de0103d5ad6d9326`,
rechecks the retained OWNNEW source against all98saved hashes and all five exact
catalogue families after the three full profiles. All nine other owned profile
clones are absent; DEV/TEST strict0028 and all298frozen files remain unchanged.
Repository-wide `uv run ruff check .` and `git diff --check` pass. The exact source
delta from91to92 is90unchanged files, one migration changed and one test added.
After qualification, staged diff validation found one extra EOF blank line in
`media_process_runtime.py` and `media_process_0030_check.py`. Only those two final
CRLF lines were removed. The complete Python AST, including every literal, is
identical; all SQL/catalogue constants are unchanged. Tests were not repeated for
this formatting-only delta. Exact executed bytes remain in the full source capsule;
`work/media-process-postqualification-eof-formatting-first.json`, SHA256
`0305fd09f251fb99f5d67335a90949b16680738e14eb9f63e98cc6b23fb9cbe7`, records
both old/current hashes. Repository-wide Ruff and staged diff validation pass.
Operational domain retirement, shared-head migration, live DB-fault/cancellation,
native supervisor restart, scanner readiness and production readiness remain open.
Media stays default-off; full1996 was not rerun and the full A–F goal stays active.

## Earlier0029 SQL candidate failures and remaining gates

The first applied SQL candidate installed but its first intent failed42703:
generic trigger expression planned `NEW.account_id` for a table without that
field. After nested-branch repair, the second vertical reached34 checks and
failed physical purge: one eligible terminal ciphertext yielded zero items
because a local record shadowed the SQL alias under `use_variable`.
`work/media-0029-purge-diagnostic-second.log` confirms1candidate/0items/ciphertext
still present. Distinct aliases repaired this. The third40-check vertical passed;
independent helper review then identified narrow metadata-keyset/purge-response
oracle gaps, so the fourth profile adds exact keyset/values and scoped response
checks. Failures and earlier passes remain separate. Current catalog capture has
16protected tables/43functions/60triggers/31policies/240constraints/33indexes/
184columns. The initial independent checker and final fresh migration/runtime
profiles above pass, as do full legacy0029 restore, authenticated ASGI/PG upload,
the narrow real h11/TCP profile and16actual SQL source/aggregate subcases.
Remaining gates include broader actual catalog DDL adversaries, extended wire
framing/proxies, other transport faults, RSS/backpressure and verified
dead-process recovery. None of these
counts is added to the old full1996 result.

## M1 standalone inspection and antivirus protocol

Implemented [components and limits](media-components.md) are separate from the
unfinished complete media/scanner vertical. That standalone component
checkpoint preceded0028 and changed no migration/application entry point.
`structural_ok` and `clean_observation`
cannot promote media or establish scanner readiness. Linux is disabled; only
Windows/Python3.12 is verified. AV source/tests are committed in `d22951b`.

| Проверка | Evidence | Результат и граница |
|---|---|---|
| Optional media profile | `uv run --frozen --no-sync ... python -m pytest tests/test_media_import_boundary.py tests/test_media_inspection_contract.py tests/test_media_antivirus_protocol.py tests_media -q`; `work/media-components-focused-final.log` | **299 passed,0 skipped,29.83s**:201 core +98 native. Real Pillow12.3.0 PNG/TXT and real Windows Job/resource/pipe/cancellation/parent-loss checks; strict loopback fake ClamAV protocol, not an antivirus scan |
| Base environment without Pillow | Same three `tests/` files without `tests_media`; `work/media-components-base-final.log` | **201 passed,2.93s**. Actual no-site interpreter import gate loads no PIL; base environment remains without Pillow |
| Final protocol-focused repeat | `work/media-antivirus-protocol-tests-final.log` | **137 passed,2.03s**. Exact clean+EOF, bounded framing/digests, errors/limit heuristics, slow drip/backpressure/deadlines and cancellation. No native daemon or database assertion |
| Native containment | Included in current299 | Creation-time JOB_LIST; suspended membership and non-inherited Job handle;256MiB process+Job committed memory/3s per-process CPU/8 processes; actual crash, blocked2MiB pipe cancellation, start/stdio/constructor faults, resource limits and supervisor+descendant loss. Exact retained process handles are reaped and Jobs empty before reuse; no filesystem/network sandbox claim |
| Windows timer diagnosis and fix | `work/media-timer-diagnostic.log` | Proactor monotonic resolution15.625ms:600 sub-resolution waits with10ms peer completed in15ms, producing busy spin. Resolution-aware polling removes this scheduler starvation; barriers now measure the intended3s monotonically. New deterministic coarse/fine and retained150ms controller-turn regressions included in299 |
| First AV attempt | `work/media-antivirus-protocol-tests.log` | **133 passed,2 failed,2 errors,2.83s**. IPv4-mapped classification differed on installed Python; non-listening Windows port reached timeout before refusal; a2MiB automatic pytest ID exceeded Windows environment limit. Explicit mapped rejection, deterministic refusal plus real unconfirmed outcomes, bounded IDs fixed these cases |
| First inspection attempt | `work/media-inspection-focused-first.log` | **157 passed,2 failed,25.17s**. Parent-loss fixture expected LF from Windows text print; changed to exact binary marker. Cancellation iteration barrier could exhaust early due timer resolution |
| Second inspection attempt and narrow diagnosis | `work/media-inspection-focused-second.log`; `work/media-cancel-prefix-tests.log` | **158 passed,1 failed,25.30s**, then **1 passed,1 failed,0.36s**. Parent-loss passed; early spawn barrier remained. Phase diagnostics did not prove a native syscall hang. Isolated cancellation3/3 passed with Job0/reaped handles; timer measurement established the real scheduler/barrier cause before the final fix |
| Dependency/static integrity | `uv lock --check --offline`, `uv run --frozen --no-sync ruff check .`, `git diff --check`; `work/media-components-verification.json` | PASS. Only optional Pillow12.3.0 added; previous package versions unchanged.14 final source/test hashes match frozen manifests; inspection manifest SHA256 `e6c042415818ef92900413c278162cf706106bdc87437ecee7567f5061efc852` |

The second run loaded the preceding frozen test module while a test-only cleanup
helper update crossed dispatch; it is not evidence for that later helper. The
final299 ran the complete final freeze, including fatal-cleanup propagation.
Earlier failures remain failures. UI/build/old1621 PostgreSQL baseline were not
rerun for these isolated components; no route, worker or schema integrates them.
Native ClamAV preparation is separately [recorded](media-scanner-prerequisites.md):
main database missing after CDN429, no clamd/scan/ready. Complete M1 and A–F remain open.

Separate original-authority component `media_auth.py` passed **50 focused checks,
69.37s** on its first frozen version (`work/media-authority-focused-first.log`).
Static review then found an omitted bounded/unique Referer fallback guard; this
was not a demonstrated origin bypass. The final version passed **57 checks,
0 skipped,69.58s** (`work/media-authority-focused-final.log`), adding six invalid
fallback cases and one valid fallback. Existing-parent actual PostgreSQL races
verify original session/factor/member generations after account/IAM/identity waits,
action-specific final permission, owner MFA, fresh DB expiry, non-touch/pool release,
rollback/commit and cancellation. The module reads no body and holds no SQL scope
across external I/O; API/worker/routes/middleware/schema remain unwired/unchanged.
These57 are a separate focused profile, not a rerun or arithmetic extension of
the old full1621 or the299 inspection/INSTREAM profile.

Pure SQL codec for the [next storage boundary](inbox-storage-authority-next-plan.md):

| Проверка | Evidence | Результат и граница |
|---|---|---|
| First actual codec profile | `work/storage-canonical-focused-first.log` | **53 passed,3 failed,10.36s**. Golden Unicode, logical/flat-input bounds, compressed TOAST and two application receipts passed. Test assumptions failed: internal catalog char values arrived as bytes, and varchar argument coercion returned22001 before entering the helper |
| Final actual codec profile | `work/storage-canonical-focused-final.log` | **58 passed,0 skipped,10.35s**. Catalog fields cast to text; multibyte values reach helper byte checks within varchar character limits; two separate typmod cases verify22001. SQL source unchanged by these test fixes. DDL installation rolls back per fixture; four invoker/immutable functions have fixed pg_catalog search path and no PUBLIC execute |
| Existing DEV receipt parity | `work/storage-canonical-existing-dev-report.json` | All **61** existing metadata records match SQL/Python bytes and their stored byte counts. Four functions existed only inside an owned transaction and were rolled back; signatures absent afterward, receipt set unchanged. This is no installed migration or sealed meter |
| Full source preservation after rollback | `work/media-codec-source-preservation.json` | All **79 table counts/hashes/7381 rows** and payment/financial/collaboration/realtime protections match encrypted checkpoint **8e5cc11472954b96bc16034151b7cdd8**. Schema0027 and absence of the temporary codec functions confirmed |

Final codec source SHA256 `b85d78a6280aa707579852e4790b1b222058d55b60f4e7d96d8f3958d5374d18`,
tests `d81eace4d3935d711cb20046eaf3e8a6e3c45b3f5cb92399d64e92c21c1f4b91`;
manifest `work/storage-canonical-source-freeze.json` SHA256
`b6c5e2d51869d9bf248b2751e2de758358efa2ef499ee6fe26e719060ace5a73`.
The codec cannot attest JSON spelling already erased by JSONB, authorization,
persistence, exact aggregate accounting or the future combined storage cap.

## Realtime/presence/typing0026–0027: кандидат и граница evidence

Source baseline `dc52de8` реализует durable metadata-only Inbox SSE,
encrypted actor-bound replay cursor, fresh non-touch cookie authority,
advisory presence/typing, bounded retention/отдельную compaction role и durable
MAX observed-result capture перед projection. [Контракт](inbox-realtime.md)
описывает implemented поведение. Live channels, реальные платежи и полный D/A–F
этими локальными проверками не подтверждены.

Первый full1616 ниже относится к версии до MAX result fairness fix. Current full
прошёл **1621 Python tests/7 warnings/1537.14s** на Python source `003dd20`,
не менявшемся в current `0c38df4`; final console — **222 UI/7 Node checks/build**.
На том checkpoint TEST и DEV находились на0027. Третий actual run прошёл **7/7**, включая cold API2
restart; первые два6PASS/1FAIL сохранены ниже. Новый encrypted nonempty restore0027
тоже PASS. Clean `31ff0e9`/schema0027 owned-process smoke30/30 и exact post-smoke
preservation79 tables/7381 rows PASS; локальные gates realtime-среза закрыты.

| Проверка | Команда / область | Подтверждённый результат и граница |
|---|---|---|
| Frozen full Python baseline | `local.py test -q`; `work/realtime-python-full-first.log` | **1616 passed,0 skipped,7 warnings,1521.72s**. Включает actual PostgreSQL realtime/presence/cursor/identity waits, atomic writer hints, migrations/roles/compaction, durable raw pending и MAX observed proof capture/projection, старые B–F regressions. Версия до нового result-projection fairness fix; предупреждения остаются existing deprecations |
| Current full Python | `local.py test -q`; `work/realtime-python-full-final.log` | **1621 passed,7 warnings,1537.14s (25:37)**. Python source unchanged since003dd20, current0c38df4. Включает поздние MAX fairness/fresh-snapshot guards; existing deprecation warnings сохранены |
| Current MAX result fairness и fresh snapshot guards | `work/realtime-fairness-focused-final.log` | **102 passed,100.10s**. Fair выбор доLIMIT не блокирует free B заполненным A; два actual READ COMMITTED query/LockRows snapshot gaps дают candidate1/fresh follow-up0 при concurrent first-proof capture или projection. Workers сохраняют proof/reserve без повторного POST. Вошло в current full1621 |
| Selected backend regression до full | `work/realtime-max-proof-second.log` | **109 passed,112.15s**: fixed MAX reply-typing current connection proof, background automatic POST seen без idle touch, raw pending account fairness, durable first result/late evidence и cold/injected recovery без второго POST. Это selected subset, не отдельное live/whole-platform acceptance |
| First focused backend attempt и repeat | `work/realtime-focused-second.log` и история subset | Первый run **80 passed/17 failed** из-за test Request ASGI header casing; `.raw` headers нормализованы `name.lower()`. Повтор **97 passed,74.25s**. Authentication implementation этой fixture правкой не ослаблялся |
| Focused UI | `npx playwright test tests/inbox-realtime.spec.ts tests/inbox-presence.spec.ts tests/inbox-editor-retention.spec.ts` | Первый run **20 passed/2 failed,20.6s**; test-only startup/actual410 timing barriers исправлены. Повтор **22 passed,20.5s**. Metadata-only parser/epochs, ready/resync, degraded/TTL refresh, presence/typing и editor-retention covered; actual DB/feed этим run не проверены |
| Full mock UI и build | `work/realtime-ui-full-current.log`; `work/realtime-console-build-final.log` | Current0c38df4: **222 passed,3.0min**, TypeScript/build PASS, **205ms/65 modules**, JS500.21KB/gzip144.07KB с >500KB chunk warning. Ранний full216passed/3failed (ambiguous `role=status`) и последующий219passed/2.8min сохранены; уточнение selectors не меняло production send |
| Offline runtime fix и focused UI | `work/realtime-ui-offline-focused.log` | **24 passed,20.1s**: initialoffline не открывает stream/private reads; activeoffline отменяет feed/retry и queued reads/presence, сохраняет cursor/drafts; online coalesces duplicate events и ждёт нового ready. Native offline/online assertions добавлены в actual case, strict5s expectation не ослаблен. Current full222 также включает stranded-stream/45s watchdog case |
| DEV protected same-revision checkpoint | `work/realtime-preupgrade-backup-report.json` | Backup **d850521c5a274a46bf4e1360b8193c77**, schema0025: **74 tables/4421 rows/61 FORCE RLS**, encrypted roundtrip/snapshot/canonical hashes, старые role/financial/private guards и source unchanged; marked restore target removed. `migration_replay=false` намеренно:0026 тогда ещё review draft. Это0025 restore, не новый restore0027 |
| Actual TEST0025→0026 preservation | `work/realtime-test-upgrade-report.json` | Все **74 prior tables/39797 prior rows**, counts и hashes прежних fields сохранены; exception только migration revision. Пять новых таблиц пустые до fixtures. Scratch migration target removed |
| Actual TEST0026→0027 preservation | `work/realtime-test-0027-upgrade-report.json` | Все **79 prior tables/40868 prior rows**, counts и hashes прежних fields сохранены; exception только migration revision. Добавлен partial pending-result index, новых таблиц нет. Scratch migration target removed |
| Actual DEV0025→0027 preservation | `work/realtime-development-upgrade-report.json` | Все **74 prior tables/4421 prior rows**, counts и canonical hashes прежних fields совпали, old financial/collaboration protection definitions сохранены; exception только revision. Пять новых таблиц пустые до actual fixtures. Upgrade опирался на защищённый checkpoint d850521c…; это preservation, не nonempty restore новой схемы |
| Current schema drift | `work/realtime-schema-drift-check.log` | **No new upgrade operations detected** на current metadata/schema0027 |
| Nonempty encrypted restore0027 | `work/realtime-backup-restore-final.log`; `work/realtime-restore-index-report.json` | Backup **8e5cc11472954b96bc16034151b7cdd8**: **79 tables/7381 rows/66 FORCE RLS**, encrypted roundtrip/snapshot/all canonical hashes, migration replay, sealed role boundaries/meters/floors/rollback probes; все5 realtime tables nonempty: streams66/events278/budgets33/connections8/presence5. Exact0027 pending-result index columns/predicate/valid/ready preserved. Source unchanged, all source row hashes unchanged, clone removed. Локальный restore, не production/off-site recovery |
| Предварительный auto-head0027 | `work/realtime-max-proof-first.log` | Запуск до freeze остановился на SQLAlchemy JSON-colon bind parsing, **до pytest**. Transactional DDL откатился, TEST остался0026. Fixed literal с пробелами; compile regression проверяет exact predicate/model/static DDL без accidental bind parameters. Эта неудачная попытка не считается pass |
| Public OpenAPI export | `scripts/export_openapi.py`; current `docs/openapi.json` | Экспорт прошёл после явного route response status200; SSE объявлен как `text/event-stream`. Первый export не прошёл: FastAPI не мог вывести status default из конструктора streaming class. Declaration-only correction не является новым runtime/browser proof |
| Owned controller OS self-check | `work/realtime-process-self-check-final.log` | Два Python и два hidden conhost processes с exact Job Object membership: active_before4, active_after0. Test parent завершился1 как fault fixture. Это подтверждение process ownership/cleanup для controller, а не запущенные API, API2 restart, graceful drain или functional realtime |
| Первый actual7 browser run | `work/realtime-real-e2e-first.log` | **6 passed/1 failed,2.7min**. Новый realtime case получил native offline, но indicator оставался connected до strict5s failure; до cold API2 restart не дошёл. API2 restart не выполнялся. Whole-suite run не считается PASS; offline fix имеет focused24 UI evidence |
| Второй actual7 browser run | `work/realtime-real-e2e-second.log`; `work/realtime-real-e2e-controller-second-report.json` | **6 passed/1 failed**. Offline assertion прошёл, owned API2 cold restart выполнен; после него новая note не появилась за15s. Старый connected indicator позволял пройти barrier до нового ready, half-open Vite proxy задерживал EOF. Исправлены scoped premature-close propagation и ready barrier; добавлен stranded-stream/45s watchdog mock case. Run не считается PASS; durable data loss не установлен |
| Третий actual7 browser run | `work/realtime-real-e2e.log`; `work/realtime-real-e2e-controller-report.json` | **7 passed,2.7min**, realtime case **32.0s**. Actual API1 mutation→API2 stream, two operators/two tenants/three accounts, typing, native offline/cursor reconnect, exact owned API2 cold restart с old tree0/new health, fresh ready bootstrap/draft retention и current scope revoke. EN desktop1440px/narrow390px screenshots просмотрены: no geometric overflow; RU functionality проверена до EN screenshots |
| First actual controller cleanup и connection observation | `work/realtime-real-e2e-controller-first-report.json` | Все7 owned Job trees после terminate имеют active0; все observed PIDs reaped, cleanup_errors empty,8000/8001/5173 free. Configured application pool ceiling50; sampled client peak **45**, включая **1** transient admin sampler, **TEST0**. Это observation failed functional run/Windows reap, не production capacity или graceful drain; fixture/source-hash cleanup остаётся отдельным gate |
| Final actual controller cleanup/connection observation | `work/realtime-real-e2e-controller-report.json` | Все **8 owned role trees→0**, direct process handles reaped, cleanup_errors empty,8000/8001/5173 free; old API2 tree0 и new health подтверждены отдельно. Configured app pool ceiling50, sampled client peak **45**, включая **1** transient admin sampler, **TEST0**. Это local functional observation/Windows reap, не capacity/SLA/graceful drain |
| Vite proxy query redaction и SSE close handling | `npm run test:config`; `work/realtime-vite-proxy-check-final.log` | **7 standalone Node tests passed,348.6ms**: query удалён из proxy errors, обычные diagnostics/Error identity сохранены; premature aborted/error/close закрывает downstream, normal end/piped SSE сохраняются. Ранние2 logger checks/648.7ms сохранены. Source review нашёл потенциальный вывод query; фактической утечки первого actual run не установлено (root inspection count0). В third actual unavailable-API2 retry дал4redacted proxy error lines и0lines с stream+cursor; это scoped check этого run, не полный production log audit |
| Clean owned-process smoke0027 | `load_simulator.py --run --profile smoke --api-workers 2 --jobs-workers 2 --api-routing round-robin`; `work/load/3cda710c58c14d5392764f4694f25b2d.json` | Clean **31ff0e9/schema0027**, run **3cda710c58c14d5392764f4694f25b2d**: **30/30 PASS**,4 logical accounts,10.0/s за3s,15/15 perAPI.0errors/lost/duplicates/HMAC failures,30unique signed webhook events/outbox done/provider_accepted/committed usage; quota/period30committed/0reserved. API p95/p99 **154.706/158.222ms**; webhook conservative upper-bound p95/p99 **122.282/127.551ms**. Queue peaks4send/1webhook, oldest0.469539s, drain0.504s. Все4 direct owned PID3052/17052/9188/3116 reaped, independent Get-Process не нашёл их; listeners59164/59165 absent. Cleanup exit codes1 означают forced termination, не graceful drain |
| Exact post-smoke preservation0027 | `work/realtime-post-smoke-preservation.json` | После exact owned fixture cleanup все **79 table counts/canonical hashes/7381 rows**, payment/financial/collaboration/realtime protection definitions совпали с encrypted backup **8e5cc11472954b96bc16034151b7cdd8**. Это отдельная read-only проверка после harness cleanup |

Седьмой actual scenario пройден третьим run на current source; failures первых двух
не скрыты и не перенесены в PASS. Restore0027 доказан отдельно от upgrade preservation.
Clean current owned2API+2jobs smoke30/30 и exact post-smoke fixture/source-hash
preservation завершены. Webhook metric — sink complete-body receipt minus
`event_log.created_at` (transaction-start timestamp до commit): conservative upper
bound для commit-to-dispatch-start на same-host clocks, не exact commit timestamp
или worker send-start timer. Host был shared, с параллельным scanner dependency
download; этот small smoke не является isolated capacity measurement.
[Порядок завершения](inbox-realtime-next-plan.md) сохраняет эти доказательства
отдельно от последующих media/teams/Cloud/live требований.

Исторические результаты0025 и более ранних revisions ниже сохранены для своих
source/schema boundaries. Ни current1621/222/7actual, ни small smoke30/30 не заменяют
три FAILED1000-account capacity targets, off-site/production recovery или полный
acceptance1–26. Goal A–F остаётся active.

## Исторический Private Inbox collaboration0022–0025

Код локального среза зафиксирован в `e38741f` (полный hash
`e38741f36f2c32ccb65de34f3f5ce83015713697`). Notes/revisions/mentions,
labels, saved replies, scoped search, panel-read/needs-reply и separate-role
retention используют PostgreSQL. Все account/provider/browser fixtures
синтетические; настоящие аккаунты и внешние сообщения не подключены. Realtime,
presence/typing, media и оставшийся D/E/F не становятся завершёнными от этих проверок.

Третий полный Python run `.venv/Scripts/python.exe scripts/local.py test -q`
завершился успешно: **1505 passed,0 skipped,7 warnings,1245.52s**.
Лог — `work/inbox-full-tests-final.log`; completion подтверждён живым handle.
Два предыдущих full runs имели по одному failure и не считаются pass.

| Проверка | Команда / область | Подтверждённый результат |
|---|---|---|
|Первый full Python attempt|`local.py test -q`|**1504 passed / 1 failed / 7 warnings,1278.45s**. `test_conversation_migration.py` читал current conversation Table с новыми0022 columns в deliberately historical0018 scratchDB; получен UndefinedColumn. Исправлен только test projection на id/tenant/account0018, exact scoped rows и pooled reset; applied migrations/runtime не ослаблены|
|Второй full Python attempt|Та же full command после historical test fix|**1504 passed / 1 failed / 7 warnings,1365.10s**. MFA replay test повторно вызвал `totp.now()` после rotate: при crossing30s boundary это новый код, а не replay. Test сохраняет и повторяет exact submitted OTP. Auth implementation/factors не изменены и не публиковались|
|Focused test-only fixes|`local.py test tests/test_mfa_recovery.py tests/test_conversation_migration.py -q`|**21 passed,75.44s**:19 MFA cases и2 historical conversation cases. Ранее isolated historical repeat2/2 прошёл3.25s. Финальный full run выше включает оба исправления|
|Final full Python|`local.py test -q`|**1505 passed,0 skipped,7 warnings,1245.52s**. Включены реальные PostgreSQL notes/catalog/search/attention/expiry/authority races, миграции, bounded retention/role isolation, backup checker/resource meter и прежние B/C/D/E/F сценарии. Warnings — existing Starlette/SQLAlchemy/TLS deprecations|
|Final UI regression и build|`cd apps/console; npx playwright test`; `npm --prefix apps/console run build`|**197 passed,2.8min**; production build passed,62 modules, JS479.33KB/gzip137.45KB. RU/EN private forms/history/redact/mentions, independent drafts/retry/CAS, catalog create/edit/archive, labels, snippet append/replace/cancel, attention и context-loss clearing; existing UI verticals сохранены|
|Final actual browser/API/jobs|`npx playwright test --config playwright.e2e.config.ts` на bounded local launcher|**6/6 passed,2.2min**; новый collaboration scenario23.5s. Synthetic two-operator/two-tenant/three-account поток проверяет incoming/panel seen, private note+mention, labels, mentions/search navigation, saved reply в draft, explicit claim/reply/provider result, reload/revoke и изоляцию другого account. Остальные identity, Inbox, billing foundation, payments/refunds actual verticals прошли в том же run. RU desktop и390px EN screenshots просмотрены root; private note не customer message|
|Предыдущие actual attempts|Focused new scenario и общий six-case run до pool fix|Focused новый case **1/1 passed,44s**. Предыдущий общий run: **5 passed / 1 failed**,503 PostgreSQL connection-slot exhaustion; это не successful full browser run. Bounded launcher pool ceiling34 установлен до final6/6; ожидание spinner/response completion не выдаётся за provider delivery|
|Actual DEV forward preservation|Owned writers остановлены; encrypted preupgrade snapshot, then DEV0021→0025|Preupgrade backup **a6765db017cf4e659eca6ca1e017531d** сохранён и проверен в same-revision restore; `migration_replay=false` для этого исторического archive. После actual upgrade все **63 prior tables/2421 rows**, row counts и canonical hashes прежних fields совпали; исключены только revision и добавленные columns. Новые11 tables были empty. Без online/zero-downtime claim; `work/inbox-dev-upgrade-report.json`|
|Final nonempty encrypted restore0025|`.venv/Scripts/python.exe scripts/backup_restore_check.py`|Backup **5e4a6bed96e444769b54f70fb0325f1d**: **74 tables/4421 rows/61 FORCE RLS**, consistent snapshot/encrypted roundtrip и canonical row hashes. Все11 collaboration tables непустые; exact role/grants/context reset,24 collaboration triggers,25 scoped FK, sealed bounded purge,3 stored simple GIN search vectors, reconstructed retained-resource bytes/counters и immutable/purge rollback probes проверены. Payment/refund evidence/guards также retained. Forward replay passed; source unchanged; marked temporary DB removed. Роли существующего локального кластера — это не off-site/rekey/production recovery|
|Observed connection budget|Readonly sampling during final local synthetic browser regression|**180s/693 samples**, интервал target0.25s. Peak DEV restricted connections **30**: runtime16/identity7/maintenance2/ingress2/fake3. Peak cluster client connections **39**, sampler исключён; max60, superuser-reserved3, reserved0. Ceiling34 относится к owned bounded launcher, измерение не гарантирует production capacity; `work/inbox-connection-peak.json`|
|Owned launcher lifecycle|Исходный launcher18264 и bounded launcher17892|Наблюдавшиеся5 children первого launcher отсутствуют. У bounded launcher PID8180/15904/13232/23004/19944 отсутствуют; listeners8000/5173 свободны по независимой root проверке. Windows termination/reaping, без claim graceful live-provider drain|
|Owned-process smoke0025|`load_simulator.py --run --profile smoke --api-workers 2 --jobs-workers 2 --api-routing round-robin`|Clean`e38741f`/schema0025 run **7667d811217a48c9bc7bbdd2ed66a09b**: **30/30 PASS**,4 logical accounts,10.0/s,2 API+2jobs,15 accepted perAPI,0errors/loss/duplicate IDs/webhooks. Все30stored/provider_accepted/committed usage/signedwebhooks; period/quota30committed/0reserved. APIp95114.328ms; webhook creation-to-sink upper-boundp95127.277ms; drain0.538s. Queue peaks sends4/webhooks1/oldest0.41702s. Это малый messaging regression, не1000-account capacity, collaboration load или live provider proof|
|Exact smoke cleanup и source preservation|Post-cleanup read-only comparison against final encrypted snapshot|Все **74 tables/4421 rows**, counts и canonical row fingerprints совпали с backup5e4a6bed… после удаления exact owned fixture IDs; `work/inbox-post-smoke-preservation.json`. Независимая OS проверка подтвердила отсутствие всех4 PID12280/10344/13400/20964; `work/inbox-owned-process-stop.json`. Это отдельно от harness cleanup/reap|
|Static/schema/contracts|Ruff/static checks, OpenAPI export и `local.py exec -m messenger_platform_api.migrate --check`|Passed; Alembic сообщает No new upgrade operations detected. Additive cookie-only private routes не превращают API key в private reader; old message request/hash protocol сохранён|

Final restore retained row counts новых таблиц: notes14/revisions18/mentions8/
mention receipts3/labels5/conversation labels4/saved replies5/reply revisions5/
read markers23/changes32/resource usage14. Purge очищает только expired payload,
сохраняет original hash/version/actor/tombstone и освобождает exact UTF-8 bytes;
metadata/revisions counters и command receipts не обнуляются вместе с billing period.
`reply_confirmed_at` сохраняет coverage proof при late failed receipt; private
note/label updates с неизменным attention не сканируют весь message history.

Прочие промежуточные failures сохраняют своё значение: early0022 role validation
не принимала safe local LOGIN maintenance role; draft attention proof зависел от
current status и был исправлен forward0023; recursive receipt CHECK попадал на
scalar JSON и исправлен forward0024; private-only attention scan ограничен0025.
Scratch rehearsal и локальная controlled draft repair не означают production
upgrade или успешный run до исправления. Исторические0018 и TOTP failures выше
устранены test-only изменениями, без ослабления real backend fences.

Diagnostic Settings repr скрывает database URLs и encryption key; после раннего
диагностического вывода собственные restricted local DB credentials заменены,
а affected ignored log очищен. Один слишком широкий поиск затронул собственные
synthetic TEST mail records и был остановлен. Файлы почты не экспортировались.
После финального suite отдельный read-only audit только filenames/DB metadata
подтвердил: из44 matching token rows **0 active unused capabilities**;
`work/inbox-mail-capability-audit.json`. При audit содержимое почты не читалось,
identity/credential данные не менялись. Старые recruiter secrets не затрагивались.

Протокол среза: [inbox-collaboration](inbox-collaboration.md). Более поздний
[realtime/presence/typing кандидат](inbox-realtime.md) и его current gates описаны
выше; historical0025 evidence не переносится на него.
Pending/snoozed, teams/round-robin, media/quarantine/upload/reply-to/cancel,
provider templates/window/routing, scoped export/history и live MAX/WhatsApp
сохраняются в полном D. Исторические три1000-account capacity targets остаются
**FAILED/open**; успешный smoke30/30 их не заменяет. Полный goal A–F остаётся active.
Ниже сохранены прежние проверенные срезы без переноса их counts на0025.

## Локальные возвраты, споры и period-scoped suspension0021

Код зафиксирован в `e02afa6`. Все новые финансовые операции используют независимый
локальный fake-provider; реальные деньги, merchant sandbox и live messaging не
подключены. Полный E и A–F остаются открытыми.

| Проверка | Наблюдаемый результат |
|---|---|
|Полная Python regression|`local.py test -q --tb=short`: **1251 passed,0 skipped,7 warnings,986.12s**. Включает provider/refund bounds, actual0020→0021 preservation, signed financial intake/application, partial/full/dispute, ordering fence, financial dispatch/late proof, actual authority waits и cold commands/jobs recovery; существующие B/C/D/E/F сценарии также включены|
|Последний restore checker|После baseline исправлено сравнение PostgreSQL CHECK: pg_dump/restore flatten ассоциативный AND, при сохранении mixed AND/OR grouping и literals. Финальные58 checker tests прошли0.75s; затем final checker+harness **84passed,0skipped,9.12s**, включая actual SQL aggregate/cleanup regression. Actual encrypted restore ниже подтверждает последнюю версию. Десять новых Boolean comparison cases не входят в1251 baseline|
|UI и build|После исправления accessible label поля суммы: **168/168,2.0min**; отдельно24 refund UI cases24.0s. RU/EN, exact minor units, confirmation/cancel, frozen replay/CAS, unknown/failure reserves, won hold, role/context clearing и default-off history. Финальный production build прошёл|
|Actual browser/API/jobs|Первый общий run:4 passed/1 failed,1.3min; payment10.9s,foundation7.8s,identity21.9s,Inbox15.9s прошли. Новый refund test читал reservation раньше завершения route.fetch fault. Добавлен explicit fault completion barrier; финальный refund repeat **1/1,51.5s** (scenario50.2s): RUB/USD funding, реальная потеря browser HTTP response после201, прежний key/body, partial success, confirmed failure/released reserve, replacement full refund, dispute opened→won с retained hold, scoped billing_viewer/reload/390px EN. RU desktop/EN narrow screenshots просмотрены, overflow отсутствует, auth/factor/key forms закрыты|
|Nonempty encrypted restore0021|**a8186e909c0c437daaf3fe5771281b5e**:63tables/2421rows/50FORCE RLS; все canonical hashes и snapshot/encrypted roundtrip совпали. Новые6таблиц непустые: refund attempts4/facts2/dispute facts2/blocks2/fake refunds4/fake disputes1. Проверены10triggers,7PUBLIC EXECUTE revokes,5sealed SECURITY DEFINER с fixed search_path/owner,10scoped FK, exact4role grants/RLS/context reset, rollback balance/provenance/time/event/pair probes и forward replay. Source unchanged; exact marked target DB removed. Роли существующего локального кластера; off-site/rekey/production recovery не проверены|
|Owned launcher lifecycle|Все5 наблюдавшихся app PID7512/15816/9504/15860/9172 отсутствуют; ports8000/5173 свободны. Windows termination/reaping, не доказательство graceful live-provider drain|
|Owned-process smoke|Clean`e02afa6`/schema0021 run**6f58e869e1a84d848fb22bb97c6e42ac**:2API+2jobs, round-robin15requests perAPI, **30/30 PASS**,10.0/s,0errors/loss/duplicates, all30provider_accepted/committed usage/signedwebhooks, quota30committed/0reserved. APIp95107.812ms, webhook creation-to-sink upper-boundp95113.229ms, drain0.520s. Все4 own PID1908/13380/14972/16508 отсутствуют. Exact workspace/user rows0 и encrypted fixture checkpoint отсутствует; все63source fingerprints совпали с pre-smoke encrypted snapshot. Fake effects выключены в child whitelist. Это messaging regression; прежний1000-account capacity gate остаётся FAILED/open|
|Static/schema checks|Финальные Ruff и cached diff checks прошли; `local.py exec -m messenger_platform_api.migrate --check`: No new upgrade operations detected. Public default-off OpenAPI обновлён с financial GET; fake mutation routes не публикуются|

Промежуточные неуспешные результаты не считаются pass:0021 PL/pgSQL CASE compile
ошибка откатилась до0020; provider UUID helper не принимал asyncpg UUID subclass;
historical trigger snapshot имел collision по одинаковому tgname; dispatch fixture
использовал неверные chat/text/generation; API denial fixture сравнивал journal до
своего разрешённого account setup; UI13failures/155passes были до label fix.
Первые restore attempts удалили свои marked target DB; отличие CHECK deparser
устранено без удаления условий или смешанной Boolean группировки. Неизменённый
backend подтверждён full baseline; последняя checker версия — focused и actual restore.

Протокол: [billing-refunds](billing-refunds.md). Следующая D реализация:
[notes/mentions/labels/saved replies/search/unread/needs-reply](inbox-collaboration-next-plan.md).

## Исторический payment срез0020

Все payment/provider/receipt fixtures синтетические. Fake billing включается явно
только в development/test; real payment, merchant sandbox и live messaging не проверялись.
Полный baseline ниже завершён до последнего изменения worker fault classification
и новых тестов этого изменения. Его нельзя считать проверкой этих поздних изменений.

| Проверка | Команда / область | Наблюдаемый результат |
|---|---|---|
|Полный Python baseline на0020|`.venv/Scripts/python.exe scripts/local.py test -q --tb=short`|1013 passed,0 skipped,2 warnings,687.14s (2026-10-11). Includes immutable invoice/server amounts, cookie owner authority, independent fake truth, signed encrypted raw intake, paid facts/activation, period/capacity/cancellation, lost response/cold jobs recovery, migration/RLS/role checks и reflected cleanup с непустыми invoices. Последние worker fault tests и actual SQL schema regression добавлены позже и сюда не входят|
|Совместный payment/cleanup regression до worker guard|`local.py test tests/test_billing_payment_migration.py tests/test_billing_fake_provider.py tests/test_billing_checkout.py tests/test_billing_payment_authority.py tests/test_billing_payment_recovery.py tests/test_load_harness.py -q --tb=short`|135 passed,93.35s. Actual PostgreSQL0020 preservation/roles/RLS/immutability, provider/intake commit-before-ACK and rollback, checkout/paid application, authority waits, recovery/fairness и load fixtures. Run предшествует последнему worker fault guard и позднейшему расширению existing cleanup test непустыми invoices; последнее расширение включено в1013 baseline|
|Payment authority и cold recovery|`local.py test tests/test_billing_payment_authority.py tests/test_billing_payment_recovery.py -q --tb=short`|23 passed,17.95s: merchant FK waits recheck revocation/key rotation before raw ACK/create/confirm commit; role identity/membership/catalog attributes; current unknown intent after20 old pending attempts, own receipt behind101 foreign mapped receipts, два actual cold jobs процесса с одним paid fact/application|
|Console build и payment mock UI|`npm --prefix apps/console run build`; `cd apps/console; npx playwright test`; focused Billing/payment files|Build passed; full144/144,1.7min до notice-only RU/EN fix; final focused61/61,39.2s после fix. Default-off financial effects, safe integer/UTC/price snapshots, frozen checkout/invoice binding, polling/CAS replay, denied context clearing и shared cancellation/payment mutation locks covered. Stable notice keys меняют feedback при RU/EN переключении. Mock /v1|
|Последний payment worker guard и actual SQL schema regression|`local.py test tests/test_billing_checkout.py tests/test_billing_payment_worker_faults.py tests/test_billing_payment_recovery.py -q --tb=short`|47 passed,63.32s после исправления SQL-cause privacy. Затем actual SQL schema case с финальным traceback assertion отдельно1 passed,3.67s. Includes27 worker fault cases,17 checkout и3 recovery: revoked merchant не блокирует queued simulator send; bounded retry, strict method failure и programming/SQL fatal errors безопасны; invoice после actual SQL failure можно восстановить без второй оплаты. Последние27+1 cases не входят в1013 baseline|
|Metadata drift на0020|`local.py exec -m messenger_platform_api.migrate --check`|No new upgrade operations detected (2026-10-11)|
|Actual browser на0020|`npx playwright test --config playwright.e2e.config.ts`|4/4 passed51.5s: identity/recovery22.0s, two-operator Inbox15.0s, foundation5.7s, payments7.6s. USD purchase остаётся unpaid до явного confirmation, затем applied; paid renewal ждёт period, cancellation/reconcile сохраняет paid_unapplied без второй активации; invoice snapshots и viewer read-only проверены. После notice-only fix payment повтор1/1 passed8.1s; final RU1440/EN390 screenshots просмотрены, overflow/secrets отсутствуют|
|Nonempty encrypted restore на0020|`local.py exec scripts/backup_restore_check.py`|Backup e0f312b560f542eb80cc6c7d73d6d87c:57 tables,1769 rows,44 FORCE RLS; encrypted archive/manifest, snapshot-consistent canonical hashes и migration replay совпали. Все8 payment tables непустые: invoices/attempts/facts/mappings/objects/events/raw по4, merchant1. Проверены определения и rollback mutation probes7 guards, deferred scoped current-intent FK, exact grants/role attributes, tenant/merchant context reset. Source unchanged; marked temporary DB removed. Роли того же кластера; off-site/rekey/production recovery не проверены|
|Launcher lifecycle на0020|Owned local API/jobs/console/mail после actual browser|Наблюдались5 собственных app children; после Ctrl+C все5 PID отсутствуют и listeners8000/5173 отсутствуют. Windows termination/reaping, не claim graceful live-provider drain|
|Owned-process smoke на0020|`.venv/Scripts/python.exe scripts/load_simulator.py --run --profile smoke --api-workers 2 --jobs-workers 2 --api-routing round-robin`|Run988a14561fae4f4d85a841b8e937b58b на clean0ec0a67/schema0020: PASS30/30,15 perAPI,10.0/s; allstored/provider_accepted/committed usage/signedwebhooks,0errors/loss/duplicates/reservations. Period/quota committed30/reserved0; APIp95121.477ms, webhook creation-to-sink upper-boundp9588.795ms, drain0.541s. Все4 own PID отсутствуют, exact workspace/user rows0 и encrypted checkpoint отсутствует. Read-only post-cleanup fingerprints/counts всех57source tables совпали с pre-smoke encrypted snapshote0f312b5…; browser/payment fixtures сохранены. Fake effects выключены в child whitelist; это малая messaging regression, не100/1000-account capacity или payment-load/live proof|

Invoice/attempt/current intent и actor-bound journal фиксируются одной transaction
под subscription guard; provider I/O начинается после commit, вне tenant/IAM locks.
Stable key восстанавливает один independent provider object;
signed raw intake подтверждается только после commit. Immutable paid fact требует
сверки provider truth, protected tenant mapping и invoice money. Renewal ждёт target
begin, capacity не удаляет accounts/members, obsolete/canceled/expired intent сохраняет
`paid_unapplied`; failed payment не создаёт paid fact. Old-period reserves/late
settlement остаются связаны с исходным period. Refund/dispute/chargeback, proration,
scheduled downgrade/provider costs/admin и sandbox/live остаются открыты;
полный goal A–F остаётся active.

Промежуточный payment full run дал1 failed/989 passed: reflected metadata cleanup
потерял `use_alter` hint для current-intent FK и нарушил порядок удаления load fixtures.
Cleanup теперь сохраняет оба period/intent hints, flushes deferred FK effects и
восстанавливает immutable guards в той же transaction; subsequent1013 baseline
включает actual непустые invoice rows и guard assertions. Неуспешный run не считается
pass. Предшествующие focused попытки с teardown errors также не являются успешной
проверкой; повторный совместный135-run прошёл после исправления deferred-FK cleanup.

Первый final worker/schema subset дал74 passed/1 failed,83.08s: actual PostgreSQL
ProgrammingError выявил, что ASGI middleware восстанавливает private SQL cause,
несмотря на `raise ... from None` внутри exception handler. Provision теперь
сохраняет invariant flag и поднимает fixed error после выхода из DB exception scope,
чтобы отсутствовал и private `__context__`; SQL regression дополнен actual traceback
privacy assertion. Повторный47-case checkout/worker fault/recovery subset прошёл;
финальный traceback assertion отдельно прошёл1case. Промежуточный неуспешный
результат не считается pass. Strict once failure проверен методом Worker;
два actual cold jobs процесса отдельно подтверждают успешный once recovery.

Первая backup попытка остановилась при JSON serialization manifest до создания
restore DB: PostgreSQL `char` для trigger enabled-state вернулся bytes. Явный cast
в text сохраняет catalog comparison и JSON type; последующий полный restore выше
прошёл. Неуспешная попытка не является pass, исходная база не менялась.

## Исторические результаты foundation0019 и предыдущих срезов

Записи ниже сохранены с исходными schema/run/commit evidence. Их числа и timestamps
не переносятся на поздние0020 changes; ранее неуспешные capacity/smoke runs остаются
неуспешными.

| Проверка | Команда | Наблюдаемый результат |
|---|---|---|
|Billing migration and resource authority|`local.py test tests/test_billing_migration.py tests/test_billing_allocations.py tests/test_billing_connections.py -q` via focused checks and fullsuite|Actual0018→0019 preserves old IDs/hashes/outbox/usage/quota, finite legacy backfill and RLS/FK/immutable boundaries. Concurrent caps, actor replay, invitation→membership seat transfer, role/revoke rollback, finite deadlines, verified mock MAX reservation/identity/expiry/cancel/reconnect and savepoint rollback covered; no real payment/provider claim|
|Billing cancellation and original-period accounting|`local.py test tests/test_billing_api.py tests/test_billing_usage.py -q` via focused checks and fullsuite|Cookie-only role/MFA/CSRF/strict-CAS/replay, committed expired-state conflict, original-session logout at actual guard wait; old-period reserve settlement after rollover, duplicate unknown receipt and already-started MAX proof versus suspension, queued/prepared denial and maintenance expiry covered|
|Final authority/lock regression|`local.py test tests/test_identity_touch_races.py tests/test_billing_workspace_lock_order.py tests/test_billing_allocations.py tests/test_billing_api.py tests/test_billing_usage.py tests/test_identity_races.py tests/test_session_bootstrap.py tests/test_mfa_recovery.py -q --tb=short`|150 passed156.54s. Session touch cannot revive actual held-row revocation/absolute/idle expiry; exact workspace/subscription/FK overlap commits both writers; past_due and scheduled grace cancellation materialize one expiry/version/journal|
|Invitation observer compatibility|`local.py test tests/test_invitation_mail.py tests/test_invitation_races.py tests/test_send_authorization_races.py -q --tb=short`|37 passed65.13s. Six old race observers were updated for the real FOR NO KEY UPDATE workspace mutex; exact backend wait proof and request drain replace SQL-text-only signals. Logout/reset still prevents stale create/revoke/accept; no production behavior weakened|
|Python contracts/onboarding/IAM/recovery/inbox/billing/API/worker/RLS/transport/email/MAX|`.venv/Scripts/python.exe scripts/local.py test -q --tb=short`|904 passed,0 skipped,562.48s (2026-10-11),118 additional checks since Inbox baseline. Includes final subscription/period/slot/seat, cookie cancellation, original-period settlement, MAX onboarding/dispatch deadlines, actual workspace/FK and session-touch races. Two known warnings: Starlette/httpx and intentionally insecure TLS1.1 negative fixture|
|Inbox identity/linkage and dispatch policy|`local.py test tests/test_inbox.py tests/test_inbox_max_dispatch.py -q` through finalfullsuite|19 linkage/API/policy/boundary checks and2 actualPG MAX takeover checks included in904. Typed user/chat/account/tenant separation, deterministic sequence/cursors, history excluded from live preview, replay/dedup/rollback; queued/prepared takeover blocks I/O and releases reservation, started POST keeps validated result/one usage|
|Inbox control and read authority|`local.py test tests/test_inbox_control.py tests/test_inbox_read_races.py -q` through finalfullsuite|55 control checks and28 actualPG read races included in904: CAS claim200/409, actor-bound replay, target role/scope/session/expiry, append-only journal/audit; all6 new/legacy read routes revalidate member/key/scope after actual blocker waits, logout while query waits and DB-clock key expiry. Events-only key remains compatible; API key never advertises cookie-only reply|
|Inbox actual migration|`local.py test tests/test_conversation_migration.py -q`|2 passed,0 skipped,2.49s; then included in904. Marked owned scratchDB actual0017→0018: old messages/hashes/outbox/usage/attempts/events/audit/quota unchanged, equal-time stable order, live/history projection, scopedFK/RLS/runtime/identity roles and append-only journal; scratchDB removed|
|Invitation mail and IAM|`.venv/Scripts/python.exe scripts/local.py test tests/test_invitation_mail.py tests/test_invitations.py -q`|21 passed,30.74s; rollback, RLS, concurrent claims, revoke/accept/issuer/expiry, stale lease, uncertain retry, failed local disk, physical I/O outside locks; create/revoke blocked by logout/reset after workspace lock|
|MAX prototype identity/text/incoming|`.venv/Scripts/python.exe scripts/local.py exec -m pytest tests/test_max_identity_transport.py tests/test_max_text_transport.py tests/test_onboarding.py tests/test_contracts.py -q`|247 passed,4.11s; bounded body/depth/UTF8/JSON, TLS/redirect/proxy/deadline, int64 destinations, uncertain send and stream cleanup. Mock only, ordinary sending disabled|
|MAX protected connections|`local.py test tests/test_max_connections.py -q`|25 passed,31.32s; actualPG encrypted context/global ownership, role/RLS/FK boundaries, claim recovery, TTL/cancel/session/generation races and rollback|
|MAX durable dispatch + prior worker locks|`local.py test tests/test_max_dispatch.py tests/test_worker.py tests/test_message_lock_order.py -q`|51 passed,24.27s:35 dispatch (13 pure+22PG),16 priorworker/lock checks; HTTP outsideSQL, prepared recovery, started unknown/no resend, bounded late evidence, authorization/TTL/token/connection/lease checks, conservative2/s pacing and healthy-account fairness|
|MAX raw ingress|`local.py test tests/test_max_raw_ingress.py -q` plus finalfullsuite|Initial50 passed,24.47s; narrow pool-exhaustion503 addition passed12 pure checks; current51 all included in final680. Commit-before-ACK, strict auth/body/context, raw/semantic/cross-generation dedup, encoding classification/legacy ciphertext, quarantine, rollback/storage503 and tenant/role/race boundaries|
|Protected MAX vertical and send revocation|`local.py test tests/test_send_authorization_races.py tests/test_api.py tests/test_max_vertical.py -q` plus finalfullsuite|23 passed,30.29s before additional explicitTTL/quota case; finalfullsuite includes15races+7API+2vertical. Actual cookie/MFA→MAX attempt→mock/me→connection→accepted command→worker→validated receipt→signed customer delivery→authenticated incoming/dedup/quarantine; actual reconnect duringPOST fences late proof and reserve. No live providerHTTP|
|Destination/hash upgrade|`local.py test tests/test_destinations.py tests/test_destination_migration.py tests/test_api.py tests/test_provider_inbox.py -q`|37 passed,13.67s at initialCcheckpoint; finalfullsuite repeats. Own temporaryDB actual0012→0013 upgrade preserves legacy storedhash/version1 and exact/typedchat replay despite disconnect/fullquota; IDs>2^53/negative/business remain strings; user never fillschat_id|
|Actual mail worker processes|`.venv/Scripts/python.exe scripts/mail_worker_smoke.py --run`|2026-10-11 run1206417847e644469a15a1579bf40662: two actual base-Python children exit0/0, one scoped identity delivery and one tenant invitation,2 local files,2 terminal ciphertexts cleared, own fixtures removed; SMTP forcibly off|
|Scoped identity worker CLI|`.venv/Scripts/python.exe scripts/local.py test tests/test_local_mail_env.py -q`|10 passed,0 skipped,1.84s after full suite; --user-id requires --once and valid UUID; adoption+dispatch receive same scope. Actual PostgreSQL A delivered while B pending token mail and legacy notice remain exactly unchanged, no B outbox adoption/file|
|Actual local launcher lifecycle|`.venv/Scripts/python.exe scripts/local.py up` then Ctrl+C|2026-10-11 at0019: observed5 children API/jobs/identitymail/invitationmail/direct Node Vite, ready/console HTTP200. After Ctrl+C all5 PIDs absent and no8000/5173 listener. Windows terminate/reap check; no claim of graceful provider drain|
|Owned process load harness|`.venv/Scripts/python.exe scripts/local.py test tests/test_load_harness.py -q --tb=short`|26 passed,8.57s (2026-10-11); shared/dedicated API listeners, per-target accounting, real child startup/exit/socket release, shard isolation, resource measurement semantics and partial checkpoint fault cleanup. Actual PostgreSQL finite billing fixtures send/settle4 messages, retain period links, produce exact JSON integer aggregates and remove only owned rows with immutable trigger restored|
|MFA recovery and IAM|`.venv/Scripts/python.exe scripts/local.py test -q tests/test_identity.py tests/test_identity_races.py tests/test_session_bootstrap.py tests/test_mfa_recovery.py`|49 passed, 58.94s; one-use codes, concurrent recovery/confirmation, last-code replacement, current-session/password recheck, CSRF/user/DB-role isolation, notification failure and rollback|
|Lint|`.venv/Scripts/python.exe -m ruff check .`|All checks passed|
|Console|`npm --prefix apps/console run build`|TypeScript + Vite8.3.1 build passed|
|Browser mock UI|`cd apps/console; npx playwright test`|124 passed, Edge channel msedge,1.4min (2026-10-11), including41 Billing and17 Inbox cases. Billing validates bounded JSON shapes/safe integers/UTC/money, preserves frozen key/body until confirmed same-subscription cancellation, keeps newer polled state on replay, joins slow initial/manual/poll reads and clears denied contexts. Existing identity/access/webhook/Inbox RU/EN checks pass|
|Real local browser vertical|`cd apps/console; npx playwright test --config playwright.e2e.config.ts`|3 passed,49.3s (2026-10-11), actual API/PostgreSQL/jobs/local mail/browser at0019. Existing identity/recovery and two-operator/two-tenant Inbox scenarios pass. New Billing: exact7-day2-slot/3-seat trial, third account409, stop retains slot, deallocate preserves transcript, slot reuse, usage1, owner cancellation/version/reload and billing_viewer without account/message/usage queries or mutations. After neutral Billing sidebar copy: focused41 mock checks26.0s, build and actual Billing1 passed8.2s; safe RU desktop/390px EN screenshots reviewed|
|WA lab|`cd apps/connector-whatsapp/engine; npm test`|9 passed; mocked SDK, no browser/provider access|
|SDK import|Installed whatsapp-web.js Client(NoAuth) construction|Passed; browserStarted=false|
|Full HTTP smoke|`.venv/Scripts/python.exe scripts/smoke.py`|2026-10-11:2 tenants,2 sends,2 verified signed webhooks; foreign GET404; replay same ID; conflict409;5.312s; acceptance47/15ms (two samples, no capacityclaim)|
|PG runtime|`postgres --version` + init/migrate|PostgreSQL18.6; separate NOSUPERUSER NOBYPASSRLS non-owner runtime; FORCE RLS|
|Dependency audit|engine `npm audit --json --registry=https://registry.npmjs.org`|WA9 high on 2026-10-07, 0 critical/moderate; remediation research ongoing, real engine remains gated. Historical console audit: 0 vulnerabilities on 2026-09-29|
|Migration drift|`.venv/Scripts/python.exe scripts/local.py exec -m messenger_platform_api.migrate --check`|No new upgrade operations detected; tenant/inbox/identity/MAX/billing metadata at revision0019 (2026-10-11)|
|Encrypted restore|`.venv/Scripts/python.exe scripts/backup_restore_check.py`|2026-10-11 backupb922dabd6efd4815943d32d291eabb58:49 tables,1284 rows, canonical hashes match; snapshot-consistent separate restore DB at0019,36 FORCE RLS, runtime/identity/email/MAX/Inbox/billing role boundaries and migration replay verified. Includes2contacts/28conversations/10control changes; billing20subscriptions/20periods/26account/24seat allocations/12changes. Runtime catalog SELECT-only, journals append-only and immutable triggers enabled. Source unchanged, temporary DB removed; synthetic only, no nonempty live MAX rows|
|Load smoke after lock-order fix|`.venv/Scripts/python.exe scripts/load_simulator.py --run --profile smoke --api-pid <observed PID>`|2026-10-07 run0d1a36bf72c446b3b79850d0db715d9c: 30/30 sends stored/provider_accepted/usage committed/signed webhooks; no loss/errors/reservations; API p95 32.069ms, webhook upper-bound p95 83.404ms|
|First full target, before scheduler/TLS/quota improvements|`.venv/Scripts/python.exe scripts/load_simulator.py --run --profile target --api-pid <observed PID>`|2026-10-07 run53d0866addc64382a43b58798c4819a0: FAILED performance; 24,000/24,000 accepted and stored, no lost acknowledged IDs; API p95 about 3s, burst 99.607/sec, pending sends after300s drain. See capacity-report.md|
|Owned-process HTTP smoke|`.venv/Scripts/python.exe scripts/load_simulator.py --run --profile smoke --api-workers 2 --jobs-workers 2`|2026-10-08 run1e4bc2e0d11f4774bff2a00e234c10f2: PASS,30/30 accepted/stored/provider_accepted/signed webhooks; API p95 28.349ms, webhook upper-bound p95 72.595ms; own processes/fixtures cleaned|
|Second full target, shared Windows API listener|`.venv/Scripts/python.exe scripts/load_simulator.py --run --profile target --api-workers 4 --jobs-workers 4`|2026-10-08 run3d36f63cb02d49dc8c02e6be13772b46: FAILED error/latency/throughput checks;23,999/24,000 requests accepted, all accepted persisted/processed/usage committed/webhooks acknowledged,0 lost/duplicate; baseline62.726/sec,burst59.768/sec,API p95 4422/3349ms,webhook upper-bound p95 462.608ms; drain2.226s; own processes/fixtures cleaned. See capacity-report.md|
|Dedicated-listener smoke|`.venv/Scripts/python.exe scripts/load_simulator.py --run --profile smoke --api-workers 2 --jobs-workers 2 --api-routing round-robin`|2026-10-08 run9b6181fccfe1485cb510938b36ddb729: PASS30/30,15 per API; API p95 58.984ms, webhook upper-bound p95 55.796ms; own processes/fixtures cleaned|
|Third full target, explicit request distribution|`.venv/Scripts/python.exe scripts/load_simulator.py --run --profile target --api-workers 4 --jobs-workers 2 --api-routing round-robin`|2026-10-08 run46ee4f0120c04b719ce051ba829ce640, clean021cec3: FAILED requested-rate check only;24,000/24,000 accepted/stored/provider_accepted/usage committed/webhooks acknowledged,0 errors/loss/duplicates,6000 per API; baseline99.998/sec,burst206.123/sec; API p95 35.008/125.316ms,webhook upper-bound p95 530.613ms; pending-send peak16,075,drain202.886s; own processes/fixtures cleaned|
|Owned-process smoke after MAX/admission integration|`.venv/Scripts/python.exe scripts/load_simulator.py --run --profile smoke --api-workers 2 --jobs-workers 2 --api-routing round-robin`|2026-10-11 rune28dcda660674617b5ede1dd50b9f161, clean d945f74/schema0017: PASS30/30,15 perAPI, allstored/provider_accepted/usagecommitted/signedwebhooks,0errors/loss/duplicates/reservations; rate10.0/s, APIp9567.954ms, webhookupperboundp9562.560ms, drain0.516s; owned4processes reaped and exactfixturesremoved. Smallsynthetic smoke, not1000-accountcapacity orliveMAXproof|
|Owned-process smoke after shared Inbox integration|`.venv/Scripts/python.exe scripts/load_simulator.py --run --profile smoke --api-workers 2 --jobs-workers 2 --api-routing round-robin`|2026-10-11 run8d951f367ba94a3d94cbb77b694d2ff6, clean e82a771/schema0018: PASS30/30,15 perAPI, allstored/provider_accepted/usagecommitted/signedwebhooks,0errors/loss/duplicates/reservations; rate10.0/s, APIp95121.017ms, webhookupperboundp95111.685ms, drain0.511s. Four owned processes reaped; reflected FK cleanup removed only this run's fixtures, including new Inbox tables. Small synthetic regression, not1000-accountcapacity orlivechannelproof|
|Owned-process smoke after billing foundation|`.venv/Scripts/python.exe scripts/load_simulator.py --run --profile smoke --api-workers 2 --jobs-workers 2 --api-routing round-robin`|2026-10-11 run710ed6870c584f3da6eccf3fd679a1c8, clean42bfafd/schema0019: PASS30/30,15 perAPI; allstored/provider_accepted/usagecommitted/signedwebhooks,0errors/loss/duplicates. Period and quota both committed30/reserved0; rate10.0/s, APIp95118.450ms, webhookupperboundp95111.348ms, drain0.533s. Four owned PIDs absent after stop/reap; exact fixtures removed and encrypted checkpoint absent. Small synthetic regression;1000-account gate remains open|

Smoke acceptance samples47ms/15ms являются двумя наблюдениями, **не p95/нагрузочным
измерением**. Они не подтверждают100/1000 accounts или SLA. Synthetic provider_accepted
означает результат симулятора; сообщений в MAX/WhatsApp не было.

Первый post-billing smoke31dc183a1b2f4620a5ac66b5ad6bcde9 на clean78f89bb
принял30/30, но завершился TypeError при сохранении JSON: SUM(BIGINT) вернул
Decimal. Этот запуск не считается pass; финальные delivery/usage/latency результаты
не восстановлены из checkpoint. До повтора отдельно проверено: четыре его PID
отсутствуют, собственных workspace/user rows0, encrypted checkpoint удалён.
42bfafd преобразует агрегаты в точные Python/JSON int; actual PostgreSQL regression
и последующий полный process smoke выше подтверждают исправление. Backend904 suite
и UI не повторялись после изменения только формата load report.

UI tests mock /v1: screenshots `work/console-webhook-management.png` and
`work/console-webhook-management-mobile.png`. Полный HTTP smoke использует
настоящие API/processes/PostgreSQL/jobs/loopback HTTP; JSON report `work/http-smoke.json`.
Secrets отсутствуют в отчётах; synthetic credentials остаются только в игнорируемом work.

Reviewed actual Inbox screenshots: `work/inbox-real-e2e.png` and
`work/inbox-real-e2e-narrow.png` (390px viewport, no horizontal overflow).
Both contain only synthetic thread/message evidence; MFA/password/key forms are closed.
Both actual launcher runs for Inbox observed five owned application children;
after Ctrl+C every observed PID was absent and ports8000/5173 had no listeners.
This is Windows termination/reaping, not a claim of graceful real-provider drain.

Промежуточные D fixtures были исправлены до финального полного прогона: прежний
operator fixture не имел all_accounts scope; scratch migration fixture сбрасывает
cached SELECT* plan перед ALTER; rendered webhook Python example запускается из
apps/console, как требует его relative path. Успешный781-run предшествовал пяти
дополнительным BIGINT/StrictInt checks; текущий904-run включает их все.

Промежуточный full run C дал1 failed/673 passed: прежний quota-race fixture ожидал,
что8 отправок одним API key одновременно дойдут до quota barrier. Admission теперь
удерживает authorizing key lock до commit; fixture изменён на8 независимых scoped keys,
чтобы реально проверить конкуренцию accounts за2 оставшихся workspace slots. Также
добавлена финальная проверка session/key expiry/TTL после quota wait с rollback.
Повторный полный run выше прошёл680 checks; неуспешный результат не считается pass.

Не выполнены: live QR/identity/send/receive, Docker builds/Compose, production/off-site restore,
successful 1000-account capacity gate, soak, real browser capacity, real payment sandbox, production security audit.
WA lab background startup smoke был отклонён автоматической проверкой Start-Process/Stop-Process
с причиной `blocked by policy`; вместо этого HTTP boundary подтверждён Node integration tests.

Portable PostgreSQL: официальный PostgreSQL Windows download указывает на EDB; скачанный
EDB18.6-4 Windows archive SHA256:
`1df55002afe95b945d934c078b13e82c1603fa546731e511d068aa983b4ead28`.
Это pin скачанного по TLS артефакта, не отдельная подпись производителя. Извлечены только
bin/lib/share с ZIP CRC/path confinement; pgAdmin/StackBuilder не запускались.
