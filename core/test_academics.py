"""Tests for the class structure, permissions, student lifecycle, promotion and longitudinal history."""
import datetime

from django.apps import apps as django_apps
from django.test import TestCase
from django.urls import reverse

from . import academics, structure
from .academics import LifecycleError
from .forms import ClassForm
from .models import (
    AcademicSession, AcademicTerm, Class, DailyAttendance, Enrollment, Grade, Leader, PermissionGrant,
    PromotionBatch, SchoolSettings, StaffResponsibility, Student, StudentStatusChange, Subject, Teacher, User,
)
from .permissions import effective_permissions, forget, has_perm
from .test_tenancy import TwoSchoolsBase
from .tests import PW, SchoolTestCase, verified


def make_leader(username, position, title='', sections=(), n=20):
    u = User.objects.create_user(username, password=PW, role=position, first_name=username.title())
    Leader.objects.create(user=u, position=position, title=title, sections=list(sections))
    verified(u, n)
    return u


# ── Part 1: class structure ───────────────────────────────
class StructureTests(TestCase):
    def test_standard_ghana_basic_school_order(self):
        codes = [c for c, *_ in structure.CLASS_LEVELS if structure.info(c)['section'] in structure.BASIC_SECTIONS]
        self.assertEqual(codes, ['KG1', 'KG2', 'B1', 'B2', 'B3', 'B4', 'B5', 'B6', 'JHS1', 'JHS2', 'JHS3'])

    def test_sections(self):
        self.assertEqual(structure.section_for('kg', 2), 'kg')
        self.assertEqual(structure.section_for('primary', 3), 'lower_primary')
        self.assertEqual(structure.section_for('primary', 4), 'upper_primary')
        self.assertEqual(structure.section_for('jhs', 1), 'jhs')
        self.assertEqual(structure.section_for('nursery', 2), 'pre_school')

    def test_next_class_crosses_sections_and_stops_after_jhs3(self):
        self.assertEqual(structure.next_level('kg', 2), ('primary', 1))
        self.assertEqual(structure.next_level('primary', 3), ('primary', 4))
        self.assertEqual(structure.next_level('primary', 6), ('jhs', 1))
        self.assertIsNone(structure.next_level('jhs', 3))
        self.assertTrue(structure.is_final('jhs', 3))

    def test_existing_names_still_generated(self):
        self.assertEqual(structure.class_name_for('jhs', 1, 'a'), 'JHS 1A')
        self.assertEqual(structure.class_name_for('creche', 1), 'Creche')
        self.assertEqual(structure.stream_from_name('jhs', 1, 'JHS 1A'), 'A')
        self.assertEqual(structure.stream_from_name('jhs', 1, 'Gold room'), '')


class ClassSetupTests(SchoolTestCase):
    def test_section_is_saved_from_level(self):
        k = Class.objects.create(name='Basic 4', level='primary', grade_level=4)
        self.assertEqual(k.section, 'upper_primary')
        self.assertEqual(k.level_code, 'B4')
        self.assertEqual(self.klass.section, 'jhs')

    def test_same_name_allowed_in_different_years_but_not_the_same_year(self):
        y1 = AcademicSession.objects.get(name='2025/2026')
        y2 = AcademicSession.objects.create(name='2026/2027')
        Class.objects.create(name='Basic 1', level='primary', grade_level=1, academic_session=y1)
        ok = ClassForm(data={'level': 'primary', 'grade_level': 1, 'academic_session': y2.pk, 'is_active': 'on'})
        self.assertTrue(ok.is_valid(), ok.errors)
        clash = ClassForm(data={'level': 'primary', 'grade_level': 1, 'academic_session': y1.pk, 'is_active': 'on'})
        self.assertFalse(clash.is_valid())

    def test_year_outside_level_rejected(self):
        form = ClassForm(data={'level': 'primary', 'grade_level': 7})
        self.assertFalse(form.is_valid())

    def test_term_dates_must_not_overlap(self):
        y = AcademicSession.objects.get(name='2025/2026')
        AcademicTerm.objects.create(session=y, term='term1', start_date=datetime.date(2025, 9, 1),
                                    end_date=datetime.date(2025, 12, 15))
        t2 = AcademicTerm(session=y, term='term2', start_date=datetime.date(2025, 12, 1),
                          end_date=datetime.date(2026, 3, 30))
        with self.assertRaises(Exception):
            t2.full_clean()


