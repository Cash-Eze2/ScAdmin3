import datetime
import io
import shutil
import tempfile
from unittest import mock

import pyotp
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (
    User, Teacher, Student, Parent, Accountant, Class, Subject, Enrollment, Attendance, DailyAttendance, Grade,
    FeeStructure, FeePayment, AcademicSession, SchoolSettings, IdentityVerification, AuditLog,
    Announcement, Assignment, Submission, Message, School, Plan,
)
from .tenancy import reset_scope, set_scope, use_school, unscoped
from .identity import DojahProvider, names_match, run_check

PW = 'pass12345word'
TMP_MEDIA = tempfile.mkdtemp(prefix='scadmin-test-')


def img(name='photo.png'):
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (8, 8), (200, 160, 60)).save(buf, 'PNG')
    return SimpleUploadedFile(name, buf.getvalue(), content_type='image/png')


def verified(user, n=1):
    IdentityVerification.objects.create(user=user, card_number=f'GHA-{n:09}-1', consent_at=timezone.now(),
                                        status=IdentityVerification.VERIFIED)


@override_settings(DEBUG=True, IDV_PROVIDER='test', PRIVATE_MEDIA_ROOT=TMP_MEDIA, MEDIA_ROOT=TMP_MEDIA)
class SchoolTestCase(TestCase):
    """One admin, teacher, accountant, student, parent, class and subject."""
    def setUp(self):
        # Everything in these tests belongs to one school, opened on its own address.
        self.school = School.objects.create(name='Test School', slug='testschool',
                                            plan=Plan.objects.get(code='premium'), status='active')
        self.addCleanup(reset_scope, set_scope(self.school))
        self.client.defaults['HTTP_HOST'] = 'testschool.localhost'
        self.admin = User.objects.create_superuser('admin', 'a@a.com', PW, first_name='Esi', last_name='Agyeman')
        tu = User.objects.create_user('teach', password=PW, role='teacher', first_name='Kofi', last_name='Mensah')
        self.teacher = Teacher.objects.create(user=tu, employee_id='T1')
        verified(tu, 2)
        au = User.objects.create_user('bursar', password=PW, role='accountant', first_name='Yaa', last_name='Frimpong')
        Accountant.objects.create(user=au, employee_id='A1')
        verified(au, 3)
        su = User.objects.create_user('stud', password=PW, role='student', first_name='Ama', last_name='Owusu')
        self.student = Student.objects.create(user=su, admission_number='A001')
        su2 = User.objects.create_user('stud2', password=PW, role='student', first_name='Yaw', last_name='Osei')
        self.other = Student.objects.create(user=su2, admission_number='A002')
        pu = User.objects.create_user('parent', password=PW, role='parent', first_name='Adjoa', last_name='Owusu')
        self.parent = Parent.objects.create(user=pu)
        self.parent.children.add(self.student)
        AcademicSession.objects.create(name='2025/2026', is_current=True)
        self.klass = Class.objects.create(name='JHS1A', grade_level=1, class_teacher=self.teacher)
        self.subject = Subject.objects.create(name='Maths', code='MTH1', class_name=self.klass, teacher=self.teacher)
        Enrollment.objects.create(student=self.student, class_name=self.klass, session='2025/2026')
        Enrollment.objects.create(student=self.other, class_name=self.klass, session='2025/2026')
        self.fee = FeeStructure.objects.create(class_name=self.klass, term='term1', amount=1800)

    def login(self, username):
        self.assertTrue(self.client.login(username=username, password=PW))


# ── Roles and access ──────────────────────────────────────
class RoleTests(SchoolTestCase):
    def test_new_users_default_to_student(self):
        self.assertEqual(User.objects.create_user('x', password=PW).role, 'student')

    def test_superuser_is_admin(self):
        self.assertEqual(self.admin.role, 'admin')

    def test_each_role_lands_on_its_own_home(self):
        homes = {'admin': '/admin-dashboard/', 'teach': '/teacher-dashboard/', 'bursar': '/fees/',
                 'parent': '/parent-dashboard/', 'stud': '/student-dashboard/'}
        for username, home in homes.items():
            self.client.logout()
            role = {'teach': 'teacher', 'bursar': 'accountant', 'stud': 'student'}.get(username, username)
            r = self.client.post(f'/sign-in/{role}/', {'username': username, 'password': PW})
            self.assertRedirects(r, home, fetch_redirect_response=False)
            self.assertEqual(self.client.get(home).status_code, 200, username)

    def test_student_cannot_open_management_pages(self):
        self.login('stud')
        self.assertEqual(self.client.get('/manage/students/').status_code, 403)

    def test_accountant_sees_payments_but_not_teachers(self):
        self.login('bursar')
        self.assertEqual(self.client.get('/manage/payments/').status_code, 200)
        self.assertEqual(self.client.get('/manage/teachers/').status_code, 403)

    def test_logout_requires_post(self):
        self.login('stud')
        self.assertEqual(self.client.get(reverse('logout')).status_code, 405)
        self.assertEqual(self.client.post(reverse('logout')).status_code, 302)

    def test_every_sidebar_link_opens(self):
        for username in ('admin', 'teach', 'bursar', 'parent', 'stud'):
            self.client.logout()
            self.login(username)
            home = self.client.get(reverse('dashboard'), follow=True)
            for _group, items in home.context['nav_groups']:
                for label, url, *_ in items:
                    self.assertEqual(self.client.get(url).status_code, 200, (username, label))

    def test_parent_cannot_see_another_childs_records(self):
        p = FeePayment.objects.create(student=self.other, fee_structure=self.fee, amount_paid=100)
        self.login('parent')
        self.assertEqual(self.client.get(reverse('receipt', args=[p.pk])).status_code, 403)
        r = self.client.get(reverse('my_grades') + f'?child={self.other.pk}')
        self.assertEqual(r.context['student'], self.student)  # falls back to their own child

    def test_student_cannot_see_another_students_receipt(self):
        p = FeePayment.objects.create(student=self.other, fee_structure=self.fee, amount_paid=100)
        self.login('stud')
        self.assertEqual(self.client.get(reverse('receipt', args=[p.pk])).status_code, 403)


