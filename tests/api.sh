#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
project="wallet-api-test-$$"
if [ "${WALLET_SANITIZERS:-}" = 1 ]; then
    export COMPOSE_FILE=compose.yaml:tests/sanitizers.yaml
fi
compose() {
    docker compose -p "$project" "$@"
}
cleanup() {
    compose down -v --remove-orphans
}
trap cleanup EXIT
compose up -d --wait db
compose cp db db:/tmp/sql
set -- docker compose -p "$project" exec -T db sh -c \
    'exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' psql
"$@" -f /tmp/sql/migrate.sql -f /tmp/sql/seed.sql
"$@" -f - < tests/api_fixture.sql
export DEMO_TOKEN_1=client-one DEMO_TOKEN_2=client-two
compose build wallet-service
finish_api() {
    status=$?
    if [ "${WALLET_SANITIZERS:-}" = 1 ]; then
        sh tests/check-sanitizers.sh "$project-api" || status=1
    elif [ "$status" -ne 0 ]; then
        docker logs "$project-api" >&2 || true
    fi
    docker rm -f "$project-api" >/dev/null || status=1
    cleanup
    exit "$status"
}
trap finish_api EXIT
compose run --no-deps -d -p 127.0.0.1::8080 --name "$project-api" wallet-service
port=$(docker port "$project-api" 8080/tcp)
export TEST_URL="http://$port"
python3 tests/wait_ready.py "$project-api" "$TEST_URL"
python3 tests/api.py "$@"
"$@" -f /tmp/sql/audit.sql
