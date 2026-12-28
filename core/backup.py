"""Encrypted backups of the database and uploaded files, and safe restores.

Read docs/backup-and-recovery.md before using any of this on a live server.

A backup is one encrypted file (``.scbk``). Inside is a tar archive with:
  manifest.json        what was backed up, migration state, a SHA-256 for every file
  data/NNN-app.model.json   the rows, one file per model, in load order
  database.sql         (whole-platform MySQL backups only, when mysqldump is available)
  media/...            uploaded files: logos, profile pictures, assignments, submissions
  private_media/...    Ghana Card photos and selfies

Safety rules this module enforces:
  * Backups are encrypted before they are written anywhere. Without BACKUP_ENCRYPTION_KEYS
    nothing is written.
  * Backups never go under MEDIA_ROOT, PRIVATE_MEDIA_ROOT or STATIC_ROOT.
  * A restore never overwrites an existing row, except the "records" mode, which replaces
    only the rows you name and keeps their previous values in the restore log.
  * A school restore only touches rows of that school. If any row it would write already
    belongs to another school, or a restored row points at another school's row, the whole
    restore is refused and rolled back.
  * Writing into the live database ('default') needs allow_production, the school's address
    typed again as confirm, a named authoriser and a reason, and takes a pre-restore backup
    first. A whole-platform restore only goes into an empty database.
  * Every restore, refused or not, is logged in RestoreRun.
"""
import contextlib
import datetime
import hashlib
import io
import json
import logging
import os
import shutil
import struct
import subprocess
import tarfile
import tempfile
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core import serializers
from django.core.mail import send_mail
from django.core.management import call_command
from django.core.management.color import no_style
from django.db import DEFAULT_DB_ALIAS, connections, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone

from .tenancy import TenantModel, unscoped

log = logging.getLogger('scadmin.backup')

FORMAT = 1
MAGIC = b'SCADMINBK1\n'
CHUNK = 4 * 1024 * 1024
TIERS = ('hourly', 'daily', 'weekly', 'monthly', 'manual', 'pre-migrate', 'pre-restore')
# Not worth backing up, or rebuilt by migrate: content types and permissions are referred to
# by natural key, so they line up in any database.
SKIP_MODELS = {'contenttypes.contenttype', 'auth.permission', 'sessions.session', 'admin.logentry',
               'core.backuprun', 'core.restorerun'}


class BackupError(Exception):
    pass


class BackupCorrupt(BackupError):
    pass


class RestoreRefused(BackupError):
    pass


# ── Encryption ────────────────────────────────────────────
def new_key():
    from cryptography.fernet import Fernet
    return Fernet.generate_key().decode()


def _cipher():
    from cryptography.fernet import Fernet, MultiFernet
    keys = [k.strip() for k in (settings.BACKUP_ENCRYPTION_KEYS or []) if k.strip()]
    if not keys:
        raise BackupError('BACKUP_ENCRYPTION_KEYS is not set. Make a key with `python manage.py backup new-key`, '
                          'put it in .env and keep a copy somewhere other than this server.')
    try:
        return MultiFernet([Fernet(k.encode()) for k in keys])
    except ValueError as e:
        raise BackupError(f'A backup key is not valid: {e}')


def encrypt_file(src, dst):
    """Encrypt in 4 MB chunks. Each chunk carries its position, and an end marker closes the
    file, so a swapped, cut-off or altered file fails to decrypt instead of half-restoring."""
    f = _cipher()
    plain = hashlib.sha256()
    with open(src, 'rb') as i, open(dst, 'wb') as o:
        o.write(MAGIC)
        n = 0
        while True:
            chunk = i.read(CHUNK)
            last = len(chunk) < CHUNK
            plain.update(chunk)
            token = f.encrypt(struct.pack('>Q?', n, last) + chunk)
            o.write(struct.pack('>I', len(token)) + token)
            n += 1
            if last:
                break
    return plain.hexdigest()


def decrypt_file(src, dst):
    from cryptography.fernet import InvalidToken
    f = _cipher()
    plain = hashlib.sha256()
    with open(src, 'rb') as i, open(dst, 'wb') as o:
        if i.read(len(MAGIC)) != MAGIC:
            raise BackupCorrupt('This is not a ScAdmin backup file, or its start is damaged.')
        n = 0
        while True:
            head = i.read(4)
            if len(head) < 4:
                raise BackupCorrupt('The backup file is cut off (no end marker).')
            token = i.read(struct.unpack('>I', head)[0])
            try:
                data = f.decrypt(token)
            except InvalidToken:
                raise BackupCorrupt(f'Chunk {n} is damaged or was encrypted with a key that is not configured.')
            pos, last = struct.unpack('>Q?', data[:9])
            if pos != n:
                raise BackupCorrupt('The backup file chunks are out of order.')
            o.write(data[9:])
            plain.update(data[9:])
            n += 1
            if last:
                break
        if i.read(1):
            raise BackupCorrupt('There is extra data after the end of the backup.')
    return plain.hexdigest()


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


