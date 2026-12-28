# Backups and disaster recovery

This is the runbook for keeping ScAdmin's data safe and getting it back. Read it before the
first backup, and again before any restore.

> **Targets, not guarantees.** The plan below aims for a recovery point objective (RPO) of at
> most **24 hours** of lost data and a recovery time objective (RTO) of **8 hours** to get
> essential services back. Neither is achieved until the off-site storage, scheduler and alerts
> are configured on the real server **and** a timed restore drill in staging has met them.
> Record each drill (below) so you can show it.

## What is backed up

| | Whole-platform backup | One-school backup |
| --- | --- | --- |
| Database rows | every school, platform owner, plans | only that school's rows (plus its plan) |
| MySQL dump (`database.sql`) | yes, when `mysqldump` is installed | no |
| Uploaded files (`MEDIA_ROOT`) | all: logos, profile photos, homework, submissions | only files that school's records use |
| Ghana Card photos (`PRIVATE_MEDIA_ROOT`) | all | only that school's |
| Not included | sessions, backup/restore logs, content types and permissions (rebuilt by `migrate`) | |

Each backup is **one encrypted file** (`.scbk`). Inside is a manifest with the migration state,
row counts and a SHA-256 checksum of every file. Encryption is Fernet (AES-128-CBC with
HMAC-SHA256) in 4 MB chunks, with each chunk numbered and an end marker, so a damaged, cut-off,
reordered or altered file fails instead of half-restoring.

After every backup ScAdmin decrypts it again and checks every checksum and row count
("verified"). A backup that fails this is treated as failed and alerts you.

## What you need to set up (infrastructure)

| Need | Why | Examples |
| --- | --- | --- |
| Off-site object storage | Backups on the same server die with it | Backblaze B2, Wasabi, AWS S3, DigitalOcean Spaces, Cloudflare R2 |
| A bucket key that can only read and write backups | A leaked web-server key must not delete history | Bucket-scoped key; turn on **object lock / versioning** if offered |
| An encryption key, stored twice | No key = no restore | `.env` on the server **and** a password manager / sealed envelope with the director |
| An hourly scheduler | Takes due backups, prunes old ones, checks health | cron or a systemd timer |
| Working email | Failure and "overdue" alerts | The SMTP settings already in `.env` |
| A staging database and disk | Practice restores never touch live data | A second MySQL database (or a small second server) with room for one full restore |
| `mysqldump` / `mysql` client | Fast whole-database dump alongside the portable data files | `apt install mysql-client` (or `mariadb-client`) |

### 1. Settings (`.env`)

```bash
python manage.py backup new-key          # prints a key; copy it into .env and your password manager
```

```
BACKUP_ENCRYPTION_KEYS=<the key>
BACKUP_DIR=/var/backups/scadmin          # outside the project and never served by the web server
BACKUP_S3_BUCKET=scadmin-backups
BACKUP_S3_ENDPOINT_URL=https://s3.eu-central-003.backblazeb2.com   # leave empty for AWS
BACKUP_S3_REGION=eu-central-003
BACKUP_S3_ACCESS_KEY_ID=...
BACKUP_S3_SECRET_ACCESS_KEY=...
BACKUP_ALERT_EMAILS=it@yourschool.com,director@yourschool.com
# Practice restores
RESTORE_DB_NAME=scadmin_restore
RESTORE_DB_USER=scadmin_restore
RESTORE_DB_PASSWORD=...
```

Keep `.env` readable only by the app user (`chmod 600 .env`). Never commit it.
To rotate the key: put the new key **first** and keep the old one after it
(`BACKUP_ENCRYPTION_KEYS=new,old`). New backups use the new key; old ones still open.

`BACKUP_DIR` must not be inside `MEDIA_ROOT`, `PRIVATE_MEDIA_ROOT` or static files; ScAdmin
refuses to write there. Files are created `0600` in a `0700` folder.

Install the extra packages: `pip install -r requirements.txt` (adds `cryptography` and `boto3`).

### 2. Schedule

Run `backup scheduled` **every hour**. It takes a backup only when one is due, catches up a
missed slot (server off at 02:00), deletes backups past retention, and emails you if anything is
wrong.

cron (`crontab -e` as the app user):

```
15 * * * *  cd /srv/scadmin && /srv/scadmin/venv/bin/python manage.py backup scheduled >> /var/log/scadmin-backup.log 2>&1
```

or systemd (`/etc/systemd/system/scadmin-backup.service` and `.timer`):

