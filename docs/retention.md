# Сроки хранения: реализованное и обязательный следующий шаг

У каждой принятой команды есть aware UTC expires_at. Default TTL — 1 час, максимум — 24 часа от acceptance.
not_before должен быть раньше expires_at. queue_if_offline=false по умолчанию; true разрешает durable queue
для offline simulator. Перед simulator dispatch TTL проверяется повторно; expired не отправляется и release
reservation. Учёт expire выполняется при очередном worker scan; если worker выключен, обработка ждёт его запуска.

Idempotency replay window — 7 суток. Связь tenant/account/key остаётся в messages и после этого срока;
повтор возвращает idempotency_key_expired, не новое сообщение. Автоматический GC не реализован,
поэтому локальные данные не удаляются сами. Сохранение дольше семи суток не является гарантией
бесконечной дедупликации будущих коммерческих версий.

Локальные event_log и audit тоже не имеют запущенного GC. Cursor events — account_sequence,
а production retention cursor_expired/resync ещё отсутствуют. Webhook retry budget — 12 попыток/24 часа на cycle;
реализован scoped idempotent replay, максимум 10 новых cycles на delivery. Dead-letter хранится для диагностики,
автоматическое удаление ещё не реализовано. Replay idempotency записи сохраняются вместе с delivery.
Предыдущий webhook secret действует не дольше 1 часа и очищается следующим worker scan после expiry.
Status event содержит идентификаторы без text content; live message.received содержит нормализованный текст.

Identity verify/reset email intent живёт до TTL исходного token (30 минут), security
notice — 7 суток. Invitation intent живёт до TTL приглашения (72 часа). После
delivered/expired/dead-letter и cancellation ciphertext удаляется; consumed/revoked
tokens повторно проверяются перед отправкой. Mail metadata, verifier, уведомления и
локальные synthetic mail files пока требуют операторского retention; автоматического
GC и удаления local sink нет. SMTP retry budget:6 для identity и12 для invitation;
это не увеличение срока жизни token. Подробнее: [identity](identity-email.md),
[invitations](invitation-email.md).

MAX connection attempt TTL — 5 минут. Terminal attempts и superseded connections
очищают token ciphertext; истёкшая попытка запрещает verification и очищается при
poll/verify/новом start. Фоновая очистка attempts недоступной сессии ещё отсутствует.
Encrypted raw receipts, stable provider dedup и bounded late-result evidence сохраняются;
автоматический GC/экспорт и договорный срок пока не реализованы. Pending message TTL
и expired release применяются также к synthetic MAX. После started неопределённый
эффект сохраняет резерв до будущей явной reconciliation; автоматического resend нет.

До production необходимо определить договорные сроки по region/plan для message content,
media, events, dedup tombstones, audit и billing ledger. Pending work может удерживать нужный payload
только до ограниченного TTL/replay window; unknown jobs требуют bounded reconciliation policy.
Явное tenant delete должно остановить новые jobs, отменить точно не начатые отправки, release резервы,
удалить контент и сохранить лишь допустимые tombstones/ledger. Этого delete workflow пока нет.
Media upload/download и object storage lifecycle не реализованы; невозможно обещать media retention
или replay download для удалённого объекта.

Это политика локального этапа и перечень открытых требований, а не выполненная privacy/retention гарантия.

Conversation/contact identity и append-only control journal первого inbox сохраняются
в локальной базе без GC. Replay control intents сейчас не имеет отдельного срока
истечения; это не договорная гарантия бесконечного хранения. Timeline/list cursors
являются навигацией, не snapshot и не production retention token. Режим manual и
assignment сохраняются после restart, а resolved thread требует явного reopen.
Account/tenant delete, redaction/export и ограниченная retention journal/content
требуют отдельного workflow с сохранением допустимых audit/tombstones; они ещё не реализованы.