# ── Where backups live ────────────────────────────────────
def backup_dir():
    d = Path(settings.BACKUP_DIR).resolve()
    served = [settings.MEDIA_ROOT, getattr(settings, 'PRIVATE_MEDIA_ROOT', None),
              getattr(settings, 'STATIC_ROOT', None)] + list(getattr(settings, 'STATICFILES_DIRS', []))
    for root in filter(None, served):
        root = Path(root).resolve()
        if d == root or root in d.parents:
            raise BackupError(f'BACKUP_DIR ({d}) is inside {root}. Backups must not sit where files are served from.')
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


class Offsite:
    """An S3-compatible bucket. Files are already encrypted before upload."""
    def __init__(self):
        self.bucket = settings.BACKUP_S3_BUCKET
        self.prefix = settings.BACKUP_S3_PREFIX or ''

    @property
    def configured(self):
        return bool(self.bucket)

    def client(self):
        import boto3
        kw = {'endpoint_url': settings.BACKUP_S3_ENDPOINT_URL, 'region_name': settings.BACKUP_S3_REGION}
        if settings.BACKUP_S3_ACCESS_KEY_ID:
            kw.update(aws_access_key_id=settings.BACKUP_S3_ACCESS_KEY_ID,
                      aws_secret_access_key=settings.BACKUP_S3_SECRET_ACCESS_KEY)
        return boto3.client('s3', **kw)

    def upload(self, path, name):
        key = f'{self.prefix}{name}'
        c = self.client()
        c.upload_file(str(path), self.bucket, key)
        size = c.head_object(Bucket=self.bucket, Key=key)['ContentLength']
        if size != os.path.getsize(path):
            raise BackupError(f'Off-site copy has {size} bytes, expected {os.path.getsize(path)}.')
        return key

    def download(self, key, path):
        self.client().download_file(self.bucket, key, str(path))

    def delete(self, key):
        self.client().delete_object(Bucket=self.bucket, Key=key)


def offsite():
    return Offsite()


# ── Alerts ────────────────────────────────────────────────
def alert(subject, body, level='danger'):
    log.error('%s: %s', subject, body)
    to = list(settings.BACKUP_ALERT_EMAILS or []) or [e for _, e in getattr(settings, 'ADMINS', [])]
    if to:
        try:
            send_mail(f'[ScAdmin backups] {subject}', body, settings.DEFAULT_FROM_EMAIL, to)
        except Exception:                               # noqa: BLE001 - an alert must not hide the original failure
            log.exception('Could not email the backup alert')
    from .models import AuditLog
    with unscoped():
        AuditLog.objects.create(school=None, action=f'Backup: {subject}'[:80], detail=body[:255], level=level)


# ── What goes into a backup ───────────────────────────────
def _models():
    from django.core.serializers import sort_dependencies
    pairs = [(c, list(c.get_models())) for c in apps.get_app_configs()]
    return [m for m in sort_dependencies(pairs, allow_cycles=True) if m._meta.label_lower not in SKIP_MODELS]


def _file_fields(model):
    return [f for f in model._meta.fields if f.get_internal_type() in ('FileField', 'ImageField')]


def _media_prefix(field):
    from django.core.files.storage import default_storage
    same = Path(field.storage.location).resolve() == Path(default_storage.location).resolve()
    return 'media' if same else 'private_media'


def _queryset(model, school, using):
    qs = model._base_manager.using(using).order_by('pk')
    label = model._meta.label_lower
    if school is None:
        return qs
    if label == 'core.school':
        return qs.filter(pk=school.pk)
    if label == 'core.plan':
        return qs.filter(pk=school.plan_id) if school.plan_id else qs.none()
    if label == 'auth.group':
        return qs                                       # names only, needed for staff group links
    if issubclass(model, TenantModel):
        return qs.filter(school_id=school.pk)
    return qs.none()                                    # platform-only data never goes in a school backup


def migration_state(using=DEFAULT_DB_ALIAS):
    applied = MigrationRecorder(connections[using]).applied_migrations()
    state = {}
    for app, name in sorted(applied):
        state.setdefault(app, []).append(name)
    return state


# Content types, permissions and groups get different ids in different databases, so links to
# them are stored by name. Everything else keeps its id: usernames, for example, are only
# unique inside one school, so they can't identify a user across the platform.
_BY_NAME = ('contenttypes.contenttype', 'auth.permission', 'auth.group')


def _naturalise(path, model, using):
    fields = [f for f in model._meta.get_fields()
              if f.is_relation and f.concrete and f.related_model is not None
              and f.related_model._meta.label_lower in _BY_NAME]
    if not fields:
        return
    rows = json.loads(Path(path).read_text(encoding='utf-8'))
    cache = {}

    def name_of(rel, pk):
        key = (rel, pk)
        if key not in cache:
            cache[key] = list(rel._base_manager.using(using).get(pk=pk).natural_key())
        return cache[key]

    for row in rows:
        for f in fields:
            v = row['fields'].get(f.name)
            if v is None:
                continue
            row['fields'][f.name] = [name_of(f.related_model, x) for x in v] if f.many_to_many \
                else name_of(f.related_model, v)
    Path(path).write_text(json.dumps(rows, indent=None), encoding='utf-8')


