# План интеграции backup/restore для 0030

Исходный план от 23.10.2026, локальная интеграция выполнена. Пункты ниже сохраняют
план и требования к проверке; фактические результаты и failed attempts записаны
в [verification](verification.md). Operational restore остаётся отдельным gate.
Состав схемы: **97 application tables + `alembic_version` = 98**, не 99.
Полный restore должен сохранить непустыми все **19 protected tables**:
4 authority0028, 12 media0029 и `media_process_domain`, `media_process_owners`,
`media_receive_ownership`. Количества строк берутся из actual source snapshot.

Текущий результат:159pure routing/cleanup и2actual PostgreSQL cases проходят;
дополнительный полный240-row catalogue digest после pg_restore прошёл независимое
review,18pure и4actual preservation/drift cases. Encrypted0030 archive
`bc3de879b44945e4a9f3b323caf500ff` прошёл75.734s:98tables/7651rows,19nonempty,
все5legacy callbacks, old/fresh AEAD, replay/delete/purge rollback и saved0030
migration no-op. Старый retained0029 source не подключался; новая source copy
сохранена в own inventory, restore copy удалена, DEV/TEST0028 неизменны.
Historical domain/owners/bindings не переписывались и не активировались.
Локальные архивные row fingerprints используют Asia/Novosibirsk; переносимость
между часовыми поясами не квалифицирована.

## Исходный план точек входа и изменений

| Файл / функция | Требуемая интеграция после завершения текущих профилей |
|---|---|
| `scripts/storage_schema_dispatch.py::_CHECKERS`, `select_storage_checker` | Добавить только точную revision `0030` и literal tuple19. Collector/validator брать из `media_process_0030_check`, source callback — отдельно из `media_process_0030_source.verify_media_process_storage_resource_meter`. Для0030 `requires_readonly_snapshot=True`. Проверять настоящий approval и полный interface до возврата adapter; import/interface/validation failure никогда не выбирает29/28. |
| `scripts/backup_restore_check.py::_manifest_storage_revision` | Разрешить точные строки28/29/30. Saved manifest по-прежнему обязателен для restore; `None` допустим только при первоначальном source capture. Missing/multi/unknown head и mismatch отвергать до checker callbacks. |
| `storage_snapshot_checker` | Сохранить caller-owned RO RR/serializable и single head. Передавать actual head и сохранённую revision без переименования, подмены `alembic_version` или поиска ближайшей версии. |
| `verify_storage_snapshot` | Сохранить raw schema-only catalogue в manifest, проверять все19 nonempty. В0030 вызвать напрямую `verify_storage_snapshot_0030` с полным `verify_collaboration_resource_meter`, actual administrator/4 restricted roles, `canonical_check_definition`, exact manifest и обоими nonempty flags `True`. Ни старый публичный29 wrapper, ни zero-media28 audit сюда не попадают. |
| `verify_snapshot_preservation` | Для30 сохранить все98 table counts/hashes, payment/financial/collaboration/realtime/storage catalogues и независимые Inbox/media/ownership checks. Restored CHECK сравнивать существующим Boolean-tree comparator; source-after — точное equality всех исходных каталогов. |
| `verify_collaboration_rollback_probes`, `_verify_collaboration_rollback_phase` | Добавить explicit30 phase. После всех обычных immutable/runtime-denial/bad-limit probes вернуть retained revision и сначала завершить rollback. Затем вызвать `verify_storage_purge_rollback_probe_0030` с exact manifest/admin/roles/parser/full Inbox callback. До интеграции special return был только для29: простое добавление30 в dispatcher ошибочно направило бы30 в old28 purge с zero-media premise. |
| `verify_storage_restore` | Проверять direct SELECT denial всех19 таблиц каждой из4 настоящих restricted connections, с полным RO preservation до и после. Catalogue отдельно фиксирует owner/maintenance/supervisor boundaries, включая6 supervisor RPC и отсутствие прямых table capabilities. |
| `run`, итоговый report | Добавить отдельные0030 evidence flags только после исполнения соответствующих gates; не выставлять operational/scanner/ready/download/production readiness. Сохранить exact saved-revision migration replay. |

