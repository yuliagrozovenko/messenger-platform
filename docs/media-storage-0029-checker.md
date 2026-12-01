# Проверка storage authority на head 0029

`scripts/media_storage_0029_check.py` — отдельная версия checker для 0029.
`scripts/inbox_storage_check.py` и его literal pins 0028 не меняются. Выбор
checker делается по точному `alembic_version`, без fallback при ошибке новой
проверки. Исходники подготовлены source-only; автор этой части не запускал
Python, тесты, SQL, миграции или backup/restore. Приведённые ниже actual
проверки отдельно выполнил root на принадлежащем задаче изолированном clone.

## Происхождение pins и состояние gate

`scripts/media_storage_0029_catalog.py` содержит литеральный снимок каталога,
а не импорт current SQL/migration. Источник — предоставленный root безопасный
schema-only artifact `work/media-0029-actual-protection-catalog-third.json`,
SHA256 `b720ea63f4b3921daa9bdf3ac999f86fac07cbf6879426d7145eff96a69f14b1`.
Источник не содержит source rows, cookie, plaintext, ciphertext или keys.

Pins включают все 16 защищённых таблиц, 43 функции с двумя SHA256 (полное
определение и тело), точные интерфейсы/types/header/search_path, 60 triggers,
31 policies, 240 constraints, 33 indexes и 184 columns. CHECK сравниваются
только через переданный reviewed Boolean-tree normalizer; текст FK/index/
trigger/function остаётся точным. 12 старых функций дополнительно сравниваются
с literal 0028 definition hashes. Старые constraints, triggers, indexes и columns
также отдельно сверяются с 0028 pins; исключение — единственный намеренно
заменённый `media_resource_usage:ck_media_resource_bounds`, для которого
обязателен точный pin 0029. Новая версия не подменяет CHECK фиктивным старым
текстом, чтобы пропустить strict validator 0028.

Root включил `PINS_APPROVED = True` только после независимой actual сверки
всех семи групп с исходным b720 artifact и восьми legacy body/interface checks.
Evidence — `work/media-0029-pins-root-review-second.json`. Явное добавление
function_schema=public в header подтверждено public namespace filter исходного
collector query; прочие поля групп не удалялись и не нормализовались ради
совпадения. Первая ошибка comparison helper из-за отсутствовавшего явного
function_schema сохранена; исправлен helper, значения pins не менялись.

Одобренный catalog имеет SHA256
`8ea563fcadd247bfb503bc1e641aade7678a63ecfb411d036cdda969fcc70877`.
Approval — отдельное явное source изменение root с provenance comment.
При False validator и source audit по-прежнему завершаются с
`media_catalog_pins_not_approved`. Approval literals не доказывает прохождение
negative probes, encrypted restore или готовность M1.

## Интерфейс подключения

```python
from media_storage_0029_check import (
    storage_protections, validate_storage_protections,
    verify_media_storage_resource_meter,
)

catalog = await storage_protections(admin_connection, restricted_roles)
summary = validate_storage_protections(
    catalog, administrator, restricted_roles,
    normalize_check=canonical_check_definition,
    maintenance_login=False,  # True только после отдельного provisioning worker
)
async with admin_connection.transaction(isolation="repeatable_read", readonly=True):
    audit = await verify_media_storage_resource_meter(
        admin_connection, require_nonempty=True,
    )
    # В том же stable snapshot остаются обязательны существующая полная
    # Python reconstruction Inbox и hash/count capture всех source tables.
```

`restricted_roles` — ровно прежние четыре роли в прежнем порядке: runtime
первым, затем identity/billing roles. Checker сам добавляет два старых
maintenance principal, новый media maintenance и NOLOGIN owner. Root передаёт
текущего проверенного administrator, не читает его имя из function pins.

`storage_protections` возвращает None только при полном отсутствии всех 16
таблиц. Частично установленная схема запрещена. Validator требует head0029
и весь новый набор полей, включая extensions; прежнего collector artifact
недостаточно для прохождения новой проверки. `maintenance_login=False` —
строгий default. Только явное `maintenance_login=True` после отдельного
проверенного provisioning допускает LOGIN worker; None и не-bool запрещены.
Owner остаётся NOLOGIN при любом значении этого параметра.

