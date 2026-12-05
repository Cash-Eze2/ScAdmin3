"""
Fills the database with demo data so you can click around.
Usage:  python manage.py seed
Every demo account's password is: demo12345
"""
import datetime
import random
from django.core.management.base import BaseCommand
from django.utils import timezone
from core.models import (User, Teacher, Student, Class, Subject, Enrollment, Attendance,
                         Grade, FeeStructure, FeePayment, Timetable, AcademicSession)

PASSWORD = 'demo12345'
FIRST = ['Chidi', 'Ngozi', 'Emeka', 'Aisha', 'Tunde', 'Fatima', 'Ifeanyi', 'Zainab', 'Segun', 'Amaka',
         'Bola', 'Kelechi', 'Yemi', 'Halima', 'Obinna', 'Funke']
LAST = ['Okafor', 'Adeyemi', 'Bello', 'Eze', 'Ibrahim', 'Okeke', 'Balogun', 'Nwosu']


class Command(BaseCommand):
    help = 'Create demo users, classes, subjects, attendance, grades and fees.'

    def make_user(self, username, role, first, last):
        user, created = User.objects.get_or_create(
            username=username, defaults={'role': role, 'first_name': first, 'last_name': last})
        if created:
            user.set_password(PASSWORD)
            user.save()
        return user

    def handle(self, *args, **options):
        session, _ = AcademicSession.objects.get_or_create(
            name='2025/2026', defaults={'is_current': True, 'current_term': 'term1'})

        admin = self.make_user('demo_admin', 'admin', 'School', 'Admin')
        admin.is_staff = True
        admin.save()

        teachers = []
        for i, (first, last) in enumerate([('Ada', 'Obi'), ('Musa', 'Garba'), ('Grace', 'Udo')], 1):
            u = self.make_user(f'teacher{i}', 'teacher', first, last)
            teachers.append(Teacher.objects.get_or_create(user=u, defaults={'employee_id': f'T{i:03}'})[0])

        classes = []
        for i, name in enumerate(['JSS1A', 'JSS2A'], 0):
            c, _ = Class.objects.get_or_create(name=name, defaults={'grade_level': i + 1, 'class_teacher': teachers[i]})
            classes.append(c)
            FeeStructure.objects.get_or_create(class_name=c, term='term1', defaults={'amount': 45000 + i * 5000})

        subjects = []
        for c in classes:
            for j, (name, code) in enumerate([('Mathematics', 'MTH'), ('English', 'ENG'), ('Basic Science', 'BSC')]):
                s, _ = Subject.objects.get_or_create(code=f'{code}{c.grade_level}',
                    defaults={'name': name, 'class_name': c, 'teacher': teachers[j]})
                subjects.append(s)
                for d, day in enumerate(['monday', 'wednesday', 'friday']):
                    start = datetime.time(8 + j + (c.grade_level - 1) * 3 % 6, 0)
                    end = datetime.time(start.hour, 45)
                    Timetable.objects.get_or_create(class_name=c, day=day, start_time=start,
                                                    defaults={'subject': s, 'end_time': end})

        today = timezone.localdate()
        for n in range(16):
            first, last = FIRST[n], random.choice(LAST)
            u = self.make_user(f'student{n + 1}', 'student', first, last)
            st, _ = Student.objects.get_or_create(user=u, defaults={
                'admission_number': f'ADM{n + 1:04}', 'guardian_name': f'Mr/Mrs {last}',
                'guardian_phone': f'080{random.randint(10000000, 99999999)}'})
            c = classes[n % 2]
            Enrollment.objects.get_or_create(student=st, class_name=c, session=session.name)
            for s in [s for s in subjects if s.class_name == c]:
                Grade.objects.get_or_create(student=st, subject=s, term='term1',
                                            defaults={'score': random.randint(40, 98)})
                for back in range(5):
                    Attendance.objects.get_or_create(student=st, subject=s, date=today - datetime.timedelta(days=back),
                        defaults={'status': random.choices(['present', 'absent', 'late'], [8, 1, 1])[0]})
            fee = FeeStructure.objects.get(class_name=c, term='term1')
            if not FeePayment.objects.filter(student=st).exists() and n % 3:
                FeePayment.objects.create(student=st, fee_structure=fee,
                                          amount_paid=fee.amount if n % 2 else fee.amount / 2)

        self.stdout.write(self.style.SUCCESS(
            f'Demo data ready. Log in as demo_admin, teacher1 or student1 (password: {PASSWORD}).'))
