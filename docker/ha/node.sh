#!/bin/sh
# The controller alone can update /ha. No data directory is overwritten on rejoin.
set -eu
base=/var/lib/postgresql/data
if [ "$(id -u)" = 0 ]; then
    chown postgres:postgres "$base"
    chmod 700 "$base"
    exec gosu postgres /bin/sh "$0" "$@"
fi
umask 077
case "$NODE" in a|b) ;; *) exit 1 ;; esac
if [ "$1" = init ]; then
    [ "$NODE" = a ] && [ ! -e /ha/state ] || exit 1
    export PGDATA="$base/db-1"
    [ ! -e "$PGDATA" ] || exit 1
    printf '%s\n' "$HA_ADMIN_PASSWORD" | initdb --pwfile=/dev/stdin --auth-local=peer \
        --auth-host=scram-sha-256 --data-checksums -E UTF8
    echo 'host replication stream_repl all scram-sha-256' >>"$PGDATA/pg_hba.conf"
    echo 'host all all all scram-sha-256' >>"$PGDATA/pg_hba.conf"
    pg_ctl -w -l /tmp/init.log -o "-c listen_addresses='' -c log_min_error_statement=panic" start
    psql -X -v ON_ERROR_STOP=1 -d postgres <<'SQL'
\getenv repl HA_REPLICATION_PASSWORD
CREATE ROLE stream_repl LOGIN REPLICATION PASSWORD :'repl';
CREATE DATABASE manufoundry;
\connect manufoundry
CREATE EXTENSION pg_stat_statements;
SQL
    pg_ctl -w -m fast stop
    exit 0
fi

read -r writer system generation < /ha/state
phase=active
case "$writer" in
    a|b) ;;
    blocked-a|blocked-b|promoting-a|promoting-b)
        phase=${writer%-*}
        writer=${writer#*-}
        [ "$NODE" != "$writer" ] && [ "$1" = start ] || exit 1 ;;
    *) exit 1 ;;
esac
case "$generation" in ''|*[!0-9]*) exit 1 ;; esac
if [ "$writer" != "$NODE" ]; then generation=$((generation + 1)); fi
export PGDATA="$base/db-$generation"
export PGPASSFILE="$base/pass-$generation"
if [ "$1" = seed ] || [ "$1" = reseed ]; then
    exec 9>"$base/.clone.lock"
    flock -n 9
    [ "$NODE" != "$writer" ] || exit 1
    if [ -e "$PGDATA" ]; then
        # Retry a completed, atomically installed clone after a controller crash.
        [ -e "$PGDATA/standby.signal" ] && [ ! -e "$PGDATA/postmaster.pid" ] &&
            [ "$(cat "$PGDATA/.mf-clone")" = "$NODE $system $generation" ] || exit 1
        if [ "$1" = seed ]; then exit 0; fi
    fi
    printf 'pg-%s:5432:replication:stream_repl:%s\n' "$writer" "$HA_REPLICATION_PASSWORD" > "$PGPASSFILE"
    partial=$(mktemp -d "$PGDATA.partial.XXXXXXXX")
    pg_basebackup -w -R -X stream -D "$partial" -c fast \
        -d "host=pg-$writer user=stream_repl passfile=$PGPASSFILE application_name=pg-$NODE connect_timeout=5"
    pg_verifybackup "$partial"
    echo "$NODE $system $generation" > "$partial/.mf-clone"
    if [ -e "$PGDATA" ]; then
        [ "$1" = reseed ] && [ ! -e "$partial.old" ] || exit 1
        mv "$PGDATA" "$partial.old"
    fi
    mv "$partial" "$PGDATA"
    sync
    exit 0
fi
[ "$1" = start ] && [ -s "$PGDATA/PG_VERSION" ] || exit 1
actual=$(LC_ALL=C pg_controldata "$PGDATA" | awk '/Database system identifier:/ {print $NF}')
[ "$system" = "$actual" ] || exit 1
if [ "$NODE" = "$writer" ]; then
    [ ! -e "$PGDATA/standby.signal" ] || exit 1
elif [ "$phase" != promoting ]; then
    [ -e "$PGDATA/standby.signal" ] || exit 1
fi
exec postgres -c listen_addresses='*' -c wal_keep_size=256MB -c shared_preload_libraries=pg_stat_statements
