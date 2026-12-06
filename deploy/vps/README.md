# VPS production configuration

Files here are installed manually on the VPS (I can't SSH). Each file's
header comment contains its install commands.

| File | Install target | Purpose |
|---|---|---|
| `journald-bizzman.conf` | `/etc/systemd/journald.conf.d/bizzman.conf` | Persistent journald, 300M cap, 14-day retention |
| `logrotate-bizzman-gunicorn` | `/etc/logrotate.d/bizzman-gunicorn` | Rotate `/home/collins/logs/gunicorn/*.log` daily, keep 14 |
| `pg_stat_statements.sql` | run via `sudo -u postgres psql -f` | Enable query statistics extension |
| `backup.sh` | `~/backups/backup.sh` + cron | Daily full `pg_dump` (all tenant schemas), 14-day retention |

## Suggested order

1. `journald-bizzman.conf` → `sudo systemctl restart systemd-journald`
2. `logrotate-bizzman-gunicorn` → `sudo logrotate -d /etc/logrotate.d/bizzman-gunicorn` (dry-run first)
3. `pg_stat_statements.sql` → requires `shared_preload_libraries` change + PostgreSQL restart
4. `backup.sh` → run once manually, verify dump, then add cron entry

## Backup caveat

`backup.sh` writes to local disk only. For real disaster recovery, copy
dumps offsite (e.g. `rclone`/`scp` to object storage or a second machine).
A backup that has never been restored is not verified — test a restore
to a scratch database monthly.
