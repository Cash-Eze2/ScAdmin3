"""Take a verified whole-platform backup, then migrate. Use this instead of `migrate` when
deploying:   python manage.py safe_migrate --by "Your name"
If the backup fails or doesn't verify, nothing is migrated."""
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS, connections
from django.db.migrations.executor import MigrationExecutor

from core import backup


class Command(BaseCommand):
    help = 'Back up (and verify), then run migrate.'

    def add_arguments(self, parser):
        parser.add_argument('--by', default='deploy')
        parser.add_argument('--note', default='')

    def handle(self, *args, by, note, **o):
        executor = MigrationExecutor(connections[DEFAULT_DB_ALIAS])
        plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
        if not plan:
            self.stdout.write('No migrations to apply. No backup taken.')
            return
        self.stdout.write(f'{len(plan)} migration(s) to apply: ' + ', '.join(f'{m.app_label}.{m.name}' for m, _ in plan))
        run = backup.create_backup(tiers=('pre-migrate',), created_by=by, note=note or 'Before migrate')
        if not (run.succeeded and run.verify_ok):
            raise CommandError(f'Pre-migration backup failed, so nothing was migrated: {run.error or run.verify_note}')
        self.stdout.write(self.style.SUCCESS(f'Pre-migration backup {run.pk} verified ({run.filename}).'))
        call_command('migrate', interactive=False)
        self.stdout.write(f'If this deployment misbehaves, see "Failed deployment or migration" in '
                          f'docs/backup-and-recovery.md and use backup {run.pk}.')
