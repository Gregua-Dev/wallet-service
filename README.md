# wallet-service

Каркас HTTP-сервиса для Apple Silicon (linux/arm64 в Docker Desktop).
Нужны Docker с Compose v2, доступ к сети при сборке и свободный порт 8080.

```sh
cp .env.example .env
./scripts/db_init.sh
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

## Устройство

C++20, Drogon 1.9.11 с Trantor из подмодуля, JsonCpp 1.9.6,
libpqxx 7.10.1, PostgreSQL 17.12. Системные пакеты берутся из Debian Bookworm.
HTTP-маршруты находятся в src/http, проверка БД в src/persistence.
Модули application, domain, payments и web появятся вместе с бизнес-логикой.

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
Аудит в одном read-only снимке выводит отрицательные остатки, расхождения
с суммой проводок и повторные эффекты. Норма для каждого запроса — 0 строк.
Ненулевой результат выборки сам по себе не меняет exit code psql.

Суммы хранятся в целых центах до 9223372036854775807. Модуль delta_cents
входит в составные внешние ключи вместе с владельцем и ID источника.
Для истории кошелька используйте порядок created_at DESC, id DESC.
При будущей записи движения сервис должен менять баланс и добавлять проводку
в одной транзакции. Прямой UPDATE остатка может нарушить равенство с журналом.
Для webhook требуется уже сохранённый provider_session_id. До привязки
сессии обработчику потребуется повторная доставка события.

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
POST игнорирует тело. Поля code, status, order_id и balance_cents описывают итог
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
MOCK_OPERATOR_TOKEN и MOCK_WEBHOOK_SECRET задают локальные тестовые значения.
Каждая доставка подписывает байты JSON с префиксом Unix timestamp и точкой через HMAC-SHA256.
До реализации POST /api/webhooks/stripe ожидается webhook_status 404. Wallet сохраняет PENDING,
баланс не меняется. redeliver повторяет исходное тело, duplicate создаёт новый event id.