class _HashingReader(io.RawIOBase):
    def __init__(self, fh, h):
        self.fh, self.h = fh, h

    def read(self, n=-1):
        data = self.fh.read(n)
        self.h.update(data)
        return data


def _add_file(tar, src, arcname, files):
    h = hashlib.sha256()
    info = tar.gettarinfo(str(src), arcname)
    info.uid = info.gid = 0
    info.uname = info.gname = ''
    with open(src, 'rb') as fh:
        tar.addfile(info, _HashingReader(fh, h))
    files[arcname] = {'sha256': h.hexdigest(), 'size': info.size}


def _build_archive(tmp, kind, school, using):
    data_dir = tmp / 'data'
    data_dir.mkdir()
    counts, media = {}, set()
    with unscoped():
        for i, model in enumerate(_models()):
            qs = _queryset(model, school, using)
            label = model._meta.label_lower
            path = data_dir / f'{i:03d}-{label}.json'
            with open(path, 'w', encoding='utf-8') as fh:
                serializers.serialize('json', qs.iterator(chunk_size=500), stream=fh)
            _naturalise(path, model, using)
            counts[label] = qs.count()
            fields = _file_fields(model)
            if fields and school is not None:
                for row in qs.values(*[f.name for f in fields]):
                    for f in fields:
                        if row[f.name]:
                            media.add((_media_prefix(f), row[f.name], f.storage.path(row[f.name])))

    sql = None
    engine = connections[using].settings_dict['ENGINE']
    if kind == 'full' and 'mysql' in engine and shutil.which(settings.MYSQLDUMP_PATH):
        sql = tmp / 'database.sql'
        _mysqldump(connections[using].settings_dict, sql)

    archive = tmp / 'archive.tar.gz'
    files = {}
    roots = {'media': settings.MEDIA_ROOT, 'private_media': getattr(settings, 'PRIVATE_MEDIA_ROOT', None)}
    missing = []
    with tarfile.open(archive, 'w:gz') as tar:
        for p in sorted(data_dir.iterdir()):
            _add_file(tar, p, f'data/{p.name}', files)
        if sql:
            _add_file(tar, sql, 'database.sql', files)
        if school is None:
            for prefix, root in roots.items():
                if root and Path(root).is_dir():
                    for p in sorted(Path(root).rglob('*')):
                        if p.is_file() and not p.is_symlink():
                            _add_file(tar, p, f'{prefix}/{p.relative_to(root).as_posix()}', files)
        else:
            for prefix, name, path in sorted(media):
                p = Path(path)
                if p.is_file():
                    _add_file(tar, p, f'{prefix}/{name}', files)
                else:
                    missing.append(f'{prefix}/{name}')
        manifest = {
            'format': FORMAT, 'kind': kind, 'created_at': timezone.now().isoformat(),
            'school': {'id': school.pk, 'slug': school.slug, 'name': school.name} if school else None,
            'database_engine': engine, 'migrations': migration_state(using),
            'counts': counts, 'files': files, 'missing_media': missing,
            'data_order': [n for n in sorted(files) if n.startswith('data/')],
        }
        raw = json.dumps(manifest, indent=1, sort_keys=True).encode()
        info = tarfile.TarInfo('manifest.json')
        info.size, info.mtime = len(raw), int(timezone.now().timestamp())
        tar.addfile(info, io.BytesIO(raw))
    return archive, manifest


def _mysqldump(db, out):
    env = dict(os.environ, MYSQL_PWD=db.get('PASSWORD') or '')    # not on the command line, so `ps` can't see it
    cmd = [settings.MYSQLDUMP_PATH, '--single-transaction', '--quick', '--routines', '--triggers',
           '--default-character-set=utf8mb4', f"--host={db.get('HOST') or '127.0.0.1'}",
           f"--port={db.get('PORT') or 3306}", f"--user={db.get('USER')}", db['NAME']]
    with open(out, 'wb') as fh:
        r = subprocess.run(cmd, stdout=fh, stderr=subprocess.PIPE, env=env, timeout=6 * 3600)
    if r.returncode:
        raise BackupError(f'mysqldump failed: {r.stderr.decode(errors="replace")[-500:]}')