Поле `revision_protections` — отдельная явная privilege delta после исходного
schema-only freeze: `GRANT SELECT(version_num) ON public.alembic_version TO
messenger_runtime`. Только runtime получает SELECT этой единственной колонки,
без table SELECT, write, MAINTAIN, REFERENCES или grant option. Collector
сохраняет полный all-grantee raw table/column ACL и effective matrix всех
восьми ролей. Требуются обычная permanent administrator-owned revision table,
отсутствие RLS, единственная живая колонка version_num, baseline owner ALL на
table и ровно один новый runtime SELECT column grant от administrator.
Migration0029 проверяет чистую baseline после неизменённого preflight0028,
выдаёт ровно этот grant и проверяет тот же postcondition также в конце upgrade.
Ни authority owner, ни maintenance не получает revision read capability.

Эта дельта не входит в 16 protected tables и не изменяет 43 function pins,
240 constraint pins или прочие старые literals. Исходный artifact third её не
содержит и не считается молча перебазированным: новый collector обязан получить
это отдельное поле заново, а root сверить actual narrow ACL после применения.

Поле `table_storage` отдельно требует для всех 16 protected relations
`relkind=r, relpersistence=p`. Это проверка durable обычных permanent tables,
которая не меняет прежние table literals. Additive preflight migration0029
проверяет старые4 после frozen preflight0028, postcondition — все16. Поэтому
перевод blob/shadow/старого meter в UNLOGGED не проходит новый gate.

`parameter_acls` содержит полные raw grants pg_parameter_acl для всех восьми
проверяемых ролей и PUBLIC; допустим только пустой список. SET/ALTER SYSTEM,
в том числе session_replication_role, нельзя получить через такую скрытую
capability. Migration дополнительно проверяет пустую boundary для runtime,
owner, media maintenance и PUBLIC до изменения схемы и в postcondition.
`ownership_boundary` считает generic ownership через pg_shdepend для всех
восьми ролей: owner допускает только функции (текущие43 проверяются отдельно),
у остальных ownership запрещено независимо от класса объекта.

Source audit требует уже открытую READ ONLY транзакцию REPEATABLE READ или
SERIALIZABLE. Он не начинает/не закрывает caller transaction, не меняет роль,
tenant context или isolation. Вне такого snapshot завершается с
`media_audit_snapshot_required`. Результаты — только безопасные фиксированные
коды и counts; checker не возвращает source rows или значения криптографии.

Backup integration должна сохранить весь новый catalog в manifest, сверить
его с actual восстановленным catalog после проверки каждого через validator,
а также отдельно сравнить до/после исходные hashes/counts. Для переносимого
сравнения нормализуются только CHECK через тот же parser и явно выбранное
administrator identity, если restore меняет владельца. Поля grants/roles/
namespaces/default ACL не удаляются ради сравнения. Имя текущей базы в
database ACL нормализовано collector в литерал `current_database`; secret
или DSN в catalog не попадает.

## Что проверяет каталог

Все защищённые таблицы принадлежат administrator и имеют ENABLE + FORCE RLS.
Проверяются все policies на этих таблицах, включая неизвестные permissive
policies других ролей, и все owner policies на прочих source/lock таблицах.
Все 43 authority functions принадлежат NOLOGIN owner, имеют точные headers,
body/definition, namespace и ACL. SECURITY DEFINER/INVOKER, immutable/volatile,
parallel, config, types и PUBLIC EXECUTE не определяются по mutable SQL.

Runtime имеет только 13 RPC EXECUTE (два прежних Inbox и 11 media), maintenance
только `media_expire_account` и `media_purge_account`. Прямой SELECT/DML на
16 защищённых таблицах запрещён всем семи не-owner principals. Проверяются
raw all-grantee table/column/function ACL, grantor, отсутствие grant option,
default ACL и owner/membership/unsafe role attrs. У owner нет LOGIN. У worker
нет role membership, функции/table/schema ownership или дополнительных прав.
Табличные ACL administrator также проверяются точно, включая MAINTAIN PG18.

