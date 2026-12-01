# Durable MAX Bot connection fixture

Это локальная реализация подключения MAX Bot с долговечными попытками в PostgreSQL.
Она проверяет контракт `GET /me` через явно переданный `httpx.MockTransport`.
Успех имеет `synthetic=true`, `test_only=true`, а account получает статус
`test_connected`. Этот результат не подтверждает реальное подключение к MAX.
Обычный `create_app` не выполняет проверку провайдера: запуск и verify возвращают
`connector_disabled`. Переменная окружения не включает этот путь.

Для fixture приложение принимает `max_identity_probe=MaxBotIdentityClient(...)`.
Сервис допускает точный тип этого клиента и точный тип `httpx.MockTransport`
только в `test` или `development`. Подмена transport после создания сервиса
снимает разрешение synthetic readiness. Реальный transport, subclass клиента и
production configuration отвергаются до сетевого вызова.

## HTTP lifecycle

Все операции принадлежат workspace и account из авторизованного контекста.
Нужна cookie-сессия с MFA и разрешением на account; mutation также проверяет
Origin и CSRF. API key не может запускать onboarding. Секрет передаётся только
в JSON body первого запроса.

| Операция | Результат |
|---|---|
| `POST /v1/accounts/{account_id}/max-bot/attempts`, `{"token":"..."}` | `202`: durable pending attempt, generation, TTL |
| `POST .../attempts/{attempt_id}/verify` | mock identity check; synthetic connection или безопасный код ошибки |
| `GET .../attempts` | последняя попытка этого user/session; восстановление после потерянного start response |
| `GET .../attempts/{attempt_id}` | состояние своей попытки |
| `POST .../attempts/{attempt_id}/cancel` | отмена активной попытки и смена generation |
| `GET .../connection` | текущая synthetic connection или `connection_not_ready` |

Start отменяет предыдущую активную попытку, очищает её token, supersede предыдущую
ready connection с очисткой token и увеличивает account generation. TTL попытки —
300 секунд. Verify сначала сохраняет claim на срок до 30 секунд, завершает SQL
transaction и только затем вызывает mock `GET /me`. Одновременный verify получает
`connection_verification_in_progress`. После истечения claim ту же попытку можно
проверить ещё раз; старый результат не проходит проверку claim. Успешный повтор
verify возвращает уже committed connection без дополнительного provider call.

Истечение TTL при verify или poll очищает token и переводит текущий connecting
account в disconnected с новой generation. Cancel и новый start также блокируют
поздний результат. Приложение пока не содержит фонового сборщика истёкших
onboarding attempts: недоступная исходная сессия оставляет зашифрованную запись до
следующего start/обслуживания account. TTL запрещает использовать её для connection.

Перед каждым изменением сервис берёт workspace/account locks, проверяет членство,
исходный user/session и MFA после ожидания locks. Finalization после GET/me делает
эти проверки заново, затем проверяет attempt actor, TTL, claim, account status и
generation. Logout, отзыв membership, отмена, supersede и изменение generation
не позволяют установить connection из позднего ответа.

## Хранение и границы доступа

Migration `0014` создаёт `max_bot_connection_attempts`, `max_bot_identity_owners`
и `max_bot_connections`. Все таблицы используют ENABLE/FORCE RLS с transaction-local
`app.tenant_id`, composite foreign keys к account и runtime role; identity role
доступа к ним не имеет. Session UUID хранится как fence без foreign key в другую
SQLAlchemy metadata.

`provider_bot_id` занимает глобальный primary key ownership table. Claim появляется
только после успешной проверки bot identity. Другой account или tenant не может
присвоить тот же bot. Повторное подключение того же account к тому же bot допускается;
смена bot для уже принадлежащего account возвращает общий `provider_identity_conflict`.
Ответ не раскрывает владельца. Исторические версии connection неизменны по ID,
generation и identity; superseded версии теряют token. Ownership сохраняется.

Token зашифрован envelope с tenant/account/entity/id/generation. Connection envelope
дополнительно связан с provider identity, contract version и verification source.
Перенос ciphertext в другую строку не проходит contextual validation. Token не
попадает в responses, audit, provider query string и SQL logs. Pending/claim intent,
ownership, connection version, account status и audit фиксируются в своих атомарных
transactions; precommit failure finalization откатывает ownership и connection.

Для dispatcher экспортируются:

```python
MaxConnectionService(engine, settings, identity_probe=None, verified_hook=None)
await connection_ready(session, account, allow_synthetic=False)
decrypt_connection_token(connection_row, encryption_key)  # SecretStr
```

Caller должен явно передать `allow_synthetic=True` после проверки собственного
fixture injection. По умолчанию helper возвращает None. Он проверяет current
account generation, `test_connected`, ready state, synthetic provenance, contract
version и наличие token. Проверка readiness сама по себе не разрешает реальные
provider calls. Dispatcher дополнительно использует свой exact mock transport gate
и snapshots connection ID/generation. Опциональный trusted `verified_hook` выполняет
SQL после insert connection в той же transaction; обычное приложение его не включает.

Локальные проверки используют только synthetic tokens и mocked responses. Сценарии
включают RLS/FK/role denial, зашифрованный contextual token, конкурирующий verify,
claim recovery, global ownership conflict, rollback, TTL, logout во время ожидания
account lock и stale result fencing. Реальные onboarding, lifecycle/disconnect,
token rotation и удаление общих provider assets остаются отдельными этапами.