# ── Taking a backup ───────────────────────────────────────
def create_backup(school=None, tiers=('manual',), created_by='', note='', using=DEFAULT_DB_ALIAS, upload=True):
    """Back up the whole platform (school=None) or one school. Returns the BackupRun.
    Never raises for an ordinary failure: the run is marked failed and an alert goes out."""
    from .models import BackupRun
    bad = [t for t in tiers if t not in TIERS]
    if bad:
        raise BackupError(f'Unknown backup tier: {", ".join(bad)}')
    kind = BackupRun.SCHOOL if school else BackupRun.FULL
    run = BackupRun.objects.using(DEFAULT_DB_ALIAS).create(
        kind=kind, school=school if using == DEFAULT_DB_ALIAS else None, school_slug=school.slug if school else '',
        tiers=','.join(tiers), created_by=created_by[:150], note=note[:200])
    tmp = None
    try:
        _cipher()
        target_dir = backup_dir()
        tmp = Path(tempfile.mkdtemp(prefix='scbk-', dir=target_dir))
        archive, manifest = _build_archive(tmp, kind, school, using)
        stamp = run.started_at.strftime('%Y%m%d-%H%M%S')
        name = f"scadmin-{school.slug if school else 'platform'}-{stamp}-{run.pk}.scbk"
        final = target_dir / name
        run.content_sha256 = encrypt_file(archive, final)
        os.chmod(final, 0o600)
        run.filename, run.local_path = name, str(final)
        run.size_bytes, run.sha256 = final.stat().st_size, sha256_of(final)
        run.manifest = {k: v for k, v in manifest.items() if k != 'files'} | {'file_count': len(manifest['files'])}
        run.status = BackupRun.LOCAL_ONLY
        site = offsite()
        if upload and site.configured:
            run.offsite_key = site.upload(final, name)
            run.status = BackupRun.OK
        run.finished_at = timezone.now()
        run.save(using=DEFAULT_DB_ALIAS)
        ok, why = verify(run)
        if not ok:
            alert('Backup failed verification', f'{run}: {why}')
        elif run.status == BackupRun.LOCAL_ONLY and not settings.DEBUG:
            alert('Backup not copied off-site', f'{run} is only on this server. Set BACKUP_S3_BUCKET so a copy '
                  'survives losing the server.', level='warning')
        if manifest['missing_media']:
            alert('Files missing during backup', f'{run}: {len(manifest["missing_media"])} uploaded file(s) are '
                  'referenced by records but not on disk, for example ' + manifest['missing_media'][0],
                  level='warning')
    except Exception as e:                              # noqa: BLE001
        log.exception('Backup %s failed', run.pk)
        run.status, run.error, run.finished_at = BackupRun.FAILED, f'{type(e).__name__}: {e}'[:4000], timezone.now()
        run.save(using=DEFAULT_DB_ALIAS)
        alert('Backup failed', f'{run}: {run.error}')
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    return run


# ── Opening and checking a backup ─────────────────────────
def _fetch(run, tmp, from_offsite=False):
    if not from_offsite and run.local_path and Path(run.local_path).is_file():
        return Path(run.local_path)
    if run.offsite_key and offsite().configured:
        dst = Path(tmp) / (run.filename or 'backup.scbk')
        offsite().download(run.offsite_key, dst)
        return dst
    raise BackupError(f'Backup {run.pk} is not available locally or off-site.')


def _safe_extract(tar, dest):
    dest = Path(dest).resolve()
    for m in tar.getmembers():
        target = (dest / m.name).resolve()
        if not (m.isfile() or m.isdir()) or (target != dest and dest not in target.parents):
            raise BackupCorrupt(f'Unsafe entry in backup: {m.name}')
    tar.extractall(dest, filter='data') if hasattr(tarfile, 'data_filter') else tar.extractall(dest)  # noqa: S202


@contextlib.contextmanager
def open_backup(source, from_offsite=False):
    """Decrypt and unpack a backup (a BackupRun or a path) into a private temp folder.
    Yields (folder, manifest). Checks every file against the manifest first."""
    from .models import BackupRun
    tmp = Path(tempfile.mkdtemp(prefix='scrs-', dir=backup_dir()))
    try:
        if isinstance(source, BackupRun):
            enc = _fetch(source, tmp, from_offsite)
            if source.sha256 and sha256_of(enc) != source.sha256:
                raise BackupCorrupt('The encrypted file does not match the checksum recorded when it was made.')
        else:
            enc = Path(source)
        plain = tmp / 'archive.tar.gz'
        digest = decrypt_file(enc, plain)
        if isinstance(source, BackupRun) and source.content_sha256 and digest != source.content_sha256:
            raise BackupCorrupt('The decrypted archive does not match the checksum recorded when it was made.')
        out = tmp / 'x'
        out.mkdir()
        try:
            with tarfile.open(plain, 'r:gz') as tar:
                _safe_extract(tar, out)
        except (tarfile.TarError, EOFError, OSError) as e:
            raise BackupCorrupt(f'The archive inside the backup is damaged: {e}')
        plain.unlink()
        mf = out / 'manifest.json'
        if not mf.is_file():
            raise BackupCorrupt('The backup has no manifest.')
        manifest = json.loads(mf.read_text())
        if manifest.get('format') != FORMAT:
            raise BackupCorrupt(f'Unknown backup format {manifest.get("format")}.')
        for name, meta in manifest['files'].items():
            p = out / name
            if not p.is_file():
                raise BackupCorrupt(f'{name} is listed in the manifest but missing.')
            if p.stat().st_size != meta['size'] or sha256_of(p) != meta['sha256']:
                raise BackupCorrupt(f'{name} does not match its checksum.')
        yield out, manifest
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def verify(run, from_offsite=False):
    """Decrypt, unpack and check every file and row count. Records the result on the run."""
    try:
        with open_backup(run, from_offsite) as (folder, manifest):
            for name in manifest['data_order']:
                label = name.split('-', 1)[1][:-5]
                rows = json.loads((folder / name).read_text(encoding='utf-8'))
                if len(rows) != manifest['counts'].get(label, len(rows)):
                    raise BackupCorrupt(f'{label} has {len(rows)} rows, the manifest says {manifest["counts"][label]}.')
        ok, note = True, f'Checked {len(manifest["files"])} files' + (' (off-site copy)' if from_offsite else '')
    except (BackupError, OSError, ValueError) as e:
        ok, note = False, str(e)
    run.verified_at, run.verify_ok, run.verify_note = timezone.now(), ok, note[:2000]
    run.save(using=DEFAULT_DB_ALIAS, update_fields=['verified_at', 'verify_ok', 'verify_note'])
    return ok, note


