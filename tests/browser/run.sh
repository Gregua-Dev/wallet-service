#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
export COMPOSE_PROJECT_NAME="wallet-browser-$$"
export COMPOSE_FILE="./.browser-$$.yaml"
export POSTGRES_USER=browser POSTGRES_DB=wallet_browser
export POSTGRES_PASSWORD=$(openssl rand -hex 24)
export DEMO_TOKEN_1=browser-one DEMO_TOKEN_2=browser-two
export MOCK_OPERATOR_TOKEN=browser-operator MOCK_WEBHOOK_SECRET=whsec_browser
# Checkout URLs must match on both services before the mock starts.
mock_port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
export MOCK_PUBLIC_URL="http://127.0.0.1:$mock_port"
sed -e "s/127.0.0.1:8090:8090/127.0.0.1:$mock_port:8090/" -e 's/127.0.0.1:8080:8080/127.0.0.1::8080/' compose.yaml > "$COMPOSE_FILE"
cleanup() {
    docker compose down -v
    rm -f "$COMPOSE_FILE"
}
trap cleanup EXIT
sh scripts/db_init.sh --seed
# Adjacent order IDs that would collapse to the same JavaScript Number.
docker compose exec -T db psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    -c 'ALTER TABLE orders ALTER COLUMN id RESTART WITH 9007199254740992'
docker compose up -d mock-stripe
docker compose up -d --build --wait wallet-service
export WALLET_URL="http://$(docker compose port wallet-service 8080)"
npx --prefix tests/browser playwright test --config tests/browser/playwright.config.js
sh scripts/db_init.sh --audit