Минимальное изменение dispatcher сохраняет dataclass и сигнатуры старых callbacks:
отдельный literal source-module mapping нужен только для30;28/29 по-прежнему берут
collector, validator и audit из своих прежних модулей. Не делать dynamic fallback
по наличию атрибута. Отдельные проверки должны обнаруживать отсутствие0030
catalogue **и** source module.

Новый RO helper возвращает только counts/head/policy, а manifest требует raw
catalogue. При первом подключении оставить его frozen interface: controller
собирает raw catalogue для manifest/comparison и вызывает helper в той же RO
транзакции, принимая повторную коллекцию внутри helper. Не передавать saved
catalogue как замену actual capture и не подменять функции collector. Удаление
дублирующей коллекции, если понадобится, — отдельное изменение после измерения.
При30 controller не должен дополнительно вызывать старый generic source branch.

## CLI и источник полного rehearsal

Реальный backup entry point — `scripts/backup_restore_check.py::run` / `__main__`.
Отдельного `scripts/backup.py` нет. `scripts/local.py` имеет общий `exec`, но не
backup command. Текущий backup CLI принимает только development
`messenger_platform` на `127.0.0.1:55432`; этот target contract сохраняется.
DEV/TEST остаются0028, default-off media и миграции не включаются этим планом.

Для первого0030 encrypted proof нужен **новый root-controlled controller**, а не
правка retained `work/qualify_media_0029_full_restore.py`. Старый controller
содержит точные0029 target/marker/frozen hashes/row totals и исторический report.
Его `capture`, `comparable`, `decrypt_sample`, `rollback_media_probe`, `run`
задают полный набор прежних gates, но не являются готовым0030 launcher.

Новый controller создаёт только собственные UUID/marker source и restore clones.
Источник должен содержать все прежние payment/refund/dispute/private/realtime
evidence, как qualified0029 full restore, затем пройти explicit upgrade30:
94 прежние data tables сохраняют hashes, а `alembic_version` ожидаемо меняется
29→30. Fresh `process_scratch` с несколькими
demo tenants достаточен для helper tests, но не заменяет полный legacy dataset.
Новые synthetic seed rows учитываются явно; прежние строки не переписываются.

Добавить actual encrypted retained media и отдельно historical dead owner + held
binding с действительно истёкшим lease. Сохранить все19 таблиц непустыми.
Для paid note/purge выбрать отдельный действующий actor/scope на tenant с
ненулевой media occupancy: historical revoked member/session не «чинить» ради
probe. Не изменять dead/held rows, timestamps, verifier, lease или generation.

## Порядок полного0030 gate

1. Проверить frozen sources, owned source database/marker, exact30 и независимые
   approved pins. В одном RO RR snapshot собрать98 counts/hashes и5 catalogue
   families, выполнить full Inbox + new media/ownership audit с обоими nonempty
   gates. Проверить retained sample AEAD и наличие прежних purged blobs без
   ciphertext/DEK. Экспортировать этот же snapshot для custom-format `pg_dump`.
2. Сохранить dump + exact0030 manifest в новом exclusive Fernet artifact;
   проверить dump SHA после повторного чтения и decrypt **сохранённого файла**.
   Fresh synthetic media key escrow хранить отдельно, зашифрованно в ignored work;
   для sample decrypt заново прочитать этот escrow. JSON/report содержит только
   counts/hashes/schema metadata, без plaintext/cookie/owner verifier/URL/key.
3. Восстановить именно saved dump в новый проверенный UUID/marker target с
   сохранением owners и ACL. Не применять `--no-owner`/`--no-acl`. В RO RR проверить
   exact saved head30, все98 hashes,5 catalogue families, full source arithmetic,
   actual stored sample decrypt и отсутствие resurrection purged bytes.
4. Запустить все5 официальных restore callbacks: payment → financial →
   collaboration → storage → realtime. Сохранить их настоящие restricted roles,
   tenant/merchant context reset, immutable guards, bounded compaction и counters.
   Collaboration30 выполняет ordinary RW phase с rollback, затем отдельный
   `media_process_0030_restore_probe.verify_storage_purge_rollback_probe_0030`:
   pre RO full audit → paid receipt/birth/xid + first physical purge + repeat zero
   в отдельной rollback-only RW phase → post RO full audit. Сохраняются4 media
   dimensions и complete hashes всех3 ownership sidecars. Caller дополнительно
   сравнивает все98 saved rows и все каталоги до/после каждого mutating callback.