```ini
[Service]
Type=oneshot
User=scadmin
WorkingDirectory=/srv/scadmin
ExecStart=/srv/scadmin/venv/bin/python manage.py backup scheduled

[Timer]
OnCalendar=hourly
Persistent=true
[Install]
WantedBy=timers.target
```

| Setting | Default | Meaning |
| --- | --- | --- |
| `BACKUP_DAILY_HOUR` | `2` | Daily backup at 02:00 server time |
| `BACKUP_WEEKLY_DAY` | `6` | Weekly on Sunday (0 = Monday) |
| `BACKUP_MONTHLY_DAY` | `1` | Monthly on the 1st (max 28) |
| `BACKUP_HOURLY` | `False` | Also one every hour |
| `BACKUP_KEEP_HOURLY / DAILY / WEEKLY / MONTHLY` | 24 / 14 / 8 / 12 | How many of each to keep |
| `BACKUP_KEEP_PRE_MIGRATE / PRE_RESTORE / MANUAL` | 10 / 10 / 20 | |
| `BACKUP_RPO_HOURS` | `24` | Alert when the newest verified backup is older than this |
| `BACKUP_RTO_HOURS` | `8` | Shown on the Backups page next to your last drill time |

One backup can serve several tiers (the Sunday 02:00 backup is daily **and** weekly). A backup
is deleted only when none of its tiers still wants it, and the newest verified whole-platform
backup is never deleted. The log row stays after the file is removed.

On the off-site bucket, also set a lifecycle rule that deletes objects older than about 400
days, as a safety net if the server stops pruning.

### 3. Check it works

```bash
python manage.py backup create --by "Your name"   # whole platform now
python manage.py backup list
python manage.py backup verify <id> --offsite     # downloads the off-site copy and checks it
python manage.py backup check                     # exits 1 and emails if anything is wrong
```

The platform console has a read-only **Backups** page (platform owner only, 2-step sign-in)
with health, every backup and every restore. Backups cannot be downloaded, started or
restored from a web page.

## Before risky changes

Deploy with `safe_migrate` instead of `migrate`:

```bash
git pull && pip install -r requirements.txt
python manage.py safe_migrate --by "Your name"
```

It does nothing if there are no migrations. Otherwise it takes a whole-platform backup tagged
`pre-migrate`, verifies it, and only then migrates. If the backup fails, nothing is migrated.
Before any other risky change (bulk import, manual SQL), take one by hand:
`python manage.py backup create --tier pre-migrate --note "Before fee import"`.

## Restoring

**Rules ScAdmin enforces**

- Everything is a **dry run** unless you add `--apply`. The dry run performs every check,
  inside a transaction it then rolls back.
- Every run, including refused and dry runs, is logged (RestoreRun and the platform audit log)
  with `--authorized-by` and `--reason`. Both are required.
- A whole-platform restore goes **only into an empty database** (no schools, no users). It can
  never overwrite live data.
- A school restore writes only that school's rows. If any row it would write already belongs
  to another school, or would link to another school's row, **the whole restore is refused and
  nothing changes**. This is checked again after writing, inside the transaction.
- Nothing existing is overwritten except in `records` mode, which replaces only the rows you
  name and keeps their previous values in the restore log.
- Writing into the live database needs `--allow-production --confirm <school address>`, and
  ScAdmin takes and verifies a backup of that school first.
- Restored files never replace existing files (except in `records` mode). In staging, files go
  to `BACKUP_DIR/restored-media/restore-<id>/` unless you give `--media-dir`.

**Always practise in staging first.** Restore into `--target staging`, sign in to a staging copy
of the app pointed at that database (and media folder), and check the data looks right before
touching live data.

### A. Whole platform after losing the server

1. Build the new server: code at the **same version** as the backup (or newer), `.env` with the
   **same `BACKUP_ENCRYPTION_KEYS`** and S3 settings, an empty MySQL database, `pip install`.
2. Run `python manage.py migrate` so the database has tables.
3. Find the backup: with an empty database there's no list, so take its name from the bucket
   and download it, e.g. with the provider's web console or `aws s3 cp`.
4. Dry run, then restore:

   ```bash
   python manage.py restore platform --backup /path/scadmin-platform-....scbk --target default \
       --authorized-by "Ama Mensah, director" --reason "Server lost on <date>"
   python manage.py restore platform --backup /path/... --target default \
       --authorized-by "Ama Mensah, director" --reason "Server lost on <date>" \
       --apply --media-dir /srv/scadmin            # puts files into /srv/scadmin/media and private_media
   ```

   (`--target default` is accepted only because the new database is empty.) If the backup is
   older than the code, ScAdmin migrates the database to the backup's version, loads it, then
   migrates forward.
