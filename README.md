# wallet-service

Каркас HTTP-сервиса для Apple Silicon (linux/arm64 в Docker Desktop).
Нужны Docker с Compose v2, доступ к сети при сборке и свободный порт 8080.

```sh
cp .env.example .env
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

Миграции запускаются вручную через psql. Из корня проекта при запущенном db
выполните в одной сессии shell:

```sh
sql_dir=$(docker compose exec -T db mktemp -d)
docker compose cp db/. "db:$sql_dir/"
wallet_sql() {
    docker compose exec -T db sh -c 'exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f "$1"' psql "$sql_dir/$1.sql"
}
wallet_sql migrate
wallet_sql seed
wallet_sql audit
```

Для повторного применения снова скопируйте актуальный каталог db в новый
временный каталог и выполните команды выше. Мигратор сериализует запуск
транзакционной advisory-блокировкой и пропускает версии из schema_migrations.
Новые версии подключайте в db/migrate.sql через \ir с отдельной проверкой
номера. Уже применённые файлы не редактируйте. Ошибка откатывает транзакцию.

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

На отдельной чистой БД после migrate и seed можно выполнить
`psql -X -d "$TEST_DATABASE" -f tests/constraints.sql`. Тест откатывает
данные, но может продвинуть последовательность ledger_entries.
Для проверки сумм нужен компилятор C++20:

```sh
mkdir -p build
c++ -std=c++20 -Isrc tests/money.cpp -o build/money-test
./build/money-test
```
