# wallet-service

Docker Compose автоматически выбирает архитектуру для запуска HTTP-сервиса.
Нужны Docker с Compose v2, доступ к сети при сборке и свободные порты 8080 и 8090.

```sh
cp .env.example .env
./scripts/db_init.sh --seed
docker compose up --build -d --wait
curl -i http://127.0.0.1:8080/health/live
curl -i http://127.0.0.1:8080/health/ready
```

Демо-реквизиты предназначены для локального запуска. PostgreSQL применяет их
при первой инициализации тома pgdata. База доступна внутри сети Compose.

Для проверки отказа выполните `docker compose stop db` и повторите оба запроса.
Ожидаются 200 для live и 503 для ready. Выполните `docker compose start db`
и повторите ready после запуска PostgreSQL. Ожидается 200.
Логи доступны через `docker compose logs wallet-service db`.
Команда `docker compose down` останавливает проект и сохраняет том.

## Создание заказа

Примените миграции командой `sh scripts/db_init.sh`, затем выполните
`docker compose up -d --build --wait`. Миграция 005 добавляет генерацию ID в PostgreSQL
с учётом уже занятых номеров и резервирует ID демо-заказов до 203 включительно.

В разделе «Заказы» нажмите «Стандарт · $80» или «Мини · $20». Каждое нажатие
создаёт один заказ со статусом CREATED. Оплата выполняется отдельно. При создании
баланс и журнал операций остаются прежними.

```sh
curl -i http://localhost:8080/api/orders \
  -H 'Authorization: Bearer demo-wallet-one' \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: demo-order-1' \
  -d '{"product_id":"standard"}'
```

POST /api/orders принимает только поле product_id. Сервер определяет цену
по коду товара (standard — 8000 центов, mini — 2000) и владельца по токену.
При создании ответ HTTP 201 содержит id, amount_cents и status. Неизвестный
товар или лишние поля дают 400. Ключ Idempotency-Key необязателен. Интерфейс
сохраняет его для повтора при таймауте. Тот же пользователь и товар с тем же
ключом получают HTTP 200 и текущий заказ. Другой товар с тем же ключом даёт
409 PRODUCT_CONFLICT. Без ключа каждый запрос создаёт отдельный заказ.

## Демо-кошелёк в браузере

Откройте http://localhost:8080/ и введите значение DEMO_TOKEN_1 или DEMO_TOKEN_2
из окружения Compose. По умолчанию это `demo-wallet-one` и `demo-wallet-two`.
Для совместной работы откройте второй профиль браузера с тем же токеном.
Вкладка хранит токен в sessionStorage. После закрытия вкладки войдите заново.
Кнопка ↻ запрашивает актуальное состояние кошелька.

