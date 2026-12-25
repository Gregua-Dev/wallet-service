#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export COMPOSE_PROJECT_NAME="wallet-hooks-$$"
export DEMO_TOKEN_1=demo-wallet-one DEMO_TOKEN_2=demo-wallet-two
export MOCK_OPERATOR_TOKEN=demo-operator MOCK_WEBHOOK_SECRET=whsec_local_test
export COMPOSE_FILE="./.hooks-$$.yaml"
sed -e 's/127.0.0.1:8080:8080/127.0.0.1::8080/' -e 's/127.0.0.1:8090:8090/127.0.0.1::8090/' compose.yaml > "$COMPOSE_FILE"
config=$COMPOSE_FILE
if [ "${WALLET_SANITIZERS:-}" = 1 ]; then
    export COMPOSE_FILE="$config:tests/sanitizers.yaml"
fi
cleanup() {
    status=$?
    if [ "${WALLET_SANITIZERS:-}" = 1 ]; then
        container=$(docker compose ps -aq wallet-service)
        if [ -n "$container" ]; then
            sh tests/check-sanitizers.sh "$container" || status=1
        fi
    fi
    docker compose down -v
    rm -f "$config"
    exit "$status"
}
trap cleanup EXIT
sh scripts/db_init.sh --seed
docker compose exec -T db sh -c 'exec psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < tests/constraints.sql
docker compose up -d --build --wait
export TEST_URL="http://$(docker compose port wallet-service 8080)"
export MOCK_URL="http://$(docker compose port mock-stripe 8090)"
python3 tests/checkout.py
python3 tests/webhook.py