# ── Part 2: roles and permissions ─────────────────────────
class PermissionTests(SchoolTestCase):
    def test_head_titles_share_the_same_permissions(self):
        a = make_leader('headmistress', 'head', 'Headmistress', n=21)
        b = make_leader('principal', 'head', 'Principal', n=22)
        self.assertEqual(effective_permissions(a), effective_permissions(b))
        self.assertEqual(a.role_label, 'Headmistress')
        self.assertTrue(has_perm(a, 'students.view_all'))
        self.assertTrue(has_perm(a, 'promotion.approve'))
        for code in ('school.settings', 'fees.manage', 'staff.manage'):
            self.assertFalse(has_perm(a, code), code)

    def test_admin_holds_every_school_permission_and_platform_none(self):
        self.assertTrue(has_perm(self.admin, 'school.settings'))
        platform = User.objects.create_user('owner', password=PW, role='platform')
        self.assertEqual(effective_permissions(platform), frozenset())

    def test_grants_and_withholding_override_the_role(self):
        teacher = self.teacher.user
        self.assertFalse(has_perm(teacher, 'students.awards'))
        PermissionGrant.objects.create(user=teacher, code='students.awards', allow=True)
        PermissionGrant.objects.create(user=teacher, code='students.comment', allow=False)
        forget(teacher)
        self.assertTrue(has_perm(teacher, 'students.awards'))
        self.assertFalse(has_perm(teacher, 'students.comment'))

    def test_teacher_can_also_hold_a_coordinator_responsibility(self):
        teacher = self.teacher.user
        StaffResponsibility.objects.create(user=teacher, kind='coordinator', title='Head of JHS', sections=['jhs'])
        forget(teacher)
        self.assertTrue(has_perm(teacher, 'dashboard.school'))
        self.assertTrue(has_perm(teacher, 'students.view_assigned'))      # still a teacher too

    def test_head_reaches_leadership_but_not_settings_or_fees(self):
        make_leader('head', 'head', 'Headmaster')
        self.login('head')
        self.assertRedirects(self.client.get(reverse('dashboard')),
                             reverse('leadership_dashboard'), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse('leadership_dashboard')).status_code, 200)
        self.assertEqual(self.client.get(reverse('school_settings')).status_code, 403)
        self.assertEqual(self.client.get(reverse('record_list', args=['payments'])).status_code, 403)
        self.assertEqual(self.client.get(reverse('record_list', args=['teachers'])).status_code, 403)

    def test_only_permission_managers_change_permissions_and_not_their_own(self):
        self.login('teach')
        self.assertEqual(self.client.get(reverse('staff_permissions')).status_code, 403)
        self.login('admin')
        r = self.client.post(reverse('user_permissions', args=[self.teacher.user.pk]),
                             {'action': 'save_grants', 'perm_students.awards': 'allow'})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(PermissionGrant.objects.filter(user=self.teacher.user, code='students.awards', allow=True).exists())
        r = self.client.get(reverse('user_permissions', args=[self.admin.pk]))
        self.assertRedirects(r, reverse('staff_permissions'), fetch_redirect_response=False)

    def test_leader_signs_in_through_school_leadership(self):
        make_leader('head', 'head', 'Headmistress')
        r = self.client.post(reverse('role_login', args=['leader']), {'username': 'head', 'password': PW})
        self.assertEqual(r.status_code, 302)