Введите сумму в USD и нажмите «Пополнить». Оператор принимает решение
в отдельном окне на [странице оператора](http://localhost:8090/operator).
Вернитесь в кошелёк
кнопкой на странице или через историю браузера. Пока есть PENDING, видимая
вкладка обновляет данные каждые пять секунд. При таймауте нажмите «Повторить»
в той же вкладке. Для пополнения сохраняются исходная сумма и Idempotency-Key.

Backend раздаёт файлы public/ из образа wallet-service. После их изменения
выполните `docker compose up -d --build wallet-service`.

## Устройство

C++20, Drogon 1.9.11 с Trantor из подмодуля, JsonCpp 1.9.6,
libpqxx 7.10.1, PostgreSQL 17.12. Системные пакеты берутся из Debian Bookworm.
HTTP-маршруты находятся в src/http, проверка БД в src/persistence.
Модули application, domain, payments и web появятся вместе с бизнес-логикой.

API выполняет операции БД в четырёх рабочих потоках на каждый экземпляр
backend. Лимит в 32 задачи включает выполняемые и ожидающие операции. Если
мест нет, API возвращает 503 DB_BUSY. Каждый поток при первой операции
открывает собственную сессию PostgreSQL с application_name=wallet-worker и
переиспользует её до разрыва связи или завершения потока. Транзакция
ограничена одной операцией. После разрыва соединение отбрасывается.
При неизвестном результате COMMIT клиент получает 503 COMMIT_UNKNOWN_RECHECK_WALLET.
Сервис не повторяет операцию автоматически.

Для ready выделен один поток и одно место ожидания. При переполнении
возвращается 503. Каждая проверка открывает своё соединение и выполняет
SELECT 1. Проверка охватывает подключение и запрос, доступность схемы
кошелька пока не проверяется. Live отвечает независимо от базы.

На macOS arm64 проверена нативная сборка и работа с PostgreSQL 17.12.
Для нативной сборки с установленными библиотеками и доступными CMake-конфигами:

```sh
cmake -S . -B build
cmake --build build -j 4
```

Для AppleClang 21 при сборке Trantor потребовался флаг
`-DCMAKE_CXX_FLAGS=-Wno-error=unused-result`. При нативном запуске
задайте PGHOST, PGPORT, PGDATABASE, PGUSER и PGPASSWORD для своей БД.
На Apple Silicon проверены сборка образа linux/arm64 и запуск через Docker
Compose v5.8.1. При остановке PostgreSQL live вернул 200, ready вернул 503.
После запуска базы ready снова вернул 200 без перезапуска сервиса.

## Схема и демо-данные

Из корня проекта выберите одну команду. Скрипт запускает сервис db при
необходимости и ждёт готовности PostgreSQL до 60 секунд.

```sh
./scripts/db_init.sh                 # только новые миграции
./scripts/db_init.sh --seed          # затем добавить демо-данные
./scripts/db_init.sh --audit         # затем проверить кошельки
./scripts/db_init.sh --seed --audit  # миграции, демо-данные и аудит
```

Для обновления схемы повторите `./scripts/db_init.sh`. Мигратор сериализует запуск
транзакционной advisory-блокировкой и пропускает версии из schema_migrations.
Новые версии подключайте в db/migrate.sql через \ir с отдельной проверкой
номера. Уже применённые файлы не редактируйте. При ошибке Docker или SQL
скрипт завершается с ненулевым кодом и пропускает оставшиеся шаги.
Каждый SQL-файл выполняется в своей транзакции. Ошибка seed сохраняет уже
применённые миграции. Скрипт очищает свой временный каталог внутри db
при выходе и сохраняет том pgdata.

Seed предназначен для пустой демо-БД. Пользователи 1 и 2 получают по нулевому
USD-кошельку. Заказы 101–103 и 201–203 стоят по 80, 80 и 20 USD соответственно.
Повтор пропускает занятые ID, сохраняя текущие статусы и балансы.
Аудит в одном снимке PostgreSQL проверяет отрицательные остатки, расхождения
с суммой проводок, дубликаты и соответствие проводок статусам. Для заказа
CREATED проводок быть не должно, для PAID и ISSUED нужна одна PURCHASE,
для CANCELED — одна PURCHASE и один REFUND. Пополнение SUCCEEDED требует
одну TOPUP, а PENDING и FAILED — ни одной.

При нарушениях аудит выводит в stderr все найденные расхождения с ID,
фактическими и ожидаемыми значениями. Команда `./scripts/db_init.sh --audit`
возвращает 3 при нарушении инвариантов и 0 при успешной проверке.
Тесты аудита запускаются в отдельном Compose-проекте с временной БД
командой `python3 -m pytest -q tests/test_audit.py` (нужны pytest и Docker Compose).

Суммы хранятся в целых центах до 9223372036854775807. Модуль delta_cents
входит в составные внешние ключи вместе с владельцем и ID источника.
Для истории кошелька используйте порядок created_at DESC, id DESC.
Сервис меняет баланс и добавляет проводку в одной транзакции. Прямой UPDATE остатка может нарушить равенство с журналом.
Для webhook требуется уже сохранённый provider_session_id. До привязки
сессии обработчик возвращает 503 SESSION_NOT_LINKED. После повтора create с тем же ключом выполните redeliver.

## Проверки

### REST кошелька

Выполните `./scripts/db_init.sh --seed`, затем
выполните `docker compose up -d --build --wait wallet-service`.
Локальные демо-токены DEMO_TOKEN_1 и DEMO_TOKEN_2 задаются в .env.
По умолчанию это публичные demo-wallet-one и demo-wallet-two для пользователей
1 и 2. Сервер сопоставляет Bearer-токен с пользователем на каждом запросе.
Два клиента с одним токеном видят общий баланс. Для запуска вне Compose
нужно явно задать токены в окружении. Эти реквизиты только для локального демо.

```sh
auth="Authorization: Bearer demo-wallet-one"
curl -i -H "$auth" http://127.0.0.1:8080/api/wallet
curl -i -H "$auth" -X POST http://127.0.0.1:8080/api/orders/101/pay
curl -i -H "$auth" -X POST http://127.0.0.1:8080/api/orders/101/cancel
```

Чистый seed даёт ноль центов, поэтому первая оплата вернёт 409 INSUFFICIENT_FUNDS.
Команды pay и cancel игнорируют тело запроса. Поля code, status, order_id и balance_cents описывают итог
операции под блокировками. При повторе успешной операции ALREADY_PAID или
ALREADY_CANCELED возвращаются с HTTP 200. Чужой и неизвестный заказ дают
одинаковый 404. При 503 COMMIT_UNKNOWN_RECHECK_WALLET или потере ответа
запросите GET /api/wallet и сверьте статус и ledger по order_id.
Повтор той же команды для того же заказа защищён от повторного движения денег.
Если ранее была нехватка средств, новая попытка может пройти после пополнения.
Snapshot возвращает всю историю за один запрос, без пагинации.

Запустите `sh tests/api.sh` из корня проекта с Docker Compose, curl и Python 3.
Скрипт создаёт отдельный проект Compose с временной БД и случайным портом
на loopback, применяет миграции, seed и тестовые пополнения по 100 USD
с проводками, проверяет HTTP, моделирует выдачу SQL-фикстурой и удаляет
тестовый проект с его томом. Используйте tests/api.py только через этот скрипт.

На отдельной чистой БД после migrate и seed можно выполнить
`psql -X -d "$TEST_DATABASE" -f tests/constraints.sql`. Тест откатывает
данные, но может продвинуть последовательность ledger_entries.
Для проверки сумм нужен компилятор C++20:

```sh
mkdir -p build
c++ -std=c++20 -Isrc tests/money.cpp -o build/money-test
./build/money-test
```

## Оператор Mock Stripe

Для обновления существующей установки запустите `sh scripts/db_init.sh`, затем
`docker compose up -d --build --wait`. Миграция 004 добавляет время создания
пополнения в PostgreSQL. При запуске mock обновляет собственную SQLite.
У старых записей без достоверной даты отображается «Дата неизвестна».
Оба списка показывают новые записи сверху. Время отображается в часовом поясе браузера.
Wallet отсчитывает время от создания пополнения, mock — от создания сессии.

1. Откройте http://localhost:8090/operator и введите `MOCK_OPERATOR_TOKEN`
   (по умолчанию `demo-operator`). Страница входа публична. Для просмотра данных
   и действий нужен Bearer-токен. Страница хранит его в памяти до выхода или перезагрузки.
2. Нажмите «Обновить», выберите ожидающие сессии или найдите запись по ID.
   Список содержит сессии mock. Пополнение, для которого ещё не создана сессия,
   видно только в кошельке.
3. Нажмите «Подтвердить» или «Отклонить». При любом результате доставки webhook
   решение mock остаётся окончательным. Вверху страницы появятся результат доставки и ID события.
4. Для повторной отправки раскройте «События» и нажмите «Повторить webhook»
   рядом с нужным событием. Повтор сохраняет event ID и тело, подпись формируется заново.
   После ошибки доставки проверьте состояние wallet и повторите отправку.

В карточке сессии виден результат доставки самого нового события.
В разделе «События» у каждого webhook хранится последняя завершившаяся
попытка доставки. Поле last_delivery содержит HTTP-статус или unreachable,
код ответа wallet и время завершения в миллисекундах Unix. При перезапуске
mock автоматически добавляет поле в SQLite. У событий без записанного результата
показывается «Доставка: нет данных».

Например, «Подтверждено» и HTTP 503 SESSION_NOT_LINKED означают, что mock
принял платёж, а wallet ещё ждёт привязки сессии. После привязки повторите
webhook и проверьте HTTP 200 ACCEPTED. Ответ 200 TERMINAL_CONFLICT означает,
что wallet зарегистрировал противоречие и сохранил прежний итог.
Фактическое зачисление проверяйте по статусу пополнения и истории кошелька.

### Денежные значения в браузере

Кошелёк запрашивает `GET /api/wallet?money=string&ids=string`.
Параметр `money=string` возвращает `balance_cents`, `amount_cents` и `delta_cents`
десятичными строками. Браузер форматирует целые центы через BigInt.
Параметр `ids=string` независимо переводит `orders[].id`, `ledger[].id`
и ненулевые `ledger[].order_id` в строки. Это сохраняет точность при подстановке
номера заказа в URL. Значения null и UUID сохраняют исходный формат.
По умолчанию суммы и bigint ID остаются числами. Поле `topups[].created_at`
содержит время с часовым поясом или null для старых записей.

При восстановлении страницы кошелёк сверяет владельца сохранённой операции
с токеном текущей сессии. Повтор использует исходный ключ идемпотентности.
Выход, новый вход и ответ 401 сбрасывают сохранённую операцию.

## Локальный Checkout

Mock поддерживает только описанные ниже JSON-запросы. Карты и учётные данные Stripe не нужны.
Для новой демо-БД с настроенным .env выполните следующие команды. Для уже заполненной базы
запустите scripts/db_init.sh без --seed.

```sh
sh scripts/db_init.sh --seed
docker compose up -d --build --wait
python3 tests/checkout.py
```

Пример для стандартных демо-токенов (bash, jq). Ключ уникален в пределах пользователя.
Сумма от 1 до 10 000 000 центов USD. При 502 повторите запрос с тем же ключом и суммой.

```bash
key=$(uuidgen)
create() {
  curl -fsS http://localhost:8080/api/topups -H 'Authorization: Bearer demo-wallet-one' \
    -H "Idempotency-Key: $key" -H 'Content-Type: application/json' -d '{"amount_cents":1250}'
}
result=$(create)
echo "$result"
id=$(jq -r .id <<< "$result")
sid=$(jq -r .provider_session_id <<< "$result")
curl -fsS "$(jq -r .checkout_url <<< "$result")"
docker compose restart mock-stripe wallet-service
curl -fsS --retry 10 --retry-connrefused http://localhost:8080/health/ready
create
curl -fsS "http://localhost:8080/api/topups/$id" -H 'Authorization: Bearer demo-wallet-one'

operator() {
  curl -fsS "http://localhost:8090/operator/$sid/$1" -H 'Authorization: Bearer demo-operator' \
    -H 'Content-Type: application/json' -d "$2"
}
operator unpaid '{}'
paid=$(operator async-success '{}')
echo "$paid"
event=$(jq -c '{event_id:.event.id}' <<< "$paid")
operator redeliver "$event"
operator duplicate "$event"
operator contradiction '{}'
```

Откройте checkout_url в браузере. Страницу можно закрыть до решения оператора.
Для новой сессии доступны success (completed с paid) или failure (async_payment_failed).
unpaid отправляет completed без завершения. async-success отправляет async_payment_succeeded.
Повторное завершение возвращает 409. Только contradiction создаёт противоположное событие
с флагом contradiction в ответе оператора. Исходный результат сохраняется в SQLite в volume checkout.

Mock принимает POST /v1/checkout/sessions с Idempotency-Key и JSON
`{"amount_total":1250,"currency":"usd"}`. Wallet использует UUID пополнения как ключ.
При повторе mock возвращает ту же сессию с текущим payment_status.
Переменная MOCK_PUBLIC_URL задаёт публичный адрес mock для браузера (по умолчанию http://localhost:8090).
Wallet проверяет совпадение URL с этим адресом и путём /checkout/{session_id}.
MOCK_OPERATOR_TOKEN и MOCK_WEBHOOK_SECRET задают локальные тестовые значения.
Каждая доставка подписывает байты JSON с префиксом Unix timestamp и точкой через HMAC-SHA256.

### Приём событий Checkout

POST /api/webhooks/stripe проверяет Stripe-Signature формата t=...,v1=... по исходным байтам
запроса. Допуск времени составляет 300 секунд в обе стороны. Для этого подмножества
Checkout принимаются только usd и сумма в центах из связанного пополнения.
Владельца определяет wallet по provider_session_id.

| Событие | payment_status | Действие для PENDING |
| --- | --- | --- |
| checkout.session.completed | unpaid | Записать событие, оставить PENDING |
| checkout.session.completed | paid | SUCCEEDED и зачисление |
| checkout.session.async_payment_succeeded | paid | SUCCEEDED и зачисление |
| checkout.session.async_payment_failed | unpaid | FAILED без зачисления |

Обработчик блокирует кошелёк, затем пополнение и проверяет привязку повторно.
Событие, статус, проводка TOPUP и баланс фиксируются одной транзакцией.
redeliver повторяет исходное тело, duplicate создаёт новый event id.
Оба получают HTTP 200 после commit. Существующий event id для другой сессии
или другого целевого статуса возвращает 409. В webhook_events.processed_status
хранится целевой статус из события. Первый терминальный переход окончателен.
Противоположный исход сохраняется для диагностики, получает HTTP 200 TERMINAL_CONFLICT
и предупреждение в логе. Поздний unpaid также сохраняет конечный статус пополнения.
Сверка с реальным Stripe выходит за рамки демо.

Запустите `sh tests/webhook.sh` из корня проекта с настроенным .env.
Скрипт создаёт отдельный Compose-проект со случайными портами, запускает HTTP-проверки,
перезапускает сервисы и PostgreSQL, выполняет tests/webhook.sql и удаляет тестовые volumes.
Тест tests/checkout.py при отдельном запуске зачисляет 1250 демо-центов первому пользователю.

## Проверки и нагрузка

Для `make verify` нужны C++20, Docker Compose v2, curl, Python 3 с pip и pytest.
Задайте POSTGRES_USER, POSTGRES_DB и POSTGRES_PASSWORD в окружении
или в локальном .env по образцу .env.example. Команда последовательно запускает
`make unit`, `make docker`, `make integration` и `make e2e`.
Интеграционные проверки используют отдельные проекты Compose с временными томами.

На GitHub откройте Actions → Wallet load → Run workflow для полного
[нагрузочного прогона](tests/load/README.md). Сводка появится в Summary запуска.
Исторические результаты Docker Desktop доступны отдельно:
[основной прогон](docs/benchmarks/summary.md),
[повторные замеры](docs/benchmarks/repeat/summary.md),
[сравнение подключений A/B](docs/benchmarks/workers/summary.md).

### ASan и UBSan

В окружении с заданными POSTGRES_USER, POSTGRES_DB и POSTGRES_PASSWORD
выполните из корня проекта:

```sh
export WALLET_SANITIZERS=1
sh tests/api.sh
sh tests/webhook.sh
sh tests/e2e.sh
```

Эти сценарии собирают Docker-этап `sanitizers` с
`-DCMAKE_BUILD_TYPE=Sanitizers`. Инструментируется исполняемый файл
`wallet-service`. Перед удалением контейнеров тесты выводят логи backend
за все перезапуски и завершаются с ошибкой при диагностике ASan или UBSan.
В GitHub Actions откройте шаг соответствующего сценария в задании
**C++ backend · ASan + UBSan**. Для возврата к обычным тестам выполните
`unset WALLET_SANITIZERS`.

### Браузерные тесты Playwright

Нужны Node.js 22 с npm, Python 3, Docker Compose v2 и OpenSSL. Из корня репозитория:

```sh
npm ci --prefix tests/browser
tests/browser/node_modules/.bin/playwright install --with-deps chromium
sh tests/browser/run.sh
```

Скрипт создаёт отдельный проект Compose с PostgreSQL, C++ backend и mock Stripe
на свободных локальных портах. Две независимые сессии проверяют один кошелёк:
ожидающее пополнение обновляется автоматически, после оплаты и отмены
пользователь нажимает «Обновить». Мобильный сценарий использует сенсорный
Chromium с экраном 390 × 844. После тестов скрипт запускает SQL-аудит
и удаляет контейнеры и тома проекта.

При падении теста снимки экрана доступны в `tests/browser/test-results/`.
GitHub Actions хранит их в артефакте `playwright-screenshots` семь дней.
