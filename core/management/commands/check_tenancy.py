"""Checks that every school-owned record is safely inside one school.

    python manage.py check_tenancy

Run it after `migrate` on a copy of your data, and before letting a pilot school in.
It reports:
  * records with no school that should have one (they would be invisible to every school,
    but they should not exist at all)
  * records that point to a record in a different school
  * platform-owner accounts that look wrong
It changes nothing. It exits with an error code if it finds a problem.
"""
from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db.models import F, Q

from core.tenancy import TenantModel, unscoped

# Only these may have rows with no school: they hold the platform owner's own data.
PLATFORM_ALLOWED = {'User', 'SchoolSettings', 'AuditLog', 'BackupCode'}


class Command(BaseCommand):
    help = 'Report school-owned records that are unassigned or linked across schools.'

    def handle(self, *args, **options):
        problems = 0
        with unscoped():
            for model in apps.get_app_config('core').get_models():
                if not issubclass(model, TenantModel):
                    continue
                name = model.__name__
                qs = model._base_manager.all()
                orphans = qs.filter(school__isnull=True)
                if name == 'User':
                    orphans = orphans.exclude(role='platform')
                elif name == 'BackupCode':
                    orphans = orphans.exclude(user__school__isnull=True)
                elif name in PLATFORM_ALLOWED:
                    orphans = orphans.none()
                n = orphans.count()
                if n:
                    problems += n
                    self.stdout.write(self.style.ERROR(f'{name}: {n} record(s) with no school'))
                for field in model._meta.concrete_fields:
                    if not (field.many_to_one or field.one_to_one) or field.name == 'school':
                        continue
                    if not field.related_model or not issubclass(field.related_model, TenantModel):
                        continue
                    bad = qs.exclude(**{f'{field.name}__isnull': True}) \
                            .exclude(**{f'{field.name}__school__isnull': True}) \
                            .exclude(**{f'{field.name}__school': F('school')}).count()
                    if bad:
                        problems += bad
                        self.stdout.write(self.style.ERROR(
                            f'{name}.{field.name}: {bad} record(s) point to another school'))
                for m2m in model._meta.many_to_many:
                    if not issubclass(m2m.related_model, TenantModel):
                        continue
                    bad = qs.filter(~Q(**{f'{m2m.name}__school': F('school')}),
                                    **{f'{m2m.name}__isnull': False}).distinct().count()
                    if bad:
                        problems += bad
                        self.stdout.write(self.style.ERROR(
                            f'{name}.{m2m.name}: {bad} record(s) linked to another school'))
            User = apps.get_model('core', 'User')
            wrong = User._base_manager.filter(role='platform', school__isnull=False).count()
            if wrong:
                problems += wrong
                self.stdout.write(self.style.ERROR(f'User: {wrong} platform-owner account(s) inside a school'))
        if problems:
            raise CommandError(f'{problems} problem(s) found. Fix them before letting schools in.')
        self.stdout.write(self.style.SUCCESS('All school-owned records are in exactly one school.'))
