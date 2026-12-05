import datetime
from django.test import TestCase
from django.urls import reverse
from .models import (User, Teacher, Student, Class, Subject, Enrollment, Attendance,
                     Grade, FeeStructure, FeePayment, AcademicSession)


class SchoolTestCase(TestCase):
    """Creates one admin, one teacher, one student, a class and a subject."""
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@a.com', 'pass12345')
        tu = User.objects.create_user('teach', password='pass12345', role='teacher')
        self.teacher = Teacher.objects.create(user=tu, employee_id='T1')
        su = User.objects.create_user('stud', password='pass12345', role='student')
        self.student = Student.objects.create(user=su, admission_number='A001')
        AcademicSession.objects.create(name='2025/2026', is_current=True)
        self.klass = Class.objects.create(name='JSS1A', grade_level=1, class_teacher=self.teacher)
        self.subject = Subject.objects.create(name='Maths', code='MTH1', class_name=self.klass, teacher=self.teacher)
        Enrollment.objects.create(student=self.student, class_name=self.klass, session='2025/2026')
        self.fee = FeeStructure.objects.create(class_name=self.klass, term='term1', amount=50000)

    def login(self, username):
        self.client.login(username=username, password='pass12345')


class RoleTests(SchoolTestCase):
    def test_new_users_default_to_student(self):
        self.assertEqual(User.objects.create_user('x', password='pass12345').role, 'student')

    def test_superuser_is_admin(self):
        self.assertEqual(self.admin.role, 'admin')

    def test_student_cannot_open_management_pages(self):
        self.login('stud')
        self.assertEqual(self.client.get('/manage/students/').status_code, 403)

    def test_logout_requires_post(self):
        self.login('stud')
        self.assertEqual(self.client.get(reverse('logout')).status_code, 405)
        self.assertEqual(self.client.post(reverse('logout')).status_code, 302)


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


class AttendanceTests(SchoolTestCase):
    def test_marking_twice_updates_instead_of_duplicating(self):
        self.login('teach')
        url = f'/subjects/{self.subject.pk}/attendance/'
        for status in ('late', 'present'):
            self.client.post(url, {'date': '2026-01-12', f'status_{self.student.pk}': status})
        self.assertEqual(Attendance.objects.count(), 1)
        self.assertEqual(Attendance.objects.get().status, 'present')


class FeeTests(SchoolTestCase):
    def test_receipt_number_is_generated(self):
        p = FeePayment.objects.create(student=self.student, fee_structure=self.fee, amount_paid=1000)
        self.assertTrue(p.receipt_number.startswith('RCP-'))

    def test_cannot_overpay(self):
        self.login('admin')
        r = self.client.post('/manage/payments/new/', {
            'student': self.student.pk, 'fee_structure': self.fee.pk, 'amount_paid': '60000'})
        self.assertContains(r, 'remaining balance')
        self.assertEqual(FeePayment.objects.count(), 0)
