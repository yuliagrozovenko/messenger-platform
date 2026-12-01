# ADR 0002: изолированный engine WhatsApp и кандидаты MAX

Дата: 2026-09-29. Статус: принято для прототипа этапа A; production decision зависит от live и resource gates.

## Контекст и решение

Публичный контракт должен переживать замену engine и не выдавать DOM-названия/позиции за provider IDs. Выбираем `whatsapp-web.js 1.34.7` для первого `whatsapp_web` адаптера в отдельном Node.js runtime. Browser dependencies не входят в API/jobs image. HTTP/SSE либо эквивалентный версионированный внутренний контракт несёт tenant/account/session generation, immutable IDs и доказательства результата; только API назначает tenancy, engine не выбирает workspace по входному payload.

`max_web` остаётся отключённым исследовательским кандидатом с Playwright; для него нужен стабильный mapping identity до включения send. `max_open_client` отключён по архитектурному gate в [исследовании](../channel-research.md). `max_bot_api` и `whatsapp_cloud` используют собственные официальные HTTP/webhook адаптеры.

## Сравнение

| Вариант | Стабильность/identity | Media и статусы | Reconnect и хранение | Память | Лицензия/решение |
|---|---|---|---|---|---|
| Старый Playwright DOM | Зависит от селекторов; fallback на title/position/text непригоден для внешнего API | Старый контракт text + bool; delivery receipts не доказаны | Есть lock/таймауты, но один профиль и прикладная HR-логика | Браузер на аккаунт, значения не измерены | Playwright Apache-2.0; лицензия старого кода не найдена. Не переносим как SDK |
| whatsapp-web.js 1.34.7 | Использует внутренние функции web-клиента через Puppeteer; upstream сопровождает изменения, совместимость всё равно может ломаться | Документированы text/media/reply, `message_ack`, edit/revoke, provider IDs | Auth strategies и lifecycle events; durable journal/lease/retry обеспечивает наша оболочка | Chromium остаётся; RAM/CPU надо измерять | Apache-2.0. Первый кандидат, не гарантия стабильности |
| Baileys 7.0.0-rc14 | WebSocket engine, не нужен DOM; RC и закрытый протокол создают риск изменений | Документированы media, message updates и history; полный adapter contract ещё не проверен | Нужно правильно сохранять постоянно меняющиеся auth keys, reconnect и store реализуем сами | Без Chromium ожидается меньший overhead; это гипотеза, не benchmark | MIT у пакета; libsignal license gate. Отложенный кандидат |
| WAHA 2026.9.1 | Готовая self-hosted оболочка над несколькими engine; фактические функции зависят от engine | Существуют feature matrix, sessions, events; не все engine эквивалентны | Собственный management layer и storage, дополнительная граница доверия | WEBJS/WPP с browser, NOWEB/GOWS без него; наших измерений нет | Core/edition/image/license проверяются отдельно. Оставлен возможным адаптером, не основой ядра |

Источники сравнения: [wwebjs](https://github.com/wwebjs/whatsapp-web.js), [Client API](https://docs.wwebjs.dev/Client.html), [Message API](https://docs.wwebjs.dev/Message.html), [Baileys README](https://raw.githubusercontent.com/WhiskeySockets/Baileys/master/README.md), [WAHA engines](https://waha.devlike.pro/docs/how-to/engines/). Сравнение с DOM — наш инженерный вывод по исходникам, а не результат нагрузочного эксперимента. Заявления upstream об уменьшении блокировок не превращаются в обещание продукта.

## Почему этот компромисс

Прямой library adapter оставляет контроль над tenancy, журналом, политиками и очередью в платформе. Заимствовать поддерживаемую интеграцию с web-client предпочтительнее собственной реализации закрытого протокола. Браузерная стоимость принимается только для прототипа: решение о 100 → 1000 аккаунтов требует измерений RSS/CPU, recovery и reconnect storm. WAHA добавляет management API, которое нужно защищать и обновлять отдельно; для этапа A это лишняя зависимость. Baileys заслуживает повторного рассмотрения после license/RC gates и сравнительного live теста.

## Условия реализации и пересмотра

- Один runtime owner на account с fencing generation и отдельным private profile; старый worker не исполняет новую неизвестную schema version.
- QR/challenge видит только authorized workspace; не логировать QR, raw events, токены, session keys или message bodies. `authenticated` без проверенной account identity не означает `ready`.
- Bounded backlog и полный lifecycle. После возможной внешней отправки без результата — `outcome_unknown`, без слепого retry и без автоматической смены provider.
- Наблюдаемые `sent`/`delivered`/`read` должны иметь источник. Локальный Promise/HTTP success не повышает статус до прочитанного.
- Отправка требует стабильного provider recipient ID и recheck политики после очереди. Привязка по title/телефону без scope запрещена.
- Promotion gate: text/media/reply в обе стороны, внешний outgoing, restart/reconnect, неверная identity, revoked/expired QR, ограничения, отсутствие секретов в логах; затем soak/resource benchmark.
- Решение пересматривается при несовместимом web update, существенной нагрузке browser, license/security изменении или официальном допуске другого пути. Replacement не меняет публичные account/message IDs и не replay-ит uncertain sends.
