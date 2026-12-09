# UCaseLab

UCaseLab хранит юзер-кейсы, их версии и результаты проверок в самостоятельно развёртываемом веб-приложении с MCP-доступом для агентов.

Стек: FastAPI, SQLAlchemy/Alembic, PostgreSQL 17, React/TypeScript, Vite, Tailwind CSS и Python MCP SDK. Зависимости закреплены в `uv.lock` и `apps/web/package-lock.json`.

## Общий вход через Keycloak

По умолчанию доступен прямой вход. Для дополнительного входа используйте
существующий realm Gitmora и отдельный закрытый OIDC-клиент `ucaselab`.
Укажите серверу `KEYCLOAK_ISSUER`, `KEYCLOAK_CLIENT_ID`
и `KEYCLOAK_CLIENT_SECRET`. Issuer заканчивается путём realm,
например `https://gitmora.example.com/auth/realms/gitmora`.
Зарегистрируйте точный URL возврата
`${PUBLIC_URL}/api/auth/keycloak/callback` с доменом этого кабинета.
В клиенте включите Authorization Code, PKCE S256 и подпись ID token RS256.
Настройте прокси так, чтобы у URL возврата не записывалась строка запроса.
Примените штатные миграции базы перед запуском. [Настройка realm Gitmora](https://github.com/afkbot-io/gitmora/blob/main/docs/identity-hosting.md#общий-вход-для-notemora-ucaselab-и-tasktopia)

При первом входе через Keycloak подтвердите пароль существующего аккаунта
UCaseLab. Привязка использует точную пару issuer и subject из проверенного
ID token. Проекты, роли и история остаются у исходного аккаунта. Прямой
вход доступен и при недоступности Keycloak. Для отключения Keycloak уберите
все три переменные из окружения приложения.

## Возможности

- Юзер-кейсы со шагами, ожиданиями, положительными и отрицательными вариантами данных; папки и связанные спецификации.
- Черновики, опубликованные версии, сравнение изменений, предложения и обсуждения.
- Планы и прогоны с подготовкой доступов, наблюдениями, доказательствами и отчётами PDF/CSV/JSON. Внешнюю задачу можно связать ссылкой.
- Проекты с четырьмя ролями, окружения и зашифрованные тестовые аккаунты.

## Быстрый старт

Для новой локальной копии нужны Git, работающий Docker Engine (или Docker Desktop) с Compose v2 и Python 3.12–3.14. Проверьте `git --version`, `docker compose version` и `python3 --version`; Compose должен поддерживать `up --wait`:

```bash
git clone https://github.com/afkbot-io/ucaselab.git
cd ucaselab
python3 scripts/init_env.py
python3 scripts/package_skills.py
docker compose -f compose.yaml -f compose.dev.yaml -f compose.local.yaml up -d --build
```

`init_env.py` создаёт `.env` с уникальными ключами и правами 0600; существующий файл не перезаписывает. Не добавляйте `.env` в Git. Для существующей установки следуйте [порядку обновления](docs/DEPLOYMENT.md#обновление).

Дождитесь успешного ответа http://localhost:8080/api/health/ready (после первой сборки это может занять время); состояние сервисов — `docker compose -f compose.yaml -f compose.dev.yaml -f compose.local.yaml ps`. Откройте http://localhost:8080, зарегистрируйтесь и подтвердите адрес через локальную почту Mailpit на http://localhost:8029. Создайте проект: его создатель становится руководителем. Демонстрационные данные не добавляются, письма остаются в Mailpit.

## Развёртывание

Установка на Linux с HTTPS и основным `compose.yaml` описана в [руководстве развёртывания](docs/DEPLOYMENT.md). Настройте SMTP либо задайте `EMAIL_ENABLED=false`: без почты доступен вход по паролю, ссылки восстановления не отправляются.

Сохраняйте `.env`, пароль БД, `SECRET_KEY` и `ENCRYPTION_KEY` вне репозитория. Перед обновлением подготовьте [резервную копию и проверьте порядок восстановления](docs/DEPLOYMENT.md#резервное-копирование): копия содержит БД, вложения и секретный `environment.env`, ей нужно закрытое хранение. Прежние ключи нужны для восстановления; `docker compose down -v` удаляет данные.

## Разработка и проверки

Дополнительно нужны [uv 0.10.9](https://docs.astral.sh/uv/getting-started/installation/) (версия CI и API-образа), Python 3.13, Node.js 22.12+ с npm 10 и GNU Make. Vite 7 также поддерживает Node.js 20.19+; контейнер frontend и CI используют Node.js 22. Git и Make не закреплены по версии: нужны обычные `clone` и выполнение целей Makefile. Linux и macOS используют команды ниже; в Windows используйте WSL2 с Docker integration. Убедитесь, что `uv --version`, `node --version`, `npm --version` и `make --version` доступны в текущем терминале. uv может загрузить Python 3.13 при синхронизации.

Из корня локальной копии сгенерируйте `.env`, если его ещё нет, и установите зависимости:

```bash
python3 scripts/init_env.py
uv sync --frozen --python 3.13
make dev-db
make migrate
npm ci --prefix apps/web
make skills
```

`make dev-db` ждёт успешного healthcheck PostgreSQL перед возвратом; при ошибке устраните причину до `make migrate`. `make api`, `make worker` и миграции читают локальный `.env`. При существующем `.env` пропустите первую команду и проверьте локальные настройки. В отдельных терминалах запустите `make api`, `make worker` и `make web`. Интерфейс: http://localhost:5173, API: http://127.0.0.1:8017, Mailpit: http://localhost:8029. Порты БД и SMTP — 54329 и 10259. Готовность API: http://127.0.0.1:8017/api/health/ready. Регистрация, подтверждение письма в Mailpit и создание первого проекта выполняются так же, как в быстром старте. `make skills` собирает каталог и архивы навыков для скачивания и MCP; он также входит в `make test`.

- `make test` — тесты, линтеры, типы, документация и сборка.
- `make test-ui` — браузерные проверки Playwright.
- `make test-all` — обе группы.

Используйте отдельный локальный PostgreSQL с применёнными миграциями, без рабочих данных. Подготовка, состав проверок, браузерная матрица и отчёты — в [TESTING.md](docs/TESTING.md); выполненные проверки и их ограничения — в [VERIFICATION.md](docs/VERIFICATION.md).

## Документация

Для агента создайте токен в профиле → «MCP-доступ»: endpoint `https://ваш-домен/mcp/`, транспорт Streamable HTTP, заголовок `Authorization: Bearer …`. Выберите «Выбранные проекты» или «Все проекты» (включая будущие доступные проекты). Доступ можно изменить в профиле без перевыпуска и продления токена. Токен показывается один раз. Передайте агенту `https://ваш-домен/ai.md` с каталогом девяти навыков; токен и инструкции проекта выдаются отдельно с проверкой доступа. Навыки также скачиваются в профиле. Агент выполняет действия собственным браузером, устройством или API-инструментами, а платформа сохраняет сценарии и результаты.

- [Модель приложения и ограничения](docs/IMPLEMENTATION.md)
- [MCP-контракт](docs/MCP_CONTRACT.md), [схемы](docs/API_SCHEMA.json) и [их генератор](scripts/generate_api_schema.py)
- [Навыки: версии и пересборка](docs/SKILLS.md), [задачи их оценки](docs/evals/README.md)
- [Подготовка прогона](docs/RUN_PREPARATION.md)
- [Темы и чтение кейсов](docs/APPEARANCE.md), [визуальная система](docs/implementation/DESIGN.md)

## Лицензия

Собственный код UCaseLab распространяется по [MIT](LICENSE). Условия шрифтов и сведения о зависимостях — в [уведомлениях о сторонних компонентах](THIRD_PARTY_NOTICES.md).
