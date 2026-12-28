"""Lists records that break ScAdmin's data rules. Changes nothing.

    python manage.py integrity_report
    python manage.py integrity_report --school accrahills

Run it before `migrate` if migration 0016 stops with a message, and after restoring a backup.
It exits with an error code when it finds a problem, so it can run in a deployment script.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, F, Q

from core.models import (AcademicTerm, Enrollment, FeePayment, FeeStructure, Grade, School, Student)
from core.tenancy import unscoped


def problems(school=None):
    """(label, queryset) for every rule. Each queryset holds the records that break it."""
    def scoped(model):
        qs = model._base_manager.all()
        return qs.filter(school=school) if school else qs
    rules = [
        ('Results with a score outside 0-100', scoped(Grade).filter(Q(score__lt=0) | Q(score__gt=100))),
        ('Fees with a negative amount', scoped(FeeStructure).filter(amount__lt=0)),
        ('Receipts with a negative amount', scoped(FeePayment).filter(amount_paid__lt=0)),
        ('Terms that end before they start', scoped(AcademicTerm).filter(end_date__lt=F('start_date'))),
        ('Students whose sign-in belongs to another school',
         scoped(Student).exclude(user__school_id=F('school_id'))),
        ('Results whose student is in another school', scoped(Grade).exclude(student__school_id=F('school_id'))),
        ('Students active in class with no enrolment at all',
         scoped(Student).filter(status=Student.ACTIVE).annotate(n=Count('enrollment')).filter(n=0)),
    ]
    return rules


class Command(BaseCommand):
    help = 'List records that break ScAdmin data rules. Changes nothing.'

    def add_arguments(self, parser):
        parser.add_argument('--school', help='School address (slug). Default: every school.')

    def handle(self, *args, **opts):
        with unscoped():
            school = None
            if opts['school']:
                school = School.objects.filter(slug=opts['school']).first()
                if not school:
                    raise CommandError(f"No school with the address {opts['school']!r}.")
            bad = 0
            for label, qs in problems(school):
                n = qs.count()
                if not n:
                    continue
                # "Active with no enrolment" is a warning: it hides the pupil from class lists but loses nothing.
                serious = not label.startswith('Students active')
                bad += n if serious else 0
                self.stdout.write(f"{'PROBLEM' if serious else 'WARNING'}  {label}: {n}")
                for obj in qs[:20]:
                    self.stdout.write(f"    school {obj.school_id}  #{obj.pk}  {obj}")
            if bad:
                raise CommandError(f'{bad} record(s) break the data rules. Nothing was changed.')
            self.stdout.write(self.style.SUCCESS('No problems found.'))
