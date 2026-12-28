"""Puts back the attendance history fields that 0010 removed by mistake.

0010 was generated while core/models.py was only partly updated, so it dropped who took each
register and when, and the reason for each change, while the attendance pages still use them.
Entries saved while the fields were gone get their best record back: whoever last saved them.
"""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


def backfill_recorded(apps, schema_editor):
    db = schema_editor.connection.alias if schema_editor else 'default'   # the database being migrated
    for name in ('DailyAttendance', 'Attendance'):
        model = apps.get_model('core', name)
        model._base_manager.using(db).filter(recorded_by__isnull=True).update(recorded_by=models.F('marked_by'))
        model._base_manager.using(db).filter(recorded_at__isnull=True).update(recorded_at=models.F('marked_at'))


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0010_remove_attendance_correction_reason_and_more'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='attendance',
            name='marked_at',
            field=models.DateTimeField(default=django.utils.timezone.now, verbose_name='last edited at'),
        ),
        migrations.AlterField(
            model_name='attendance',
            name='marked_at',
            field=models.DateTimeField(auto_now=True, verbose_name='last edited at'),
        ),
        migrations.AddField(
            model_name='attendance',
            name='correction_reason',
            field=models.CharField(blank=True, max_length=200),
        ),
        migrations.AddField(
            model_name='attendance',
            name='recorded_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='attendance',
            name='recorded_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name='lessons_recorded', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name='dailyattendance',
            name='correction_reason',
            field=models.CharField(blank=True, max_length=200),
        ),
        migrations.AddField(
            model_name='dailyattendance',
            name='recorded_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='dailyattendance',
            name='recorded_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name='registers_recorded', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AlterField(
            model_name='attendance',
            name='marked_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name='lessons_marked', to=settings.AUTH_USER_MODEL,
                                    verbose_name='last edited by'),
        ),
        migrations.AlterField(
            model_name='dailyattendance',
            name='marked_at',
            field=models.DateTimeField(auto_now=True, verbose_name='last edited at'),
        ),
        migrations.AlterField(
            model_name='dailyattendance',
            name='marked_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name='registers_marked', to=settings.AUTH_USER_MODEL,
                                    verbose_name='last edited by'),
        ),
        migrations.RunPython(backfill_recorded, migrations.RunPython.noop),
    ]
