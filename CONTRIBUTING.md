# Разработка Messenger Platform

## Ветка, ответственность и передача работы

1. Проверьте `git status -sb`, `git worktree list`, `git fetch origin` и открытые PR.
   Начните от актуальной `origin/main` в собственной ветке, например `fix/inbox-filter`.
   Не переключайте чужую копию. При параллельной работе используйте отдельные worktree.
2. Зафиксируйте в текущей задаче или PR владельца, базовый SHA, границы файлов,
   ожидаемое поведение и проверки. Разделите работу по модулям. За общий контракт,
   миграции и итоговый OpenAPI отвечает один интегратор. Согласуйте изменения до правок.
3. Давайте коммитам короткие названия по смыслу изменения. При передаче укажите
   ветку, SHA, незакоммиченные файлы, команды, результаты, пропуски и следующий шаг.
   Обновляйте [статус продукта](docs/project-status.md) при изменении возможностей.
4. Перед PR проверьте `git diff --check` и `git diff origin/main...HEAD`, отдельно
   просмотрите незакоммиченные файлы. Попросите независимого ревьюера проверить diff,
   воспроизвести важный сценарий и проверить границы доступа. Для `main` нужны PR,
   актуальная база, закрытые обсуждения и успешные **Python checks** и **Console checks**.
   Публикация и слияние требуют согласования с владельцем.

## Подготовка и быстрые проверки

Из корня проекта используйте Python 3.12, uv 0.12.20 и Node.js 24, как в
[CI](.github/workflows/ci.yml). Локально поддерживается также Python 3.13.
После клонирования или изменения зависимостей установите их по lock-файлам.

```powershell
uv sync --locked --extra media --python 3.12
npm --prefix apps/console ci
```

Если uv отсутствует в PATH, Windows-скрипт [подготовки стенда](docs/runbook.md#проверки-с-postgresql)
устанавливает его в `work/uv-0.12.20/Scripts/uv.exe`. Для этого режима нужен
отдельный локальный стенд. Не запускайте подготовку БД ради проверки одного файла.

Для итерации выберите файл или один тест. После синхронизации достаточно
интерпретатора из `.venv`. Ниже даны независимые примеры для Windows.

```powershell
.venv/Scripts/python.exe -m pytest -q tests/test_local_launcher.py
.venv/Scripts/python.exe -m pytest -q tests/test_contracts.py
npm --prefix apps/console run test:ui -- inbox.spec.ts
```

UI-тесты используют Edge, синтетические ответы и свой Vite на порту 4174.
Для сценариев с базой используйте [отдельный тестовый запуск](docs/runbook.md#проверки-с-postgresql).

## Проверки перед выпуском

Оба задания CI обязательны для слияния. На Windows задание **Python checks**
поднимает отдельный PostgreSQL 18.6, запускает основной набор и `tests_media`,
проверяет оба отчёта JUnit и останавливает базу. Любой пропущенный тест или
пустой отчёт прерывает проверку. Задание **Console checks** проверяет кабинет
и запускает тесты WhatsApp с имитацией клиента без браузера и QR-сессии.

После установки зависимостей повторите проверки в [отдельной копии для
синтетических данных](docs/runbook.md#проверки-с-postgresql). Подготовка
PostgreSQL создаёт или обновляет локальные базы и роли. Для полного профиля Python требуется Windows.

```powershell
uv run --locked --no-sync ruff check .
uv run --locked --no-sync python scripts/export_openapi.py --check
./scripts/setup-postgres.ps1
uv run --locked --no-sync python scripts/local.py test -q -rs -W error
uv run --locked --no-sync python -m pytest -q -rs -W error tests_media
./.venv/Scripts/python.exe scripts/local.py pg-stop
npm --prefix apps/console run test:config
npm --prefix apps/console run build
npm --prefix apps/connector-whatsapp/engine test
```

При изменении публичного API проверьте [совместимость](docs/api-compatibility.md),
обновите контракты и примеры, запустите `uv run --locked --no-sync python scripts/export_openapi.py`
и просмотрите diff схемы. Обычный pytest без подключения пропускает интеграционные
тесты. Для полной локальной проверки добавьте `npm --prefix apps/console run test:ui`,
[HTTP smoke и E2E](docs/runbook.md#проверки-с-postgresql). Укажите точные результаты
каждого профиля и окружение. Правила [безопасности](docs/security-model.md)
и [условия внешних проверок](docs/live-smoke.md) действуют отдельно.
