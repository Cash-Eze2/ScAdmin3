"""Fills the new academic-history fields from data that is already in the database.

Nothing is guessed:
  * Class.section comes from the class level and year (Basic 1-3 = Lower Primary, Basic 4-6 = Upper Primary).
  * Class.stream is read from class names made by ScAdmin, e.g. 'JHS 1A' -> 'A'. Other names stay as they are.
  * Grade.class_name is the class the grade's subject belongs to.
  * Grade.session is filled only when the pupil has exactly one enrolment in that class, so the
    year is certain. Otherwise it stays empty and shows as "year not recorded";
    `python manage.py history_gaps` lists these so the school can fix them from its own records.
Existing enrolments keep the status 'active' ("Enrolled"), meaning no outcome was recorded.
Reversing this migration leaves the filled values in place (they are harmless).
"""
from django.db import migrations

LOWER = {1, 2, 3}


def section_for(level, grade):
    if level == 'primary':
        return 'lower_primary' if grade in LOWER else 'upper_primary'
    return {'creche': 'pre_school', 'nursery': 'pre_school', 'kg': 'kg', 'jhs': 'jhs'}.get(level, '')


NAMES = {'creche': 'Creche', 'nursery': 'Nursery', 'kg': 'KG', 'primary': 'Basic', 'jhs': 'JHS'}
ONE_YEAR = {'creche'}


def stream_from_name(level, grade, name):
    label = NAMES.get(level, '')
    base = label if level in ONE_YEAR else f"{label} {grade}"
    name = (name or '').strip()
    for prefix in (base, base.replace(' ', '')):
        if prefix and name.upper().startswith(prefix.upper()):
            rest = name[len(prefix):].strip()
            return rest.upper() if rest.isalpha() and len(rest) <= 10 else ''
    return ''


def forwards(apps, schema_editor):
    db = schema_editor.connection.alias if schema_editor else 'default'   # the database being migrated
    Class = apps.get_model('core', 'Class')
    Grade = apps.get_model('core', 'Grade')
    Enrollment = apps.get_model('core', 'Enrollment')

    for c in Class._base_manager.using(db).all().iterator():
        section = section_for(c.level, c.grade_level)
        stream = c.stream or stream_from_name(c.level, c.grade_level, c.name)
        if section != c.section or stream != c.stream:
            Class._base_manager.using(db).filter(pk=c.pk).update(section=section, stream=stream)

    subject_class = dict(apps.get_model('core', 'Subject')._base_manager.using(db).values_list('pk', 'class_name_id'))
    for g in Grade._base_manager.using(db).filter(class_name__isnull=True).iterator():
        klass = subject_class.get(g.subject_id)
        if klass:
            Grade._base_manager.using(db).filter(pk=g.pk).update(class_name_id=klass)

    # (student, class) -> the one session they were enrolled in, if only one
    sessions = {}
    for student_id, class_id, session in Enrollment._base_manager.using(db).values_list('student_id', 'class_name_id', 'session'):
        sessions.setdefault((student_id, class_id), set()).add(session)
    for g in Grade._base_manager.using(db).filter(session='').iterator():
        found = sessions.get((g.student_id, subject_class.get(g.subject_id)), set())
        if len(found) == 1:
            session = next(iter(found))
            # Never create a clash with a grade that already has this year
            clash = Grade._base_manager.using(db).filter(student_id=g.student_id, subject_id=g.subject_id, term=g.term,
                                               session=session, assessment_type=g.assessment_type).exists()
            if not clash:
                Grade._base_manager.using(db).filter(pk=g.pk).update(session=session)


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0012_academic_structure_roles_lifecycle'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
