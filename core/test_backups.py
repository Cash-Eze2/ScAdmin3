"""Backups and restores: encryption, what goes in a backup, verification, schedule and
retention, and above all that a restore never overwrites or exposes another school."""
import datetime
import json
import shutil
import tempfile
from io import StringIO
from pathlib import Path

from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from . import backup
from .models import AuditLog, BackupRun, Grade, RestoreRun, School, Student, User
from .tenancy import unscoped, use_school
from .test_tenancy import TwoSchoolsBase

TMP_BACKUPS = tempfile.mkdtemp(prefix='scadmin-test-backups-')
KEY = backup.new_key()


def backup_settings(**extra):
    return override_settings(BACKUP_DIR=TMP_BACKUPS, BACKUP_ENCRYPTION_KEYS=[KEY], BACKUP_S3_BUCKET='',
                             BACKUP_ALERT_EMAILS=['ops@example.com'], **extra)


@backup_settings()
class EncryptionTests(TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.src = self.dir / 'plain'
        self.src.write_bytes(b'pupil records ' * 500000)          # more than one chunk

    def test_round_trip(self):
        digest = backup.encrypt_file(self.src, self.dir / 'enc')
        self.assertNotIn(b'pupil records', (self.dir / 'enc').read_bytes()[:100000])
        self.assertEqual(backup.decrypt_file(self.dir / 'enc', self.dir / 'out'), digest)
        self.assertEqual((self.dir / 'out').read_bytes(), self.src.read_bytes())

    def test_altered_cut_off_or_wrong_key_is_refused(self):
        backup.encrypt_file(self.src, self.dir / 'enc')
        data = bytearray((self.dir / 'enc').read_bytes())
        data[500] ^= 1
        (self.dir / 'bad').write_bytes(bytes(data))
        with self.assertRaises(backup.BackupCorrupt):
            backup.decrypt_file(self.dir / 'bad', self.dir / 'out')
        (self.dir / 'short').write_bytes(bytes(data[:len(data) // 2]))
        with self.assertRaises(backup.BackupCorrupt):
            backup.decrypt_file(self.dir / 'short', self.dir / 'out')
        with self.settings(BACKUP_ENCRYPTION_KEYS=[backup.new_key()]):
            with self.assertRaises(backup.BackupCorrupt):
                backup.decrypt_file(self.dir / 'enc', self.dir / 'out')

    def test_old_keys_still_decrypt_after_rotation(self):
        backup.encrypt_file(self.src, self.dir / 'enc')
        with self.settings(BACKUP_ENCRYPTION_KEYS=[backup.new_key(), KEY]):
            backup.decrypt_file(self.dir / 'enc', self.dir / 'out')

    def test_no_key_means_no_backup_and_an_alert(self):
        with self.settings(BACKUP_ENCRYPTION_KEYS=[]):
            run = backup.create_backup()
        self.assertEqual(run.status, BackupRun.FAILED)
        self.assertIn('BACKUP_ENCRYPTION_KEYS', run.error)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Backup failed', mail.outbox[0].subject)

    def test_backups_never_go_where_files_are_served(self):
        with self.settings(MEDIA_ROOT=TMP_BACKUPS, BACKUP_DIR=Path(TMP_BACKUPS) / 'inside'):
            with self.assertRaises(backup.BackupError):
                backup.backup_dir()


@backup_settings()
class BackupContentTests(TwoSchoolsBase):
    def test_school_backup_holds_only_that_school(self):
        run = backup.create_backup(school=self.b, created_by='test')
        self.assertTrue(run.succeeded and run.verify_ok, run.error or run.verify_note)
        self.assertEqual(run.status, BackupRun.LOCAL_ONLY)          # no off-site storage in tests
        with backup.open_backup(run) as (folder, manifest):
            self.assertEqual(manifest['school']['slug'], 'bravo')
            for name in manifest['data_order']:
                for row in json.loads((folder / name).read_text()):
                    if 'school' in row['fields']:
                        self.assertEqual(row['fields']['school'], self.b.pk, (name, row))
                text = (folder / name).read_text()
                self.assertNotIn('Test School', text)
                self.assertNotIn('"Ama"', text)
            files = sorted(f.split('/', 1)[1] for f in manifest['files'] if not f.startswith('data/'))
            self.assertEqual(manifest['missing_media'], [])
            self.assertEqual(len(files), 4)                       # photo, homework sheet, answer, Ghana Card
            self.assertTrue(all(f.startswith(f'schools/{self.b.pk}/') for f in files), files)

    def test_full_backup_covers_every_school_and_uploaded_files(self):
        run = backup.create_backup()
        self.assertTrue(run.verify_ok, run.verify_note)
        self.assertGreaterEqual(run.manifest['counts']['core.school'], 2)
        self.assertGreaterEqual(run.manifest['counts']['core.user'], 10)
        self.assertGreater(run.manifest['file_count'], run.manifest['counts'].__len__())

    def test_verify_catches_a_damaged_file(self):
        run = backup.create_backup()
        data = bytearray(Path(run.local_path).read_bytes())
        data[-50] ^= 1
        Path(run.local_path).write_bytes(bytes(data))
        ok, why = backup.verify(run)
        self.assertFalse(ok)
        self.assertIn('checksum', why)
        self.assertFalse(BackupRun.objects.get(pk=run.pk).verify_ok)
        with self.assertRaises(CommandError):
            call_command('backup', 'verify', str(run.pk), stdout=StringIO())
        self.assertTrue(any('verification' in m.subject for m in mail.outbox))


@backup_settings()
class RestoreSchoolTests(TwoSchoolsBase):
    def setUp(self):
        super().setUp()
        self.a_grade = Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=64)
        self.a_grade2 = Grade.objects.create(student=self.other, subject=self.subject, term='term1', score=58)
        self.run = backup.create_backup(school=self.school)
        self.assertTrue(self.run.verify_ok, self.run.error or self.run.verify_note)

    def restore(self, mode='missing', apply=True, **kw):
        kw.setdefault('allow_production', True)
        kw.setdefault('confirm', 'testschool')
        return backup.restore_school(self.run, 'testschool', 'default', mode, authorized_by='Head',
                                     reason='Grades deleted by mistake', apply=apply, **kw)

    def delete_grades(self, *grades):
        with unscoped():
            Grade._base_manager.filter(pk__in=[g.pk for g in grades]).delete()

    def test_missing_records_come_back_and_nothing_else_changes(self):
        self.delete_grades(self.a_grade)
        Grade.objects.filter(pk=self.a_grade2.pk).update(score=99)           # a later, legitimate change
        rr = self.restore()
        self.assertEqual(rr.status, 'ok', rr.log)
        self.assertEqual(Grade.objects.get(pk=self.a_grade.pk).score, 64)
        self.assertEqual(Grade.objects.get(pk=self.a_grade2.pk).score, 99)  # left alone
        self.assertEqual(rr.summary['added'], {'core.grade': 1})
        self.assertEqual(rr.authorized_by, 'Head')
        self.assertTrue(rr.is_production)
        self.assertTrue(rr.pre_restore_backup.verify_ok)                     # took a backup first
        with unscoped():
            self.assertTrue(AuditLog.objects.filter(school=None, action__startswith='Restore').exists())

    def test_dry_run_writes_nothing(self):
        self.delete_grades(self.a_grade)
        rr = self.restore(apply=False)
        self.assertEqual(rr.status, 'ok', rr.log)
        self.assertTrue(rr.dry_run)
        self.assertFalse(Grade.objects.filter(pk=self.a_grade.pk).exists())

    def test_live_database_needs_permission_and_the_address_typed(self):
        self.delete_grades(self.a_grade)
        self.assertEqual(self.restore(allow_production=False).status, 'refused')
        self.assertEqual(self.restore(confirm='bravo').status, 'refused')
        with self.assertRaises(backup.RestoreRefused):
            backup.restore_school(self.run, 'testschool', 'default', 'missing', authorized_by='', reason='x')
        self.assertFalse(Grade.objects.filter(pk=self.a_grade.pk).exists())

    def test_refuses_to_overwrite_another_schools_row(self):
        self.delete_grades(self.a_grade, self.a_grade2)
        with unscoped(), use_school(self.b):
            Grade.objects.create(pk=self.a_grade.pk, student=self.b_student, subject=self.b_subject,
                                 term='term2', score=11)
        rr = self.restore()
        self.assertEqual(rr.status, 'refused')
        self.assertIn('another school', rr.log)
        with unscoped():
            self.assertEqual(Grade._base_manager.get(pk=self.a_grade.pk).school_id, self.b.pk)
            self.assertEqual(Grade._base_manager.get(pk=self.a_grade.pk).score, 11)
            self.assertFalse(Grade._base_manager.filter(pk=self.a_grade2.pk).exists())   # nothing half-restored

    def test_records_mode_replaces_only_named_rows_and_keeps_old_values(self):
        Grade.objects.filter(pk=self.a_grade.pk).update(score=3)
        Grade.objects.filter(pk=self.a_grade2.pk).update(score=4)
        rr = self.restore('records', records=[f'core.grade:{self.a_grade.pk}'])
        self.assertEqual(rr.status, 'ok', rr.log)
        self.assertEqual(Grade.objects.get(pk=self.a_grade.pk).score, 64)
        self.assertEqual(Grade.objects.get(pk=self.a_grade2.pk).score, 4)
        self.assertEqual(rr.summary['before'][f'core.grade:{self.a_grade.pk}']['score'], '3.00')

    def test_records_mode_cannot_reach_another_school(self):
        rr = self.restore('records', records=[f'core.grade:{self.b_grade.pk}'])
        self.assertEqual(rr.status, 'refused')
        with unscoped():
            self.assertEqual(Grade._base_manager.get(pk=self.b_grade.pk).score, 77)

    def test_wrong_school_or_mode(self):
        self.assertEqual(backup.restore_school(self.run, 'bravo', 'default', 'missing', authorized_by='H',
                                               reason='r').status, 'refused')
        self.assertEqual(self.restore('school').status, 'refused')        # it exists already

    def test_command_line(self):
        self.delete_grades(self.a_grade)
        out = StringIO()
        with self.assertRaises(CommandError):
            call_command('restore', 'school', '--backup', str(self.run.pk), '--school', 'testschool',
                         '--mode', 'missing', '--target', 'default', '--authorized-by', 'Head',
                         '--reason', 'oops', '--apply', stdout=out)
        call_command('restore', 'school', '--backup', str(self.run.pk), '--school', 'testschool',
                     '--mode', 'missing', '--target', 'default', '--authorized-by', 'Head', '--reason', 'oops',
                     '--apply', '--allow-production', '--confirm', 'testschool', stdout=out)
        self.assertTrue(Grade.objects.filter(pk=self.a_grade.pk).exists())
        self.assertEqual(RestoreRun.objects.count(), 2)


@backup_settings()
class RestorePlatformTests(TwoSchoolsBase):
    databases = {'default', 'staging'}

    def test_whole_platform_into_an_empty_staging_database(self):
        Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=64)
        run = backup.create_backup()
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, True)
        rr = backup.restore_platform(run, 'staging', authorized_by='Director', reason='Restore drill',
                                     apply=True, media_dir=media)
        self.assertEqual(rr.status, 'ok', rr.log)
        with unscoped():
            for model in (School, User, Student, Grade):
                self.assertEqual(model._base_manager.using('staging').count(), model._base_manager.count(), model)
            # Both schools have an "admin"; each still belongs to its own school.
            admins = dict(User._base_manager.using('staging').filter(username='admin').values_list('school__slug', 'email'))
            self.assertEqual(admins, {'testschool': 'a@a.com', 'bravo': 'b@b.com'})
        self.assertTrue(any(Path(media, 'media').rglob('*.png')))
        # Live data untouched; the drill shows up in the restore log.
        self.assertEqual(School._base_manager.count(), 2)
        self.assertFalse(rr.is_production)

    def test_never_into_a_database_with_data(self):
        run = backup.create_backup()
        rr = backup.restore_platform(run, 'default', authorized_by='Director', reason='x', apply=True)
        self.assertEqual(rr.status, 'refused')
        self.assertIn('empty database', rr.log)


@backup_settings(BACKUP_KEEP={'daily': 2, 'weekly': 1, 'monthly': 1, 'hourly': 1, 'manual': 1,
                              'pre-migrate': 1, 'pre-restore': 1})
class ScheduleTests(TestCase):
    def fake(self, tiers, hours_ago, **kw):
        return BackupRun.objects.create(kind='full', tiers=tiers, status=BackupRun.OK, verify_ok=True,
                                        started_at=timezone.now() - datetime.timedelta(hours=hours_ago), **kw)

    def test_due_tiers_and_catch_up(self):
        self.assertEqual(backup.due_tiers(), ['daily', 'weekly', 'monthly'])
        self.fake('daily,weekly,monthly', 0)
        self.assertEqual(backup.due_tiers(), [])
        with self.settings(BACKUP_HOURLY=True):
            self.assertEqual(backup.due_tiers(timezone.now() + datetime.timedelta(hours=1)), ['hourly'])
        later = timezone.now() + datetime.timedelta(days=1, hours=1)
        self.assertIn('daily', backup.due_tiers(later))

    def test_failed_or_unverified_backups_do_not_count(self):
        BackupRun.objects.create(kind='full', tiers='daily,weekly,monthly', status=BackupRun.FAILED)
        self.fake('daily,weekly,monthly', 0).__class__.objects.update(verify_ok=False)
        self.assertEqual(backup.due_tiers(), ['daily', 'weekly', 'monthly'])

    def test_retention_keeps_each_tiers_count(self):
        runs = [self.fake('daily', h) for h in (1, 25, 49, 73)]
        monthly = self.fake('daily,monthly', 200)
        gone = {r.pk for r in backup.prune()}
        self.assertEqual(gone, {runs[2].pk, runs[3].pk})
        self.assertNotIn(monthly.pk, gone)
        self.assertTrue(BackupRun.objects.get(pk=runs[3].pk).pruned_at)
        self.assertTrue(BackupRun.objects.filter(pk=runs[3].pk).exists())    # the log row stays

    def test_health_and_alerts(self):
        self.assertTrue(any('no verified' in p.lower() for p in backup.health()))
        self.fake('daily', 30)
        self.assertTrue(any('30 hours old' in p for p in backup.health()))
        with self.assertRaises(CommandError):
            call_command('backup', 'check', stdout=StringIO())
        self.assertTrue(mail.outbox)
        self.assertTrue(any('Off-site' in p for p in backup.health()))

    def test_scheduled_run_takes_a_real_backup(self):
        call_command('backup', 'scheduled', stdout=StringIO(), stderr=StringIO())
        run = BackupRun.objects.get()
        self.assertEqual(run.tiers, 'daily,weekly,monthly')
        self.assertTrue(run.verify_ok, run.error or run.verify_note)
        out = StringIO()
        call_command('backup', 'scheduled', stdout=out, stderr=StringIO())
        self.assertIn('No backup due', out.getvalue())

    def test_safe_migrate_without_pending_migrations(self):
        out = StringIO()
        call_command('safe_migrate', stdout=out)
        self.assertIn('No migrations to apply', out.getvalue())


@backup_settings()
class BackupPageTests(TwoSchoolsBase):
    def test_only_the_platform_owner_sees_backups(self):
        self.login('admin')
        self.assertEqual(self.client.get('/platform/backups/').status_code, 404)
        self.assertIn(self.client.get('/platform/backups/', HTTP_HOST='localhost').status_code, (302, 403, 404))
        backup.create_backup()
        with use_school(None):
            self.owner = User.objects.create_superuser('owner', 'o@o.com', 'pw-Owner-123', is_staff=True)
        with self.settings(PLATFORM_REQUIRE_2FA=False):
            self.client.logout()
            self.client.post('/platform/sign-in/', {'username': 'owner', 'password': 'pw-Owner-123'}, HTTP_HOST='localhost')
            r = self.client.get('/platform/backups/', HTTP_HOST='localhost')
        self.assertContains(r, 'Whole platform')
        self.assertContains(r, 'Off: backups are only on this server')
        self.assertNotContains(r, KEY)
        self.assertNotContains(r, TMP_BACKUPS)


class MigrationTargetTests(TwoSchoolsBase):
    databases = {'default', 'staging'}

    def test_data_migrations_only_touch_the_database_being_migrated(self):
        """Migrating the staging database used to create a school in the live one and move the
        platform owner into it (0006 ignored which database it was migrating)."""
        from importlib import import_module
        from types import SimpleNamespace
        from django.apps import apps as django_apps
        with use_school(None):
            User.objects.create_superuser('owner', 'o@o.com', 'pw-Owner-123', is_staff=True)
        before = School._base_manager.count()
        editor = SimpleNamespace(connection=SimpleNamespace(alias='staging'))
        import_module('core.migrations.0006_saas_existing_data').forwards(django_apps, editor)
        with unscoped():
            self.assertEqual(School._base_manager.count(), before)
            self.assertIsNone(User._base_manager.get(username='owner', school=None).school_id)
