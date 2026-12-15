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
    Announcement, Assignment, Submission, Message,
)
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
            r = self.client.post('/', {'username': username, 'password': PW})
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
        r = self.client.post('/', {'username': 'A001', 'password': PW})
        self.assertRedirects(r, '/student-dashboard/', fetch_redirect_response=False)

    def test_account_locks_after_repeated_failures(self):
        for _ in range(5):
            self.client.post('/', {'username': 'stud', 'password': 'wrong'})
        self.student.user.refresh_from_db()
        self.assertTrue(self.student.user.is_locked)
        r = self.client.post('/', {'username': 'stud', 'password': PW})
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
        r = self.client.post('/', {'username': 'teach', 'password': PW})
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
            self.client.post('/', {'username': 'teach', 'password': PW})
            self.client.post(reverse('two_factor_verify'), {'code': code, 'mode': 'backup'})
            self.assertEqual('_auth_user_id' in self.client.session, expected)

    def test_required_two_factor_sends_staff_to_setup(self):
        s = SchoolSettings.load()
        s.require_2fa_staff = True
        s.save()
        self.login('teach')
        r = self.client.get('/teacher-dashboard/')
        self.assertRedirects(r, reverse('two_factor_setup'), fetch_redirect_response=False)

    def test_django_admin_uses_app_sign_in(self):
        r = self.client.get('/admin/login/')
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r['Location'].startswith('/?next=/admin/'))

    def test_next_is_followed_only_for_local_urls(self):
        r = self.client.post('/?next=/profile/', {'username': 'stud', 'password': PW, 'next': '/profile/'})
        self.assertRedirects(r, '/profile/', fetch_redirect_response=False)
        self.client.logout()
        r = self.client.post('/', {'username': 'stud', 'password': PW, 'next': 'https://evil.example/'})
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
        Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=70)
        self.login('parent')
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
        self.login('teach')
        url = reverse('class_register', args=[self.klass.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, {'date': '2026-01-12', f'status_{self.student.pk}': 'late',
                               f'status_{self.other.pk}': 'excused', f'note_{self.other.pk}': 'Hospital visit'})
        self.client.post(url, {'date': '2026-01-12', f'status_{self.student.pk}': 'present',
                               f'status_{self.other.pk}': 'excused', f'note_{self.other.pk}': 'Hospital visit'})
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
        self.login('teach')
        url = reverse('class_register', args=[self.klass.pk])
        data = {'date': '2026-01-12', 'notify_parents': 'on', f'status_{self.student.pk}': 'absent'}
        self.client.post(url, data)
        self.client.post(url, data)  # saving again doesn't send a second message
        msgs = Message.objects.filter(recipient=self.parent.user)
        self.assertEqual(msgs.count(), 1)
        self.assertIn('absent', msgs.get().body)

    def test_no_parent_message_when_box_unticked(self):
        self.login('teach')
        self.client.post(reverse('class_register', args=[self.klass.pk]),
                         {'date': '2026-01-12', f'status_{self.student.pk}': 'absent'})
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
        day = datetime.date(2026, 1, 12)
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
        self.login('admin')  # admin can view but not save
        url = reverse('mark_attendance', args=[self.subject.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, {'date': '2026-01-12'}).status_code, 403)
        self.assertFalse(Attendance.objects.exists())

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
        self.login('teach')
        url = f'/subjects/{self.subject.pk}/attendance/'
        for status in ('late', 'present'):
            self.client.post(url, {'date': '2026-01-12', f'status_{self.student.pk}': status})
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
