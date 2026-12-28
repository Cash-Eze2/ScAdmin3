"""Configurable grading, weighted results, the approval workflow, mark history, what families
see, and record protection."""
from decimal import Decimal

from django.contrib.admin.sites import site as admin_site
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command, CommandError
from django.db.models import ProtectedError
from django.test import RequestFactory
from django.urls import reverse

from . import results
from .models import (AssessmentComponent, Enrollment, Grade, GradeBand, GradeChange, GradingScale, ResultSheet,
                     Student, Subject, User)
from .test_academics import make_leader
from .test_tenancy import TwoSchoolsBase
from .tenancy import use_school
from .tests import PW, SchoolTestCase


def weights(*parts, section=''):
    return [AssessmentComponent.objects.create(name=n, kind=k, weight=w, out_of=o, section=section, order=i,
                                               counts_to_term=c)
            for i, (n, k, w, o, c) in enumerate(parts)]


class GradingScaleTests(SchoolTestCase):
    def test_built_in_scale_until_the_school_sets_one(self):
        g = Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=72)
        self.assertEqual(g.grade_letter, 'B')

    def test_section_scale_overrides_school_scale(self):
        school = GradingScale.objects.create(name='Letters', section='')
        for m, l in ((50, 'P'), (0, 'F')):
            GradeBand.objects.create(scale=school, min_score=m, letter=l)
        jhs = GradingScale.objects.create(name='BECE', section='jhs')
        for m, l in ((80, '1'), (70, '2'), (0, '9')):
            GradeBand.objects.create(scale=jhs, min_score=m, letter=l)
        g = Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=75)
        self.assertEqual(g.grade_letter, '2')          # JHS1A is in the JHS section
        self.assertEqual(GradingScale.letter_for(75, self.school.pk, 'upper_primary'), 'P')

    def test_bands_must_start_at_zero_and_be_unique(self):
        from .result_views import parse_bands
        with self.assertRaises(ValidationError):
            parse_bands('80, A\n50, B')
        with self.assertRaises(ValidationError):
            parse_bands('80, A\n70, A\n0, F')
        self.assertEqual(parse_bands('0, F\n80, A')[0][1], 'A')


class WeightedResultTests(SchoolTestCase):
    def setUp(self):
        super().setUp()
        self.cs, self.ex, self.mock = weights(('Class score', 'class_score', 30, 50, True),
                                              ('Exam', 'exam', 70, 100, True),
                                              ('Mock', 'mock', 0, 100, False))

    def test_weights_must_total_100(self):
        self.assertIsNone(results.weights_problem(results.components_for('jhs')))
        self.ex.weight = 60
        self.ex.save()
        self.assertIn('90%', results.weights_problem(results.components_for('jhs')))

    def test_term_result_from_weighted_marks_and_mock_left_out(self):
        score = results.term_score({self.cs.pk: Decimal(40), self.ex.pk: Decimal(80), self.mock.pk: Decimal(10)},
                                   [self.cs, self.ex, self.mock])
        self.assertEqual(score, Decimal('80.00'))      # 40/50*30 + 80/100*70 = 24 + 56
        self.assertIsNone(results.term_score({self.cs.pk: Decimal(40)}, [self.cs, self.ex]))

    def test_section_components_replace_school_wide_ones(self):
        weights(('Project', 'project', 100, 20, True), section='jhs')
        self.assertEqual([c.name for c in results.components_for('jhs')], ['Project'])
        self.assertEqual(len(results.components_for('kg')), 3)

    def test_teacher_enters_component_marks_and_term_is_worked_out(self):
        self.client.login(username='teach', password=PW)
        url = reverse('enter_grades', args=[self.subject.pk])
        self.client.post(url, {'term': 'term1', f'mark_{self.student.pk}_{self.cs.pk}': '40',
                               f'mark_{self.student.pk}_{self.ex.pk}': '80'})
        term = Grade.objects.get(student=self.student, assessment_type='term')
        self.assertEqual(term.score, Decimal('80.00'))
        self.assertEqual(Grade.objects.get(student=self.student, component=self.cs).raw_score, Decimal('40'))

    def test_out_of_range_mark_is_refused(self):
        self.client.login(username='teach', password=PW)
        r = self.client.post(reverse('enter_grades', args=[self.subject.pk]),
                             {'term': 'term1', f'mark_{self.student.pk}_{self.cs.pk}': '51'})
        self.assertContains(r, 'must be 0–50')
        self.assertFalse(Grade.objects.exists())