# ── Part 3: lifecycle and progression ─────────────────────
class LifecycleTests(SchoolTestCase):
    def setUp(self):
        super().setUp()
        Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=70)

    def test_grades_are_kept_per_academic_year(self):
        g = Grade.objects.get(student=self.student)
        self.assertEqual(g.session, '2025/2026')
        self.assertEqual(g.class_name, self.klass)
        Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=40, session='2026/2027')
        self.assertEqual(Grade.objects.filter(student=self.student, term='term1').count(), 2)

    def test_entering_grades_does_not_overwrite_another_year(self):
        Grade.objects.filter(student=self.student).update(session='2024/2025')
        self.login('teach')
        self.client.post(reverse('enter_grades', args=[self.subject.pk]), {'term': 'term1', f'score_{self.student.pk}': '55'})
        self.assertEqual(sorted(Grade.objects.filter(student=self.student).values_list('session', flat=True)),
                         ['2024/2025', '2025/2026'])
        self.assertEqual(Grade.objects.get(student=self.student, session='2025/2026').recorded_by, self.teacher.user)

    def test_transfer_keeps_everything_and_leaves_the_class_list(self):
        academics.change_status(self.student, 'transfer', self.admin, destination='Accra Academy')
        self.student.refresh_from_db()
        self.assertEqual(self.student.status, Student.TRANSFERRED)
        self.assertEqual(self.student.final_class, self.klass)
        self.assertEqual(Enrollment.objects.get(student=self.student).status, Enrollment.TRANSFERRED)
        self.assertTrue(Grade.objects.filter(student=self.student).exists())
        from .views import class_students
        self.assertNotIn(self.student, class_students(self.klass))
        change = StudentStatusChange.objects.get(student=self.student)
        self.assertEqual((change.old_status, change.new_status, change.changed_by), ('active', 'transferred', self.admin))

    def test_transfer_needs_a_reason_or_destination(self):
        with self.assertRaises(LifecycleError):
            academics.change_status(self.student, 'transfer', self.admin)

    def test_only_jhs3_can_graduate(self):
        with self.assertRaises(LifecycleError):
            academics.change_status(self.student, 'graduate', self.admin)

    def test_deleting_a_student_archives_and_can_be_restored(self):
        self.login('admin')
        r = self.client.post(reverse('record_delete', args=['students', self.student.pk]))
        self.assertEqual(r.status_code, 302)
        self.student.refresh_from_db()
        self.assertEqual(self.student.status, Student.ARCHIVED)
        self.assertFalse(self.student.user.is_active)
        self.assertTrue(Grade.objects.filter(student=self.student).exists())
        self.assertNotContains(self.client.get(reverse('record_list', args=['students'])), 'Owusu, Ama')
        academics.change_status(self.student, 'restore', self.admin)
        self.student.refresh_from_db()
        self.assertEqual(self.student.status, Student.WITHDRAWN)

    def test_archived_pupils_do_not_count_against_the_plan(self):
        before = self.school.pupil_count()
        academics.change_status(self.other, 'suspend', self.admin)
        self.assertEqual(self.school.pupil_count(), before)            # suspended pupils are still on roll
        academics.change_status(self.student, 'withdraw', self.admin, reason='Moved away')
        self.assertEqual(self.school.pupil_count(), before - 1)


