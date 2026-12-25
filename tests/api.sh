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
if [ "${WALLET_SANITIZERS:-}" = 1 ]; then
    trap 'status=$?; sh tests/check-sanitizers.sh "$project-api" || status=1; cleanup; exit "$status"' EXIT
    remove=""
else
    trap 'docker rm -f "$project-api" >/dev/null; cleanup' EXIT
    remove=--rm
fi
compose run --no-deps -d $remove -p 127.0.0.1::8080 --name "$project-api" wallet-service
port=$(docker port "$project-api" 8080/tcp)
export TEST_URL="http://$port"
curl -fsS --retry 5 --retry-connrefused "$TEST_URL/health/ready"
python3 tests/api.py "$@"
"$@" -f /tmp/sql/audit.sql
