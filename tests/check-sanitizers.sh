#!/bin/sh
set -eu
# Read all starts of the container, including crashes before a restart.
status=0
for container in "$@"; do
    docker stop "$container" >/dev/null
    code=$(docker inspect -f '{{.State.ExitCode}}' "$container")
    log=$(mktemp)
    docker logs "$container" > "$log" 2>&1
    cat "$log"
    if grep -Eq 'AddressSanitizer|UndefinedBehaviorSanitizer|LeakSanitizer|runtime error:' "$log"; then
        status=1
    fi
    rm -f "$log"
    case "$code" in
        0|143) ;;
        *) echo "Backend $container exited with $code" >&2; status=1 ;;
    esac
done
exit "$status"