5. Перенести оставшийся media gate из qualified29 controller явно: immutable
   commit replay, rollback delete/purge, exact retained-byte release и repeat
   no-op, без изменения historical ownership. У bound30 mutators нельзя вызывать
   disabled unbound29 claim/release/commit. Read-only replay и delete имеют свои
   реальные текущие сигнатуры. Новая receive/owner capability для restored copy
   не создаётся. JSON wire contract перед legacy callbacks вернуть к native
   asyncpg; прежний custom JSON codec приводил к double-encoding и23514.
6. Выполнить `messenger_platform_api.migrate --revision <saved 0030>` только на
   restore clone и доказать no-op98-row/catalog/source preservation. Никогда не
   replay `head`; этот же код должен сохранить checkpoint28 при source tree30.
7. Закрыть все свои connections и дождаться своих dump/restore/migration workers
   до clone cleanup. Проверить exact marker и отсутствие own clients перед DROP,
   доказать отсутствие clone. Заново RO-сравнить source counts/hashes/catalogues
   строго, а также protected DEV/TEST0028 baselines. Только затем публиковать report.

RO helper использует одну caller-owned read-only транзакцию без собственного
таймера: nested savepoints допустимы, commit/reopen — failure. Paid probe получает
idle connection и сам открывает pre-RO → RW с rollback → post-RO транзакции под
одним исходным proof budget≤60s и отдельным cleanup-only limit≤5s. Timeout/cancellation
не создаёт новую proof attempt или свежие60секунд. Native subprocess worker futures должны быть shielded и settled
до DROP; текущий generic `command` использует `to_thread`, поэтому cancellation
этого controller требует явного settlement, а не одного отменённого await.
Фиксированные private errors не выводят сырой pg_dump/pg_restore/SQL stderr.

## Historical identity и незакрытый operational gate

Restored active domain сохраняет source database OID/name, owners и held leases.
Это корректная historical source evidence и обязательный предмет row equality.
В другой базе auth/mark-dead/discover/reap/retire отвергают такую domain identity;
activate отказывается работать при owners/bindings/held rows. Structural restore
должен пройти, сохранив эти данные, и одновременно остаться **operationally unready**.
Не переписывать OID/name, не сбрасывать registry, не считать TTL/native PID из
backup доказательством смерти, не обращаться к foreign process и не выпускать
copied reservations ради получения зелёного отчёта. Отдельный reviewed deployment/
restore-domain retirement protocol остаётся необходимым до рабочего запуска.

## Проверки интеграции

- Сохранить старые28/29 selection/signatures/approval errors и all rollback paths.
  В `tests/test_storage_schema_dispatch.py` после добавления30 заменить только
  устаревшие «30 unsupported» cases на неизвестную31; добавить exact30 split
  module routing, missing audit, incomplete interface, False/non-bool approval,
  mismatch30↔28/29 и no-fallback/no-callback assertions. Новые реальные pins
  никогда не patch True.
- Расширить `tests/test_backup_storage_dispatch.py` exact30 manifest routing,
  отсутствие saved revision, source capture без manifest, все19 nonempty, fifth
  realtime catalogue, all98 hashes и CHECK-only restore normalization. Проверить
  порядок rollback до paid30 probe и запрет old28/29 public wrappers в30 path.
- Existing `tests/test_media_process_restore.py` уже прошёл80pure/2.70s и
  1actual/24.13s отдельно от этого плана. Сохранить genuine nested-savepoint
  success и real TX replacement rejection. Отдельно квалифицировать новый paid30
  probe с nonzero media, всеми3 sidecars, cancellation/timeout rollback и98 equality.
- Новый encrypted controller должен исполнить все пункты выше, включая все5
  callbacks и дополнительный media gate. Source-only review, fake catalogue
  mutation, RO helper pass и schema-only dump этого доказательства не дают.
- После изменений routing выполнить новые owned full checkpoints28 и29, сохранив
  старые reports, и полный0030 encrypted gate на отдельной паре clones. Любой
  failed attempt хранить отдельно. Не называть schema/table counts итогом до
  actual capture. В завершённом выше profile измерены98tables и7651rows;
  прежние failed attempts не являются pass.
