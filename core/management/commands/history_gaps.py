"""List results whose academic year was not recorded (from before ScAdmin kept years).

    python manage.py history_gaps            # every school
    python manage.py history_gaps --school aha

Nothing is changed. Schools fix these from their own records; ScAdmin never guesses a year.
"""
from django.core.management.base import BaseCommand

from core.models import Grade, School
from core.tenancy import use_school


class Command(BaseCommand):
    help = "List results without an academic year, school by school. Changes nothing."

    def add_arguments(self, parser):
        parser.add_argument('--school', help='Only this school (its address slug).')

    def handle(self, *args, **opts):
        schools = School.objects.all()
        if opts.get('school'):
            schools = schools.filter(slug=opts['school'])
        total = 0
        for school in schools:
            with use_school(school):
                qs = Grade.objects.filter(session='').select_related('student__user', 'subject__class_name')
                n = qs.count()
                total += n
                if not n:
                    continue
                self.stdout.write(f"{school.name}: {n} result(s) without an academic year")
                for g in qs[:50]:
                    self.stdout.write(f"  {g.student.user.display_name} · {g.subject.class_name.name} · "
                                      f"{g.subject.name} · {g.get_term_display()}")
                if n > 50:
                    self.stdout.write(f"  … and {n - 50} more")
        self.stdout.write(self.style.SUCCESS(f"{total} result(s) without an academic year."))
