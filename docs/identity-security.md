# Identity, membership и приглашения

Проверенный локальный контур; не подтверждение production readiness.

Пароли: Argon2id, 64 MiB, 3 iterations, parallelism 1; 12–128 символов, до четырёх
параллельных вычислений. Секреты Pydantic SecretStr не попадают в API validation errors.
Email verification/reset токены случайные, хранятся как SHA-256 verifier, TTL 30 минут.
Reset отзывает все сессии, все остальные reset tokens и незавершённое MFA enrollment;
уже настроенный MFA не отключает. Повторная выдача токенов сериализована credential lock.

Сессия: случайный 256-bit secret, HttpOnly, SameSite=Strict, Secure и `__Host-` prefix
в production. В development используется только локальная cookie. Absolute lifetime 12 часов,
idle timeout 30 минут. Изменения требуют точный Origin и CSRF token; cross-site отклоняется.
Каждая current_user проверка блокирует session до чтения её authority snapshot,
читает DB clock после ожидания и перед last_seen_at touch. Concurrent logout/reset
или absolute/idle expiry не могут быть перекрыты touch по прежнему valid snapshot.
Credentials/recovery здесь читаются обычным MVCC SELECT, без обратного credential lock;
identity mutations по-прежнему используют credential → session.
CSRF token и API key остаются в памяти интерфейса, не в localStorage.
UI logout ждёт серверный отзыв. После reload GET /v1/auth/session восстанавливает
действующую cookie-сессию и тот же CSRF token. Random token дополнительно хранится как
Fernet ciphertext; verifier по-прежнему используется при проверке mutations. Bootstrap
не меняет cookie, created_at или абсолютный expires_at и не инвалидирует другую вкладку.
Сессии, созданные до migration 0008, не имеют обратимого CSRF ciphertext: получают
409 session_reauthentication_required. UI явно просит повторный вход, не заявляя об отзыве
сессии на сервере; старые открытые вкладки продолжают работать до expiry/revoke.

Bootstrap требует X-MP-Bootstrap: 1, отвергает отличный от configured public_origin
Origin и любой Sec-Fetch-Site кроме same-origin. При отсутствии обоих проверяет точный
origin Referer. Разрешительный CORS не добавлен. Ответы и ошибки имеют Cache-Control:
no-store. Cookie/CSRF никогда не появляются в URL. Перед выдачей CSRF повторно проверяются
credential/session под lock: ожидавший logout/reset/revoke/MFA request не восстанавливает
отозванную сессию.

UI читает из URL только UUID workspace/account и view, сверяет workspace с текущим
membership list, account — с доступными аккаунтами. Недоступный workspace очищается
до запросов tenant data. CSRF/API key остаются только в памяти; localStorage и sessionStorage
не используются. Поздние bootstrap/workspace ответы не заменяют выбранный способ входа
и не возвращают данные после logout. Сбой сети/503 показывается как неподтверждённое
состояние входа с возможностью повторить проверку, а не как успешный logout.

TOTP secret зашифрован Fernet. Enrollment доступен после недавнего входа, TTL 5 минут;
один time-step нельзя принять дважды. Подтверждение MFA отзывает старые сессии и выдаёт новую.
QR создаётся локально в браузере без внешнего сервиса. Для owner обязателен MFA.
Bootstrap различает enrollment, pending enrollment и подтверждение в текущей сессии;
возвращается только expiry незавершённой настройки, без QR/provisioning URI/TOTP secret.
После reload pending setup можно начать заново. Настроенный, но не подтверждённый MFA
требует повторного входа с OTP; UI не пытается заново enroll уже настроенный MFA.
Credential → session/token — единый порядок блокировок. MFA и session mutations повторно
проверяют действительность сессии под lock; запрос, ожидавший logout/reset/revoke, не выдаёт новую сессию.

