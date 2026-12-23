"""Attendance audit trail, correction requests, who may see what, and school isolation."""
import datetime

from django.urls import reverse
from django.utils import timezone

from .models import (Attendance, AttendanceChange, AttendanceCorrection, Class, DailyAttendance, Enrollment,
                     Subject, Teacher, User)
from .test_tenancy import TwoSchoolsBase
from .tests import PW, SchoolTestCase, verified


class AttendanceAuditTests(SchoolTestCase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.past = self.today - datetime.timedelta(days=3)
        self.reg_url = reverse('class_register', args=[self.klass.pk])
        self.lesson_url = reverse('mark_attendance', args=[self.subject.pk])

    def entry_url(self, kind, rec):
        return reverse('attendance_entry', args=[kind, rec.pk])

    def past_register(self, status='present'):
        return DailyAttendance.objects.create(student=self.student, class_name=self.klass, date=self.past,
                                              status=status, recorded_by=self.teacher.user,
                                              marked_by=self.teacher.user)

    def other_teacher(self):
        tu = User.objects.create_user('other_t', password=PW, role='teacher', first_name='Yaw', last_name='Ofori')
        t = Teacher.objects.create(user=tu, employee_id='T7')
        verified(tu, 7)
        return t

    # ── First save and same-day changes ──
    def test_first_save_records_who_took_it_and_when(self):
        self.login('teach')
        self.client.post(self.reg_url, {'date': self.today.isoformat(), f'status_{self.student.pk}': 'late'})
        rec = DailyAttendance.objects.get(student=self.student)
        self.assertEqual(rec.recorded_by, self.teacher.user)
        self.assertIsNotNone(rec.recorded_at)
        self.assertEqual(rec.marked_by, self.teacher.user)
        self.assertFalse(AttendanceChange.objects.exists())          # a first entry isn't a change

    def test_changing_a_saved_status_needs_a_reason_and_keeps_the_old_one(self):
        self.login('teach')
        day = self.today.isoformat()
        self.client.post(self.reg_url, {'date': day, f'status_{self.student.pk}': 'absent'})
        self.client.post(self.reg_url, {'date': day, f'status_{self.student.pk}': 'present'})   # no reason
        self.assertEqual(DailyAttendance.objects.get(student=self.student).status, 'absent')
        self.assertFalse(AttendanceChange.objects.exists())
        self.client.post(self.reg_url, {'date': day, f'status_{self.student.pk}': 'present', 'reason': 'Was in the library'})
        rec = DailyAttendance.objects.get(student=self.student)
        self.assertEqual(rec.status, 'present')
        self.assertEqual(rec.correction_reason, 'Was in the library')
        self.assertEqual(rec.recorded_by, self.teacher.user)        # original author stays
        change = AttendanceChange.objects.get()
        self.assertEqual((change.old_status, change.new_status, change.changed_by),
                         ('absent', 'present', self.teacher.user))

    def test_saving_the_same_register_again_adds_no_history(self):
        self.login('teach')
        data = {'date': self.today.isoformat(), f'status_{self.student.pk}': 'late'}
        self.client.post(self.reg_url, data)
        self.client.post(self.reg_url, data)
        self.assertFalse(AttendanceChange.objects.exists())

    def test_lesson_changes_are_recorded_too(self):
        self.login('teach')
        day = self.today.isoformat()
        self.client.post(self.lesson_url, {'date': day, f'status_{self.student.pk}': 'present'})
        self.client.post(self.lesson_url, {'date': day, f'status_{self.student.pk}': 'absent', 'reason': 'Left early'})
        rec = Attendance.objects.get(student=self.student)
        self.assertEqual(rec.status, 'absent')
        self.assertEqual(rec.changes.get().old_status, 'present')

    # ── Earlier days ──
    def test_teacher_cannot_silently_change_an_earlier_day(self):
        rec = self.past_register('absent')
        self.login('teach')
        self.client.post(self.reg_url, {'date': self.past.isoformat(), f'status_{self.student.pk}': 'present',
                                        'reason': 'sneaky'})
        self.client.post(self.entry_url('register', rec), {'action': 'correct', 'status': 'present', 'reason': 'x'})
        rec.refresh_from_db()
        self.assertEqual(rec.status, 'absent')
        self.assertFalse(AttendanceChange.objects.exists())

    def test_teacher_asks_and_admin_approves(self):
        rec = self.past_register('absent')
        self.login('teach')
        url = self.entry_url('register', rec)
        self.assertContains(self.client.get(url), 'Ask for a correction')
        self.client.post(url, {'action': 'request', 'status': 'present', 'reason': 'Note from the nurse'})
        self.client.post(url, {'action': 'request', 'status': 'late', 'reason': 'again'})     # one at a time
        req = AttendanceCorrection.objects.get()
        self.assertEqual((req.state, req.requested_by), (AttendanceCorrection.PENDING, self.teacher.user))
        rec.refresh_from_db()
        self.assertEqual(rec.status, 'absent')                      # nothing changes until approved
        self.client.post(reverse('attendance_corrections'), {'pk': req.pk, 'action': 'approve'})
        self.assertEqual(AttendanceCorrection.objects.get().state, AttendanceCorrection.PENDING)   # teachers can't approve

        self.client.logout()
        self.login('admin')
        self.assertContains(self.client.get(reverse('attendance_corrections')), 'Note from the nurse')
        self.client.post(reverse('attendance_corrections'), {'pk': req.pk, 'action': 'approve'})
        rec.refresh_from_db()
        req.refresh_from_db()
        self.assertEqual(rec.status, 'present')
        self.assertEqual(req.state, AttendanceCorrection.APPROVED)
        self.assertEqual(req.reviewed_by, self.admin)
        change = rec.changes.get()
        self.assertEqual((change.old_status, change.changed_by), ('absent', self.admin))
        self.assertIn('Note from the nurse', change.reason)

    def test_declining_needs_a_note_and_changes_nothing(self):
        rec = self.past_register('absent')
        req = AttendanceCorrection.objects.create(kind='register', daily=rec, requested_status='present',
                                                  reason='please', requested_by=self.teacher.user)
        self.login('admin')
        self.client.post(reverse('attendance_corrections'), {'pk': req.pk, 'action': 'decline'})
        req.refresh_from_db()
        self.assertEqual(req.state, AttendanceCorrection.PENDING)
        self.client.post(reverse('attendance_corrections'), {'pk': req.pk, 'action': 'decline',
                                                             'review_note': 'Register was right'})
        req.refresh_from_db()
        rec.refresh_from_db()
        self.assertEqual(req.state, AttendanceCorrection.DECLINED)
        self.assertEqual(rec.status, 'absent')
        self.assertFalse(AttendanceChange.objects.exists())

    def test_bad_request_ids_are_404_not_errors(self):
        self.login('admin')
        for pk in ('abc', '', '99999'):
            r = self.client.post(reverse('attendance_corrections'), {'pk': pk, 'action': 'approve'})
            self.assertEqual(r.status_code, 404, pk)

    def test_admin_corrects_an_earlier_day_with_a_reason(self):
        rec = self.past_register('absent')
        self.login('admin')
        url = self.entry_url('register', rec)
        self.client.post(url, {'action': 'correct', 'status': 'excused', 'reason': ''})
        rec.refresh_from_db()
        self.assertEqual(rec.status, 'absent')
        self.client.post(url, {'action': 'correct', 'status': 'excused', 'reason': 'Parent called'})
        rec.refresh_from_db()
        self.assertEqual((rec.status, rec.marked_by, rec.recorded_by), ('excused', self.admin, self.teacher.user))
        self.assertContains(self.client.get(url), 'Parent called')

    def test_nobody_saves_the_future(self):
        self.login('admin')
        future = (self.today + datetime.timedelta(days=2)).isoformat()
        self.client.post(self.lesson_url, {'date': future, f'status_{self.student.pk}': 'absent'})
        self.assertFalse(Attendance.objects.exists())

    # ── Who sees what ──
    def test_teacher_only_sees_their_own_classes_and_lessons(self):
        other = self.other_teacher()
        rec = self.past_register()
        lesson = Attendance.objects.create(student=self.student, subject=self.subject, date=self.past)
        self.login('other_t')
        self.assertEqual(self.client.get(self.entry_url('register', rec)).status_code, 403)
        self.assertEqual(self.client.get(self.entry_url('lesson', lesson)).status_code, 403)
        r = self.client.get(reverse('attendance_history'), {'from': self.past.isoformat()})
        self.assertNotContains(r, 'Ama Owusu')
        self.assertEqual(self.client.get(reverse('attendance_history'), {'class': self.klass.pk}).status_code, 403)
        self.assertEqual(self.client.get(reverse('attendance_history'),
                                         {'kind': 'lesson', 'subject': self.subject.pk}).status_code, 403)
        r = self.client.get(reverse('attendance_history'), {'from': self.past.isoformat(), 'export': 'csv'})
        self.assertNotIn('Ama Owusu', r.content.decode())
        self.assertTrue(other)

    def test_class_teacher_sees_history_and_csv(self):
        self.past_register('late')
        self.login('teach')
        r = self.client.get(reverse('attendance_history'), {'from': self.past.isoformat()})
        self.assertContains(r, 'Ama Owusu')
        csv = self.client.get(reverse('attendance_history'), {'from': self.past.isoformat(), 'export': 'csv'})
        self.assertIn('Recorded by', csv.content.decode())
        self.assertIn('Ama Owusu', csv.content.decode())

    def test_accountant_has_no_attendance_access(self):
        self.past_register()
        self.login('bursar')
        for url in (reverse('attendance_home'), reverse('attendance_history'), reverse('attendance_corrections'),
                    self.reg_url, self.lesson_url):
            self.assertNotEqual(self.client.get(url).status_code, 200, url)
        r = self.client.get(reverse('reports'))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, '<th>Attendance</th>', html=False)
        csv = self.client.get(reverse('reports'), {'export': 'csv'}).content.decode()
        self.assertNotIn('Attendance', csv.splitlines()[0])

    def test_admin_still_sees_attendance_in_reports(self):
        self.login('admin')
        self.assertContains(self.client.get(reverse('reports')), '<th>Attendance</th>', html=False)
        csv = self.client.get(reverse('reports'), {'export': 'csv'}).content.decode()
        self.assertIn('Attendance %', csv.splitlines()[0])

    def test_students_and_parents_cannot_open_staff_attendance_pages(self):
        rec = self.past_register()
        for who in ('stud', 'parent'):
            self.login(who)
            for url in (reverse('attendance_history'), reverse('attendance_corrections'),
                        self.entry_url('register', rec)):
                self.assertNotEqual(self.client.get(url).status_code, 200, (who, url))
            self.assertEqual(self.client.get(reverse('my_attendance')).status_code, 200)
            self.client.logout()

    def test_admin_dashboard_flags_pending_requests(self):
        rec = self.past_register('absent')
        AttendanceCorrection.objects.create(kind='register', daily=rec, requested_status='present',
                                            reason='please', requested_by=self.teacher.user)
        self.login('admin')
        self.assertContains(self.client.get(reverse('attendance_home')), reverse('attendance_corrections'))

    def test_unknown_entry_kind_is_404(self):
        rec = self.past_register()
        self.login('admin')
        self.assertEqual(self.client.get(f'/attendance/entry/grades/{rec.pk}/').status_code, 404)