class PromotionTests(SchoolTestCase):
    def setUp(self):
        super().setUp()
        self.y1 = AcademicSession.objects.get(name='2025/2026')
        self.y2 = AcademicSession.objects.create(name='2026/2027')
        self.klass.level = 'jhs'
        self.klass.save()
        self.next = Class.objects.create(name='JHS 2', level='jhs', grade_level=2)
        Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=80)
        Grade.objects.create(student=self.other, subject=self.subject, term='term1', score=30)
        self.head = make_leader('head', 'head', 'Principal')

    def test_suggestions_follow_the_pass_mark(self):
        batch = academics.start_batch(self.y1, self.y2, self.klass, self.admin)
        d = {x.student: x for x in batch.decisions.all()}
        self.assertEqual(d[self.student].decision, 'promote')
        self.assertEqual(d[self.student].target_class, self.next)
        self.assertEqual(d[self.other].decision, 'repeat')
        self.assertEqual(d[self.other].target_class, self.klass)

    def test_approval_creates_new_enrolments_and_keeps_the_old_ones(self):
        batch = academics.start_batch(self.y1, self.y2, self.klass, self.admin)
        academics.submit_batch(batch, self.admin)
        with self.assertRaises(LifecycleError):
            academics.apply_batch(batch, self.admin)          # someone else must approve
        academics.apply_batch(batch, self.head)
        old = Enrollment.objects.get(student=self.student, session='2025/2026')
        self.assertEqual((old.class_name, old.status), (self.klass, Enrollment.PROMOTED))
        new = Enrollment.objects.get(student=self.student, session='2026/2027')
        self.assertEqual((new.class_name, new.promoted_from), (self.next, old))
        self.assertEqual(Enrollment.objects.get(student=self.other, session='2026/2027').class_name, self.klass)
        self.student.refresh_from_db()
        self.assertEqual(self.student.status, Student.PROMOTED)
        self.assertEqual(Grade.objects.get(student=self.student).class_name, self.klass)
        self.assertEqual(PromotionBatch.objects.get().state, PromotionBatch.APPLIED)

    def test_promotion_must_go_up_and_target_the_new_year(self):
        batch = academics.start_batch(self.y1, self.y2, self.klass, self.admin)
        d = batch.decisions.get(student=self.student)
        d.target_class = self.klass
        d.save()
        with self.assertRaises(LifecycleError):
            academics.submit_batch(batch, self.admin)

    def test_cannot_promote_into_an_earlier_year(self):
        with self.assertRaises(LifecycleError):
            academics.start_batch(self.y2, self.y1, self.klass, self.admin)

    def test_jhs3_completes_school(self):
        jhs3 = Class.objects.create(name='JHS 3', level='jhs', grade_level=3)
        Enrollment.objects.filter(student=self.student).update(class_name=jhs3)
        batch = academics.start_batch(self.y1, self.y2, jhs3, self.admin)
        self.assertEqual(batch.decisions.get().decision, 'graduate')
        academics.submit_batch(batch, self.admin)
        academics.apply_batch(batch, self.head)
        self.student.refresh_from_db()
        self.assertEqual(self.student.status, Student.GRADUATED)
        self.assertEqual(Enrollment.objects.get(student=self.student).status, Enrollment.COMPLETED)

    def test_pages(self):
        self.login('admin')
        r = self.client.post(reverse('promotion_new'), {'from_session': self.y1.pk, 'to_session': self.y2.pk,
                                                         'class': self.klass.pk})
        batch = PromotionBatch.objects.get()
        self.assertRedirects(r, reverse('promotion_detail', args=[batch.pk]), fetch_redirect_response=False)
        self.assertContains(self.client.get(reverse('promotion_detail', args=[batch.pk])), 'Send for approval')
        self.login('teach')
        self.assertEqual(self.client.get(reverse('promotion_list')).status_code, 403)