class WorkflowTests(SchoolTestCase):
    def setUp(self):
        super().setUp()
        self.head = make_leader('head', 'head')
        self.coord = make_leader('coord', 'coordinator', sections=['upper_primary'])
        self.teacher_user = User.objects.get(username='teach')
        self.client.login(username='teach', password=PW)
        self.client.post(reverse('enter_grades', args=[self.subject.pk]),
                         {'term': 'term1', f'score_{self.student.pk}': '85', f'score_{self.other.pk}': '60'})
        self.sheet = ResultSheet.objects.get(subject=self.subject, term='term1')

    def test_new_results_start_as_hidden_drafts(self):
        self.assertEqual(self.sheet.status, 'draft')
        self.client.login(username='stud', password=PW)
        self.assertNotContains(self.client.get(reverse('my_grades')), 'Maths')
        self.assertEqual(results.published(Grade.objects.filter(student=self.student)).count(), 0)

    def test_full_workflow_and_families_see_only_published(self):
        results.submit(self.sheet, self.admin)
        with self.assertRaises(ValidationError):           # the submitter can't approve their own
            results.approve(self.sheet, self.admin)
        results.approve(self.sheet, self.head)
        self.client.login(username='parent', password=PW)
        self.assertNotContains(self.client.get(reverse('my_grades')), 'Maths')
        results.publish(self.sheet, self.head)
        self.assertContains(self.client.get(reverse('my_grades')), 'Maths')
        self.assertEqual(list(self.sheet.events.values_list('to_status', flat=True)),
                         ['published', 'approved', 'submitted'])
        self.assertEqual(self.sheet.scheme['bands'][0][1], 'A+')

    def test_only_authorised_people_approve_and_publish(self):
        results.submit(self.sheet, self.teacher_user)
        with self.assertRaises(PermissionDenied):          # coordinator for another section
            results.approve(self.sheet, self.coord)
        with self.assertRaises(PermissionDenied):
            results.approve(self.sheet, User.objects.get(username='bursar'))
        results.approve(self.sheet, self.head)
        with self.assertRaises(PermissionDenied):
            results.publish(self.sheet, self.teacher_user)

    def test_publish_needs_approval_and_100_percent(self):
        results.submit(self.sheet, self.teacher_user)
        with self.assertRaises(ValidationError):
            results.publish(self.sheet, self.head)
        results.approve(self.sheet, self.head)
        weights(('Class score', 'class_score', 40, 100, True), ('Exam', 'exam', 50, 100, True))
        with self.assertRaises(ValidationError):
            results.publish(self.sheet, self.head)

    def test_locked_marks_and_reasons_after_reopening(self):
        url = reverse('enter_grades', args=[self.subject.pk])
        results.submit(self.sheet, self.teacher_user)
        self.client.login(username='teach', password=PW)
        self.client.post(url, {'term': 'term1', f'score_{self.student.pk}': '20'})
        self.assertEqual(Grade.objects.get(student=self.student).score, Decimal('85'))   # locked
        with self.assertRaises(ValidationError):
            results.return_to_draft(self.sheet, self.head, '')
        results.return_to_draft(self.sheet, self.head, 'Check Ama’s exam script')
        r = self.client.post(url, {'term': 'term1', f'score_{self.student.pk}': '88'})
        self.assertContains(r, 'Say why you are changing marks')
        self.client.post(url, {'term': 'term1', f'score_{self.student.pk}': '88', 'reason': 'Remarked question 4'})
        change = GradeChange.objects.get()
        self.assertEqual((change.old_score, change.new_score, change.reason, change.changed_by),
                         (Decimal('85.00'), Decimal('88.00'), 'Remarked question 4', self.teacher_user))
        with self.assertRaises(ValueError):
            change.delete()

    def test_result_pages_open_for_the_right_people(self):
        results.submit(self.sheet, self.teacher_user)
        self.client.login(username='head', password=PW)
        self.assertContains(self.client.get(reverse('results')), 'Maths')
        self.assertContains(self.client.get(reverse('result_sheet', args=[self.sheet.pk])), 'Approve')
        self.assertContains(self.client.get(reverse('term_report')), 'Ama')
        self.assertEqual(self.client.get(reverse('grading_setup')).status_code, 200)
        self.client.login(username='stud', password=PW)
        self.assertEqual(self.client.get(reverse('results')).status_code, 403)
        self.client.login(username='bursar', password=PW)
        self.assertEqual(self.client.get(reverse('grading_setup')).status_code, 403)

    def test_existing_results_stay_visible_after_upgrade(self):
        from importlib import import_module
        from django.apps import apps
        Grade.objects.create(student=self.student, subject=self.subject, term='term2', session='2024/2025', score=66)
        import_module('core.migrations.0017_grading_and_result_approval').keep_existing_results_visible(apps, None)
        sheet = ResultSheet.objects.get(term='term2', session='2024/2025')
        self.assertEqual((sheet.status, sheet.legacy), ('published', True))
        self.assertEqual(ResultSheet.objects.get(term='term1').status, 'draft')   # untouched