Для owner и media maintenance дополнительно собираются effective privileges
по всем пользовательским namespaces, включая views/materialized views/foreign
tables, и direct grants на tables/columns/functions/schemas/types/current DB.
Разрешён только явный public footprint: owner S/I/U на защищённых таблицах,
прежний Inbox source read/meter write и bounded `UPDATE(id)` mutex grants;
maintenance не имеет table/column capability. Оба имеют public USAGE без CREATE.
Никакая неуказанная callable user-schema function не должна быть доступна
этим двум principals. Для восьми прежних PUBLIC INVOKER trigger functions из
0019/0020 есть узкий `LEGACY_PUBLIC_TRIGGER_BODIES` allowlist: public namespace,
administrator owner, zero args, plpgsql function, return type pg_catalog.trigger,
SECURITY INVOKER и точный literal body SHA256. Trigger functions нельзя вызвать
как RPC или присоединить к таблице без отдельных DDL/TRIGGER прав. Неизвестные
trigger functions и произвольные INVOKER utilities не разрешаются. Эти восемь
body literals получены один раз source-only из LF-normalized0019/0020 и затем
подтверждены root по точным actual prosrc hashes и interfaces; они не выданы
за содержимое исходного43-function artifact.
При появлении extension нужен новый reviewed literal capability contract.

Table/column/function privilege calls дополнительно обёрнуты typed CASE,
включая revision matrix: helper не зависит от порядка WHERE predicates,
выбранного planner. Column calls используют attrelid соответствующей relation;
pg_get_functiondef вызывается только для prokind=f. Это предотвращает ошибку
неверного object kind на промежуточных catalog rows, не исключая проверяемые
строки или поля из результата.

Не допускаются лишние direct grants вне public, grants на types, default ACL,
неизвестные function grants или grant options. Единственное optional изменение
provisioning — media maintenance CONNECT на текущую DB от administrator.
LOGIN worker не превращается в owner и не выдаёт ciphertext capability.

## Независимый source и arithmetic audit

Upload rows читаются keyset pages по 100, slots — не более 33 на объект.
SQL возвращает очищенный actor без cookie_hash; только наличие/shape исходного
cookie проверяется внутри SQL и возвращается bool. Checker не читает значения
ciphertext, DEK, wrapped DEK или nonce: только lengths, nullness и key identifier.
Plaintext не хранится и не читается. Диагностика не включает filenames, hashes,
actors, UUID или timestamps из проверяемых строк.

Для каждого объекта Python независимо строит все необходимые envelopes
policy1 (slots 1/4, при commit 2/3/5, terminal21, delete22, physical purge23),
проверяет точный JSON, UTF-8 canonical encoding и размер каждого <=2048 bytes.
Используется собственный json encoder с sorted keys, compact separators и
ensure_ascii=False. Epoch microseconds вычисляются целочисленно, без float.
Сумма удержанных metadata не берётся на веру из cache. Budget65536 постоянно
делится на reserved+retained; резерв metadata после delete/expiry не исчезает.

Проверяются исходный uploader binding, точные tenant/account/conversation/
upload children, admission bytes/budget/scope/history, positive bounded xid,
declared1..2MiB, PNG/TXT/profile1, SHA/key/name bounds, time relationships,
конечные версии и неизменяемые first terminal/delete receipts. Старый uploader
generation не сравнивается с current membership: законный новый delete receipt
может иметь новый generation. Historical intent/ticket actor не заменяется.
Проверяются blob scope/digest/length, AEAD envelope lengths, scan pending/
terminal binding и не более одной физической purge fact.

Восемь dimensions независимо выводятся из source facts. Payload reserved
равен D только до commit/first terminal; retained равен D до удаления ciphertext.
Objects=1, pending зависит от исходного intent, jobs=наличие immutable scan job.
Receives=1 для любого state held, включая истёкший lease или deleted upload.
Allocation и measurement обязаны по отдельности совпасть с этим результатом.

Агрегаты полного source затем сравниваются с tenant source/cache/byte meter,
account pending и global session held/measured_held. Global session <=2
проверяется по session UUID между всеми tenant. Tenant lifetime objects<=10000,
pending<=100, jobs<=10000, receives<=100; account pending<=20. Query начинается
со source union, поэтому отсутствие одновременно cache и shadow не прячет
объекты. Orphan children отвергаются отдельно. Старые Inbox cache/shadow восемь
dimensions проверяются без ошибочного hard-zero требования для новых media.