class AttendanceSchoolIsolationTests(TwoSchoolsBase):
    """Another school's attendance never shows up, even by guessing its number."""
    def test_other_schools_entries_are_404(self):
        self.login('admin')
        self.assertEqual(self.client.get(reverse('attendance_entry', args=['register', self.b_daily.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('attendance_entry', args=['lesson', self.b_att.pk])).status_code, 404)
        r = self.client.get(reverse('attendance_history'), {'from': (timezone.localdate() - datetime.timedelta(days=5)).isoformat()})
        self.assertNotContains(r, 'Bstudent')
        self.assertNotContains(r, 'Bravo 1')
        self.assertEqual(self.client.get(reverse('attendance_history'), {'class': self.b_class.pk}).status_code, 403)

    def test_other_schools_requests_cannot_be_approved(self):
        from .tenancy import use_school
        with use_school(self.b):
            req = AttendanceCorrection.objects.create(kind='register', daily=self.b_daily, requested_status='absent',
                                                      reason='x', requested_by=self.b_teacher.user)
        self.login('admin')
        r = self.client.post(reverse('attendance_corrections'), {'pk': req.pk, 'action': 'approve'})
        self.assertEqual(r.status_code, 404)
        with use_school(self.b):
            req.refresh_from_db()
            self.assertEqual(req.state, AttendanceCorrection.PENDING)