# ── Part 4: longitudinal profile and access ───────────────
class HistoryTests(SchoolTestCase):
    def setUp(self):
        super().setUp()
        y0 = AcademicSession.objects.create(name='2024/2025')
        self.old_class = Class.objects.create(name='Basic 6', level='primary', grade_level=6, academic_session=y0)
        old_maths = Subject.objects.create(name='maths', code='MTH6', class_name=self.old_class)
        Enrollment.objects.create(student=self.student, class_name=self.old_class, session='2024/2025',
                                  status=Enrollment.PROMOTED)
        Grade.objects.create(student=self.student, subject=old_maths, term='term3', score=60)
        Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=75)
        Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=90,
                             assessment_type='mock')

    def test_history_spans_classes_years_and_lines_up_subjects(self):
        h = academics.history(self.student)
        self.assertEqual([e.class_name for e in h['enrolments']], [self.old_class, self.klass])
        self.assertEqual(h['first_class'], self.old_class)
        maths = [s for s in h['subject_rows'] if s['name'] == 'Maths'][0]
        self.assertEqual(maths['count'], 2)               # Basic 6 and JHS 1 term results
        self.assertEqual(maths['trend'], 'up')
        term_row = [r for r in h['term_rows'] if r['assessment'] == 'term'][-1]
        self.assertEqual(term_row['change'], 15.0)        # compared with term results only, not the mock
        self.assertTrue(h['mixed_kinds'])
        self.assertIn('<svg', h['trend_chart'])

    def test_filters(self):
        self.assertEqual(len(academics.history(self.student, {'session': '2024/2025'})['term_rows']), 1)
        self.assertEqual(len(academics.history(self.student, {'exams': True})['term_rows']), 1)
        self.assertEqual(len(academics.history(self.student, {'class': str(self.old_class.pk)})['term_rows']), 1)

    def test_student_and_parent_see_only_their_own(self):
        self.login('stud')
        self.assertContains(self.client.get(reverse('my_history')), 'Basic 6')
        self.assertEqual(self.client.get(reverse('student_profile', args=[self.other.pk])).status_code, 404)
        self.login('parent')
        self.assertEqual(self.client.get(reverse('student_profile', args=[self.student.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse('student_profile', args=[self.other.pk])).status_code, 404)

    def test_teacher_sees_only_pupils_they_teach(self):
        outsider_class = Class.objects.create(name='KG 1', level='kg', grade_level=1)
        u = User.objects.create_user('kid', password=PW, role='student')
        outsider = Student.objects.create(user=u, admission_number='A009')
        Enrollment.objects.create(student=outsider, class_name=outsider_class, session='2025/2026')
        self.login('teach')
        self.assertEqual(self.client.get(reverse('student_profile', args=[self.student.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse('student_profile', args=[outsider.pk])).status_code, 404)

    def test_coordinator_sees_only_their_sections(self):
        make_leader('coord', 'coordinator', sections=['upper_primary'])
        self.login('coord')
        self.assertEqual(self.client.get(reverse('student_profile', args=[self.student.pk])).status_code, 404)

    def test_archived_records_hidden_from_family_and_teachers(self):
        academics.archive_instead_of_delete(self.student, self.admin)
        self.login('parent')
        self.assertEqual(self.client.get(reverse('student_profile', args=[self.student.pk])).status_code, 404)
        self.login('teach')
        self.assertEqual(self.client.get(reverse('student_profile', args=[self.student.pk])).status_code, 404)
        self.login('admin')
        self.assertEqual(self.client.get(reverse('student_profile', args=[self.student.pk])).status_code, 200)

    def test_transcript_export(self):
        self.login('admin')
        r = self.client.get(reverse('student_transcript', args=[self.student.pk]))
        self.assertEqual(r['Content-Type'], 'text/csv')
        self.assertIn(b'Basic 6', r.content)
        self.login('teach')
        self.assertEqual(self.client.get(reverse('student_transcript', args=[self.student.pk])).status_code, 403)

    def test_attendance_grouped_by_term_dates(self):
        y = AcademicSession.objects.get(name='2025/2026')
        AcademicTerm.objects.create(session=y, term='term1', start_date=datetime.date(2025, 9, 1),
                                    end_date=datetime.date(2025, 12, 15))
        DailyAttendance.objects.create(student=self.student, class_name=self.klass, date=datetime.date(2025, 10, 1),
                                       status='present')
        DailyAttendance.objects.create(student=self.student, class_name=self.klass, date=datetime.date(2025, 10, 2),
                                       status='absent')
        rows = academics.history(self.student)['attendance']
        self.assertEqual(rows[0]['label'], '2025/2026 · Term 1')
        self.assertEqual(rows[0]['pct'], 50)


class HistoryAcrossSchoolsTests(TwoSchoolsBase):
    def test_other_schools_students_are_not_found(self):
        self.login('admin')
        self.assertEqual(self.client.get(reverse('student_profile', args=[self.b_student.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('student_transcript', args=[self.b_student.pk])).status_code, 404)


# ── Migration backfill ────────────────────────────────────
class BackfillTests(SchoolTestCase):
    def test_session_filled_only_when_certain(self):
        import importlib
        backfill = importlib.import_module('core.migrations.0013_backfill_academic_history')
        g1 = Grade.objects.create(student=self.student, subject=self.subject, term='term2', score=50)
        Grade.objects.filter(pk=g1.pk).update(session='', class_name=None)
        Enrollment.objects.create(student=self.other, class_name=self.klass, session='2024/2025')
        g2 = Grade.objects.create(student=self.other, subject=self.subject, term='term2', score=50)
        Grade.objects.filter(pk=g2.pk).update(session='')
        Class.objects.filter(pk=self.klass.pk).update(section='')
        backfill.forwards(django_apps, None)
        g1.refresh_from_db(); g2.refresh_from_db(); self.klass.refresh_from_db()
        self.assertEqual((g1.session, g1.class_name), ('2025/2026', self.klass))
        self.assertEqual(g2.session, '')                       # two years in that class: not guessed
        self.assertEqual(self.klass.section, 'jhs')


class PageSmokeTests(SchoolTestCase):
    def test_every_new_page_opens(self):
        Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=70)
        make_leader('head', 'head', 'Headmistress')
        self.login('admin')
        for url in (reverse('student_directory'), reverse('student_profile', args=[self.student.pk]),
                    reverse('student_lifecycle', args=[self.student.pk]),
                    reverse('term_report_edit', args=[self.student.pk]), reverse('award_add', args=[self.student.pk]),
                    reverse('promotion_list'), reverse('staff_permissions'),
                    reverse('user_permissions', args=[self.teacher.user.pk]),
                    reverse('record_list', args=['leaders']), reverse('record_create', args=['leaders']),
                    reverse('record_list', args=['terms']), reverse('record_create', args=['terms']),
                    reverse('record_create', args=['classes']), reverse('record_list', args=['classes']),
                    reverse('record_list', args=['students']) + '?status=all',
                    reverse('record_delete', args=['students', self.student.pk])):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.login('head')
        for url in (reverse('leadership_dashboard'), reverse('student_directory'),
                    reverse('student_profile', args=[self.student.pk])):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.login('parent')
        self.assertEqual(self.client.get(reverse('my_history')).status_code, 200)

    def test_lifecycle_page_changes_status(self):
        self.login('admin')
        r = self.client.post(reverse('student_lifecycle', args=[self.student.pk]),
                             {'action': 'withdraw', 'reason': 'Family moved'})
        self.assertRedirects(r, reverse('student_profile', args=[self.student.pk]), fetch_redirect_response=False)
        self.student.refresh_from_db()
        self.assertEqual(self.student.status, Student.WITHDRAWN)

    def test_admin_can_add_a_headmistress(self):
        self.login('admin')
        r = self.client.post(reverse('record_create', args=['leaders']), {
            'first_name': 'Abena', 'last_name': 'Boateng', 'position': 'head', 'title': 'Headmistress',
            'password': 'a-strong-pass-123', 'username': 'abena'})
        self.assertEqual(r.status_code, 302, r.content[:2000])
        u = User.objects.get(username='abena')
        self.assertEqual((u.role, u.role_label), ('head', 'Headmistress'))
        self.assertTrue(u.leader.employee_id)
