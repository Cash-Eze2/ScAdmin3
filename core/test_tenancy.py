"""Multi-school security tests.

Two schools, A (the usual test school) and B, each with a full set of records. Everything
here is about one thing: nobody at one school can see, change, delete, download or link
anything that belongs to another school, and school staff can't reach platform controls.
"""
import datetime
import io
from io import StringIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (Accountant, Announcement, Assignment, Attendance, AuditLog, Class, DailyAttendance,
                     Enrollment, FeePayment, FeeStructure, Grade, IdentityVerification, Message, Parent,
                     Plan, School, Student, Subject, Submission, Teacher, Timetable, User)
from .tenancy import CrossSchoolAccess, unscoped, use_school
from .tests import PW, TMP_MEDIA, SchoolTestCase, verified

PNG = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15'
       b'\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82')


@override_settings(MEDIA_ROOT=TMP_MEDIA, PRIVATE_MEDIA_ROOT=TMP_MEDIA)
class TwoSchoolsBase(SchoolTestCase):
    def setUp(self):
        super().setUp()
        today = timezone.localdate()
        self.b = School.objects.create(name='Bravo School', slug='bravo', plan=Plan.objects.get(code='premium'),
                                       status='active')
        with use_school(self.b):
            self.b_admin = User.objects.create_superuser('admin', 'b@b.com', 'bravo-pass-1', first_name='Kojo')
            tu = User.objects.create_user('teach', password=PW, role='teacher', first_name='Bteach')
            self.b_teacher = Teacher.objects.create(user=tu, employee_id='BT1')
            verified(tu, 8)
            au = User.objects.create_user('bursar', password=PW, role='accountant', first_name='Bbursar')
            self.b_accountant = Accountant.objects.create(user=au, employee_id='BA1')
            verified(au, 9)
            su = User.objects.create_user('stud', password=PW, role='student', first_name='Bstudent',
                                          profile_pic=SimpleUploadedFile('me.png', PNG))
            self.b_student = Student.objects.create(user=su, admission_number='A001')
            pu = User.objects.create_user('parent', password=PW, role='parent', first_name='Bparent')
            self.b_parent = Parent.objects.create(user=pu)
            self.b_parent.children.add(self.b_student)
            self.b_class = Class.objects.create(name='Bravo 1', grade_level=1, class_teacher=self.b_teacher)
            self.b_subject = Subject.objects.create(name='Bmaths', code='BM1', class_name=self.b_class,
                                                    teacher=self.b_teacher)
            self.b_enrol = Enrollment.objects.create(student=self.b_student, class_name=self.b_class, session='2025/2026')
            self.b_daily = DailyAttendance.objects.create(student=self.b_student, class_name=self.b_class, date=today)
            self.b_att = Attendance.objects.create(student=self.b_student, subject=self.b_subject, date=today)
            self.b_grade = Grade.objects.create(student=self.b_student, subject=self.b_subject, term='term1', score=77)
            self.b_fee = FeeStructure.objects.create(class_name=self.b_class, term='term1', amount=999)
            self.b_pay = FeePayment.objects.create(student=self.b_student, fee_structure=self.b_fee, amount_paid=123)
            self.b_tt = Timetable.objects.create(class_name=self.b_class, subject=self.b_subject, day='monday',
                                                 start_time=datetime.time(8), end_time=datetime.time(9))
            self.b_ann = Announcement.objects.create(title='Bravo news', body='secret', author=self.b_admin)
            self.b_msg = Message.objects.create(sender=pu, recipient=tu, subject='Bravo msg', body='private')
            self.b_asg = Assignment.objects.create(subject=self.b_subject, title='Bravo homework', due_date=today,
                                                   attachment=SimpleUploadedFile('sheet.pdf', b'%PDF bravo'))
            self.b_sub = Submission.objects.create(assignment=self.b_asg, student=self.b_student, text='x',
                                                   file=SimpleUploadedFile('answer.pdf', b'%PDF answer'))
            self.b_idv = IdentityVerification.objects.get(user=tu)
            self.b_idv.card_front = SimpleUploadedFile('front.png', PNG)
            self.b_idv.save()



