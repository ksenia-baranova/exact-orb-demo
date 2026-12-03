#!/bin/sh
set -eu
umask 077

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
current="$root/current"
if [ ! -L "$current" ]; then
    if [ -e "$current" ]; then
        printf '%s\n' 'The staging current path must be a release symlink' >&2
        exit 1
    fi
    exec "$root/bin/run-local"
fi

release=$(realpath -e -- "$current")
case "$release" in
    "$root"/releases/*) ;;
    *) printf '%s\n' 'The staging release is outside releases/' >&2; exit 1 ;;
esac

set -a
. "$root/config/stage.env"
set +a
export EXACT_ORB_PLACES_DB="$release/data/places.sqlite"
export EXACT_ORB_EPHEMERIS_PATH="$release/ephe"
export EXACT_ORB_EPHE_PATH="$EXACT_ORB_EPHEMERIS_PATH"
export EXACT_ORB_SESSION_DB="${EXACT_ORB_SESSION_DB:-$root/state/sessions.sqlite3}"
cd "$root"
exec "$release/venv/bin/python" -I "$root/bin/serve.py"
