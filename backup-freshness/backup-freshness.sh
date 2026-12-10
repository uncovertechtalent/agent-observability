#!/usr/bin/env bash
# Backup freshness: how old is each backup's LAST_OK marker on its target?
#
# Reads a list of backups from a config file (one line each), asks the target over ssh for the marker's
# modification time, and writes node_exporter textfile metrics. Prometheus rules (prometheus/rules/backups.yml)
# ticket at 36 hours and page at 72 hours. A new backup is one line in the config.
#
#   backup-freshness.sh            run as root (the ssh key is root-only); the systemd timer does this
#
# Config (BACKUP_FRESHNESS_CONF, default /etc/backup-freshness/backups.conf), see backups.example.conf:
#   ssh_key=/path/to/key            defaults for every line below
#   known_hosts=/path/to/known_hosts
#   remote_sudo=sudo                 command put before stat on the target; empty when the user owns the folder
#   <name> <ssh target> <remote path of the LAST_OK file>
#
# Metrics (file BACKUP_FRESHNESS_OUT, default /var/lib/prometheus/node-exporter/backup_freshness.prom):
#   backup_last_ok_timestamp_seconds{backup}   mtime of the marker; absent when the check failed
#   backup_freshness_check_success{backup}     1 when the marker was read, 0 on ssh failure or a missing file
#   backup_freshness_last_run_timestamp_seconds  when this script last finished
set -uo pipefail

CONF=${BACKUP_FRESHNESS_CONF:-/etc/backup-freshness/backups.conf}
OUT=${BACKUP_FRESHNESS_OUT:-/var/lib/prometheus/node-exporter/backup_freshness.prom}
[ -r "$CONF" ] || { echo "backup-freshness: cannot read $CONF" >&2; exit 2; }

key="" known_hosts="" remote_sudo=""
tmp=$(mktemp "$OUT.XXXXXX.tmp") || exit 2
trap 'rm -f "$tmp"' EXIT
{
  echo '# HELP backup_last_ok_timestamp_seconds Modification time of the backup'"'"'s LAST_OK marker on its target.'
  echo '# TYPE backup_last_ok_timestamp_seconds gauge'
} >"$tmp.ts"
{
  echo '# HELP backup_freshness_check_success 1 when the marker could be read, 0 on ssh failure or a missing marker.'
  echo '# TYPE backup_freshness_check_success gauge'
} >"$tmp.ok"
trap 'rm -f "$tmp" "$tmp.ts" "$tmp.ok"' EXIT
rc=0
seen=" "

while IFS= read -r line || [ -n "$line" ]; do
  line=${line%%#*}
  [ -n "${line//[[:space:]]/}" ] || continue
  case $line in
    ssh_key=*) key=${line#ssh_key=}; continue ;;
    known_hosts=*) known_hosts=${line#known_hosts=}; continue ;;
    remote_sudo=*) remote_sudo=${line#remote_sudo=}; continue ;;
  esac
  read -r name target path extra <<<"$line"
  if [[ ! $name =~ ^[a-z0-9_-]+$ || ! $target =~ ^[A-Za-z0-9_.@-]+$ || ! $path =~ ^/[A-Za-z0-9_./-]+$ || -n ${extra:-} ]]; then
    echo "backup-freshness: bad config line, skipped: $name" >&2; rc=1; continue
  fi
  if [[ $seen == *" $name "* ]]; then echo "backup-freshness: duplicate name, skipped: $name" >&2; rc=1; continue; fi
  seen+="$name "
  opts=(-o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes)
  [ -n "$key" ] && opts+=(-i "$key")
  [ -n "$known_hosts" ] && opts+=(-o "UserKnownHostsFile=$known_hosts")
  mtime=$(timeout 30 ssh "${opts[@]}" -n "$target" "$remote_sudo stat -c %Y -- '$path'" 2>/dev/null | tail -n1)
  if [[ $mtime =~ ^[0-9]+$ ]]; then
    echo "backup_last_ok_timestamp_seconds{backup=\"$name\"} $mtime" >>"$tmp.ts"
    echo "backup_freshness_check_success{backup=\"$name\"} 1" >>"$tmp.ok"
  else
    echo "backup-freshness: $name: could not read $path on $target" >&2; rc=1
    echo "backup_freshness_check_success{backup=\"$name\"} 0" >>"$tmp.ok"
  fi
done <"$CONF"

{
  cat "$tmp.ts" "$tmp.ok"
  echo '# HELP backup_freshness_last_run_timestamp_seconds When the freshness check last finished.'
  echo '# TYPE backup_freshness_last_run_timestamp_seconds gauge'
  echo "backup_freshness_last_run_timestamp_seconds $(date +%s)"
} >"$tmp"
chmod 644 "$tmp"
mv -f "$tmp" "$OUT"
exit $rc