# ── Sign-in security ──────────────────────────────────────
class SignInTests(SchoolTestCase):
    def test_sign_in_with_admission_number(self):
        r = self.client.post('/sign-in/student/', {'username': 'A001', 'password': PW})
        self.assertRedirects(r, '/student-dashboard/', fetch_redirect_response=False)

    def test_account_locks_after_repeated_failures(self):
        for _ in range(5):
            self.client.post('/sign-in/student/', {'username': 'stud', 'password': 'wrong'})
        self.student.user.refresh_from_db()
        self.assertTrue(self.student.user.is_locked)
        r = self.client.post('/sign-in/student/', {'username': 'stud', 'password': PW})
        self.assertEqual(r.status_code, 200)       # still on the sign-in page
        self.assertContains(r, 'locked')
        self.assertTrue(AuditLog.objects.filter(action__icontains='lock').exists())

    def test_admin_can_unlock(self):
        u = self.student.user
        u.locked_until = timezone.now() + datetime.timedelta(minutes=10)
        u.save()
        self.login('admin')
        self.client.post(reverse('unlock_user', args=[u.pk]))
        u.refresh_from_db()
        self.assertFalse(u.is_locked)

    def test_two_factor_flow(self):
        u = self.teacher.user
        secret = pyotp.random_base32()
        u.totp_secret, u.two_factor_enabled = secret, True
        u.save()
        r = self.client.post('/sign-in/teacher/', {'username': 'teach', 'password': PW})
        self.assertRedirects(r, reverse('two_factor_verify'), fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', self.client.session)   # not signed in yet
        r = self.client.post(reverse('two_factor_verify'), {'code': '000000'})
        self.assertNotIn('_auth_user_id', self.client.session)
        r = self.client.post(reverse('two_factor_verify'), {'code': pyotp.TOTP(secret).now()})
        self.assertRedirects(r, '/teacher-dashboard/', fetch_redirect_response=False)
        self.assertIn('_auth_user_id', self.client.session)

    def test_two_factor_setup_gives_backup_codes(self):
        self.login('teach')
        self.client.get(reverse('two_factor_setup'))
        secret = self.client.session['new_totp_secret']
        r = self.client.post(reverse('two_factor_setup'), {'code': pyotp.TOTP(secret).now()})
        self.assertEqual(len(r.context['codes']), 8)
        self.teacher.user.refresh_from_db()
        self.assertTrue(self.teacher.user.two_factor_enabled)

    def test_backup_code_works_once(self):
        from .security import make_backup_codes
        u = self.teacher.user
        u.totp_secret, u.two_factor_enabled = pyotp.random_base32(), True
        u.save()
        code = make_backup_codes(u)[0]
        for expected in (True, False):
            self.client.logout()
            self.client.post('/sign-in/teacher/', {'username': 'teach', 'password': PW})
            self.client.post(reverse('two_factor_verify'), {'code': code, 'mode': 'backup'})
            self.assertEqual('_auth_user_id' in self.client.session, expected)

    def test_required_two_factor_sends_staff_to_setup(self):
        s = SchoolSettings.load()
        s.require_2fa_staff = True
        s.save()
        self.login('teach')
        r = self.client.get('/teacher-dashboard/')
        self.assertRedirects(r, reverse('two_factor_setup'), fetch_redirect_response=False)

    def test_django_admin_is_only_for_the_platform_owner(self):
        # Not on a school's address at all
        self.assertEqual(self.client.get('/admin/login/').status_code, 404)
        # On the main address it uses the app's own sign-in (2-step sign-in and lockout apply)
        r = self.client.get('/admin/login/', HTTP_HOST='localhost')
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r['Location'].startswith('/platform/sign-in/?next=/admin/'))
        # A school admin can't use it, even signed in on the main address
        self.login('admin')
        r = self.client.get('/admin/', HTTP_HOST='localhost')
        self.assertNotEqual(r.status_code, 200)

    def test_next_is_followed_only_for_local_urls(self):
        r = self.client.post('/sign-in/student/?next=/profile/', {'username': 'stud', 'password': PW, 'next': '/profile/'})
        self.assertRedirects(r, '/profile/', fetch_redirect_response=False)
        self.client.logout()
        r = self.client.post('/sign-in/student/', {'username': 'stud', 'password': PW, 'next': 'https://evil.example/'})
        self.assertRedirects(r, '/student-dashboard/', fetch_redirect_response=False)

    def test_password_reset_email(self):
        from django.core import mail
        self.client.post(reverse('password_reset'), {'email': 'a@a.com'})
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('/reset/', mail.outbox[0].body)


# ── Ghana Card ────────────────────────────────────────────
class IdentityTests(SchoolTestCase):
    def new_teacher(self):
        u = User.objects.create_user('newt', password=PW, role='teacher', first_name='Akua', last_name='Darko')
        Teacher.objects.create(user=u, employee_id='T9')
        self.login('newt')
        return u

    def submit(self, number):
        return self.client.post(reverse('verify_identity'), {
            'card_number': number, 'card_front': img('f.png'), 'card_back': img('b.png'),
            'selfie': img('s.png'), 'consent': 'on'})

    def test_unverified_staff_are_sent_to_verification(self):
        self.new_teacher()
        r = self.client.get('/teacher-dashboard/')
        self.assertRedirects(r, reverse('verify_identity'), fetch_redirect_response=False)

    def test_students_and_parents_are_not_forced(self):
        for username in ('stud', 'parent'):
            self.client.logout()
            self.login(username)
            self.assertEqual(self.client.get(reverse('dashboard'), follow=True).status_code, 200)

    def test_superuser_is_never_locked_out(self):
        self.login('admin')
        self.assertEqual(self.client.get('/admin-dashboard/').status_code, 200)

    def test_valid_card_is_verified_in_test_mode(self):
        u = self.new_teacher()
        self.submit('GHA-123456789-0')
        u.refresh_from_db()
        self.assertTrue(u.id_verified)
        self.assertEqual(self.client.get('/teacher-dashboard/').status_code, 200)

    def test_upload_boxes_are_shown(self):
        self.new_teacher()
        r = self.client.get(reverse('verify_identity'))
        self.assertContains(r, '<label class="upload', count=3)
        self.assertContains(r, 'ph-card', count=2)
        self.assertContains(r, 'ph-face')
        self.assertContains(r, 'data-ghana-card')

    def test_bad_format_is_refused(self):
        u = self.new_teacher()
        r = self.submit('12345')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(IdentityVerification.objects.filter(user=u).exists())

    def test_mismatch_goes_to_admin_review(self):
        u = self.new_teacher()
        self.submit('GHA-123456789-9')
        v = u.identity
        self.assertEqual(v.status, IdentityVerification.REVIEW)
        self.client.logout()
        self.login('admin')
        self.assertContains(self.client.get(reverse('identity_queue')), 'Akua')
        self.client.post(reverse('identity_review', args=[v.pk]), {'action': 'approve'})
        v.refresh_from_db()
        self.assertEqual(v.status, IdentityVerification.VERIFIED)

    def test_card_cannot_be_reused_by_another_account(self):
        self.new_teacher()
        r = self.submit('GHA-000000002-1')      # belongs to the 'teach' account
        self.assertContains(r, 'already linked')

    def test_rejected_card_can_resubmit_keeping_photos(self):
        u = self.new_teacher()
        self.submit('GHA-000000000-0')
        self.assertEqual(u.identity.status, IdentityVerification.REJECTED)
        self.client.post(reverse('verify_identity'), {'card_number': 'GHA-123456780-0', 'consent': 'on'})
        u.identity.refresh_from_db()
        self.assertEqual(u.identity.status, IdentityVerification.VERIFIED)

    def test_id_photos_are_private(self):
        u = self.new_teacher()
        self.submit('GHA-123456789-0')
        url = reverse('identity_image', args=[u.identity.pk, 'selfie'])
        self.assertEqual(self.client.get(url).status_code, 200)       # owner
        self.client.logout()
        self.login('stud')
        self.assertEqual(self.client.get(url).status_code, 403)       # someone else

    @override_settings(DEBUG=False)
    def test_test_mode_never_auto_approves_on_a_live_site(self):
        v = IdentityVerification.objects.create(user=self.admin, card_number='GHA-123456789-0',
                                                consent_at=timezone.now())
        run_check(v)
        self.assertEqual(v.status, IdentityVerification.REVIEW)


