# WhatsApp engine dependency audit — updated 07.10.2026

## Текущее состояние: 9 high, production gate остаётся закрытым

Повторный `npm.cmd audit --omit=dev --json` 07.10.2026 на **неизменённом**
`apps/connector-whatsapp/engine/package-lock.json` дал 9 high, 0 critical,
0 moderate. Версии приложения не менялись: `whatsapp-web.js=1.34.7`,
`puppeteer=24.38.0`, `@puppeteer/browsers=2.13.0`, `qrcode=1.5.4`.
Увеличение с исторических 5 до 9 связано с новой записью advisory для
`basic-ftp`, а не с добавлением runtime-функций приложения.

| Корневая причина | Установленная цепочка | Состояние исправления |
| --- | --- | --- |
| ZIP symlink/path traversal, две записи advisory | whatsapp-web.js → puppeteer / puppeteer-core → @puppeteer/browsers → extract-zip 2.0.1 | Latest extract-zip остаётся 2.0.1; patched version не опубликована |
| CPU DoS в FTP directory listing parser | @puppeteer/browsers → proxy-agent 6.5.0 → pac-proxy-agent 7.2.0 → get-uri 6.0.5 → basic-ftp 5.3.1 | basic-ftp исправлен с 6.2.1; latest 6.2.2. Ветка 5 заканчивается на 5.3.1, а get-uri требует ^5.0.2 |

Затронутые npm packages: `whatsapp-web.js`, `puppeteer`, `puppeteer-core`,
`@puppeteer/browsers`, `extract-zip`, `proxy-agent`, `pac-proxy-agent`, `get-uri`,
`basic-ftp`. Это девять отмеченных узлов dependency graph и три advisory, а не
девять независимо доказанных exploit paths.

