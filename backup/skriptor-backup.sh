#!/bin/bash
# Skriptor backups (compose service pg-backup, profile: backup; docs/OPERATIONS.md).
#
#   skriptor-backup run     back up now, then every BACKUP_INTERVAL_SECONDS (default)
#   skriptor-backup once    back up now; exit status 1 if a part failed
#   skriptor-backup health  container healthcheck: last run complete and not overdue
#
# One run writes a backup set into /backups, all files named with the same UTC
# timestamp <ts>:
#   whisperx-<ts>.dump.age             app database (pg_dump -Fc)
#   keycloak-<ts>.dump.age             bundled Keycloak database (BACKUP_KEYCLOAK_DB=true)
#   minio-<bucket>-<ts>.tar.zst.age    transcripts bucket (tar + zstd)
# Each file is encrypted with age to the public key(s) in BACKUP_AGE_RECIPIENTS while
# it is written, so no plaintext copy reaches /backups. Restoring needs the private
# key, which belongs off this host; `restore-probe` test-restores a set.
# Next to the sets, erasure-journal.jsonl is a copy of the maintenance service's
# erasure journal (UUIDs of deleted accounts and jobs, not encrypted): after a
# restore, the deletions made since the dump are replayed from it. It is refreshed
# after each app-database dump and every 5 minutes between runs.
set -o pipefail
umask 077

BACKUP_DIR=${BACKUP_DIR:-/backups}
SECRETS_DIR=${BACKUP_SECRETS_DIR:-/run/secrets}
STATE_FILE=${BACKUP_STATE_FILE:-/var/tmp/skriptor-backup.status}
MINIO_URL=${BACKUP_MINIO_URL:-http://minio:9000}
INTERVAL=${BACKUP_INTERVAL_SECONDS:-86400}
BUCKET=${MINIO_BUCKET_TRANSCRIPTS:-transcripts}
# Backups kept per kind (app DB, Keycloak DB, bucket), plus whole complete sets. The
# app reads the same BACKUP_KEEP to tell how long deleted data stays in backups.
KEEP=${BACKUP_KEEP:-14}
JOURNAL=${BACKUP_JOURNAL_FILE:-/journal/erasure-journal.jsonl}
JOURNAL_EVERY=300 # seconds between two copies of the journal while the loop waits

age_args=()
protected=" "
# Scratch directory of the bucket part: plaintext objects and the MinIO client's config
# (with the MinIO keys). Removed by backup_bucket, and by the EXIT trap whenever the
# script ends early: on TERM/INT/HUP through the traps below, which bash runs only after
# the running command returns, so no copy is still writing into it. Only SIGKILL (after
# docker's stop timeout) skips the trap; `run` sweeps such leftovers when it starts.
stage=
trap '[ -z "$stage" ] || rm -rf "$stage"' EXIT

log() { echo "$(date -u +%FT%TZ) $*"; }
err() { echo "$(date -u +%FT%TZ) $*" >&2; }

# whole_number <name> <value>: >= 1 and without a leading zero ("00" would keep no
# backup at all, and shell arithmetic reads "010" as octal).
whole_number() {
  case $2 in
  '' | *[!0-9]* | 0*)
    err "$1 must be a whole number >= 1 without leading zeros (is '$2'). Nothing was backed up."
    return 1
    ;;
  esac
}

load_settings() {
  whole_number BACKUP_KEEP "$KEEP" && whole_number BACKUP_INTERVAL_SECONDS "$INTERVAL"
}

