# MFA recovery codes и замена аутентификатора

Локальный backend, migration `0010`, 2026-10-08. Это продолжение этапа B, а не
заявление о production readiness или сертификации NIST. Внешние уведомления не
отправляются. Owner по-прежнему требует подтверждённый второй фактор.

## Формат и хранение

После успешного первого `POST /v1/auth/mfa/confirm` API возвращает 10 резервных
кодов вместе с новой cookie-сессией. Каждый код содержит независимые 128 случайных
бит, пример формы: `mrc1-01234567-89abcdef-01234567-89abcdef`. Допустимо ровно 40
ASCII-символов; hex и префикс принимаются без учёта регистра. Другие разделители,
пробелы и Unicode не нормализуются.

В `mfa_recovery_codes` хранится только SHA-256 verifier с разделением по назначению
и user ID, generation набора, created/used/revoked timestamps. Ни plaintext, ни
обратимого ciphertext кодов в базе нет. Генерация нового набора атомарно отзывает
предыдущий. Код после успешного использования нельзя использовать ещё раз; неудача
пароля/фактора либо rollback транзакции его не расходует.

`GET /v1/auth/mfa/recovery-codes` возвращает только `remaining`, `total=10`,
`generated_at`. `total` — проектный размер нового набора, а не число доступных кодов.
У существующего MFA пользователя без набора возвращаются remaining=0 и generated_at=null.
Ни list, ни `/me`, ни bootstrap не восстанавливают секреты. Клиент показывает новые
коды один раз и держит их только в памяти до явного сохранения/закрытия.

## API

Все нижеуказанные пути имеют prefix `/v1/auth`; mutations существующей сессии
требуют cookie, точный Origin и CSRF. Client API key не заменяет user session.

| Метод и путь | Запрос | Результат |
|---|---|---|
| POST `/login` | email, password; для enrolled MFA ровно одно из otp/recovery_code | Новая cookie/CSRF, session metadata. Recovery code расходуется, все прежние сессии отзываются |
| POST `/mfa/confirm` | otp первого enrollment | Новая MFA сессия и recovery_codes[10] |
| GET `/mfa/recovery-codes` | текущая сессия | remaining, total, generated_at; без кодов |
| POST `/mfa/recovery-codes/rotate` | password и ровно одно из otp/recovery_code | recovery_codes[10], remaining=10, generated_at |
| POST `/mfa/replacement/start` | password и свежий otp/recovery_code; исключение ниже | replacement_id, provisioning_uri, expires_in=300, expires_at, mfa_replacement metadata |
| POST `/mfa/replacement/confirm` | replacement_id, otp **нового** аутентификатора | Новая MFA cookie/CSRF и recovery_codes[10]; старые фактор, коды и сессии отозваны |
| POST `/mfa/replacement/cancel` | replacement_id | 204; собственный pending challenge отменён и ciphertext удалён |

Одновременная передача otp и recovery_code — 422. Неверный фактор возвращает
`mfa_required_or_invalid`; неверный повторно введённый пароль —
`reauthentication_failed`. Отсутствующий обязательный свежий фактор — 403
`mfa_factor_required`. Чужая, отменённая или завершённая replacement attempt — 404
`mfa_replacement_not_found`; истёкшая — 409 `mfa_replacement_expired`; устаревшая
generation — 409 `mfa_replacement_superseded`; неверный новый OTP — 400 `mfa_code_invalid`.

Сессия дополнительно сообщает `authentication_method` (password/totp/recovery_code),
`recovery_codes_remaining`, `recovery_replacement_expires_at`, `mfa_replacement`.
Последнее поле — только `{id, expires_at}` активной попытки **этой** сессии, иначе null.
QR, seed и коды никогда не возвращаются bootstrap-запросом.

## Последний код и потерянное устройство

Recovery login подтверждает пароль и владение одноразовым резервным кодом, создаёт
обычную MFA сессию и отзывает прежние. В течение первых **5 минут от created_at этой
сессии** replacement/start допускает свежий пароль без второго расходования кода.
Это ограниченное право предназначено только для замены аутентификатора: иначе
использование последнего кода для входа сразу заблокировало бы восстановление.
Для rotation набора исключения нет — там всегда нужен свежий OTP либо неиспользованный
recovery code. Явно переданный неверный фактор не заменяется правом недавней сессии.

Bootstrap, активность пользователя и перезапуск QR не продлевают эти 5 минут.
Каждый replacement challenge живёт отдельно 5 минут, привязан к исходной сессии и
generation действующего MFA. Новый start отменяет предыдущую попытку пользователя;
после reload можно начать заново в пределах права или со свежим фактором. Logout,
отзыв исходной сессии, password reset и recovery login отменяют её. Без кода нового
аутентификатора подтверждение невозможно.

