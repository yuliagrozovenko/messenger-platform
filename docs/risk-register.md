# Risk register

Состояние: 2026-09-29, этап A. Риск закрывается измеримым доказательством, не наличием интерфейса. Ниже роли — ответственная область будущей команды, не назначение реального человека.

| ID / уровень | Риск и влияние | Снижение / текущий статус | Gate и требуемое доказательство | Область |
|---|---|---|---|---|
| R01 critical | MAX Open Client не допускает опубликованную server-side модель | Disabled; [источник](https://legal.max.ru/openclient-docs) | Иные явно применимые условия + App-ID + техдокументация, затем проверка сценария. Без них не реализовать серверный мост | Product/Legal/Connector |
| R02 critical | Обычный MAX аккаунт недоступен безопасно через выбранный adapter | max_web research-only, стабильный mapping не доказан | Проверенная account и recipient identity, text/media roundtrip; неоднозначный title должен отказать | MAX connector |
| R03 high | Неофициальный WhatsApp engine несовместим с обновлением/ограничен провайдером | wwebjs isolated, exact pin, rollback; нет обещания отсутствия блокировок | Owner-owned test account, live smoke, soak, canary на обновления | WhatsApp connector |
| R04 high | Неполные лицензии/уязвимые транзитивные зависимости | Старый код не копировать; Baileys libsignal и WAHA edition gates | SBOM конкретного lock/image, notices и проверка условий до распространения | Release |
| R05 critical | Межтенантная утечка account/message/QR/secret/webhook | Deny-by-default scope; не доверять tenant_id из события engine | PostgreSQL RLS + application auth, два tenant с одинаковыми provider IDs, pooled connection/revoke/realtime tests | API/Security |
| R06 critical | Повторная внешняя отправка при потерянном ответе/смене engine | `outcome_unknown`, запрещён blind retry | Fault после внешней отправки, reconciliation доказательство, ни одного автоматического дубля | Jobs/Connector |
| R07 critical | Два runtime владеют одной сессией после lease expiry | Account fencing generation + private lock | Два worker, expired lease, stale generation, crash/restart в реальной БД | Runtime/SRE |
| R08 high | Fake `ready` без provider identity, QR leakage | Authenticated отдельно от ready, challenge scoped/expiring | Неверная identity, expired/rotated QR, чужой tenant, revoked member; secrets absent logs | Connector/Security |
| R09 high | Документация Meta недоступна/меняется: version, BSUID, routing, signup | Явный `unverified`; [research](channel-research.md) | Читаемая актуальная spec и eligibility именно приложения; dates/Graph version не по памяти | Cloud connector |
| R10 critical | Cloud policy устаревает, пока сообщение стоит в очереди | Service window/opt-out/template recheck перед отправкой | Переход границы окна, изменённый opt-out/template, без silent template substitution | API/Jobs |
| R11 high | Pricing ошибочно связывается с service window | Effective-dated tariff отдельно от send eligibility; 01.10.2026 claim unverified | Проверенный rate card, currency/market/category, reconciliation с provider facts | Billing |
| R12 critical | Batch Meta или shared phone удаляется/маршрутизируется неверно | Разделённые account identities и scopes, unknown ID карантин | Подписанный batch двух phone IDs → два tenant; unknown не попадает первому; offboard не deregister общий asset | Cloud/API |
| R13 high | Browser RAM/CPU срывает 100 → 1000 и reconnect storm | Данных измерений нет; bounded queues/backoff/jitter и fairness проектируются | RSS/CPU boot/idle/media, p95, capacity formula с reserve и soak. Simulator не proxy для browser | SRE |
| R14 critical | Webhook/media URL ведёт к внутренней сети, файл опасен/слишком велик | SSRF/stream bounds/inspection — обязательные будущие gates | Redirect/DNS rebinding/private targets, forged media, archive/size tests; signed delivery replay | API/Jobs/Security |
| R15 high | Event/receipt потерян после ACK или restart | Durable intake/journal/outbox в PostgreSQL, Redis лишь wake-up | Kill между commit/wake-up/ACK; restore, DB/storage unavailable, full disk | Persistence/SRE |
| R16 high | История и external outgoing запускают автоответы/usage повторно | Imported events отдельного происхождения, default side effects off | Duplicate/import/out-of-order tests, external send dedup и billing invariants | API/Inbox |
| R17 high | `sent`, `delivered`, `read` выдумываются или откатываются | Status evidence + monotonic transitions; simulator synthetic | Out-of-order receipts, no-read scenario, unknown outcome не считается доставленным | Contracts |
| R18 high | Устаревшие MAX endpoint/TLS настройки ломают официальный канал | platform-api2; verified TLS; старые list/add-member выключены | Trusted CA chain, `/me` identity, handling 401/429/503, актуальная spec | MAX connector |
| R19 high | Реальные данные/платежи/production попадают в разработку | Synthetic-only default; старые secrets/VPS не используются | Отдельные owner-provided тестовые assets и разрешённый получатель; sandbox billing до live | Owner/Release |
| R20 high | Автономный прототип объявляется коммерчески готовым | Capabilities/progress разделяют docs/local/live/blocked | v1 text+media DM, security/recovery/soak и A–F acceptance evidence по каждому продаваемому каналу | Product/QA |

Ни один risk gate не требует прекращать независимую локальную разработку. Внешние approvals, тестовый аккаунт и допустимая архитектура не заменяются mocks. При изменении источника/версии матрица и register обновляются до включения функции.