# BACKUP_AGE_RECIPIENTS: one or more age public keys (age1...), separated by spaces or
# commas. Validated once by encrypting nothing, so a typo stops the service at start.
load_recipients() {
  local r
  set -f # split on spaces/commas, no globbing
  for r in $(printf '%s' "${BACKUP_AGE_RECIPIENTS:-}" | tr ',' ' '); do
    age_args+=(-r "$r")
  done
  set +f
  if [ ${#age_args[@]} -eq 0 ]; then
    err "BACKUP_AGE_RECIPIENTS is empty: set the age public key(s) the backups are" \
      "encrypted to (docs/OPERATIONS.md, Backups). Nothing was backed up."
    return 1
  fi
  if ! age -e "${age_args[@]}" -o /dev/null </dev/null; then
    err "BACKUP_AGE_RECIPIENTS holds an invalid age recipient. Nothing was backed up."
    return 1
  fi
}

# encrypt_to <file> <command...>: encrypt the command's output to <file>. It is written
# as <file>.part and renamed only when complete, so a failed or interrupted run never
# leaves a file that looks like (and is counted as) a backup.
encrypt_to() {
  local out=$1
  shift
  if "$@" | age -e "${age_args[@]}" -o "$out.part" && mv "$out.part" "$out"; then
    return 0
  fi
  rm -f "$out.part"
  return 1
}

# dump_db <name> <host> <user> <database> <password-file>
dump_db() {
  (
    PGPASSWORD=$(cat "$5") || exit 1
    export PGPASSWORD
    if ! pg_isready -q -h "$2" -U "$3" -d "$4" -t 60; then
      err "database $4 on $2 is not reachable"
      exit 1
    fi
    encrypt_to "$BACKUP_DIR/$1-$ts.dump.age" pg_dump -h "$2" -U "$3" -d "$4" -F c
  )
}

tar_zst() { tar -C "$1" -cf - "$2" | zstd -q -c; }

# copy_journal: refresh $BACKUP_DIR/erasure-journal.jsonl from the journal volume
# (atomically: a reader never sees half a file). No journal yet is not an error.
# World-readable despite the umask (it holds only UUIDs and times): the operator's
# shell reads it for `make erasure-replay FILE=backups/erasure-journal.jsonl`.
copy_journal() {
  [ -f "$JOURNAL" ] || return 0
  if cp "$JOURNAL" "$BACKUP_DIR/.erasure-journal.tmp" &&
    chmod 0644 "$BACKUP_DIR/.erasure-journal.tmp" &&
    mv "$BACKUP_DIR/.erasure-journal.tmp" "$BACKUP_DIR/erasure-journal.jsonl"; then
    return 0
  fi
  rm -f "$BACKUP_DIR/.erasure-journal.tmp"
  err "WARNING: could not copy the erasure journal to $BACKUP_DIR"
  return 1
}

# The MinIO client keeps its config, including the keys, in the scratch directory
# instead of ~/.mcli in the container layer. Bucket names cannot start with a dot.
mc() { mcli --config-dir "$stage/.mcli" "$@"; }

# backup_bucket <bucket>: copy the bucket to a scratch directory inside the container
# (never into /backups) and store it as one encrypted archive. Objects deleted while
# the copy runs are skipped, not an error.
backup_bucket() {
  local rc=1
  stage=$(mktemp -d "${TMPDIR:-/tmp}/bucket.XXXXXX") || return 1
  mkdir "$stage/$1"
  # Keys on stdin: neither argv nor the environment of mcli carries them.
  if printf '%s\n%s\n' "$(cat "$SECRETS_DIR/minio_access_key")" \
    "$(cat "$SECRETS_DIR/minio_secret_key")" | mc alias set local "$MINIO_URL" --api S3v4 >/dev/null &&
    mc mirror --quiet "local/$1" "$stage/$1" >/dev/null; then
    encrypt_to "$BACKUP_DIR/minio-$1-$ts.tar.zst.age" tar_zst "$stage" "$1"
    rc=$?
  fi
  rm -rf "$stage"
  stage=
  return $rc
}

# set_complete <ts>: every part this configuration writes is there (the rule
# restore-probe uses to pick a set).
set_complete() {
  [ -f "$BACKUP_DIR/whisperx-$1.dump.age" ] &&
    [ -f "$BACKUP_DIR/minio-$BUCKET-$1.tar.zst.age" ] &&
    { [ "${BACKUP_KEYCLOAK_DB:-false}" != true ] || [ -f "$BACKUP_DIR/keycloak-$1.dump.age" ]; }
}

# protect_complete_sets: $protected lists the timestamps of the newest $KEEP complete
# sets. Otherwise a part that keeps failing (MinIO down) would let the other kinds
# rotate the last complete set out, and no set could be restored as a whole.
protect_complete_sets() {
  local i t n=0 dumps=("$BACKUP_DIR"/whisperx-????????-??????.dump.age) # oldest first
  protected=" "
  for ((i = ${#dumps[@]} - 1; i >= 0 && n < KEEP; i--)); do
    t=${dumps[i]##*/whisperx-}
    t=${t%.dump.age}
    if set_complete "$t"; then
      protected="$protected$t "
      n=$((n + 1))
    fi
  done
}

# prune <prefix> <suffix>: keep the newest $KEEP backups of one kind and every one of
# a protected set. The timestamp in the name sorts chronologically (and so does the
# glob); .part files never match.
prune() {
  local i t files=("$BACKUP_DIR/$1"-????????-??????"$2")
  for ((i = ${#files[@]} - 1 - KEEP; i >= 0; i--)); do
    t=${files[i]##*/"$1"-}
    t=${t%"$2"}
    case $protected in *" $t "*) ;; *) rm -f "${files[i]}" ;; esac
  done
}

warn_plaintext() {
  local f
  for f in "$BACKUP_DIR"/*.dump; do
    if [ -f "$f" ]; then
      err "WARNING: unencrypted dumps of an older version are still in $BACKUP_DIR" \
        "(e.g. ${f##*/}) and are no longer rotated; delete them once encrypted backups" \
        "exist (docs/OPERATIONS.md, Backups)"
      return
    fi
  done
}

run_once() {
  local failed=()
  ts=$(date -u +%Y%m%d-%H%M%S)
  warn_plaintext
  dump_db whisperx postgres "${POSTGRES_USER:-whisperx}" "${POSTGRES_DB:-whisperx}" \
    "$SECRETS_DIR/postgres_password" || failed+=(whisperx)
  # The copy is at least as new as this dump, so a replay after restoring it finds
  # every deletion made since.
  copy_journal
  if [ "${BACKUP_KEYCLOAK_DB:-false}" = true ]; then
    dump_db keycloak keycloak-db keycloak keycloak "$SECRETS_DIR/kc_db_password" ||
      failed+=(keycloak)
  fi
  # After the databases: every object a dumped artifact row points to is in the archive
  # unless it was deleted in between.
  backup_bucket "$BUCKET" || failed+=("minio-$BUCKET")
  protect_complete_sets
  prune whisperx .dump.age
  prune keycloak .dump.age
  prune "minio-$BUCKET" .tar.zst.age
  if [ ${#failed[@]} -gt 0 ]; then
    err "BACKUP FAILED: ${failed[*]} (set $ts)"
    echo "failed $(date +%s)" >"$STATE_FILE"
    return 1
  fi
  log "backup ok: set $ts"
  echo "ok $(date +%s)" >"$STATE_FILE"
}

health() {
  local state when age
  if [ ! -f "$STATE_FILE" ]; then
    echo "no backup run has finished yet"
    return 1
  fi
  read -r state when <"$STATE_FILE"
  case $when in '' | *[!0-9]*) when=0 ;; esac
  age=$(($(date +%s) - when))
  if [ "$state" != ok ]; then
    echo "the last backup run failed (docker compose logs pg-backup)"
    return 1
  fi
  if [ $age -gt $((2 * INTERVAL + 3600)) ]; then
    echo "the last complete backup is ${age}s old"
    return 1
  fi
  echo "last complete backup ${age}s ago"
}

case "${1:-run}" in
run)
  load_settings && load_recipients || exit 1
  # Left by a run that was killed (SIGKILL skips the EXIT trap).
  rm -f "$BACKUP_DIR"/*.part "$BACKUP_DIR/.erasure-journal.tmp"
  rm -rf "${TMPDIR:-/tmp}"/bucket.*
  sleeper=
  # docker stop: the sleep ends at once; a running backup step first finishes (or is
  # killed after the stop timeout), the rest of the run is skipped.
  trap '[ -n "$sleeper" ] && kill "$sleeper" 2>/dev/null; exit 0' HUP INT TERM
  while :; do
    run_once
    next=$(($(date +%s) + INTERVAL))
    # Until the next run, refresh the journal copy every JOURNAL_EVERY seconds.
    while left=$((next - $(date +%s))) && [ "$left" -gt 0 ]; do
      sleep "$((left < JOURNAL_EVERY ? left : JOURNAL_EVERY))" &
      sleeper=$!
      wait "$sleeper"
      sleeper=
      copy_journal
    done
  done
  ;;
once)
  load_settings && load_recipients || exit 1
  trap 'exit 1' HUP INT TERM
  run_once
  ;;
health)
  health
  ;;
*)
  echo "usage: skriptor-backup [run|once|health]" >&2
  exit 2
  ;;
esac
