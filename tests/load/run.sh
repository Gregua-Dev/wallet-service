#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
out=${1:-load-$(date -u +%Y%m%dT%H%M%SZ)}
if [ "$#" -gt 0 ]; then shift; fi
deps=$(mktemp -d)
trap 'rm -rf "$deps"' EXIT
python3 -m pip install -q --target "$deps" 'psycopg[binary]==3.2.13'
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$deps" python3 tests/load/run.py "$out" "$@"
python3 tests/load/report.py "$out"