class CrossSchoolAccessTests(TwoSchoolsBase):
    # ── Pages: viewing, editing and deleting by changing the ID in the address ──
    def test_record_pages_404_for_other_schools_ids(self):
        self.login('admin')
        for kind, obj in (('students', self.b_student), ('teachers', self.b_teacher),
                          ('accountants', self.b_accountant), ('parents', self.b_parent),
                          ('classes', self.b_class), ('subjects', self.b_subject),
                          ('enrollments', self.b_enrol), ('fee-structures', self.b_fee),
                          ('payments', self.b_pay), ('timetable', self.b_tt)):
            for action in ('record_update', 'record_delete'):
                url = reverse(action, args=[kind, obj.pk])
                self.assertEqual(self.client.get(url).status_code, 404, url)
                self.assertEqual(self.client.post(url, {'name': 'hacked'}).status_code, 404, url)
        with use_school(self.b):
            self.assertEqual(Student.objects.count(), 1)
            self.assertEqual(Class.objects.get().name, 'Bravo 1')

    def test_teaching_and_records_pages_404(self):
        self.login('admin')
        urls = [
            reverse('class_register', args=[self.b_class.pk]),
            reverse('mark_attendance', args=[self.b_subject.pk]),
            reverse('enter_grades', args=[self.b_subject.pk]),
            reverse('assignment_detail', args=[self.b_asg.pk]),
            reverse('student_report_card', args=[self.b_student.pk]),
            reverse('receipt', args=[self.b_pay.pk]),
            reverse('announcement_edit', args=[self.b_ann.pk]),
            reverse('announcement_delete', args=[self.b_ann.pk]),
            reverse('message_detail', args=[self.b_msg.pk]),
            reverse('message_edit', args=[self.b_msg.pk]),
            reverse('message_delete', args=[self.b_msg.pk]),
            reverse('identity_review', args=[self.b_idv.pk]),
            reverse('identity_image', args=[self.b_idv.pk, 'card_front']),
            reverse('unlock_user', args=[self.b_admin.pk]),
            reverse('reset_two_factor', args=[self.b_admin.pk]),
        ]
        for url in urls:
            self.assertIn(self.client.get(url).status_code, (404, 405), url)   # 405: page only takes POST
            self.assertIn(self.client.post(url, {'action': 'approve', 'body': 'x'}).status_code, (404, 405), url)
        with use_school(self.b):
            self.assertTrue(Announcement.objects.filter(pk=self.b_ann.pk).exists())
            self.assertTrue(Message.objects.filter(pk=self.b_msg.pk).exists())

    def test_posting_other_schools_ids_into_forms_is_rejected(self):
        self.login('admin')
        # A payment for Bravo's pupil, on Bravo's fee, from School A
        r = self.client.post(reverse('record_create', args=['payments']),
                             {'student': self.b_student.pk, 'fee_structure': self.b_fee.pk,
                              'amount_paid': '5', 'method': 'cash'})
        self.assertEqual(r.status_code, 200)            # form shown again with errors
        self.assertFalse(FeePayment.objects.filter(amount_paid=5).exists())
        with unscoped():
            self.assertFalse(FeePayment.objects.filter(amount_paid=5).exists())
        # A message to Bravo's teacher
        self.client.post(reverse('message_new'), {'recipient': self.b_teacher.user_id, 'subject': 'hi', 'body': 'x'})
        with unscoped():
            self.assertFalse(Message.objects.filter(subject='hi').exists())
        # Enrolling A's pupil in Bravo's class
        self.client.post(reverse('record_create', args=['enrollments']),
                         {'student': self.student.pk, 'class_name': self.b_class.pk, 'session': '2025/2026'})
        with unscoped():
            self.assertFalse(Enrollment.objects.filter(student=self.student, class_name=self.b_class).exists())

    # ── Lists, search, exports, dashboards ──
    def test_lists_search_and_exports_only_show_this_school(self):
        self.login('admin')
        for kind in ('students', 'teachers', 'accountants', 'parents', 'classes', 'subjects', 'payments',
                     'fee-structures', 'timetable', 'enrollments'):
            r = self.client.get(reverse('record_list', args=[kind]), {'q': 'B'})
            self.assertEqual(r.status_code, 200, kind)
            for word in ('Bstudent', 'Bteach', 'Bbursar', 'Bparent', 'Bravo 1', 'Bmaths', '999'):
                self.assertNotContains(r, word, msg_prefix=kind)
            csv = self.client.get(reverse('record_list', args=[kind]), {'export': 'csv'})
            self.assertNotIn(b'Bstudent', csv.content, kind)
            self.assertNotIn(b'Bravo', csv.content, kind)
        for name in ('admin_dashboard', 'reports', 'fees_overview', 'announcements', 'inbox',
                     'identity_queue', 'security_settings', 'attendance_home', 'timetable_week', 'subjects_overview'):
            r = self.client.get(reverse(name))
            for word in ('Bstudent', 'Bravo news', 'Bravo msg', 'Bteach', 'Bmaths'):
                self.assertNotContains(r, word, msg_prefix=name)
        r = self.client.get(reverse('inbox'), {'tab': 'all'})
        self.assertNotContains(r, 'Bravo msg')

    def test_role_dashboards_only_show_this_school(self):
        for user, name in (('teach', 'teacher_dashboard'), ('stud', 'student_dashboard'),
                           ('parent', 'parent_dashboard'), ('bursar', 'fees_overview')):
            self.client.logout()
            self.login(user)
            r = self.client.get(reverse(name))
            self.assertEqual(r.status_code, 200, name)
            for word in ('Bstudent', 'Bravo', 'Bmaths', 'Bteach'):
                self.assertNotContains(r, word, msg_prefix=name)

    # ── Parents and teachers ──
    def test_parent_cannot_switch_to_another_schools_child(self):
        self.login('parent')
        r = self.client.get(reverse('parent_dashboard'), {'child': self.b_student.pk})
        self.assertNotContains(r, 'Bstudent')
        r = self.client.get(reverse('my_grades'), {'child': self.b_student.pk})
        self.assertNotContains(r, 'Bmaths')
        self.assertEqual(self.client.get(reverse('receipt', args=[self.b_pay.pk])).status_code, 404)

    def test_teacher_cannot_reach_other_schools_classes(self):
        self.login('teach')
        for url in (reverse('class_register', args=[self.b_class.pk]),
                    reverse('mark_attendance', args=[self.b_subject.pk]),
                    reverse('enter_grades', args=[self.b_subject.pk]),
                    reverse('assignment_detail', args=[self.b_asg.pk])):
            self.assertEqual(self.client.get(url).status_code, 404, url)
            self.client.post(url, {f'status_{self.b_student.pk}': 'absent', f'score_{self.b_student.pk}': '1'})
        with use_school(self.b):
            self.b_daily.refresh_from_db()
            self.assertEqual(self.b_daily.status, 'present')
            self.assertEqual(Grade.objects.get().score, 77)

    def test_parent_cannot_add_other_schools_child_by_link(self):
        with self.assertRaises(CrossSchoolAccess):
            self.parent.children.add(self.b_student)

    # ── Files ──
    def test_homework_files_are_checked(self):
        a_url = reverse('assignment_file', args=[self.b_asg.pk])
        s_url = reverse('submission_file', args=[self.b_sub.pk])
        self.login('admin')
        self.assertEqual(self.client.get(a_url).status_code, 404)        # other school
        self.assertEqual(self.client.get(s_url).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(a_url, HTTP_HOST='bravo.localhost').status_code, 302)   # sign in first
        self.client.post('/', {'username': 'stud', 'password': PW}, HTTP_HOST='bravo.localhost')
        r = self.client.get(a_url, HTTP_HOST='bravo.localhost')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(b''.join(r.streaming_content), b'%PDF bravo')
        self.assertEqual(self.client.get(s_url, HTTP_HOST='bravo.localhost').status_code, 200)

    def test_submission_file_only_for_owner_teacher_parent_admin(self):
        with use_school(self.b):
            ou = User.objects.create_user('stud2', password=PW, role='student')
            other = Student.objects.create(user=ou, admission_number='A002')
            Enrollment.objects.create(student=other, class_name=self.b_class, session='2025/2026')
        s_url = reverse('submission_file', args=[self.b_sub.pk])
        for user, code in (('stud2', 403), ('parent', 200), ('teach', 200), ('admin', 200), ('bursar', 403)):
            self.client.logout()
            pw = 'bravo-pass-1' if user == 'admin' else PW
            self.client.post('/', {'username': user, 'password': pw}, HTTP_HOST='bravo.localhost')
            self.assertEqual(self.client.get(s_url, HTTP_HOST='bravo.localhost').status_code, code, user)

    def test_raw_media_addresses_are_not_served(self):
        raw = '/media/' + self.b_asg.attachment.name
        self.assertEqual(self.client.get(raw, HTTP_HOST='bravo.localhost').status_code, 404)
        self.assertEqual(self.client.get('/media/' + self.b_sub.file.name, HTTP_HOST='bravo.localhost').status_code, 404)
        pic = '/media/' + self.b_student.user.profile_pic.name
        self.assertEqual(self.client.get(pic, HTTP_HOST='bravo.localhost').status_code, 404)   # signed out
        self.login('admin')
        self.assertEqual(self.client.get(pic).status_code, 404)                                # other school
        self.client.post('/', {'username': 'stud', 'password': PW}, HTTP_HOST='bravo.localhost')
        self.assertEqual(self.client.get(pic, HTTP_HOST='bravo.localhost').status_code, 200)
        self.assertEqual(self.client.get('/media/schools/../../etc/passwd', HTTP_HOST='bravo.localhost').status_code, 404)

    def test_upload_names_are_random_and_types_checked(self):
        self.assertNotIn('/sheet.pdf', self.b_asg.attachment.name)
        self.assertTrue(self.b_asg.attachment.name.endswith('-sheet.pdf'))
        self.login('teach')
        r = self.client.post(reverse('assignment_new'), {
            'subject': self.subject.pk, 'title': 'Bad', 'due_date': timezone.localdate() + datetime.timedelta(days=2),
            'max_score': 10, 'attachment': SimpleUploadedFile('run.exe', b'MZ')})
        self.assertFalse(Assignment.objects.filter(title='Bad').exists())
        self.assertContains(r, "file type isn")

    # ── Model-level guards (don't rely only on the filtered queries) ──
    def test_saving_or_deleting_another_schools_record_is_blocked(self):
        with unscoped():
            s = Student.objects.get(pk=self.b_student.pk)
        s.guardian_name = 'hacked'
        with self.assertRaises(CrossSchoolAccess):
            s.save()
        with self.assertRaises(CrossSchoolAccess):
            s.delete()
        with unscoped():
            self.assertFalse(Student.objects.filter(pk=s.pk, guardian_name='hacked').exists())

    def test_linking_to_another_schools_record_is_blocked(self):
        with unscoped():
            b_student = Student.objects.get(pk=self.b_student.pk)
        with self.assertRaises(CrossSchoolAccess):
            FeePayment.objects.create(student=b_student, fee_structure=self.fee, amount_paid=1)
        with self.assertRaises(CrossSchoolAccess):
            Grade.objects.create(student_id=self.b_student.pk, subject=self.subject, term='term1', score=1)
        with self.assertRaises(CrossSchoolAccess):
            DailyAttendance.objects.bulk_create([DailyAttendance(student=b_student, class_name=self.klass,
                                                                 date=timezone.localdate())])

    def test_combined_queries_stay_in_school(self):
        qs = Student.objects.all().union(Student.objects.all())
        self.assertEqual(len(qs), 2)
        self.assertNotIn(self.b_student.pk, [s.pk for s in qs])

    def test_subqueries_stay_in_school(self):
        ids = Student.objects.values('pk')
        with unscoped():
            self.assertEqual(Student.objects.filter(pk__in=Student.objects.all()).count(), 3)
        self.assertEqual(Grade.objects.filter(student__in=ids).count(), 0)
        self.assertEqual(Student.objects.filter(pk__in=ids).count(), 2)

    # ── Sessions ──
    def test_session_is_tied_to_its_school(self):
        self.login('admin')
        s = self.client.session
        s['_school_id'] = self.b.pk          # a tampered / misplaced session
        s.save()
        r = self.client.get(reverse('admin_dashboard'))
        self.assertEqual(r.status_code, 302)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_school_users_cannot_sign_in_on_main_address(self):
        r = self.client.post(reverse('platform_login'), {'username': 'admin', 'password': PW}, HTTP_HOST='localhost')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_invalid_host_names(self):
        self.assertEqual(self.client.get('/', HTTP_HOST='nosuch.localhost').status_code, 404)
        self.assertEqual(self.client.get('/', HTTP_HOST='a.b.localhost').status_code, 404)
        self.assertEqual(self.client.get('/', HTTP_HOST='evil.example.com').status_code, 400)


