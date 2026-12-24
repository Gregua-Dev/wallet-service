#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
deps=$(mktemp -d)
trap 'rm -rf "$deps"' EXIT
python3 -m pip install -q --target "$deps" -r tests/e2e/requirements.txt
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$deps" python3 -m pytest -p no:cacheprovider -x -q tests/e2e