До подтверждения нового seed старый TOTP остаётся действующим. Это выбранный
компромисс для сценария потери доступа: неудачный QR/таймаут не выключает MFA.
Это **не** процедура немедленного отзыва заведомо скомпрометированного устройства.
Такой отдельный suspend/recovery flow ещё нужен. Сочетание украденной недавней
recovery-cookie и известного пароля позволит начать замену в пределах её 5 минут;
поэтому право ограничено назначением/временем, требует свежего пароля, CSRF и
повторной проверки живой сессии. Оно не основывается только на наличии cookie.

## Транзакции, гонки и уведомления

Любая выдача/расходование кода и смена MFA сначала блокируют строку credentials
пользователя. Cookie mutations затем блокируют и повторно проверяют исходную
сессию, после чего изменяют recovery codes/attempt. Credential lock сериализует
также login, password reset и отзыв; нельзя выдать сессию после отзыва, ожидая lock.
Дорогой Argon2 выполняется вне lock; password_hash повторно сравнивается под lock.

Consumption, session revoke/issue, смена generation, новый набор, audit и намерение
уведомления фиксируются одной PostgreSQL-транзакцией. Два входа с одним кодом
создают максимум одну сессию. Два confirm одной попытки создают один новый фактор
и один набор. При завершении/cancel ciphertext pending seed удаляется; expiry
обрабатывается при попытке confirm, остальные устаревшие строки требуют retention.

Новые таблицы `mfa_recovery_codes`, `mfa_replacements`, `identity_notifications`
доступны отдельной identity role; runtime role не получает SELECT. Composite FK
replacement(user_id,session_id) исключает привязку к сессии другого пользователя.

`identity_notifications` — durable намерения без кодов/паролей/QR. Миграция0011 добавляет
encrypted `identity_email_outbox`: новая notification и delivery intent создаются в
той же транзакции, что смена фактора. После commit local fast path и отдельный
identity-role worker доставляют в закрытый `work/mail` с
`purpose=security_notification`, `synthetic_delivery=true`. Ошибка файловой системы
сохраняет intent, не превращая committed mutation в ошибочный HTTP ACK. Mail UUID
предотвращает второй local file при сбое между publish и finish. Legacy pending
уведомления принимает bounded bridge. SMTP transport реализован и default-off;
внешняя доставка и sender infrastructure ещё не проверены. [Протокол](identity-email.md).

## Потеря HTTP-ответа

Секреты выдаются только в ответе mutation. POST не повторяется автоматически, GET
для восстановления plaintext отсутствует. Если потерян ответ rotation, новый набор
можно выдать заново с паролем и действующим TOTP/другим доступным фактором. Если
потерян confirm replacement после commit, новый TOTP уже работает: можно войти с
ним и создать новый набор, не пытаясь повторить старый OTP.

Если ответ recovery login потерян после commit и браузер не получил новую cookie,
код уже расходован, а прежние сессии отозваны. Нужен другой recovery code либо
действующий TOTP. При последнем коде и полностью потерянном устройстве этот
неоднозначный сетевой сбой **не имеет автоматического безопасного обхода** в текущем
срезе; возвращать использованный код или разрешать вход одним email нельзя.
Понадобится отдельно проверяемая процедура восстановления/дополнительный фактор.
Оставшийся валидный MFA метод не отключается reset-письмом.

## Основания и проверка

Проверены первичные документы 2026-10-08: OWASP рекомендует одноразовые recovery
codes, повторную аутентификацию действующим фактором перед заменой и независимое
уведомление о смене. [OWASP MFA](https://cheatsheetseries.owasp.org/cheatsheets/Multifactor_Authentication_Cheat_Sheet.html#resetting-mfa).
NIST описывает look-up secrets как фактор владения: одноразовое принятие, hash-only
хранение, rate limits; для секретов менее 112 бит нужны дополнительные требования
к password hashing. [NIST SP 800-63B-4 §3.1.2](https://pages.nist.gov/800-63-4/sp800-63b/authenticators/#look-up-secrets).
NIST account recovery требует уведомлений, предусматривает recovery code вместе с
сохранившимся фактором и требует заменить использованный saved recovery code.
Текущий набор уменьшается до явной ротации, внешний notification delivery отсутствует,
а old-TOTP suspend не реализован, поэтому полное соответствие NIST не заявляется.
[NIST §4.2–4.3](https://pages.nist.gov/800-63-4/sp800-63b/events/#account-recovery).

Проверки — `scripts/local.py test -q tests/test_mfa_recovery.py` на настоящей
PostgreSQL и отдельной identity/runtime role: digest-only выдача, secret-free metadata,
one-use/concurrent login, last-code replacement, свежий пароль/фактор, session binding,
expiry/cancel, concurrent confirm, reset/logout races, rollback и отказ local mail.
Live пользовательские аккаунты, внешние письма и production уведомления не использовались.
