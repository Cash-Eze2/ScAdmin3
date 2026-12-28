"""Records the academic year on receipts that were issued before receipts carried one.

Nothing is guessed:
  * If the pupil has exactly one enrolment in the fee's class, that is the year.
  * Otherwise, the year whose start and end dates contain the payment date, if the pupil was
    enrolled in that class that year.
  * Otherwise it stays empty. Fee totals then count it towards the pupil's latest year in that
    class (see core/finance.py).
Reversing this migration leaves the filled values in place.
"""
from django.db import migrations


def forwards(apps, schema_editor):
    db = schema_editor.connection.alias if schema_editor else 'default'   # the database being migrated
    FeePayment = apps.get_model('core', 'FeePayment')
    Enrollment = apps.get_model('core', 'Enrollment')
    AcademicSession = apps.get_model('core', 'AcademicSession')
    years = {}
    for s in AcademicSession.objects.using(db).exclude(start_date=None).exclude(end_date=None):
        years.setdefault(s.school_id, []).append(s)
    enrolled = {}
    for e in Enrollment.objects.using(db).values('student_id', 'class_name_id', 'session'):
        enrolled.setdefault((e['student_id'], e['class_name_id']), set()).add(e['session'])
    for p in FeePayment.objects.using(db).filter(session='').select_related('fee_structure'):
        options = enrolled.get((p.student_id, p.fee_structure.class_name_id), set())
        session = ''
        if len(options) == 1:
            session = next(iter(options))
        else:
            for s in years.get(p.school_id, ()):
                if s.name in options and s.start_date <= p.date <= s.end_date:
                    session = s.name
                    break
        if session:
            FeePayment.objects.using(db).filter(pk=p.pk).update(session=session)


class Migration(migrations.Migration):
    dependencies = [('core', '0014_financial_controls_approvals')]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