Новая запись [GHSA-c475-qrg2-pj4r](https://github.com/advisories/GHSA-c475-qrg2-pj4r)
опубликована в GitHub Advisory Database 01.10.2026: затронуты версии basic-ftp
до 6.2.0 включительно, исправление — 6.2.1. `get-uri` действительно вызывает
`Client.list()` как fallback после MDTM; считать весь FTP-путь невозможным
по одному имени зависимости нельзя.
[Исходник get-uri 6.0.5](https://raw.githubusercontent.com/TooTallNate/proxy-agents/get-uri@6.0.5/packages/get-uri/src/ftp.ts).

## Проверенные варианты обновления

Registry и upstream проверены 07.10.2026. Latest whatsapp-web.js по-прежнему
1.34.7 с exact dependency на Puppeteer 24.38.0.
[Upstream package](https://raw.githubusercontent.com/wwebjs/whatsapp-web.js/v1.34.7/package.json).
Latest веток Puppeteer 24 и browsers 2 — 24.43.1 и 2.13.2; это обновление
не устраняет обе уязвимые цепочки.
[Последний Puppeteer 24 dependency manifest](https://raw.githubusercontent.com/puppeteer/puppeteer/puppeteer-v24.43.1/packages/browsers/package.json).

Три **отдельных scratch graph** построены только в `work/wa-audit-candidates/`
через `npm install --package-lock-only --ignore-scripts`. Package/lock приложения
и его node_modules не изменялись; `npm audit fix --force` не запускался.

| Вариант scratch override | Реальный npm audit 07.10.2026 | Вывод |
| --- | --- | --- |
| whatsapp-web.js → puppeteer 24.43.1 | 9 high | Same-major обновление не исправляет проблему |
| get-uri → basic-ftp 6.2.2 | 5 high | Убирает новую цепочку, но нарушает declared major range и сохраняет ZIP advisory |
| whatsapp-web.js → puppeteer 25.12.0 | 0 findings | Кандидат для отдельной проверки совместимости, ещё не принят в приложение |

Puppeteer 25.12.0 согласованно устанавливает `puppeteer-core=25.12.0` и
`@puppeteer/browsers=3.2.3`. В собранном scratch lock нет `extract-zip`,
`proxy-agent` и `basic-ftp`. У browsers 3.2.3 proxy-agent остаётся **optional peer**;
добавление proxy support может вернуть FTP-цепочку и требует нового audit.
[Puppeteer 25 manifest](https://raw.githubusercontent.com/puppeteer/puppeteer/puppeteer-v25.12.0/packages/puppeteer/package.json),
[browsers 3.2.3 manifest](https://raw.githubusercontent.com/puppeteer/puppeteer/puppeteer-v25.12.0/packages/browsers/package.json).

Major 25 меняет ESM packaging и переводит `executablePath`/`defaultArgs` на
Promise; минимальный Node для текущего candidate — 22.12.0. Это нельзя молча
подменить под exact pin SDK и объявить совместимым.
[Официальный changelog 25.0.0](https://raw.githubusercontent.com/puppeteer/puppeteer/puppeteer-v25.0.0/packages/puppeteer/CHANGELOG.md).

В изолированном candidate выполнен `npm ci --ignore-scripts --no-fund`, затем
на Node 24.19.0 успешно проверены SDK import, используемый SDK CommonJS
`require('puppeteer')`, наличие `launch`/`connect` и конструирование
`Client(NoAuth)` без `initialize()`. Browser и profile не создавались, запросов
к WhatsApp не было. Это подтверждает только module loading/constructor,
**не** QR, readiness, reconnect или реальные сообщения. npm по-прежнему
показывает deprecation notices для glob 10.5.0 и fluent-ffmpeg 2.1.3; отсутствие
advisory в candidate audit не является доказательством полной безопасности.

Следующий конкретный путь — проверять полный Puppeteer 25.12.0 candidate,
сохранив current SDK и явный browser executable, а не менять отдельный
browsers major под Puppeteer 24. До принятия нужны:

1. Закреплённые Node/browser версии, reproducible clean install без scripts,
   graph audit и контроль отсутствия скачивания browser/неявного proxy path.
2. Local-only browser integration с новым временным профилем и локальной
   fixture-страницей: launch/close, page evaluate/exposeFunction, события,
   cancellation и отсутствие оставшегося процесса. В этом read-only review
   browser integration **не выполнялась**.
3. Полные lab authorization/QR lifecycle тесты, затем интеграция актуального SDK
   с owner-authorized live QR → stable identity → cancel/reconnect. Mock tests
   не заменяют этот этап; отправка требует отдельного указанного получателя.
4. Зафиксированный rollback и итоговое решение о совместимости. Только после
   этого обновляются app package/lock и пересматривается production gate.

Доказательства текущего review: `work/wa-audit-2026-10-07.json`,
`work/wa-tree-2026-10-07.json`, `work/wa-registry-2026-10-07.json` и три
candidate `audit.json`/lock. Они не содержат пользовательских аккаунтов или
credentials. Registry metadata и audit отражают дату проверки и могут измениться.

## Исторический результат — 29.09.2026: 5 high

Проверка: `npm.cmd audit --omit=dev --json` в `apps/connector-whatsapp/engine`. Установлены `whatsapp-web.js=1.34.7`, `puppeteer=24.38.0`, `qrcode=1.5.4`; lock committed. npm install выполнен с `PUPPETEER_SKIP_DOWNLOAD=true --ignore-scripts`; browser не скачивался. SDK import/Client(NoAuth) прошли без запуска браузера.

Результат: 5 high, 0 critical, 0 moderate. Пять flagged packages относятся к одной цепочке уязвимого распаковщика, а не пяти доказанным runtime exploit путям:

| Package | Dependency cause |
| --- | --- |
| extract-zip <=2.0.1 | Symlink archive path traversal / arbitrary writes |
| @puppeteer/browsers <=2.13.2 | extract-zip |
| puppeteer-core | @puppeteer/browsers |
| puppeteer 24.38.0 | browser installer/core |
| whatsapp-web.js 1.34.7 | pinned puppeteer |

Advisories: [GHSA-jmr9-qjv8-65gv](https://github.com/advisories/GHSA-jmr9-qjv8-65gv), [GHSA-7pqw-9j4j-h8q3](https://github.com/advisories/GHSA-7pqw-9j4j-h8q3). Проверено по npm audit и GitHub Advisory Database. Версия `@puppeteer/browsers=2.13.2` — последняя ветки 2 по registry на момент проверки; latest `3.2.3` имеет другой major. Автоматический npm fix предлагает downgrade whatsapp-web.js до1.34.2, это не принято без независимой проверки совместимости и безопасности.

В локальном prototype installer отключён: `.npmrc ignore-scripts=true`, runtime требует явно заданный `WA_BROWSER_EXECUTABLE` к отдельно установленному актуальному browser. Ни install scripts, ни CLI download не запускались. Это сокращает используемую поверхность, но не означает устранение advisory из dependency tree и не является разрешением production.

Перед live/pilot: пересмотреть актуальный patched upstream engine/Puppeteer, обновить lock, проверить отсутствие high/critical либо документировать отдельно обоснованное принятие риска, повторить SDK/QR/identity/recovery тесты на разрешённом аккаунте. NoAuth сохраняет только временный профиль Chromium во время lab; production encryption и persistent session lifecycle ещё не реализованы.

Дополнительные npm deprecation notices: `glob=10.5.0`, `fluent-ffmpeg=2.1.3`. Media API в этом prototype не включён. Сам факт отсутствия используемых media routes не отменяет необходимости обновления upstream dependencies.
