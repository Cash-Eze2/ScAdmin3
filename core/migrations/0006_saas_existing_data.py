"""Moves the data you already have into its own school.

Before this update ScAdmin held one school. That school becomes the first school on the
platform, on the Premium plan so nothing it already uses is switched off. Its web address
is made from its name (e.g. accra-hills-academy) unless DEFAULT_SCHOOL_SLUG is set in .env.
"""
import re

from decouple import config
from django.db import migrations
from django.utils import timezone
from django.utils.text import slugify

TENANT_MODELS = [
    'User', 'Teacher', 'Accountant', 'Student', 'Parent', 'Class', 'Subject', 'Enrollment',
    'DailyAttendance', 'Attendance', 'Grade', 'FeeStructure', 'FeePayment', 'Timetable',
    'AcademicSession', 'SchoolSettings', 'BackupCode', 'AuditLog', 'IdentityVerification',
    'Announcement', 'Assignment', 'Submission', 'Message',
]

PLANS = [
    dict(code='basic', name='Basic', tagline='For small schools getting started', price_term=450,
         price_year=1150, max_pupils=150, sort_order=1, highlighted=False,
         features=['sis', 'attendance', 'fees', 'parent_portal']),
    dict(code='standard', name='Standard', tagline='Everything a growing school needs', price_term=950,
         price_year=2420, max_pupils=500, sort_order=2, highlighted=True,
         features=['sis', 'attendance', 'fees', 'parent_portal', 'homework', 'report_cards']),
    dict(code='premium', name='Premium', tagline='For large schools and groups', price_term=1900,
         price_year=4850, max_pupils=None, sort_order=3, highlighted=False,
         features=['sis', 'attendance', 'fees', 'parent_portal', 'homework', 'report_cards',
                   'online_payments', 'sms', 'priority_support']),
]


def make_slug(name):
    slug = config('DEFAULT_SCHOOL_SLUG', default='') or slugify(name)[:30].strip('-')
    slug = re.sub(r'[^a-z0-9-]', '', slug.lower()) or 'school'
    return slug if len(slug) >= 3 else f'{slug}-school'


def forwards(apps, schema_editor):
    db = schema_editor.connection.alias if schema_editor else 'default'   # the database being migrated
    Plan = apps.get_model('core', 'Plan')
    School = apps.get_model('core', 'School')
    for p in PLANS:
        Plan.objects.using(db).get_or_create(code=p['code'], defaults=p)

    User = apps.get_model('core', 'User')
    Settings = apps.get_model('core', 'SchoolSettings')
    Student = apps.get_model('core', 'Student')
    if not (User.objects.using(db).exists() or Settings.objects.using(db).exists() or Student.objects.using(db).exists()):
        return   # a fresh install: schools are created through sign-up

    cfg = Settings.objects.using(db).order_by('pk').first()
    name = cfg.school_name if cfg and cfg.school_name and cfg.school_name != 'ScAdmin School' else 'My School'
    school = School.objects.using(db).create(
        name=name, slug=make_slug(name), plan=Plan.objects.using(db).get(code='premium'), status='active',
        status_changed_at=timezone.now(), levels=['creche', 'nursery', 'kg', 'primary', 'jhs'],
        notes='Created automatically from the data that was here before multi-school support.')
    for model_name in TENANT_MODELS:
        apps.get_model('core', model_name).objects.using(db).filter(school__isnull=True).update(school=school)
    # Keep only one settings row for the school
    Settings.objects.using(db).exclude(pk=cfg.pk if cfg else None).filter(school=school).delete()


def backwards(apps, schema_editor):
    db = schema_editor.connection.alias if schema_editor else 'default'   # the database being migrated
    if apps.get_model('core', 'School').objects.using(db).count() > 1:
        raise RuntimeError(
            'More than one school exists, so undoing multi-school support would mix their records '
            'together. Restore the database backup you took before upgrading instead.')
    for model_name in TENANT_MODELS:
        apps.get_model('core', model_name).objects.using(db).update(school=None)
    apps.get_model('core', 'School').objects.using(db).all().delete()
    apps.get_model('core', 'Plan').objects.using(db).all().delete()


class Migration(migrations.Migration):
    dependencies = [('core', '0005_saas_schools')]
    operations = [migrations.RunPython(forwards, backwards)]