5. Run `python manage.py check_tenancy` and `python manage.py integrity_report`.
6. Point DNS at the new server; tell schools what time the data is from.

Alternative for very large databases: the backup also holds `database.sql` (mysqldump). Unpack
with the restore tools in staging and load it with `mysql`; it's faster but MySQL-only.

### B. One school's data, into staging, to inspect

```bash
python manage.py restore school --backup <id> --school accrahills --mode school --target staging \
    --authorized-by "..." --reason "Parent disputes term 1 results" --apply
```

Works from a one-school backup or a whole-platform backup.

### C. Records deleted by mistake

```bash
# 1. Dry run against live data: shows what would come back. Nothing changes.
python manage.py restore school --backup <id> --school accrahills --mode missing --target default \
    --authorized-by "Head, Accra Hills" --reason "Teacher deleted JHS 2 marks on <date>"
# 2. Apply
python manage.py restore school ... --mode missing --target default --apply \
    --allow-production --confirm accrahills
```

`missing` only adds rows that no longer exist. Rows changed since the backup are left alone.

### D. Corrupted records

Find the rows (the audit trail, mark history or `integrity_report` help), then:

```bash
python manage.py restore school --backup <id> --school accrahills --mode records \
    --records core.grade:812 core.grade:813 --target default --apply --allow-production --confirm accrahills
```

The previous values are kept in the restore log (`summary.before`).

### E. Failed deployment or migration

1. Roll the code back to the previous release.
2. If the migration finished but broke data, or only partly ran (MySQL can't roll back schema
   changes): restore the `pre-migrate` backup **into staging** first to check it, then rebuild
   live from it: create a new empty database, point `.env` at it, and follow **A** with that
   backup. Keep the broken database until you're sure.
3. If only some records are wrong, use **C** or **D** instead.

### F. Restoring one school when the code has moved on

A school restore needs the backup and target at the same migration version. If they differ:
restore the whole backup into staging (A, `--target staging`), run
`python manage.py migrate --database staging`, take a school backup from there
(`backup create --school accrahills --database staging`), and restore that one.

## Restore drills

At least once a term, and after any change to the backup set-up:

1. Note the start time.
2. `backup verify <latest id> --offsite`.
3. Restore the newest whole-platform backup into an **empty** staging database
   (`restore platform --target staging --apply`). Empty it first: drop and recreate the
   staging database.
4. Sign in to a staging copy of the app and check a few schools, a report card and a receipt.
5. Note the end time. That is your measured restore time. The Backups page shows the last
   drill and how long the restore step took.

Keep a short record: date, backup used, who authorised it, time taken, problems found.

## Better than 24 h / 8 h

| Target | What it takes |
| --- | --- |
| RPO 24 h, RTO 8 h | What's here: daily verified off-site backups, a written and practised restore |
| RPO ~1 h | `BACKUP_HOURLY=True` (fine while the database is small; watch backup duration and storage cost) **or** MySQL binary logs shipped off-site for point-in-time recovery |
| RPO minutes | A MySQL replica on another server or a managed database with point-in-time recovery (e.g. DigitalOcean, AWS RDS); uploaded files on S3-compatible storage with versioning instead of local disk |
| RTO ~1–2 h | A ready staging/standby server with the app installed, scripted restore, DNS with a low TTL, regular drills |
| RTO minutes | A hot standby: replica promoted automatically, app servers behind a load balancer, files in object storage |

Each step up costs more and needs someone who can operate it. Hourly full backups are the
simplest improvement for a small platform.

## Security

- Only the platform owner sees the Backups page; schools never see backups or restores.
- Backup files are encrypted before they're written, never stored where the web server serves
  files, and never downloadable from the app.
- Database passwords go to `mysqldump` through the environment, not the command line.
- S3 credentials and the encryption key live only in `.env` (and the key also offline).
- Restores run only from the server's command line, by someone with shell access.

## Known limits

- Tested in development on SQLite: backup, verification, encryption, retention, scheduling,
  whole-platform restore into an empty database, and one-school `school`/`missing`/`records`
  restores, including refusal on cross-school conflicts. The `mysqldump` step and uploads to a
  real S3 bucket have **not** been exercised here: run `backup create` and
  `backup verify --offsite` on your server before relying on them.
- A one-school backup reads the data files into memory during restore; very large schools are
  better restored from staging (F).
- Restoring one school into the live database cannot bring back rows whose id has since been
  reused by another school; ScAdmin refuses instead, and you restore into staging and copy
  what's needed by hand.
