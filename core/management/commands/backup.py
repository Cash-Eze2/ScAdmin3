"""Encrypted backups. See docs/backup-and-recovery.md.

    python manage.py backup new-key                 print a new encryption key (put it in .env)
    python manage.py backup create                  whole platform, now
    python manage.py backup create --school slug    one school
    python manage.py backup scheduled               run every hour from cron/systemd: takes what is due, prunes, checks
    python manage.py backup list
    python manage.py backup verify 42 [--offsite]   decrypt and check a backup (the off-site copy with --offsite)
    python manage.py backup prune [--dry-run]
    python manage.py backup check                   alert and exit 1 if backups are unhealthy
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS

from core import backup
from core.models import BackupRun, School
from core.tenancy import unscoped


class Command(BaseCommand):
    help = 'Create, verify, list, prune and check encrypted backups.'

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest='action', required=True)
        sub.add_parser('new-key')
        c = sub.add_parser('create')
        c.add_argument('--school', help='School address (slug). Leave out for the whole platform.')
        c.add_argument('--tier', default='manual', choices=backup.TIERS)
        c.add_argument('--note', default='')
        c.add_argument('--by', default='', help='Your name, for the log')
        c.add_argument('--database', default=DEFAULT_DB_ALIAS,
                       help="Back up another database, e.g. 'staging' after restoring and migrating there")
        c.add_argument('--no-upload', action='store_true', help='Keep this one on this server only')
        sub.add_parser('scheduled')
        sub.add_parser('list').add_argument('--all', action='store_true')
        v = sub.add_parser('verify')
        v.add_argument('id', type=int)
        v.add_argument('--offsite', action='store_true')
        sub.add_parser('prune').add_argument('--dry-run', action='store_true')
        sub.add_parser('check')

    def handle(self, *args, action, **o):
        getattr(self, 'do_' + action.replace('-', '_'))(**o)

    def do_new_key(self, **o):
        self.stdout.write(backup.new_key())
        self.stderr.write('Add it to BACKUP_ENCRYPTION_KEYS in .env and save a copy in your password manager. '
                          'Backups made with it cannot be restored without it.')

    def _report(self, run):
        if run.succeeded and run.verify_ok:
            where = 'and off-site' if run.offsite_key else 'ONLY on this server (no off-site storage configured)'
            self.stdout.write(self.style.SUCCESS(f'Backup {run.pk} verified: {run.filename}, {run.size_bytes:,} bytes, '
                                                 f'stored locally {where}.'))
        else:
            raise CommandError(f'Backup {run.pk} failed: {run.error or run.verify_note}')

    def do_create(self, school=None, tier='manual', note='', by='', database=DEFAULT_DB_ALIAS, no_upload=False, **o):
        s = None
        if school:
            with unscoped():
                s = School._base_manager.using(database).filter(slug=school).first()
            if not s:
                raise CommandError(f'No school with the address "{school}".')
        self._report(backup.create_backup(school=s, tiers=(tier,), created_by=by or 'command line', note=note,
                                          using=database, upload=not no_upload))

    def do_scheduled(self, **o):
        run, pruned, problems = backup.run_scheduled()
        if run:
            self._report(run)
        else:
            self.stdout.write('No backup due.')
        if pruned:
            self.stdout.write(f'Removed {len(pruned)} old backup(s) past their retention.')
        for p in problems:
            self.stderr.write(self.style.WARNING(p))

    def do_list(self, all=False, **o):
        qs = BackupRun.objects.all() if all else BackupRun.objects.filter(pruned_at__isnull=True)
        for r in qs[:200]:
            check = {True: 'verified', False: 'FAILED CHECK', None: 'not checked'}[r.verify_ok]
            self.stdout.write(f'{r.pk:>5}  {r.started_at:%Y-%m-%d %H:%M}  {r.kind:<6} {r.school_slug or "-":<16} '
                              f'{r.tiers:<20} {r.get_status_display():<32} {check:<12} {r.size_bytes:>14,}')

    def do_verify(self, id, offsite=False, **o):
        run = BackupRun.objects.filter(pk=id).first()
        if not run:
            raise CommandError(f'No backup {id}.')
        ok, note = backup.verify(run, from_offsite=offsite)
        if not ok:
            backup.alert('Backup failed verification', f'{run}: {note}')
            raise CommandError(note)
        self.stdout.write(self.style.SUCCESS(note))

    def do_prune(self, dry_run=False, **o):
        gone = backup.prune(dry_run=dry_run)
        for r in gone:
            self.stdout.write(f'{"Would remove" if dry_run else "Removed"} {r.pk} {r.filename}')
        self.stdout.write(f'{len(gone)} backup(s).')

    def do_check(self, **o):
        problems = backup.check()
        if problems:
            raise CommandError('\n'.join(problems))
        self.stdout.write(self.style.SUCCESS('Backups look healthy.'))
