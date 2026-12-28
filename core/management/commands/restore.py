"""Restore from an encrypted backup. Read docs/backup-and-recovery.md first.
Everything is a dry run unless you add --apply. Every run is logged with who authorised it.

Whole platform, into an EMPTY database (staging, or a new server after losing the old one):
    python manage.py restore platform --backup 42 --target staging \\
        --authorized-by "Ama Mensah (director)" --reason "Monthly restore drill" [--apply] [--media-dir /srv/restore-media]

One school:
    python manage.py restore school --backup 42 --school accrahills --mode missing --target staging \\
        --authorized-by "..." --reason "..." [--apply]
  --mode school   the school isn't in the target yet: add all of it
  --mode missing  put back rows that were deleted; nothing existing changes
  --mode records  replace only named rows:  --records core.grade:12 core.grade:13

Writing into the live database also needs:  --target default --allow-production --confirm <school address>
A verified backup of the school is taken first. Whole-platform restores never go into a database with data.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS

from core import backup
from core.models import BackupRun


class Command(BaseCommand):
    help = 'Restore the platform or one school from a backup (dry run unless --apply).'

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest='what', required=True)
        for name in ('platform', 'school'):
            p = sub.add_parser(name)
            p.add_argument('--backup', required=True, help='Backup id (see `backup list`) or path to a .scbk file')
            p.add_argument('--target', default='staging', help="Database alias. Default 'staging'.")
            p.add_argument('--authorized-by', required=True)
            p.add_argument('--reason', required=True)
            p.add_argument('--by', default='', help='Who is running this, if not the authoriser')
            p.add_argument('--apply', action='store_true', help='Actually write. Without it: a dry run.')
            p.add_argument('--media-dir', help='Where to put restored uploaded files')
            if name == 'school':
                p.add_argument('--school', required=True, help='School address (slug)')
                p.add_argument('--mode', required=True, choices=['school', 'missing', 'records'])
                p.add_argument('--records', nargs='*', default=[], help='app.model:id, e.g. core.grade:12')
                p.add_argument('--allow-production', action='store_true')
                p.add_argument('--confirm', default='')

    def handle(self, *args, what, **o):
        src = o['backup']
        source = BackupRun.objects.filter(pk=int(src)).first() if src.isdigit() else src
        if source is None:
            raise CommandError(f'No backup {src}.')
        common = dict(authorized_by=o['authorized_by'], reason=o['reason'], run_by=o['by'] or o['authorized_by'],
                      apply=o['apply'], media_dir=o['media_dir'])
        if o['target'] == DEFAULT_DB_ALIAS and what == 'platform':
            self.stderr.write(self.style.WARNING('Target is the database this server runs on. This only works if it is '
                                                 'empty (a freshly migrated new server).'))
        try:
            if what == 'platform':
                rr = backup.restore_platform(source, o['target'], **common)
            else:
                rr = backup.restore_school(source, o['school'], o['target'], o['mode'], records=o['records'],
                                           allow_production=o['allow_production'], confirm=o['confirm'], **common)
        except backup.RestoreRefused as e:
            raise CommandError(str(e))
        self.stdout.write(rr.log)
        if rr.status != 'ok':
            raise CommandError(f'Restore {rr.pk} {rr.status}.')
        self.stdout.write(self.style.SUCCESS(f'Restore {rr.pk} {"applied" if o["apply"] else "dry run passed"}. '
                                             'Logged with the authoriser and reason.'))
