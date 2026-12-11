# Backup freshness

Alerts when a backup stops finishing. Each backup job writes a `LAST_OK` marker on its target when a run ends. A host timer reads the age of every marker over ssh and hands it to node_exporter as a metric. `prometheus/rules/backups.yml` does the rest: a ticket at 36 hours, a page at 72 hours, both through the existing Alertmanager.

## Add a backup

One line in `/etc/backup-freshness/backups.conf` on the Docker host: `<name> <ssh target> <remote LAST_OK path>`. No rule changes: the rules match every `backup` label. Example in `backups.example.conf`. Only the marker's modification time is read, never its content.

To retire a backup, remove its line. The rules read the last value seen in 7 days, so `BackupStale` for a removed backup can stay up to 7 days; silence it in Alertmanager for that time.

## Install (once, as root on the Docker host)

```bash
install -m 755 backup-freshness.sh /usr/local/sbin/backup-freshness
install -d -m 700 /etc/backup-freshness
install -m 600 backups.example.conf /etc/backup-freshness/backups.conf   # then edit the target, key and paths
install -m 644 backup-freshness.service backup-freshness.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now backup-freshness.timer
```

The script writes `/var/lib/prometheus/node-exporter/backup_freshness.prom`, the folder Ubuntu's `prometheus-node-exporter` already reads (`--collector.textfile.directory`), so the existing `node` scrape job carries it. The config holds the NAS address and key path, so it stays on the host and out of git.

## Metrics

| Metric | Meaning |
|---|---|
| `backup_last_ok_timestamp_seconds{backup}` | mtime of the marker; absent while the check cannot read it |
| `backup_freshness_check_success{backup}` | 1 read, 0 ssh failed or marker missing |
| `backup_freshness_last_run_timestamp_seconds` | when the check last finished |

## Alerts

`BackupStale` (36 h, ticket), `BackupVeryStale` (72 h, page), `BackupCheckFailing` (cannot read the marker for 2 h), `BackupFreshnessCheckStale` (check itself silent for 3 h), `BackupFreshnessMetricsMissing`. The same file holds `HomeInfraJobFailed` (nextcloud-backup, gitlab-backup, authentik-backup, pihole-sync, obsidian-collectives) and `PiholeSyncNotRunning`, read from node_exporter's systemd collector. Tests: `prometheus/tests/backups_test.yml`, run by `scripts/check-alerting.sh`.

## Force a stale value (test)

On the host, run the script against a copy of the config that points at a marker you know is old, or point `BACKUP_FRESHNESS_OUT` at a scratch file and edit the timestamp. To exercise the full path (Prometheus, Alertmanager, routing) write a `.prom` with a timestamp 40 hours back, wait two scrapes, read `/api/v2/alerts` on Alertmanager, then run `systemctl start backup-freshness.service` to restore the true value.
