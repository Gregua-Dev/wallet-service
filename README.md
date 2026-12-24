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