@override_settings(DOJAH_APP_ID='app', DOJAH_SECRET_KEY='sk', DOJAH_BASE_URL='https://api.dojah.io')
class DojahTests(TestCase):
    def setUp(self):
        school = School.objects.create(name='Dojah School', slug='dojah', plan=Plan.objects.get(code='premium'))
        self.addCleanup(reset_scope, set_scope(school))
        self.user = User.objects.create_user('k', password=PW, role='teacher', first_name='Kofi', last_name='Mensah')
        self.v = IdentityVerification(user=self.user, card_number='GHA-123456789-0', consent_at=timezone.now())

    def fake(self, status, body=None):
        res = mock.Mock(status_code=status)
        res.json.return_value = body or {}
        return mock.patch('core.identity.requests.get', return_value=res)

    def test_match(self):
        with self.fake(200, {'entity': {'first_name': 'KOFI', 'last_name': 'MENSAH'}}) as get:
            r = DojahProvider().check(self.v)
        self.assertEqual(r.status, IdentityVerification.VERIFIED)
        kwargs = get.call_args.kwargs
        self.assertEqual(kwargs['headers'], {'Authorization': 'sk', 'AppId': 'app'})
        self.assertEqual(kwargs['params'], {'id': 'GHA-123456789-0'})
        self.assertTrue(get.call_args.args[0].endswith('/api/v1/gh/kyc/card'))

    def test_name_mismatch_needs_review(self):
        with self.fake(200, {'entity': {'first_name': 'Ama', 'last_name': 'Boateng'}}):
            self.assertEqual(DojahProvider().check(self.v).status, IdentityVerification.REVIEW)

    def test_not_found_and_busy(self):
        with self.fake(404):
            self.assertEqual(DojahProvider().check(self.v).status, IdentityVerification.REJECTED)
        with self.fake(424):
            self.assertEqual(DojahProvider().check(self.v).status, IdentityVerification.PENDING)

    def test_names_match_ignores_order_and_middle_names(self):
        self.assertTrue(names_match(self.user, 'Kofi Atta', 'Mensah'))
        self.assertFalse(names_match(self.user, 'Kojo', 'Mensah'))


# ── Teaching ──────────────────────────────────────────────
class GradeTests(SchoolTestCase):
    def test_grade_letters(self):
        for score, letter in [(95, 'A+'), (85, 'A'), (75, 'B'), (65, 'C'), (55, 'D'), (45, 'F')]:
            g = Grade.objects.update_or_create(student=self.student, subject=self.subject, term='term1',
                                               defaults={'score': score})[0]
            self.assertEqual(g.grade_letter, letter)

    def test_teacher_enters_grades(self):
        self.login('teach')
        self.client.post(f'/subjects/{self.subject.pk}/grades/',
                         {'term': 'term1', f'score_{self.student.pk}': '85'})
        self.assertEqual(Grade.objects.get().grade_letter, 'A')

    def test_report_card_opens(self):
        from .models import ResultSheet
        g = Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=70)
        self.login('parent')
        # Families only see published results.
        self.assertNotContains(self.client.get(reverse('report_card')), 'Maths</strong>')
        ResultSheet.objects.create(subject=self.subject, session=g.session, term='term1', status='published')
        self.assertContains(self.client.get(reverse('report_card')), 'Maths')