# ── Schedule, retention and health ───────────────────────
def _period_start(tier, now):
    hour = settings.BACKUP_DAILY_HOUR
    day = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if tier == 'hourly':
        return now.replace(minute=0, second=0, microsecond=0)
    if tier == 'daily':
        return day if now >= day else day - datetime.timedelta(days=1)
    if tier == 'weekly':
        start = day - datetime.timedelta(days=(now.weekday() - settings.BACKUP_WEEKLY_DAY) % 7)
        return start if now >= start else start - datetime.timedelta(days=7)
    if tier == 'monthly':
        start = day.replace(day=min(settings.BACKUP_MONTHLY_DAY, 28))
        if now < start:
            prev = (start.replace(day=1) - datetime.timedelta(days=1))
            start = prev.replace(day=min(settings.BACKUP_MONTHLY_DAY, 28), hour=hour, minute=0, second=0, microsecond=0)
        return start
    raise ValueError(tier)


def due_tiers(now=None):
    """Which scheduled tiers have no good whole-platform backup in their current period.
    Missed slots (server off at 02:00) are caught up on the next hourly run."""
    from .models import BackupRun
    now = timezone.localtime(now or timezone.now())
    wanted = (['hourly'] if settings.BACKUP_HOURLY else []) + ['daily', 'weekly', 'monthly']
    done = BackupRun.objects.filter(kind=BackupRun.FULL, status__in=[BackupRun.OK, BackupRun.LOCAL_ONLY],
                                    verify_ok=True)
    return [t for t in wanted
            if not done.filter(tiers__contains=t, started_at__gte=_period_start(t, now)).exists()]


def run_scheduled(now=None):
    tiers = due_tiers(now)
    run = create_backup(tiers=tiers, created_by='scheduler') if tiers else None
    pruned = prune()
    return run, pruned, check()


def prune(dry_run=False):
    """Delete backups no tier wants any more. The newest verified whole-platform backup is
    always kept. Runs and their logs stay; only the files go."""
    from .models import BackupRun
    live = list(BackupRun.objects.filter(pruned_at__isnull=True).exclude(status=BackupRun.RUNNING)
                .order_by('-started_at'))
    keep = set()
    groups = {}
    for r in live:
        if not r.succeeded:
            continue
        for t in filter(None, r.tiers.split(',')):
            groups.setdefault((r.kind, r.school_slug, t), []).append(r)
    for (kind, slug, tier), runs in groups.items():
        keep.update(r.pk for r in runs[:settings.BACKUP_KEEP.get(tier, 10)])
    newest = next((r for r in live if r.kind == BackupRun.FULL and r.succeeded and r.verify_ok), None)
    if newest:
        keep.add(newest.pk)
    gone = [r for r in live if r.pk not in keep]
    if dry_run:
        return gone
    for r in gone:
        try:
            if r.local_path and Path(r.local_path).is_file():
                Path(r.local_path).unlink()
            if r.offsite_key and offsite().configured:
                offsite().delete(r.offsite_key)
            r.pruned_at = timezone.now()
            r.save(update_fields=['pruned_at'])
        except Exception as e:                          # noqa: BLE001
            alert('Could not remove an old backup', f'{r}: {e}', level='warning')
    return gone