| Роль | Основные полномочия |
|---|---|
|owner|Управление пространством и владельцами, полный набор действий; MFA обязателен|
|admin|Управление аккаунтами/ключами; membership/invitations только при all_accounts; владельцев менять нельзя|
|developer|Метаданные аккаунтов, ограниченные API keys и usage; переписка недоступна|
|supervisor, operator|Отправка/чтение сообщений и событий только явно назначенных account scopes|
|billing_viewer|Usage и cookie-only чтение synthetic subscription/catalog, без account scope и billing mutations|

Точная разрешённая матрица — `permissions.py`; `GET /v1/roles` возвращает её администратору.
Membership mutations блокируют workspace, повторно читают права автора и защищают последнего owner
при конкуренции. API key не может выдавать дочерние ключи или менять membership. Audit содержит
actor_user_id и actor_key_id без email, текстов сообщений и секретов.

Invitation: verifier случайного токена, tenant и recipient binding, TTL 72 часа, один приём.
Recipient должен войти под подтверждённым email; новый owner также должен пройти MFA.
Отозванное/истёкшее приглашение не принимается. Права приглашающего повторно проверяются при приёме.
Повторное приглашение того же адреса отзывает предыдущее; активный membership через accept не перезаписывается.
После ожидания workspace lock повторно проверяются исходные cookie/CSRF и identity session получателя:
logout или password reset во время ожидания запрещает приём. Старое приглашение, созданное не позже
отзыва membership, не восстанавливает доступ; для повторного присоединения нужно новое приглашение после отзыва.
Create/revoke также повторно проверяют исходную сессию после workspace lock:
logout/reset в ожидании не создаёт и не отзывает invitation. Delivery intent и audit
фиксируются атомарно, ciphertext и claim очищаются при revoke/supersede/accept/expiry.
Отдельный runtime-role worker доставляет local mail JSON в защищённый `work/mail`;
status доставки возвращается отдельно от принятия. [Протокол](invitation-email.md).
Внешние письма не отправляются.

Регрессии с настоящим PostgreSQL покрывают: CSRF/Origin, два workspace одного user, scope escalation,
последнего owner при конкуренции, API key/membership revoke перед dispatch, stale MFA после reset/logout/revoke,
две одновременные выдачи reset token, чужого recipient, concurrent invitation acceptance,
logout/reset во время ожидающего accept и запрет восстановления membership старым приглашением.

Повторное verification письмо можно запросить через `POST /v1/auth/verification-request`;
ответ не раскрывает наличие/статус аккаунта, предыдущий токен становится недействителен.

Migration0010 добавляет 10 одноразовых 128-bit recovery codes с digest-only хранением,
вход с паролем и резервным кодом и session-bound замену потерянного аутентификатора.
Recovery login отзывает прежние сессии; подтверждение замены отзывает прежний фактор,
комплект кодов и сессии. Уведомление и encrypted email intent фиксируются транзакционно;
отдельный identity-role worker доставляет local mail. TLS SMTP transport default-off,
внешняя доставка не проверена. [Подробный контракт и ограничения](mfa-recovery.md), включая потерянный
HTTP-ответ при использовании последнего кода. UI RU/EN не хранит recovery secrets
в URL/localStorage; показывает комплект один раз и очищает его при смене контекста.

Outbox миграции0011/0012 и SMTP transport реализованы; SMTP acceptance не означает
доставку в mailbox. [Бюджеты, гонки и ограничения](identity-email.md).
Осталось: разрешённая внешняя email delivery/операционная настройка, отдельный recovery flow для скомпрометированного
устройства/утраты всех факторов, полноценный support/admin,
распределённая abuse policy, retention истёкших identity записей.

Источники: [OWASP Password Storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html),
[OWASP Session Management](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html),
[OWASP CSRF](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html),
[argon2-cffi](https://argon2-cffi.readthedocs.io/en/stable/), [PyOTP](https://pyauth.github.io/pyotp/).