class AttendanceTests(SchoolTestCase):
    def make_kg(self):
        tu = User.objects.create_user('kgteach', password=PW, role='teacher', first_name='Mabel', last_name='Tetteh')
        kg_teacher = Teacher.objects.create(user=tu, employee_id='T9')
        verified(tu, 9)
        kg = Class.objects.create(name='KG 2B', grade_level=2, class_teacher=kg_teacher)
        pu = User.objects.create_user('pupil', password=PW, role='student', first_name='Nana', last_name='Yeboah')
        pupil = Student.objects.create(user=pu, admission_number='K001')
        Enrollment.objects.create(student=pupil, class_name=kg, session='2025/2026')
        kg_subject = Subject.objects.create(name='Numeracy', code='NUM2', class_name=kg, teacher=kg_teacher)
        return kg, pupil, kg_subject

    def test_level_is_guessed_from_the_class_name(self):
        self.assertEqual(self.klass.level, 'jhs')
        for name, level in [('Creche', 'creche'), ('Nursery 1', 'nursery'), ('KG 1', 'kg'), ('Basic 4A', 'primary')]:
            self.assertEqual(Class.objects.create(name=name, grade_level=1).level, level)

    def test_classes_sort_from_creche_to_jhs(self):
        Class.objects.create(name='Basic 4A', grade_level=4)
        Class.objects.create(name='Creche', grade_level=1)
        Class.objects.create(name='KG 2B', grade_level=2)
        self.assertEqual([c.name for c in Class.objects.all()], ['Creche', 'KG 2B', 'Basic 4A', 'JHS1A'])

    def test_class_teacher_takes_the_morning_register(self):
        TODAY = timezone.localdate().isoformat()
        self.login('teach')
        url = reverse('class_register', args=[self.klass.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, {'date': TODAY, f'status_{self.student.pk}': 'late',
                               f'status_{self.other.pk}': 'excused', f'note_{self.other.pk}': 'Hospital visit'})
        self.client.post(url, {'date': TODAY, f'status_{self.student.pk}': 'present',
                               f'status_{self.other.pk}': 'excused', f'note_{self.other.pk}': 'Hospital visit',
                               'reason': 'Arrived on time after all'})
        self.assertEqual(DailyAttendance.objects.count(), 2)
        self.assertEqual(DailyAttendance.objects.get(student=self.student).status, 'present')
        self.assertEqual(DailyAttendance.objects.get(student=self.other).note, 'Hospital visit')

    def test_only_the_class_teacher_or_admin_can_take_a_register(self):
        kg, _, _ = self.make_kg()
        self.login('teach')  # teaches JHS, not KG 2B
        self.assertEqual(self.client.get(reverse('class_register', args=[kg.pk])).status_code, 403)
        self.client.logout()
        self.login('admin')
        self.assertEqual(self.client.get(reverse('class_register', args=[kg.pk])).status_code, 200)

    def test_future_registers_cannot_be_saved(self):
        self.login('teach')
        future = (timezone.localdate() + datetime.timedelta(days=3)).isoformat()
        self.client.post(reverse('class_register', args=[self.klass.pk]),
                         {'date': future, f'status_{self.student.pk}': 'absent'})
        self.assertFalse(DailyAttendance.objects.exists())

    def test_parents_get_one_message_when_their_child_is_absent(self):
        TODAY = timezone.localdate().isoformat()
        self.login('teach')
        url = reverse('class_register', args=[self.klass.pk])
        data = {'date': TODAY, 'notify_parents': 'on', f'status_{self.student.pk}': 'absent'}
        self.client.post(url, data)
        self.client.post(url, data)  # saving again doesn't send a second message
        msgs = Message.objects.filter(recipient=self.parent.user)
        self.assertEqual(msgs.count(), 1)
        self.assertIn('absent', msgs.get().body)

    def test_no_parent_message_when_box_unticked(self):
        TODAY = timezone.localdate().isoformat()
        self.login('teach')
        self.client.post(reverse('class_register', args=[self.klass.pk]),
                         {'date': TODAY, f'status_{self.student.pk}': 'absent'})
        self.assertFalse(Message.objects.filter(recipient=self.parent.user).exists())

    def test_lesson_attendance_starts_from_the_morning_register(self):
        DailyAttendance.objects.create(student=self.other, class_name=self.klass, date=datetime.date(2026, 1, 12), status='absent')
        self.login('teach')
        r = self.client.get(reverse('mark_attendance', args=[self.subject.pk]) + '?date=2026-01-12')
        rows = {row['student'].pk: row for row in r.context['rows']}
        self.assertEqual(rows[self.other.pk]['status'], 'absent')
        self.assertEqual(rows[self.student.pk]['status'], 'present')
        self.assertEqual(r.context['premarked'], 1)

    def test_skipped_lesson_is_flagged(self):
        TODAY = timezone.localdate().isoformat()
        day = timezone.localdate()
        DailyAttendance.objects.create(student=self.student, class_name=self.klass, date=day, status='present')
        self.login('teach')
        url = reverse('mark_attendance', args=[self.subject.pk])
        self.client.post(url, {'date': day.isoformat(), f'status_{self.student.pk}': 'absent'})
        r = self.client.get(url + f'?date={day}')
        self.assertEqual(r.context['skipped'], 1)

    def test_only_the_subject_teacher_marks_lessons(self):
        tu = User.objects.create_user('other_t', password=PW, role='teacher', first_name='Yaw', last_name='Ofori')
        Teacher.objects.create(user=tu, employee_id='T5')
        verified(tu, 5)
        self.login('other_t')
        self.assertEqual(self.client.get(reverse('mark_attendance', args=[self.subject.pk])).status_code, 403)
        self.client.logout()
        self.login('admin')  # admins can mark a lesson when the teacher is away
        url = reverse('mark_attendance', args=[self.subject.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, {'date': '2026-01-12'}).status_code, 302)
        self.assertEqual(Attendance.objects.filter(recorded_by=self.admin).count(), 2)

    def test_lower_school_has_no_lesson_attendance(self):
        _, _, kg_subject = self.make_kg()
        self.login('kgteach')
        r = self.client.get(reverse('mark_attendance', args=[kg_subject.pk]))
        self.assertRedirects(r, reverse('class_register', args=[kg_subject.class_name_id]), fetch_redirect_response=False)

    def test_attendance_home_lists_registers_and_jhs_lessons(self):
        kg, _, kg_subject = self.make_kg()
        self.login('admin')
        r = self.client.get(reverse('attendance_home'))
        self.assertContains(r, 'KG 2B')
        self.assertContains(r, 'JHS1A')
        r = self.client.get(reverse('attendance_home') + '?mode=subject')
        self.assertContains(r, 'Maths')
        self.assertNotContains(r, 'Numeracy')

    def test_percentage_uses_register_and_ignores_excused_days(self):
        from .views import attendance_pct
        for d, st in [(12, 'present'), (13, 'late'), (14, 'absent'), (15, 'excused')]:
            DailyAttendance.objects.create(student=self.student, class_name=self.klass,
                                           date=datetime.date(2026, 1, d), status=st)
        self.assertEqual(attendance_pct(self.student), 67)

    def test_parent_sees_register_and_subject_breakdown(self):
        day = datetime.date(2026, 1, 12)
        DailyAttendance.objects.create(student=self.student, class_name=self.klass, date=day, status='present')
        Attendance.objects.create(student=self.student, subject=self.subject, date=day, status='absent')
        self.login('parent')
        r = self.client.get(reverse('my_attendance'))
        self.assertContains(r, 'Lessons by subject')
        self.assertContains(r, 'Missed lessons')

    def test_marking_twice_updates_instead_of_duplicating(self):
        TODAY = timezone.localdate().isoformat()
        self.login('teach')
        url = f'/subjects/{self.subject.pk}/attendance/'
        for status in ('late', 'present'):
            self.client.post(url, {'date': TODAY, f'status_{self.student.pk}': status, 'reason': 'Fixing a slip'})
        self.assertEqual(Attendance.objects.filter(student=self.student).count(), 1)
        self.assertEqual(Attendance.objects.get(student=self.student).status, 'present')


class HomeworkTests(SchoolTestCase):
    def test_set_submit_and_mark(self):
        self.login('teach')
        due = (timezone.localdate() + datetime.timedelta(days=2)).isoformat()
        self.client.post(reverse('assignment_new'), {'subject': self.subject.pk, 'title': 'Fractions',
                                                     'due_date': due, 'max_score': 20})
        a = Assignment.objects.get()
        self.client.logout()
        self.login('stud')
        self.client.post(reverse('submit_assignment', args=[a.pk]), {'text': 'My answers'})
        sub = Submission.objects.get()
        self.client.logout()
        self.login('teach')
        self.client.post(reverse('assignment_detail', args=[a.pk]), {f'score_{sub.pk}': '18', f'feedback_{sub.pk}': 'Good'})
        sub.refresh_from_db()
        self.assertEqual(float(sub.score), 18)
        self.client.logout()
        self.login('parent')
        self.assertContains(self.client.get(reverse('homework')), 'Good')


# ── Communication ─────────────────────────────────────────
class CommunicationTests(SchoolTestCase):
    def test_parent_messages_class_teacher_and_teacher_replies(self):
        self.login('parent')
        self.client.post(reverse('message_new'), {'recipient': self.teacher.user.pk, 'subject': 'Hello', 'body': 'How is Ama?'})
        m = Message.objects.get()
        self.client.logout()
        self.login('teach')
        self.assertEqual(self.client.get(reverse('teacher_dashboard')).context['unread_count'], 1)
        self.client.get(reverse('message_detail', args=[m.pk]))
        self.client.post(reverse('message_new') + f'?reply={m.pk}', {'recipient': self.parent.user.pk, 'subject': 'Re: Hello', 'body': 'Doing well'})
        self.assertEqual(Message.objects.filter(reply_to=m).count(), 1)

    def test_parent_cannot_message_unrelated_people(self):
        self.login('parent')
        r = self.client.post(reverse('message_new'), {'recipient': self.other.user.pk, 'subject': 'x', 'body': 'x'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Message.objects.count(), 0)

    def test_others_cannot_read_a_message(self):
        m = Message.objects.create(sender=self.admin, recipient=self.teacher.user, subject='s', body='b')
        self.login('stud')
        self.assertEqual(self.client.get(reverse('message_detail', args=[m.pk])).status_code, 403)

    def test_announcement_audiences(self):
        Announcement.objects.create(title='Staff only', body='x', audience='staff')
        Announcement.objects.create(title='For parents', body='x', audience='parents')
        self.login('parent')
        r = self.client.get(reverse('announcements'))
        self.assertContains(r, 'For parents')
        self.assertNotContains(r, 'Staff only')

    # Admins can create, read, update and delete announcements and messages
    def test_admin_announcement_crud(self):
        self.login('admin')
        self.client.post(reverse('announcement_new'), {'title': 'Sports day', 'body': 'Friday', 'audience': 'all'})
        a = Announcement.objects.get()
        self.assertContains(self.client.get(reverse('announcements')), reverse('announcement_edit', args=[a.pk]))
        self.assertEqual(self.client.get(reverse('announcement_edit', args=[a.pk])).status_code, 200)
        self.client.post(reverse('announcement_edit', args=[a.pk]),
                         {'title': 'Sports day moved', 'body': 'Now Monday', 'audience': 'parents', 'pinned': 'on'})
        a.refresh_from_db()
        self.assertEqual((a.title, a.audience, a.pinned), ('Sports day moved', 'parents', True))
        self.assertEqual(self.client.get(reverse('announcement_delete', args=[a.pk])).status_code, 200)
        self.client.post(reverse('announcement_delete', args=[a.pk]))
        self.assertFalse(Announcement.objects.exists())

    def test_teacher_manages_only_own_announcements(self):
        theirs = Announcement.objects.create(title='Office', body='x', audience='all', author=self.admin)
        self.login('teach')
        self.assertEqual(self.client.get(reverse('announcement_edit', args=[theirs.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('announcement_delete', args=[theirs.pk])).status_code, 403)
        mine = Announcement.objects.create(title='Mine', body='x', audience='students', author=self.teacher.user)
        self.client.post(reverse('announcement_delete', args=[mine.pk]))
        self.assertEqual(list(Announcement.objects.all()), [theirs])

    def test_admin_message_crud(self):
        m = Message.objects.create(sender=self.teacher.user, recipient=self.parent.user, subject='Fees', body='Due soon')
        self.login('admin')
        r = self.client.get(reverse('inbox') + '?box=all')
        self.assertContains(r, 'Fees')
        self.assertEqual(self.client.get(reverse('inbox') + '?box=all&q=nomatch').context['page'].paginator.count, 0)
        self.assertEqual(self.client.get(reverse('message_detail', args=[m.pk])).status_code, 200)
        m.refresh_from_db()
        self.assertIsNone(m.read_at)  # an admin reading it doesn't mark it read for the parent
        self.client.post(reverse('message_edit', args=[m.pk]), {'subject': 'Fees (corrected)', 'body': 'Due Friday'})
        m.refresh_from_db()
        self.assertEqual(m.subject, 'Fees (corrected)')
        self.client.post(reverse('message_delete', args=[m.pk]))
        self.assertFalse(Message.objects.exists())

    def test_only_sender_or_admin_can_change_a_message(self):
        m = Message.objects.create(sender=self.teacher.user, recipient=self.parent.user, subject='s', body='b')
        self.login('parent')
        self.assertEqual(self.client.get(reverse('message_edit', args=[m.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('message_delete', args=[m.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse('inbox') + '?box=all').context['box'], 'inbox')
        self.client.logout()
        self.login('teach')
        self.client.post(reverse('message_edit', args=[m.pk]), {'subject': 's2', 'body': 'b2'})
        m.refresh_from_db()
        self.assertEqual(m.body, 'b2')


# ── Fees and currency ─────────────────────────────────────
class FeeTests(SchoolTestCase):
    def test_receipt_number_is_generated(self):
        p = FeePayment.objects.create(student=self.student, fee_structure=self.fee, amount_paid=1000)
        self.assertTrue(p.receipt_number.startswith('RCP-'))

    def test_cannot_overpay(self):
        self.login('bursar')
        r = self.client.post('/manage/payments/new/', {
            'student': self.student.pk, 'fee_structure': self.fee.pk, 'amount_paid': '6000', 'method': 'cash'})
        self.assertContains(r, 'remaining balance')
        self.assertEqual(FeePayment.objects.count(), 0)

    def test_accountant_records_payment(self):
        self.login('bursar')
        self.client.post('/manage/payments/new/', {
            'student': self.student.pk, 'fee_structure': self.fee.pk, 'amount_paid': '500',
            'method': 'momo', 'reference': 'MP123'})
        p = FeePayment.objects.get()
        self.assertEqual(p.recorded_by.username, 'bursar')
        self.assertEqual(p.method, 'momo')

    def test_each_user_picks_their_currency(self):
        FeePayment.objects.create(student=self.student, fee_structure=self.fee, amount_paid=500)
        self.login('parent')
        self.assertContains(self.client.get(reverse('my_fees')), 'GH₵')
        u = self.parent.user
        u.currency = 'USD'
        u.save()
        r = self.client.get(reverse('my_fees'))
        self.assertContains(r, '$1,300.00')


def tearDownModule():
    shutil.rmtree(TMP_MEDIA, ignore_errors=True)


# ══════════════════════════════════════════════════════════
#   MANY SCHOOLS ON ONE PLATFORM
# ══════════════════════════════════════════════════════════
@override_settings(DEBUG=True, IDV_PROVIDER='test', PRIVATE_MEDIA_ROOT=TMP_MEDIA, MEDIA_ROOT=TMP_MEDIA,
                   PLATFORM_REQUIRE_2FA=False)
class SchoolIsolationTests(SchoolTestCase):
    """A second school with the same usernames must never see or touch the first."""
    def setUp(self):
        super().setUp()
        self.school_b = School.objects.create(name='Other School', slug='otherschool',
                                              plan=Plan.objects.get(code='premium'), status='active')
        with use_school(self.school_b):
            self.admin_b = User.objects.create_superuser('admin', 'b@b.com', 'other-pass-123', first_name='Kojo')
            sb = User.objects.create_user('stud', password=PW, role='student', first_name='Bea', last_name='Other')
            self.student_b = Student.objects.create(user=sb, admission_number='A001')   # same number is fine
            self.klass_b = Class.objects.create(name='B-Class', grade_level=1)

    def test_same_username_in_two_schools(self):
        with unscoped():
            self.assertEqual(User.objects.filter(username='admin').count(), 2)

    def test_queries_only_see_the_current_school(self):
        self.assertEqual(Student.objects.count(), 2)
        self.assertFalse(Class.objects.filter(name='B-Class').exists())
        with use_school(self.school_b):
            self.assertEqual(list(Student.objects.values_list('user__first_name', flat=True)), ['Bea'])

    def test_bulk_create_and_update_stay_in_school(self):
        with use_school(self.school_b):
            Subject.objects.bulk_create([Subject(name='Art', code='ART', class_name=self.klass_b)])
        with unscoped():
            self.assertEqual(Subject.objects.get(code='ART').school, self.school_b)
        self.assertEqual(Student.objects.update(guardian_name='x'), 2)
        self.student_b.refresh_from_db()
        self.assertNotEqual(self.student_b.guardian_name, 'x')

    def test_password_from_another_school_does_not_work(self):
        r = self.client.post('/sign-in/admin/', {'username': 'admin', 'password': 'other-pass-123'})
        self.assertNotIn('_auth_user_id', self.client.session)
        r = self.client.post('/sign-in/admin/', {'username': 'admin', 'password': 'other-pass-123'}, HTTP_HOST='otherschool.localhost')
        self.assertEqual(self.client.session['_auth_user_id'], str(self.admin_b.pk))

    def test_session_from_one_school_is_useless_on_another(self):
        self.login('admin')
        r = self.client.get('/admin-dashboard/', HTTP_HOST='otherschool.localhost')
        self.assertEqual(r.status_code, 302)    # sent to sign in: that user doesn't exist there

    def test_other_schools_records_are_404(self):
        self.login('admin')
        self.assertEqual(self.client.get(f'/manage/students/{self.student_b.pk}/edit/').status_code, 404)
        self.assertEqual(self.client.get(f'/classes/{self.klass_b.pk}/register/').status_code, 404)
        r = self.client.get(reverse('record_list', args=['students']))
        self.assertNotContains(r, 'Bea')

    def test_unknown_school_address(self):
        r = self.client.get('/', HTTP_HOST='nosuchschool.localhost')
        self.assertEqual(r.status_code, 404)
        self.assertContains(r, "couldn't find that school", status_code=404)

    def test_platform_pages_are_not_on_school_addresses(self):
        for path in ('/signup/', '/platform/', '/find-school/'):
            self.assertEqual(self.client.get(path).status_code, 404, path)

    def test_school_pages_are_not_on_the_main_address(self):
        self.assertEqual(self.client.get('/admin-dashboard/', HTTP_HOST='localhost').status_code, 404)

    def test_uploads_are_kept_per_school(self):
        from .models import profile_pic_path
        self.assertTrue(profile_pic_path(self.admin_b, 'a.png').startswith(f'schools/{self.school_b.pk}/'))


@override_settings(DEBUG=True, PLATFORM_REQUIRE_2FA=False)
class SignupTests(TestCase):
    def setUp(self):
        self.client.defaults['HTTP_HOST'] = 'localhost'

    def go(self, slug='accrahills', pupils=320):
        self.client.post('/signup/', {'name': 'Accra Hills Academy', 'slug': slug, 'region': 'Greater Accra',
                                      'levels': ['primary', 'jhs'], 'expected_pupils': pupils})
        return self.client.get('/signup/step/2/')

    def test_landing_page_on_main_address(self):
        r = self.client.get('/')
        self.assertContains(r, 'Start your free trial')
        self.assertContains(r, 'Standard')

    def test_landing_page_sections_and_links(self):
        r = self.client.get('/')
        for anchor in ('id="features"', 'id="demo"', 'id="services"', 'id="plans"', 'id="roadmap"', 'id="contact"'):
            self.assertContains(r, anchor)
        for role in ('Administrator', 'Teacher', 'Accountant', 'Parent', 'Student'):
            self.assertContains(r, role)
        self.assertContains(r, 'href="/signup/"')
        self.assertContains(r, 'href="/find-school/"')
        # No photos added yet: plain ink background, no broken image links
        self.assertContains(r, 'lp-hero no-photos')
        self.assertNotContains(r, 'images/landing/')

    def test_landing_page_uses_photos_once_added(self):
        from unittest import mock
        found = {'images/landing/hero-1.jpg', 'images/landing/hero-2.webp', 'images/landing/about.jpg'}
        with mock.patch('django.contrib.staticfiles.finders.find', side_effect=lambda p, *a, **k: p if p in found else None):
            r = self.client.get('/')
        self.assertEqual(r.context['hero_photos'], ['images/landing/hero-1.jpg', 'images/landing/hero-2.webp'])
        self.assertContains(r, 'lp-slides n2')
        self.assertContains(r, 'images/landing/about.jpg')
        self.assertNotContains(r, 'lp-hero no-photos')

    def test_landing_contact_email_from_settings(self):
        with self.settings(CONTACT_EMAIL='hello@example.com'):
            r = self.client.get('/')
        self.assertContains(r, 'mailto:hello@example.com?subject=ScAdmin%20demo')
        r = self.client.get('/')
        self.assertNotContains(r, 'mailto:')

    def test_full_sign_up_creates_a_working_school(self):
        r = self.go()
        self.assertEqual(r.context['suggested'].code, 'standard')     # 320 pupils fits Standard
        standard = Plan.objects.get(code='standard')
        self.client.post('/signup/step/2/', {'plan': standard.pk, 'billing_cycle': 'term'})
        r = self.client.post('/signup/step/3/', {
            'first_name': 'Esi', 'last_name': 'Agyeman', 'email': 'esi@accrahills.edu.gh', 'username': 'esi',
            'password1': 'Kente-Loom-2026', 'password2': 'Kente-Loom-2026', 'agree': 'on'})
        self.assertRedirects(r, '/signup/done/')
        school = School.objects.get(slug='accrahills')
        self.assertEqual((school.status, school.plan, school.trial_days_left), ('trial', standard, 30))
        with use_school(school):
            admin = User.objects.get(username='esi')
            self.assertEqual(admin.role, 'admin')
            self.assertEqual(SchoolSettings.load().school_name, 'Accra Hills Academy')
            self.assertTrue(AcademicSession.objects.filter(is_current=True).exists())
        # ...and the new admin can sign in on the school's own address
        r = self.client.post('/sign-in/admin/', {'username': 'esi', 'password': 'Kente-Loom-2026'}, HTTP_HOST='accrahills.localhost')
        self.assertEqual(r.status_code, 302)
        self.assertIn('_auth_user_id', self.client.session)

    def test_address_rules(self):
        School.objects.create(name='Taken', slug='taken', plan=Plan.objects.first())
        for slug, ok in (('taken', False), ('admin', False), ('Bad Name', False), ('-x-', False), ('good-one', True)):
            r = self.client.get('/signup/check-address/', {'slug': slug})
            self.assertEqual(r.json()['ok'], ok, slug)
        r = self.client.post('/signup/', {'name': 'X', 'slug': 'taken', 'region': 'Volta',
                                          'levels': ['kg'], 'expected_pupils': 10})
        self.assertContains(r, 'already uses that address')

    def test_steps_cannot_be_skipped(self):
        self.assertRedirects(self.client.get('/signup/step/3/'), '/signup/')

    def test_find_school(self):
        School.objects.create(name='Kumasi Ridge School', slug='kumasiridge', plan=Plan.objects.first())
        r = self.client.get('/find-school/', {'q': 'Kumasi Ridge School'})
        self.assertEqual(r['Location'], 'http://kumasiridge.localhost/')


@override_settings(DEBUG=True, PLATFORM_REQUIRE_2FA=False)
class PlatformConsoleTests(TestCase):
    def setUp(self):
        self.client.defaults['HTTP_HOST'] = 'localhost'
        self.owner = User.objects.create_superuser('owner', 'o@o.com', PW)
        self.basic = Plan.objects.get(code='basic')
        self.school = School.objects.create(name='Kumasi Ridge', slug='kumasiridge', plan=self.basic,
                                            status='trial', trial_ends=timezone.localdate() + datetime.timedelta(days=2))
        with use_school(self.school):
            self.school_admin = User.objects.create_superuser('owner', 'k@k.com', PW)   # same name, other person

    def test_superuser_without_school_is_platform_owner(self):
        self.assertEqual(self.owner.role, 'platform')
        self.assertEqual(self.school_admin.role, 'admin')

    def test_owner_signs_in_on_main_address_only(self):
        r = self.client.post('/platform/sign-in/', {'username': 'owner', 'password': PW})
        self.assertRedirects(r, '/platform/', fetch_redirect_response=False)
        self.assertEqual(self.client.session['_auth_user_id'], str(self.owner.pk))

    def test_console_lists_schools_and_flags_ending_trials(self):
        self.client.force_login(self.owner)
        r = self.client.get('/platform/')
        self.assertContains(r, 'Kumasi Ridge')
        self.assertContains(r, 'Trial ends in 2 days')

    def test_console_actions_are_logged(self):
        self.client.force_login(self.owner)
        self.client.post(f'/platform/schools/{self.school.pk}/', {'action': 'suspend'})
        self.school.refresh_from_db()
        self.assertEqual(self.school.status, 'suspended')
        self.assertTrue(AuditLog.objects.filter(action='Suspended school', school__isnull=True).exists())
        self.client.post(f'/platform/schools/{self.school.pk}/', {'action': 'extend'})
        self.school.refresh_from_db()
        self.assertEqual(self.school.status, 'trial')

    def test_owner_edits_plan(self):
        self.client.force_login(self.owner)
        r = self.client.post(f'/platform/plans/{self.basic.pk}/', {
            'name': 'Basic', 'code': 'basic', 'price_term': '500', 'price_year': '1300', 'max_pupils': '200',
            'features': ['sis', 'fees'], 'sort_order': 1, 'is_public': 'on'})
        self.assertRedirects(r, '/platform/plans/')
        self.basic.refresh_from_db()
        self.assertEqual(self.basic.max_pupils, 200)

    def test_school_users_cannot_open_the_console(self):
        self.assertRedirects(self.client.get('/platform/'), '/platform/sign-in/?next=/platform/',
                             fetch_redirect_response=False)
        self.client.post('/sign-in/admin/', {'username': 'owner', 'password': PW}, HTTP_HOST='kumasiridge.localhost')
        self.assertEqual(self.client.session['_auth_user_id'], str(self.school_admin.pk))
        self.assertEqual(self.client.get('/platform/', HTTP_HOST='kumasiridge.localhost').status_code, 404)

    def test_platform_owner_needs_2fa_by_default(self):
        with self.settings(PLATFORM_REQUIRE_2FA=True):
            from .security import two_factor_required
            self.assertTrue(two_factor_required(self.owner))


@override_settings(DEBUG=True, IDV_PROVIDER='test', PRIVATE_MEDIA_ROOT=TMP_MEDIA, MEDIA_ROOT=TMP_MEDIA)
class SubscriptionTests(SchoolTestCase):
    def test_suspended_school_cannot_sign_in(self):
        self.school.status = 'suspended'
        self.school.save()
        r = self.client.get('/')
        self.assertContains(r, 'is paused', status_code=403)

    def test_unpaid_trial_is_read_only_then_suspended(self):
        today = timezone.localdate()
        self.school.status, self.school.trial_ends = 'trial', today - datetime.timedelta(days=2)
        self.school.save()
        self.assertEqual(self.school.effective_status, 'read_only')
        self.login('admin')
        r = self.client.get('/admin-dashboard/')
        self.assertContains(r, 'read-only')
        r = self.client.post(reverse('record_create', args=['classes']), {'name': 'New', 'grade_level': 1})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Class.objects.filter(name='New').exists())
        self.school.trial_ends = today - datetime.timedelta(days=30)
        self.school.save()
        self.assertEqual(self.school.effective_status, 'suspended')

    def test_trial_ending_banner_for_admins(self):
        self.school.status, self.school.trial_ends = 'trial', timezone.localdate() + datetime.timedelta(days=3)
        self.school.save()
        self.login('admin')
        self.assertContains(self.client.get('/admin-dashboard/'), 'Your free trial ends in 3 days')

    def test_basic_plan_has_no_homework_or_report_cards(self):
        self.school.plan = Plan.objects.get(code='basic')
        self.school.save()
        self.login('teach')
        self.assertEqual(self.client.get('/assignments/').status_code, 403)
        self.assertNotContains(self.client.get('/teacher-dashboard/'), 'href="/assignments/"')
        self.client.logout()
        self.login('stud')
        self.assertEqual(self.client.get('/report-card/').status_code, 403)

    def test_pupil_limit(self):
        plan = Plan.objects.get(code='basic')
        plan.max_pupils = 2
        plan.save()
        self.school.plan = plan
        self.school.save()
        self.login('admin')
        r = self.client.post(reverse('record_create', args=['students']), {
            'first_name': 'Third', 'last_name': 'Pupil', 'username': 'third', 'password': PW,
            'admission_number': 'A003'})
        self.assertFalse(User.objects.filter(username='third').exists())
        self.assertContains(r, '2 pupils')

    def test_admin_brands_the_school(self):
        self.login('admin')
        r = self.client.post('/settings/school/', {'action': 'branding', 'name': 'Test School Renamed',
                                                    'brand_color': '#0F5132', 'school_motto': 'Knowledge is light'})
        self.assertEqual(r.status_code, 302)
        self.school.refresh_from_db()
        self.assertEqual(self.school.brand_color, '#0F5132')
        self.assertEqual(SchoolSettings.load().school_name, 'Test School Renamed')
        r = self.client.get('/admin-dashboard/')
        self.assertContains(r, '--ink: #0F5132')

    def test_admin_switches_plan_during_trial(self):
        self.school.status = 'trial'
        self.school.save()
        self.login('admin')
        basic = Plan.objects.get(code='basic')
        self.client.post('/settings/school/', {'action': 'change_plan', 'plan': basic.pk})
        self.school.refresh_from_db()
        self.assertEqual(self.school.plan, basic)

    def test_only_admins_see_school_settings(self):
        self.login('teach')
        self.assertEqual(self.client.get('/settings/school/').status_code, 403)


# ── Admission, automatic IDs, classes and subjects ────────
class AdmissionAndIdTests(SchoolTestCase):
    def admit(self, **extra):
        data = {'mode': 'new', 'first_name': 'Abena', 'last_name': 'Darko', 'other_names': 'Serwaa',
                'gender': 'female', 'date_of_birth': '2014-05-01', 'class_name': self.klass.pk,
                'session': '2025/2026', 'guardian_name': 'Kwesi Darko', 'guardian_phone': '0244000111',
                'guardian_relationship': 'Father', 'blood_group': 'O+', 'allergies': 'Peanuts',
                'password': PW}
        data.update(extra)
        return self.client.post(reverse('record_create', args=['enrollments']), data)

    def test_add_enrollment_page_asks_for_a_new_pupils_name(self):
        self.login('admin')
        r = self.client.get(reverse('record_create', args=['enrollments']))
        self.assertContains(r, 'Admit a new pupil')
        self.assertContains(r, 'name="first_name"')
        self.assertContains(r, 'name="guardian_relationship"')
        self.assertContains(r, 'autocomplete="new-password"')
        self.assertNotContains(r, 'value="Ama"')  # nothing prefilled from other records

    def test_admitting_a_pupil_creates_student_enrollment_and_ids(self):
        self.login('admin')
        r = self.admit()
        self.assertRedirects(r, '/manage/enrollments/', fetch_redirect_response=False)
        st = Student.objects.get(user__first_name='Abena')
        self.assertRegex(st.admission_number, r'^TS/\d{4}/0001$')
        self.assertRegex(st.student_id, r'^STU-[A-Z2-9]{4}-[A-Z2-9]{4}$')
        self.assertEqual(st.user.username, 'abena.darko')
        self.assertEqual(st.user.role, 'student')
        self.assertEqual((st.allergies, st.guardian_relationship), ('Peanuts', 'Father'))
        self.assertTrue(Enrollment.objects.filter(student=st, class_name=self.klass, session='2025/2026').exists())
        self.client.logout()
        self.assertTrue(self.client.login(username='abena.darko', password=PW))

    def test_admission_numbers_count_up_and_usernames_stay_unique(self):
        self.login('admin')
        self.admit()
        self.admit()
        nums = sorted(Student.objects.filter(user__first_name='Abena').values_list('admission_number', flat=True))
        self.assertTrue(nums[0].endswith('/0001') and nums[1].endswith('/0002'))
        self.assertEqual(User.objects.filter(username__startswith='abena.darko').count(), 2)
        self.assertEqual(len(set(Student.objects.values_list('student_id', flat=True))), Student.objects.count())

    def test_admission_needs_a_class(self):
        self.login('admin')
        r = self.admit(class_name='')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Student.objects.filter(user__first_name='Abena').exists())

    def test_existing_pupil_tab_still_enrols_a_current_student(self):
        self.login('admin')
        jhs2 = Class.objects.create(name='JHS 2A', level='jhs', grade_level=2)
        r = self.client.post(reverse('record_create', args=['enrollments']),
                             {'mode': 'existing', 'student': self.student.pk, 'class_name': jhs2.pk, 'session': '2026/2027'})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Enrollment.objects.filter(student=self.student, class_name=jhs2).exists())

    def test_staff_get_a_staff_id(self):
        self.login('admin')
        self.client.post(reverse('record_create', args=['teachers']),
                         {'first_name': 'Esi', 'last_name': 'Boateng', 'password': PW})
        t = Teacher.objects.get(user__last_name='Boateng')
        self.assertRegex(t.employee_id, r'^TS-T-[A-Z2-9]{6}$')
        a = Accountant.objects.create(user=User.objects.create_user('acc2', password=PW, role='accountant'))
        self.assertRegex(a.employee_id, r'^TS-A-[A-Z2-9]{6}$')

    def test_class_is_named_from_level_year_and_stream(self):
        self.login('admin')
        r = self.client.post(reverse('record_create', args=['classes']),
                             {'level': 'jhs', 'grade_level': 2, 'stream': 'b'})
        self.assertEqual(r.status_code, 302)
        c = Class.objects.get(name='JHS 2B')
        self.assertEqual((c.level, c.grade_level), ('jhs', 2))
        self.client.post(reverse('record_create', args=['classes']), {'level': 'creche'})
        self.assertTrue(Class.objects.filter(name='Creche', level='creche').exists())

    def test_class_year_must_fit_the_level_and_names_are_unique(self):
        self.login('admin')
        r = self.client.post(reverse('record_create', args=['classes']), {'level': 'jhs', 'grade_level': 5})
        self.assertEqual(r.status_code, 200)
        self.client.post(reverse('record_create', args=['classes']), {'level': 'jhs', 'grade_level': 3, 'stream': 'A'})
        r = self.client.post(reverse('record_create', args=['classes']), {'level': 'jhs', 'grade_level': 3, 'stream': 'a'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Class.objects.filter(name='JHS 3A').count(), 1)

    def test_one_subject_for_several_classes(self):
        self.login('admin')
        jhs2 = Class.objects.create(name='JHS 2A', level='jhs', grade_level=2)
        r = self.client.post(reverse('record_create', args=['subjects']),
                             {'name': 'French', 'classes': [self.klass.pk, jhs2.pk], 'teacher': self.teacher.pk})
        self.assertEqual(r.status_code, 302)
        subs = Subject.objects.filter(name='French')
        self.assertEqual(subs.count(), 2)
        self.assertEqual(len(set(subs.values_list('code', flat=True))), 2)
        r = self.client.post(reverse('record_create', args=['subjects']), {'name': 'french', 'classes': [jhs2.pk]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Subject.objects.filter(name__iexact='french').count(), 2)

    def test_editing_a_subject_keeps_working(self):
        self.login('admin')
        r = self.client.post(reverse('record_update', args=['subjects', self.subject.pk]),
                             {'name': 'Mathematics', 'class_name': self.klass.pk, 'code': 'MTH1', 'teacher': self.teacher.pk})
        self.assertEqual(r.status_code, 302)
        self.subject.refresh_from_db()
        self.assertEqual(self.subject.name, 'Mathematics')

    def test_ids_cannot_be_reused_inside_a_school(self):
        self.login('admin')
        r = self.client.post(reverse('record_create', args=['students']), {
            'first_name': 'Dup', 'last_name': 'Pupil', 'password': PW, 'admission_number': 'A001'})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(User.objects.filter(first_name='Dup').exists())