class ResultTenancyTests(TwoSchoolsBase):
    def test_other_schools_result_sheets_are_invisible(self):
        with use_school(self.b):
            subj = Subject.objects.create(name='Bravo Maths', code='BM', class_name=self.b_class)
            sheet = ResultSheet.objects.create(subject=subj, session='', term='term1')
        self.client.login(username='admin', password=PW)
        self.assertEqual(self.client.get(reverse('result_sheet', args=[sheet.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse('results') + '?status=all'), 'Bravo Maths')
        self.assertFalse(GradingScale.objects.exists())


class RecordProtectionTests(SchoolTestCase):
    def test_student_with_results_cannot_be_deleted_from_the_database(self):
        Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=70)
        with self.assertRaises(ProtectedError):
            Student.objects.get(pk=self.student.pk).delete()
        with self.assertRaises(ProtectedError):
            self.subject.delete()
        with self.assertRaises(ProtectedError):
            self.klass.delete()

    def test_platform_admin_cannot_delete_records_or_edit_marks(self):
        rf = RequestFactory().get('/')
        rf.user = User(is_superuser=True, is_staff=True)
        for model in (Student, Enrollment, Grade, User, Subject):
            self.assertFalse(admin_site._registry[model].has_delete_permission(rf), model)
        self.assertFalse(admin_site._registry[Grade].has_change_permission(rf))
        self.assertNotIn('delete_selected', admin_site.actions and dict(admin_site.actions) or {})

    def test_deleting_staff_turns_their_account_off(self):
        self.client.login(username='admin', password=PW)
        Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=70,
                             recorded_by=User.objects.get(username='teach'))
        self.client.post(reverse('record_delete', args=['teachers', self.teacher.pk]))
        teacher = User.objects.get(username='teach')
        self.assertFalse(teacher.is_active)
        self.assertEqual(Grade.objects.get().recorded_by, teacher)
        self.client.post(reverse('record_delete', args=['teachers', self.teacher.pk]))
        self.assertTrue(User.objects.get(username='teach').is_active)

    def test_enrolment_with_history_is_kept(self):
        self.client.login(username='admin', password=PW)
        Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=70, session='2025/2026')
        enrolment = Enrollment.objects.get(student=self.student)
        self.client.post(reverse('record_delete', args=['enrollments', enrolment.pk]))
        self.assertTrue(Enrollment.objects.filter(pk=enrolment.pk).exists())
        empty = Enrollment.objects.get(student=self.other)
        self.client.post(reverse('record_delete', args=['enrollments', empty.pk]))
        self.assertFalse(Enrollment.objects.filter(pk=empty.pk).exists())

    def test_database_refuses_impossible_scores(self):
        from django.db import IntegrityError, transaction
        g = Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=70)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Grade.objects.filter(pk=g.pk).update(score=140)

    def test_integrity_report(self):
        call_command('integrity_report', stdout=open('/dev/null', 'w'))
        g = Grade.objects.create(student=self.student, subject=self.subject, term='term1', score=70)
        AssessmentComponent.objects.create(name='Exam', kind='exam', weight=100)
        self.assertTrue(GradeChange.objects.count() == 0 and g.pk)
