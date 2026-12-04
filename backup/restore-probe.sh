#!/bin/bash
# Restore probe (docs/OPERATIONS.md, Backups): decrypt one backup set, restore it into
# a throwaway PostgreSQL inside this container and check what comes back. The running
# stack is not touched. The age identity (private key) is read from stdin:
#
#   make restore-probe KEY=backup-key.txt [TS=<ts>]
#
# (the compose service drops the capabilities su and chown need here; the Makefile
# adds them to the probe's one-off container only).
#
# Without <ts> (e.g. 20260101-030000) the newest complete set is probed. Exit status 0
# means the set decrypts and restores; any failure prints "RESTORE PROBE FAILED: ...".
set -o pipefail
umask 077

BACKUP_DIR=${BACKUP_DIR:-/backups}
BUCKET=${MINIO_BUCKET_TRANSCRIPTS:-transcripts}

work=
pg_started=

fail() {
  echo "RESTORE PROBE FAILED: $*" >&2
  exit 1
}

# initdb and the server refuse to run as root.
as_postgres() {
  if [ "$(id -u)" = 0 ]; then
    su -s /bin/sh postgres -c 'exec "$@"' -- restore-probe "$@"
  else
    "$@"
  fi
}

cleanup() {
  if [ -n "$pg_started" ]; then
    as_postgres pg_ctl -D "$work/pg/data" -m immediate -w stop >/dev/null 2>&1
  fi
  [ -n "$work" ] && rm -rf "$work"
}
trap cleanup EXIT
trap 'exit 1' INT TERM

[ -t 0 ] && fail "pass the age identity (private key) on stdin: restore-probe [<ts>] < key.txt"
work=$(mktemp -d "${TMPDIR:-/tmp}/restore-probe.XXXXXX") || fail "no scratch directory"
cat >"$work/identity"
[ -s "$work/identity" ] || fail "no age identity on stdin"

# complete <ts>: every part the backup service writes is there.
complete() {
  [ -f "$BACKUP_DIR/whisperx-$1.dump.age" ] &&
    [ -f "$BACKUP_DIR/minio-$BUCKET-$1.tar.zst.age" ] &&
    { [ "${BACKUP_KEYCLOAK_DB:-false}" != true ] || [ -f "$BACKUP_DIR/keycloak-$1.dump.age" ]; }
}

ts=$1
if [ -z "$ts" ]; then
  # Newest complete set; a run with a failed part is skipped (and reported).
  skipped=
  dumps=("$BACKUP_DIR"/whisperx-????????-??????.dump.age) # sorted, oldest first
  for ((i = ${#dumps[@]} - 1; i >= 0; i--)); do
    [ -f "${dumps[i]}" ] || continue # no match: the pattern itself
    f=${dumps[i]##*/whisperx-}
    f=${f%.dump.age}
    if complete "$f"; then
      ts=$f
      break
    fi
    skipped="$skipped $f"
  done
  [ -n "$ts" ] || fail "no complete backup set in $BACKUP_DIR"
  [ -n "$skipped" ] && echo "Skipped newer incomplete set(s):$skipped"
fi
case $ts in
[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9]) ;;
*) fail "not a backup timestamp: $ts (expected e.g. 20260101-030000)" ;;
esac

app=$BACKUP_DIR/whisperx-$ts.dump.age
kc=$BACKUP_DIR/keycloak-$ts.dump.age
objects=$BACKUP_DIR/minio-$BUCKET-$ts.tar.zst.age
[ -f "$app" ] || fail "${app##*/} is missing"
[ -f "$objects" ] || fail "${objects##*/} is missing (the bucket backup of this run failed?)"
if [ "${BACKUP_KEYCLOAK_DB:-false}" = true ] && [ ! -f "$kc" ]; then
  fail "${kc##*/} is missing (BACKUP_KEYCLOAK_DB=true)"
fi
echo "Restore probe of backup set $ts in $BACKUP_DIR"

decrypt() { age -d -i "$work/identity" "$1"; }

# Throwaway server: data and Unix socket in the scratch directory, no TCP listener.
mkdir "$work/pg"
if [ "$(id -u)" = 0 ]; then
  chmod 711 "$work"
  chown postgres:postgres "$work/pg"
fi
as_postgres initdb -D "$work/pg/data" -U probe --auth=trust -E UTF8 --locale=C \
  >"$work/pg/initdb.log" 2>&1 || {
  cat "$work/pg/initdb.log" >&2
  fail "initdb of the throwaway PostgreSQL"
}
as_postgres pg_ctl -D "$work/pg/data" -l "$work/pg/server.log" -w -t 60 \
  -o "-c listen_addresses='' -k $work/pg -c fsync=off" start >/dev/null || {
  cat "$work/pg/server.log" >&2
  fail "the throwaway PostgreSQL did not start"
}
pg_started=1
export PGHOST=$work/pg PGUSER=probe PGDATABASE=postgres
unset PGPASSWORD PGPORT

q() { psql -X -A -t -q -v ON_ERROR_STOP=1 -d "$1" -c "$2"; }
report() { printf '  %-22s %s\n' "$1" "$2"; }

# restore <file> <database>: decrypt and restore in one transaction; any error aborts.
restore() {
  createdb -T template0 "$2" &&
    decrypt "$1" | pg_restore -d "$2" --no-owner --no-acl --exit-on-error --single-transaction
}

restore "$app" app || fail "app database: ${app##*/} does not decrypt or restore"
rev=$(q app "SELECT version_num FROM alembic_version") && [ -n "$rev" ] ||
  fail "app database: no Alembic revision"
counts=$(q app "SELECT (SELECT count(*) FROM users) || ' users, '
  || (SELECT count(*) FROM jobs) || ' jobs, '
  || (SELECT count(*) FROM transcript_artifacts) || ' artifacts, '
  || (SELECT count(*) FROM audit_events) || ' audit events'") ||
  fail "app database: tables are missing"
report "app database" "OK  revision $rev; $counts"

if [ -f "$kc" ]; then
  restore "$kc" keycloak || fail "Keycloak database: ${kc##*/} does not decrypt or restore"
  realms=$(q keycloak "SELECT count(*) FROM realm") && [ "${realms:-0}" -gt 0 ] ||
    fail "Keycloak database: no realm"
  users=$(q keycloak "SELECT count(*) FROM user_entity") || fail "Keycloak database: no users table"
  report "Keycloak database" "OK  $realms realms, $users users"
else
  report "Keycloak database" "-   not part of this set"
fi

# Reading the whole archive also checks age's and zstd's integrity tags.
decrypt "$objects" | zstd -dc | tar -tf - >"$work/entries" ||
  fail "bucket $BUCKET: ${objects##*/} does not decrypt or unpack"
grep -v '/$' "$work/entries" | LC_ALL=C sort >"$work/have"
q app "SELECT object_key FROM transcript_artifacts" | sed "s|^|$BUCKET/|" |
  LC_ALL=C sort >"$work/want" || fail "app database: artifacts are not readable"
have=$(($(wc -l <"$work/have")))
want=$(($(wc -l <"$work/want")))
missing=$(($(LC_ALL=C comm -23 "$work/want" "$work/have" | wc -l)))
report "bucket $BUCKET" "OK  $have objects; $missing of $want artifact files missing"
if [ "$missing" -gt 0 ]; then
  echo "  (normal for files the bucket lifecycle had already deleted while the job rows" \
    "were kept, and for jobs deleted during the run)"
fi
echo "RESTORE PROBE OK: set $ts"
