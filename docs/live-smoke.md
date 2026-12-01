# Live smoke: проверка разрешённого аккаунта

Версия процедуры: 1, дата 2026-09-29. **Не выполнена.** Сейчас нет owner-approved тестового аккаунта/получателя; ни одна отправка не разрешена молчанием. Этот документ — procedure и evidence template, не live test report.

## До первого подключения

1. Локальные тесты, versioned contract, redaction и account-scoped private storage проходят. Сначала readiness-прототип и защищённый экран, затем owner gate. Если готов только QR/login, разрешается проверить только QR/login — отправку ещё не предлагать как работающую.
2. Владелец явно указывает: канал, принадлежащий ему отдельный тестовый аккаунт, конкретного согласившегося получателя, разрешение на перечисленные smoke сообщения/вложения и удобный момент ручного QR. Это разрешение не распространяется на другие контакты, массовую рассылку, регистрацию или production.
3. QR/OTP/PIN/2FA вводятся пользователем через защищённый экран flow, только если реальный provider его требует. Токены передаются через локальный secret input/mount, а не чат, аргументы команд, git или логи. Старые profiles/credentials не использовать.
4. Зафиксировать commit, lock hash, engine/browser/Graph version, OS, account scope и capability flags. В отчёте использовать случайный test account alias, не полный телефон/секрет. Внешний аккаунт не объявлять подключённым до provider identity check.
5. Проверить отсутствие исходящих сообщений в startup path и запрет незаданных recipients. Подключение не должно читать/импортировать всё содержимое аккаунта без отдельной выбранной операции.

Для MAX Bot нужен новый owner-provided bot token и проверенная CA chain; bot `/me` должен вернуть ожидаемую identity. Для Cloud нужны owner-provided Meta assets, доступный текущий technical contract, permissions/eligibility и явная Graph version. Для `max_open_client` сначала снимается архитектурный gate R01 — эта smoke-процедура не разрешает обойти его.

## Сценарии и критерии

| ID | Действие на выделенных тестовых данных | Pass |
|---|---|---|
| S01 | Включить runtime без credentials | Не `ready`, описанное ожидающее состояние; нет fake QR/success |
| S02 | Получить реальный QR, дать ему истечь, затем обновить | Старый attempt недействителен; QR видит только authorized user/account, нет QR в logs |
| S03 | Пользователь сканирует; runtime проверяет provider identity | Identity соответствует ожидаемому test account; факт записан без credentials |
| S04 | Попытка второго owner или stale generation | Второй runtime не получает активный профиль; stale command отклонена |
| S05 | Разрешённый получатель пишет уникальный короткий marker | Одно incoming событие и одно message; stable provider ID, correct tenant/account и direction |
| S06 | API посылает один согласованный marker с Idempotency-Key | Одна фактическая отправка, provider ID и результат; repeat same key не дублирует |
| S07 | Получатель вручную подтверждает/читает | Delivered/read записываются только при реальных provider facts; отсутствие receipts допустимо как capability limit |
| S08 | Ответ с цитатой на marker | Правильный referenced provider ID; unsupported возвращает явную ошибку |
| S09 | Небольшие синтетические PNG и TXT в обе стороны, затем поддерживаемые audio/video | Bytes/hash/MIME/name и доступ корректны; no public media URL; каждый вид отмечен отдельно |
| S10 | Владелец вручную посылает marker в том же тестовом диалоге | External outgoing распознан без дубля и без ошибочной отмены unrelated automation |
| S11 | Stop/start и network interruption без logout | Восстановление identity, отсутствие blind повторов, ограниченный backoff, no history autoresponse |
| S12 | Fault после возможной отправки до получения результата | `outcome_unknown`; до reconciliation повтор не уходит |
| S13 | Очередь с истёкшим TTL, затем reconnect | Истёкшее сообщение не отправлено |
| S14 | Edit/delete только созданного smoke message, если объявлены | Реальный результат соответствует capability; существующие чужие сообщения не затрагиваются |
| S15 | Stop/disconnect/logout/delete тестовой интеграции по явно выбранным действиям | Состояния различимы; shared phone/assets не deregister-ятся; restored backup не оживляет удалённое |

S09–S15 выполняются только после реализации соответствующей функции и в пределах разрешения владельца. Не создавать опасный fault на ценном рабочем аккаунте. Rate-limit и crash extremes сначала проверяются fault-injection fixtures/simulator; нельзя нагружать провайдера, чтобы искусственно вызвать блокировку.

Для Cloud дополнительно: incoming открывает service window; queue crossing window/opt-out блокирует send; outside window требует явно выбранный approved template, language и params. Проверить template sync, statuses, подпись и batch routing; coexistence/history/groups/routing проверять только после отдельного подтверждения eligibility. Owner-approved template может стоить денег: не выполнять оплачиваемую отправку без разрешения на конкретный тест.

## Отчёт

Сохранить отчёт в новом проекте без персональных данных и credentials. Raw provider payload, session/profile, QR и полная история в отчёт/git не входят. При необходимости чувствительные evidence хранятся в scoped защищённом хранилище с retention, в отчёте — ссылки/хеши и разрешённые метаданные.

```text
run_id:
date_utc:
operator:
owner_authorization_reference:
allowed_actions_and_recipient_alias:
commit / lock_hash:
connector / engine / browser_or_graph_version:
test_account_alias / scope_type:
capabilities_before:
S01..S15: pass | fail | not_run | capability_not_supported
provider_identity_verified: yes/no
message_ids: redacted/opaque test references
status_evidence: source + timestamp
media: kind + size + sha256 + result
restart/reconnect/unknown_outcome_result:
log_secret_check:
cleanup_result:
capabilities_after:
remaining_gates:
```

Один успешный QR доказывает только onboarding конкретной версии и аккаунта. Promotion для v1 требует text и основные заявленные media в личном диалоге в обе стороны, соответствующий journal/status, recovery и tenant isolation. Стабильность и масштаб доказываются отдельными soak/load тестами; smoke не создаёт SLA.
