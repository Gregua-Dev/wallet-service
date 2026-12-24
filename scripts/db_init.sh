#!/bin/sh
set -eu

usage() {
    echo 'Usage: scripts/db_init.sh [--seed] [--audit]'
}

seed=false
audit=false
for arg in "$@"; do
    case "$arg" in
        --seed) seed=true ;;
        --audit) audit=true ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $arg" >&2; usage >&2; exit 2 ;;
    esac
done

cd "$(dirname "$0")/.."
docker compose up -d --no-recreate --wait --wait-timeout 60 db

# Keep the relative paths used by psql \ir, even for concurrent runs.
sql_dir=$(docker compose exec -T db mktemp -d /tmp/wallet-sql.XXXXXXXX)
cleanup() {
    docker compose exec -T db rm -rf -- "$sql_dir"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
docker compose cp db/. "db:$sql_dir/"

run_sql() {
    docker compose exec -T db sh -c '
        exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f "$1"
    ' psql "$sql_dir/$1.sql"
}

run_sql migrate
if "$seed"; then
    run_sql seed
fi
if "$audit"; then
    run_sql audit
fi