def health(now=None):
    """Problems someone should know about, as plain sentences. Empty list = healthy."""
    from .models import BackupRun
    now = now or timezone.now()
    problems = []
    if not settings.BACKUP_ENCRYPTION_KEYS:
        problems.append('No backup encryption key is configured, so no backups can be taken.')
    if not offsite().configured:
        problems.append('Off-site storage is not configured. Backups on this server are lost with it.')
    good = BackupRun.objects.filter(kind=BackupRun.FULL, verify_ok=True,
                                    status__in=[BackupRun.OK, BackupRun.LOCAL_ONLY]).first()
    if not good:
        problems.append('There is no verified whole-platform backup.')
    elif now - good.started_at > datetime.timedelta(hours=settings.BACKUP_RPO_HOURS):
        hours = int((now - good.started_at).total_seconds() // 3600)
        problems.append(f'The newest verified backup is {hours} hours old, more than the '
                        f'{settings.BACKUP_RPO_HOURS}-hour recovery point target.')
    last = BackupRun.objects.exclude(status=BackupRun.RUNNING).first()
    if last and last.status == BackupRun.FAILED:
        problems.append(f'The last backup failed: {last.error[:200]}')
    stuck = BackupRun.objects.filter(status=BackupRun.RUNNING, started_at__lt=now - datetime.timedelta(hours=6))
    if stuck.exists():
        problems.append(f'{stuck.count()} backup(s) have been "running" for over 6 hours.')
    return problems


def check(now=None):
    problems = health(now)
    if problems:
        alert('Backups need attention', '\n'.join(problems), level='warning')
    return problems


# ── Restoring ─────────────────────────────────────────────
def is_production(alias):
    if alias == DEFAULT_DB_ALIAS:
        return True
    a, b = connections[alias].settings_dict, connections[DEFAULT_DB_ALIAS].settings_dict
    return (a['ENGINE'], str(a['NAME']), a.get('HOST') or '', str(a.get('PORT') or '')) == \
           (b['ENGINE'], str(b['NAME']), b.get('HOST') or '', str(b.get('PORT') or ''))


def _check_schema(manifest, target):
    have = migration_state(target)
    code = {}
    from django.db.migrations.loader import MigrationLoader
    for app, name in MigrationLoader(None, ignore_no_migrations=True).disk_migrations:
        code.setdefault(app, set()).add(name)
    for app, names in manifest['migrations'].items():
        unknown = set(names) - code.get(app, set())
        if unknown:
            raise RestoreRefused(f'The backup was made by newer code ({app}: {sorted(unknown)[-1]}). '
                                 'Deploy the matching code version before restoring it.')
    return have == manifest['migrations']


def _load_objects(folder, manifest, target):
    for name in manifest['data_order']:
        with open(folder / name, encoding='utf-8') as fh:
            yield from serializers.deserialize('json', fh, using=target, ignorenonexistent=True,
                                               handle_forward_references=True)


def _copy_media(folder, names, media_root, private_root, overwrite=False):
    copied = skipped = 0
    for arc in names:
        prefix, rel = arc.split('/', 1)
        src = folder / arc
        dst = Path(private_root if prefix == 'private_media' else media_root) / rel
        if not src.is_file():
            continue
        if dst.exists() and not overwrite:
            skipped += 1
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied += 1
    return copied, skipped


def _media_roots(run, target, media_dir):
    if media_dir:
        root = Path(media_dir)
        return root / 'media', root / 'private_media'
    if is_production(target):
        return Path(settings.MEDIA_ROOT), Path(settings.PRIVATE_MEDIA_ROOT)
    root = backup_dir() / 'restored-media' / f'restore-{run.pk}'
    return root / 'media', root / 'private_media'


def _start(source, mode, target, slug, authorized_by, reason, run_by, dry_run):
    from .models import BackupRun, RestoreRun
    if not (authorized_by or '').strip() or not (reason or '').strip():
        raise RestoreRefused('Say who authorised this restore and why (authorized_by and reason).')
    if target not in connections.databases:
        raise RestoreRefused(f'There is no database called "{target}" in settings. Set RESTORE_DB_NAME for staging.')
    return RestoreRun.objects.using(DEFAULT_DB_ALIAS).create(
        backup=source if isinstance(source, BackupRun) else None,
        backup_file=source.filename if isinstance(source, BackupRun) else str(source),
        mode=mode, school_slug=slug or '', target=target, is_production=is_production(target),
        dry_run=dry_run, authorized_by=authorized_by.strip()[:150], reason=reason.strip(), run_by=run_by[:150])


def _finish(rr, status, summary, lines):
    rr.status, rr.summary, rr.finished_at = status, summary, timezone.now()
    rr.log = '\n'.join(lines)[-20000:]
    rr.save(using=DEFAULT_DB_ALIAS)
    level = 'danger' if rr.is_production and not rr.dry_run else 'warning'
    from .models import AuditLog
    with unscoped():
        AuditLog.objects.create(school=None, action=f'Restore {status}'[:80],
                                detail=f'{rr} · authorised by {rr.authorized_by}'[:255], level=level)
    return rr


class _DryRun(Exception):
    pass


def _db_is_empty(target):
    from .models import School, User
    if School._meta.db_table not in connections[target].introspection.table_names():
        return True                                     # a brand-new database; migrate creates the tables
    with unscoped():
        return not School._base_manager.using(target).exists() and not User._base_manager.using(target).exists()


def restore_platform(source, target, authorized_by, reason, run_by='', apply=False, media_dir=None):
    """Restore everything into an EMPTY database (a staging database, or the new server's
    database after losing the old one). Refuses any database that already has a school or user."""
    from .models import School
    rr = _start(source, 'platform', target, '', authorized_by, reason, run_by, not apply)
    lines = []
    try:
        if not _db_is_empty(target):
            raise RestoreRefused(f'Database "{target}" already has schools or users. A whole-platform restore only '
                                 'goes into an empty database, so it can never overwrite live data.')
        with open_backup(source) as (folder, manifest):
            if manifest['kind'] != 'full':
                raise RestoreRefused('This is a one-school backup. Use a school restore.')
            if School._meta.db_table not in connections[target].introspection.table_names():
                lines.append('The target database has no tables yet; creating them.')
                if apply:
                    for app, names in manifest['migrations'].items():
                        call_command('migrate', app, sorted(names)[-1], database=target, verbosity=0)
            same = _check_schema(manifest, target)
            if not same:
                lines.append('Bringing the target database to the backup\'s migration state first.')
                if apply:
                    for app, names in manifest['migrations'].items():
                        call_command('migrate', app, sorted(names)[-1], database=target, verbosity=0)
            counts = manifest['counts']
            lines.append(f'{sum(counts.values())} rows in {len([c for c in counts.values() if c])} tables; '
                         f'{len([f for f in manifest["files"] if not f.startswith("data/")])} files.')
            if apply:
                with unscoped():
                    call_command('loaddata', *[str(folder / n) for n in manifest['data_order']],
                                 database=target, verbosity=0)
                media_root, private_root = _media_roots(rr, target, media_dir)
                copied, skipped = _copy_media(folder, [f for f in manifest['files']
                                                       if f.startswith(('media/', 'private_media/'))],
                                              media_root, private_root)
                lines.append(f'Copied {copied} files to {media_root.parent}; {skipped} already there were left alone.')
                if not same:
                    call_command('migrate', database=target, verbosity=0)
                    lines.append('Migrated the restored database to the current code.')
                _check_isolation_all(target)
                lines.append('Every record\'s links stay inside its own school.')
            else:
                lines.append('Dry run: nothing was written. Run again with apply to restore.')
        return _finish(rr, 'ok', {'counts': counts}, lines)
    except RestoreRefused as e:
        return _finish(rr, 'refused', {}, lines + [str(e)])
    except Exception as e:                              # noqa: BLE001
        log.exception('Restore %s failed', rr.pk)
        return _finish(rr, 'failed', {}, lines + [f'{type(e).__name__}: {e}'])


def _tenant_links(model):
    for f in model._meta.fields:
        if f.is_relation and f.many_to_one and issubclass(f.related_model, TenantModel):
            yield f


def _check_isolation(objs, school_pk, target):
    """Every row we are about to write, or wrote, must only point at rows of the same school."""
    with unscoped():
        for obj in objs:
            model = type(obj)
            for f in _tenant_links(model):
                ref = getattr(obj, f.attname)
                if ref is None:
                    continue
                owner = f.related_model._base_manager.using(target).filter(pk=ref).values_list('school_id', flat=True).first()
                if owner is not None and owner != school_pk:
                    raise RestoreRefused(f'{model.__name__} {obj.pk} would point at another school\'s '
                                         f'{f.related_model.__name__} {ref}. Nothing was restored.')
            for f in model._meta.many_to_many:
                if issubclass(f.related_model, TenantModel):
                    ids = [v.pk for v in getattr(obj, f.name).all()]
                    others = f.related_model._base_manager.using(target).filter(pk__in=ids).exclude(school_id=school_pk)
                    if others.exists():
                        raise RestoreRefused(f'{model.__name__} {obj.pk} is linked to another school\'s records.')


def _check_isolation_all(target):
    from .models import School
    with unscoped():
        for school in School._base_manager.using(target).all():
            for model in apps.get_app_config('core').get_models():
                if issubclass(model, TenantModel):
                    _check_isolation(model._base_manager.using(target).filter(school_id=school.pk), school.pk, target)


def restore_school(source, slug, target, mode, authorized_by, reason, run_by='', apply=False,
                   records=(), allow_production=False, confirm='', media_dir=None):
    """Restore one school's rows from a one-school or whole-platform backup.

    mode 'school'  : the school does not exist in the target yet; add all its rows.
    mode 'missing' : the school exists; add back only rows that are gone. Nothing existing changes.
    mode 'records' : replace only the named rows (e.g. ['core.grade:12']) with their backed-up values.

    Refuses, and writes nothing, if any row it would write belongs to another school in the
    target, or would link to another school's row.
    """
    from .models import BackupRun, School
    rr = _start(source, mode, target, slug, authorized_by, reason, run_by, not apply)
    lines, summary = [], {'added': {}, 'replaced': {}, 'skipped_existing': 0}
    try:
        if mode not in ('school', 'missing', 'records'):
            raise RestoreRefused(f'Unknown restore mode {mode}.')
        if mode == 'records' and not records:
            raise RestoreRefused('Name the records to replace, e.g. core.grade:12.')
        prod = is_production(target)
        if prod and apply:
            if not allow_production:
                raise RestoreRefused('This would write into the live database. Practise in staging first, then run '
                                     'again with allow_production.')
            if confirm != slug:
                raise RestoreRefused(f'Type the school address "{slug}" as confirm to write into the live database.')
        wanted = {(r.split(':')[0].lower(), str(r.split(':')[1])) for r in records}
        with open_backup(source) as (folder, manifest):
            if not _check_schema(manifest, target):
                raise RestoreRefused('The backup and the target database are at different migration versions. '
                                     'Restore the whole backup into staging, migrate it, take a one-school backup '
                                     'there (`backup create --school ... --database staging`), and restore that.')
            backup_school = next((o.object for o in _load_objects(folder, {'data_order': [
                n for n in manifest['data_order'] if n.endswith('-core.school.json')]}, target)
                if o.object.slug == slug), None)
            if backup_school is None:
                raise RestoreRefused(f'There is no school "{slug}" in this backup.')
            sid = backup_school.pk
            with unscoped():
                by_slug = School._base_manager.using(target).filter(slug=slug).first()
                by_pk = School._base_manager.using(target).filter(pk=sid).first()
            if by_slug and by_slug.pk != sid or by_pk and by_pk.slug != slug:
                raise RestoreRefused('In the target, that address or that school id belongs to a different school.')
            if mode == 'school' and by_slug:
                raise RestoreRefused('The school already exists in the target. Use "missing" or "records" mode.')
            if mode != 'school' and not by_slug:
                raise RestoreRefused('The school does not exist in the target. Use "school" mode.')

            pre = None
            if prod and apply:
                pre = create_backup(school=by_slug, tiers=('pre-restore',), created_by=run_by or authorized_by,
                                    note=f'Before restore {rr.pk}')
                if not (pre.succeeded and pre.verify_ok):
                    raise RestoreRefused('Could not take a verified backup of the school before restoring. Nothing changed.')
                rr.pre_restore_backup = pre
                rr.save(using=DEFAULT_DB_ALIAS, update_fields=['pre_restore_backup'])
                lines.append(f'Took pre-restore backup {pre.filename}.')

            to_write, media, before = [], [], {}
            with unscoped():
                for d in _load_objects(folder, manifest, target):
                    obj, model = d.object, type(d.object)
                    label = model._meta.label_lower
                    if label == 'auth.group':
                        continue                         # never change shared groups from a school restore
                    if label == 'core.plan':
                        if not model._base_manager.using(target).filter(pk=obj.pk).exists() and mode == 'school':
                            to_write.append(d)
                        continue
                    if label == 'core.school':
                        if obj.pk != sid:
                            continue
                    elif not issubclass(model, TenantModel) or obj.school_id != sid:
                        continue                         # other schools' rows in a whole-platform backup
                    existing = model._base_manager.using(target).filter(pk=obj.pk)
                    owner = (existing.values_list('pk' if label == 'core.school' else 'school_id', flat=True).first())
                    if owner is not None and owner != sid:
                        raise RestoreRefused(f'{model.__name__} {obj.pk} in the target belongs to another school. '
                                             'Nothing was restored.')
                    if mode == 'records':
                        if (label, str(obj.pk)) not in wanted:
                            continue
                        if owner is not None:
                            before[f'{label}:{obj.pk}'] = json.loads(serializers.serialize('json', existing))[0]['fields']
                            summary['replaced'][label] = summary['replaced'].get(label, 0) + 1
                        else:
                            summary['added'][label] = summary['added'].get(label, 0) + 1
                    elif owner is not None:
                        summary['skipped_existing'] += 1
                        continue
                    else:
                        summary['added'][label] = summary['added'].get(label, 0) + 1
                    to_write.append(d)
                    for f in _file_fields(model):
                        name = getattr(obj, f.attname)
                        name = getattr(name, 'name', name)
                        if name:
                            media.append(f'{_media_prefix(f)}/{name}')
            if mode == 'records':
                found = {(type(d.object)._meta.label_lower, str(d.object.pk)) for d in to_write}
                if wanted - found:
                    raise RestoreRefused(f'Not in this school\'s backup: {", ".join(":".join(w) for w in sorted(wanted - found))}')

            conn = connections[target]
            try:
                with transaction.atomic(using=target):
                    with unscoped(), conn.constraint_checks_disabled():
                        for d in to_write:
                            d.save(using=target)
                        for d in to_write:
                            if d.deferred_fields:
                                d.save_deferred_fields(using=target)
                    tables = sorted({type(d.object)._meta.db_table for d in to_write})
                    conn.check_constraints(table_names=tables)
                    _check_isolation([d.object for d in to_write if isinstance(d.object, TenantModel)], sid, target)
                    models_done = {type(d.object) for d in to_write}
                    for sql in conn.ops.sequence_reset_sql(no_style(), list(models_done)):
                        with conn.cursor() as c:
                            c.execute(sql)
                    if not apply:
                        raise _DryRun
            except _DryRun:
                lines.append('Dry run: every check passed and nothing was kept. Run again with apply to restore.')
            summary['before'] = before
            total = sum(summary['added'].values()) + sum(summary['replaced'].values())
            lines.append(f'{total} rows {"would be " if not apply else ""}written: added {summary["added"]}, '
                         f'replaced {summary["replaced"]}; {summary["skipped_existing"]} existing rows left alone.')
            if apply:
                media_root, private_root = _media_roots(rr, target, media_dir)
                copied, skipped = _copy_media(folder, media, media_root, private_root, overwrite=(mode == 'records'))
                lines.append(f'Restored {copied} uploaded files; {skipped} already present were left alone.')
        return _finish(rr, 'ok', summary, lines)
    except RestoreRefused as e:
        return _finish(rr, 'refused', summary, lines + [str(e)])
    except Exception as e:                              # noqa: BLE001
        log.exception('Restore %s failed', rr.pk)
        return _finish(rr, 'failed', summary, lines + [f'{type(e).__name__}: {e}'])