Ни `media_dimensions`, ни `media_slot_envelope`, ни `media_verify_object`, ни
SQL canonical codec не вызываются как доказательство собственных результатов.
Исторические admission cap/occupied/current-period facts невозможно заново
измерить из сегодняшнего состояния; проверяются неизменяемая запись, её
scope/FK и арифметика, а разрешённый путь её создания закреплён exact SQL pins.
Полная независимая reconstruction старого Inbox остаётся отдельным gate.

## Подтверждённый actual positive gate

Root выполнил collector/validator и source audit за 1.047s в READ ONLY
REPEATABLE READ snapshot на owned0029 clone. Evidence —
`work/media-0029-checker-first.json`. Проверены exact16 tables,43 functions,
60 triggers,31 policies,240 constraints,33 indexes,184 columns, NOLOGIN
maintenance и семь непустых media objects policy1. Отдельная независимая
reconstruction старого Inbox прошла. Все 95 source-table row hashes до/после
остались прежними. Проверяемый checker SHA256 —
`0b0050cb875d3acf48b9e4c75961e4b1044cdd96fbc8dfbfef4f6c7ae73ed0c4`;
catalog SHA256 приведён выше. Старые checker0028 и его catalog не менялись.

Этот результат подтверждает положительный путь на конкретных семи объектах.
Он не заменяет adversarial coverage и restore rehearsal; в evidence явно
сохранено `readiness=false`.

## Оставшиеся negative и restore gates

Actual SQL source/aggregate adversaries теперь выполнены ниже. Полный набор
catalog DDL negative probes ещё не закрыт и должен показать отказ при изменении body/header/type/
namespace одного старого и одного нового RPC; лишнем foreign-role policy;
unknown column/index/trigger/constraint; отключённом deferred trigger;
PUBLIC/table/column/function grant; direct и PUBLIC foreign-schema grants;
unsafe owner LOGIN/membership/default ACL; неуказанном worker capability.
Отдельно проверить отсутствие table SELECT/write на alembic_version при
работающем SELECT(version_num), отказ на PUBLIC/foreign-role revision grants,
лишней column ACL, grant option и исчезновении narrow runtime grant.
Проверить отказ на SET/ALTER SYSTEM parameter grants прямо sealed role и PUBLIC,
UNLOGGED protected relation, unexpected ownership, неявно provisioned LOGIN,
unknown invoker trigger и подмену типа/body любого legacy allowlisted trigger.
Schema-only catalog mutation tests не требуют выдавать attacker права в DB.
Отдельные rollback-only DB probes обязаны менять source, allocation и
measurement независимо, одновременно удалять обе видимые meter rows там,
где probe fixture позволяет это, и проверять, что source audit это замечает.
Нужны реальные два tenant с одной session и 2 held controls, истёкшие held
leases, historical release и nonempty purge/repeat.

Tracked `tests/test_media_storage_checker.py` теперь собирает actual catalog
один раз на собственной новой marked DB и проверяет38 Python-copy defects;
второй PG case создаёт paid Inbox receipt, real AEAD commit и pending reservation,
затем проверяет22дефекта безопасных source copies. Ignored work artifact и
скопированный целиком catalog не нужны. Отдельные7unit cases проверяют fixed
binding error channels/snapshot guards; они не являются actual SQL forgery proof.
`tests/test_storage_schema_dispatch.py` содержит31pure case строгого выбора
0028/0029 без fallback. Общий actual profile — **40passed/18.95s**,
`work/media-quarantine-pg-fourth-preservation.json`: DEV/TEST0028 unchanged,
все test clones удалены. Final checkerb7fa1f2f… с дополнительными source queries
на codec/paidreceipt/first-cleanup bindings отдельно прошёл1.110s/7objects/
95hashes unchanged (`work/media-0029-checker-second.json`).