@override_settings(MEDIA_ROOT=TMP_MEDIA, PLATFORM_REQUIRE_2FA=False)
class PlatformOwnerTests(TwoSchoolsBase):
    def setUp(self):
        super().setUp()
        with use_school(None):
            self.owner = User.objects.create_superuser('owner', 'o@o.com', PW, is_staff=True)

    def owner_login(self):
        r = self.client.post(reverse('platform_login'), {'username': 'owner', 'password': PW}, HTTP_HOST='localhost')
        self.assertEqual(self.client.session['_auth_user_id'], str(self.owner.pk))

    def test_school_admin_cannot_reach_platform_controls(self):
        self.login('admin')
        for path in ('/platform/', f'/platform/schools/{self.school.pk}/', '/platform/plans/', '/admin/', '/admin/core/school/'):
            self.assertEqual(self.client.get(path).status_code, 404, path)            # school address
            r = self.client.get(path, HTTP_HOST='localhost')                          # main address
            self.assertIn(r.status_code, (302, 404), path)
            self.assertNotContains(r, 'Bravo School', status_code=r.status_code)
        r = self.client.post(f'/platform/schools/{self.school.pk}/', {'action': 'reactivate'}, HTTP_HOST='localhost')
        self.assertNotEqual(r.status_code, 200)

    def test_school_admin_cannot_make_platform_owner(self):
        self.login('admin')
        self.client.post(reverse('record_create', args=['teachers']), {
            'username': 'sneaky', 'first_name': 'S', 'last_name': 'S', 'email': 's@s.com',
            'password1': 'Strong-pass-123', 'password2': 'Strong-pass-123', 'employee_id': 'X',
            'role': 'platform', 'is_superuser': 'on', 'is_staff': 'on'})
        u = User.objects.filter(username='sneaky').first()
        if u:
            self.assertEqual(u.role, 'teacher')
            self.assertFalse(u.is_staff or u.is_superuser or u.is_platform_owner)
            self.assertEqual(u.school, self.school)

    def test_owner_console_and_admin_are_logged(self):
        self.owner_login()
        self.assertEqual(self.client.get('/platform/', HTTP_HOST='localhost').status_code, 200)
        self.client.get(f'/admin/core/student/{self.b_student.pk}/change/', HTTP_HOST='localhost')
        self.client.post(f'/platform/schools/{self.b.pk}/', {'action': 'suspend'}, HTTP_HOST='localhost')
        with unscoped():
            actions = list(AuditLog.objects.filter(school__isnull=True, actor=self.owner).values_list('action', flat=True))
        self.assertIn('Django admin view', actions)
        self.assertIn('Suspended school', actions)

    def test_schools_cannot_be_deleted_in_admin(self):
        self.owner_login()
        r = self.client.post(f'/admin/core/school/{self.b.pk}/delete/', {'post': 'yes'}, HTTP_HOST='localhost')
        self.assertIn(r.status_code, (302, 403))
        self.assertTrue(School.objects.filter(pk=self.b.pk).exists())

    def test_owner_cannot_use_school_addresses(self):
        r = self.client.post('/', {'username': 'owner', 'password': PW})
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_platform_owner_needs_two_step_sign_in(self):
        from .security import two_factor_required
        with override_settings(PLATFORM_REQUIRE_2FA=True):
            self.assertTrue(two_factor_required(self.owner))

    def test_self_approval_of_ghana_card_blocked(self):
        v = IdentityVerification.objects.create(user=self.admin, card_number='GHA-000000099-1',
                                                consent_at=timezone.now(), status=IdentityVerification.REVIEW)
        self.login('admin')
        self.client.post(reverse('identity_review', args=[v.pk]), {'action': 'approve'})
        v.refresh_from_db()
        self.assertEqual(v.status, IdentityVerification.REVIEW)


class TenancyCheckCommandTests(TwoSchoolsBase):
    def test_clean_data_passes(self):
        out = StringIO()
        call_command('check_tenancy', stdout=out)
        self.assertIn('exactly one school', out.getvalue())

    def test_cross_school_link_is_reported(self):
        with unscoped():
            FeePayment.objects.filter(pk=self.b_pay.pk).update(fee_structure=self.fee)   # bypasses save()
        with self.assertRaises(CommandError):
            call_command('check_tenancy', stdout=StringIO())

    def test_school_user_without_school_is_reported(self):
        with unscoped():
            User.objects.filter(pk=self.b_admin.pk).update(school=None)
        out = StringIO()
        with self.assertRaises(CommandError):
            call_command('check_tenancy', stdout=out)
        self.assertIn('User: 1 record(s) with no school', out.getvalue())