`tests/test_media_storage_checker_sql_adversaries.py` выполнил actual SQL
corruption profile: **2passed,0skipped,17.77s**,11media+5old Inbox subcases,
`work/media-sql-adversaries-pg-first-preservation.json`. По одной реально
изменённой строке на fixed UPDATE/DELETE; LOCALreplica только для forgery,
origin до same-RR READ ONLY и вызова публичного checker. Только точный
StorageValidationError засчитывается, DML/trigger/FK errors — test failure.
Проверены independent source/allocation/measurement и matching counters,
missing-both media tenant и Inbox cache/shadow, paid-charge/canonical/topxid/
missing-terminal-charge, global held counters и3held sources в2tenant против
global cache2. Последнее — consistency proof, не isolated physical cap proof.
После каждого rollback все95counts/hashes/revision и5catalog hashes точны,
отдельные old Python и new public source audits проходят. DEV/TEST0028 unchanged,
clones удалены; исходный checker/SQL/runtime не менялись. Tiny owned preflight
отдельно подтвердил RW UPDATE→sameTX RO с видимым own-write и полным rollback.

Encrypted0029 roundtrip прошёл на backup **28885bec592b49d99e21aba3eac1c490**,
13.578s (`work/media-0029-encrypted-roundtrip-third.json`):95tables/7588rows,
все12новых таблиц непустые, saved encrypted artifact restored,80-byte sample
действительно расшифрован с reloaded encrypted test escrow;2purged blobs не
воскресли. Exact source/restore catalogs и оба source audits, revision replay,
runtime16direct-table denials и rollback delete/purgeonce/repeat прошли. Полный
frozen commit JSON независимо выведен из immutable rows и совпал до/после purge.
Marked clone удалён, source0029 и DEV/TEST0028 unchanged. Это ограниченный
roundtrip, предшествующий полному restore profile ниже.

Полный restore gate должен сохранить все95 tables и их hashes/counts,
полный новый catalog без удаления ACL/roles/defaults/namespace fields,
неизменные12 functions0028, runtime guard и оба независимых source audits.
Проверка должна охватить сохранённые commit/terminal/delete/purge receipts,
expired/deleted held controls и global session bound между tenant; восстановление
не освобождает held по clock и не воскрешает ciphertext или pending payload.
Непустой ciphertext следует реально decrypt/verify с project-only key material
и исходным immutable AAD binding, затем проверить plaintext length/hash;
проверка одних envelope lengths не доказывает сохранность DEK/KEK/AAD.
Keys и plaintext не включаются в catalog, manifest diagnostics или журналы.
Повторы replay/delete/purge должны сохранить исходные результаты и ровно одно
физическое освобождение. После bounded smoke/probes нужно снова сравнить все
source hashes/counts и catalog, сохранив исходную DEV/TEST без изменений.

Финальная backup dispatch интеграция прошла119pure checks/1.18s. Неизвестный
manifest revision запрещён до вызова callbacks, realtime catalog обязателен и
сравнивается всегда. Source audits работают в отдельном read-only snapshot,
а legacy mutation probes полностью откатываются до нового media-compatible
Inbox purge probe. Старые0028 checker literals и функции не менялись.

Root выполнил полный0029 encrypted restore на backup
**44633985f4874a1a938f290eaeb74781**, **20.579s**:
`work/media-0029-full-restore-second.json`. Все95tables/7588rows и12непустых
новых tables сохранены, все пять официальных payment/financial/collaboration/
storage/realtime callbacks прошли, source audits и decrypt/replay/purge/rollback
проверены. Дополнительный paid Inbox cleanup того же tenant оставил все
80retained media bytes неизменными. Первый full attempt23514 был double-encoding
JSON только в root controller; перед legacy callbacks сброшен его custom
codec. Source e50342d6…/helper3acac861… не менялись между попытками.
Собственные clones удалены, исходные0029/DEV0028/TEST0028 hashes и catalogs
сохранены. Final0028 regression на том же коде также прошла14.125s,
backup4528a323d7a842c195d2bfaf009bb305 с83tables/7433rows/70FORCE RLS.

Этот checker не реализует scanner proof, download, claim/reaper или worker
lifecycle. Dead-process recovery физически held receiver требует отдельного
verified process ownership/reap gate; clock expiry таким доказательством не
является. Эти оставшиеся M1 gates не закрываются фактом существования checker.
