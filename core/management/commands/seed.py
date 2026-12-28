"""
Fills the database with demo data so you can click around.
Usage:  python manage.py seed
Every demo account's password is: demo12345

It makes two demo schools with the same usernames, to show that schools never see each other:
    Accra Hills Academy   http://accrahills.localhost:8000   (Premium, paid)
    Kumasi Ridge School   http://kumasiridge.localhost:8000  (Basic, on trial)
and a platform owner, "owner", who signs in at http://localhost:8000/platform/sign-in/

School leadership demo accounts (sign in under "School leadership"):
    proprietor     School owner / Proprietor
    headmistress   Headteacher, titled Headmistress
    coordinator    Academic coordinator for JHS

Demo staff get a verified Ghana Card record (no photos) so they can sign in straight away.
Real staff verify their own card the first time they sign in.
"""
import datetime
import random

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import Plan, School
from core.tenancy import use_school

from core.models import (
    User, Teacher, Student, Parent, Accountant, Class, Subject, Enrollment, Attendance, DailyAttendance, Grade,
    FeeStructure, FeePayment, Timetable, AcademicSession, IdentityVerification, Announcement,
    Assignment, Submission, Message, SchoolSettings, Leader, StaffResponsibility,
)

PASSWORD = 'demo12345'
FIRST = ['Kwame', 'Ama', 'Kofi', 'Akosua', 'Yaw', 'Abena', 'Kwesi', 'Efua', 'Kojo', 'Adwoa',
         'Fiifi', 'Esi', 'Nana', 'Afia', 'Kwabena', 'Akua']
LAST = ['Mensah', 'Owusu', 'Boateng', 'Asante', 'Osei', 'Appiah', 'Darko', 'Agyeman']


class Command(BaseCommand):
    help = 'Create demo users, classes, subjects, attendance, grades, fees, homework and messages.'

    def make_user(self, username, role, first, last, **extra):
        user, created = User.objects.get_or_create(
            username=username, defaults={'role': role, 'first_name': first, 'last_name': last,
                                         'email': f'{username}@demo.scadmin', **extra})
        if created:
            user.set_password(PASSWORD)
            user.save()
        return user

    def verify(self, user, n):
        IdentityVerification.objects.get_or_create(user=user, defaults={
            'card_number': f'GHA-{700000000 + n:09}-{n % 10}', 'consent_at': timezone.now(),
            'status': IdentityVerification.VERIFIED, 'provider': 'demo',
            'provider_note': 'Demo account, verified by the seed command.',
        })

    DEMO_SCHOOLS = (
        ('accrahills', 'Accra Hills Academy', 'Greater Accra', 'premium', School.ACTIVE),
        ('kumasiridge', 'Kumasi Ridge School', 'Ashanti', 'basic', School.TRIAL),
    )

    def handle(self, *args, **options):
        owner = User.objects.filter(username='owner', school__isnull=True).first()
        if not owner:
            owner = User(username='owner', role='platform', first_name='Platform', last_name='Owner',
                         email='owner@demo.scadmin', is_staff=True)
            owner.set_password(PASSWORD)
            owner.save()
        for slug, name, region, plan_code, status in self.DEMO_SCHOOLS:
            school = School.objects.filter(slug=slug).first()
            if not school:
                school = School.objects.create(
                    name=name, slug=slug, region=region, plan=Plan.objects.get(code=plan_code), status=status,
                    levels=['creche', 'nursery', 'kg', 'primary', 'jhs'],
                    trial_ends=timezone.localdate() + datetime.timedelta(days=12) if status == School.TRIAL else None)
            with use_school(school):
                self.fill(school)
            self.stdout.write(f'  {name}: http://{slug}.{settings.PLATFORM_DOMAIN}:8000/')
        self.stdout.write(f'  Platform console: http://{settings.PLATFORM_DOMAIN}:8000/platform/sign-in/  (owner / {PASSWORD})')

    def fill(self, tenant):
        random.seed(7)
        school = SchoolSettings.load()
        if school.school_name != tenant.name:
            school.school_name = tenant.name
            school.save()
        session, _ = AcademicSession.objects.get_or_create(
            name='2025/2026', defaults={'is_current': True, 'current_term': 'term1'})

        admin = self.make_user('demo_admin', 'admin', 'Esi', 'Agyeman', is_staff=True)
        self.verify(admin, 1)

        # School leadership: sign in under "School leadership"
        for n, (username, position, first, last, title, sections) in enumerate([
                ('proprietor', 'owner', 'Kwaku', 'Asante', 'Proprietor', []),
                ('headmistress', 'head', 'Abena', 'Boateng', 'Headmistress', []),
                ('coordinator', 'coordinator', 'Kwesi', 'Appiah', 'JHS Coordinator', ['jhs'])], 5):
            u = self.make_user(username, position, first, last)
            Leader.objects.get_or_create(user=u, defaults={'position': position, 'title': title, 'sections': sections})
            self.verify(u, n)

        acc = self.make_user('bursar', 'accountant', 'Yaa', 'Frimpong')
        Accountant.objects.get_or_create(user=acc, defaults={'employee_id': 'ACC001'})
        self.verify(acc, 2)

        teachers = []
        for i, (first, last) in enumerate([('Kofi', 'Mensah'), ('Akua', 'Darko'), ('Yaw', 'Ofori')], 1):
            u = self.make_user(f'teacher{i}', 'teacher', first, last)
            teachers.append(Teacher.objects.get_or_create(user=u, defaults={'employee_id': f'T{i:03}'})[0])
            self.verify(u, 10 + i)

        classes = []
        for i, name in enumerate(['JHS 1A', 'JHS 2A']):
            c, _ = Class.objects.get_or_create(name=name, defaults={'grade_level': i + 1, 'class_teacher': teachers[i],
                                                                    'level': 'jhs'})
            if c.level != 'jhs':
                Class.objects.filter(pk=c.pk).update(level='jhs')
                c.level = 'jhs'
            classes.append(c)
            for t, amount in (('term1', 1800 + i * 200), ('term2', 1500 + i * 200)):
                FeeStructure.objects.get_or_create(class_name=c, term=t, defaults={'amount': amount, 'description': 'Tuition and levies'})

        subjects = []
        days = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday']
        for c in classes:
            for j, (name, code) in enumerate([('Mathematics', 'MTH'), ('English Language', 'ENG'), ('Integrated Science', 'SCI')]):
                s, _ = Subject.objects.get_or_create(code=f'{code}{c.grade_level}',
                                                     defaults={'name': name, 'class_name': c, 'teacher': teachers[j]})
                subjects.append(s)
                for day in days:
                    start = datetime.time(8 + j * 2 + (c.grade_level - 1), 0)
                    Timetable.objects.get_or_create(class_name=c, day=day, start_time=start,
                                                    defaults={'subject': s, 'end_time': datetime.time(start.hour, 50)})

        today = timezone.localdate()
        students = []
        for n in range(16):
            first, last = FIRST[n], random.choice(LAST)
            u = self.make_user(f'student{n + 1}', 'student', first, last)
            st, _ = Student.objects.get_or_create(user=u, defaults={
                'admission_number': f'ADM{n + 1:04}', 'guardian_name': f'Mr/Mrs {last}',
                'guardian_phone': f'024{random.randint(1000000, 9999999)}'})
            students.append(st)
            c = classes[n % 2]
            Enrollment.objects.get_or_create(student=st, class_name=c, session=session.name)
            for s in [s for s in subjects if s.class_name == c]:
                Grade.objects.get_or_create(student=st, subject=s, term='term1',
                                            defaults={'score': random.randint(38, 98)})
                for back in range(1, 10):
                    day = today - datetime.timedelta(days=back)
                    if day.weekday() < 5:
                        Attendance.objects.get_or_create(student=st, subject=s, date=day, defaults={
                            'status': random.choices(['present', 'absent', 'late'], [8, 1, 1])[0]})
            fee = FeeStructure.objects.get(class_name=c, term='term1')
            if not FeePayment.objects.filter(student=st).exists() and n % 3:
                FeePayment.objects.create(student=st, fee_structure=fee, recorded_by=acc,
                                          method=random.choice(['cash', 'momo', 'bank']),
                                          amount_paid=fee.amount if n % 2 else fee.amount / 2)

        # Demo term 1 results are published so students and parents see them straight away.
        # Real results start as drafts and go through approval (see core/results.py).
        from core.models import ResultSheet
        for s in subjects:
            for year in set(Grade.objects.filter(subject=s, term='term1').values_list('session', flat=True)):
                ResultSheet.objects.get_or_create(subject=s, session=year, term='term1',
                                                  defaults={'status': ResultSheet.PUBLISHED, 'was_submitted': True})
        # Lower school: one register a day, no lesson attendance
        lower = []
        for k, (name, level, year, first, last) in enumerate([
                ('Creche', 'creche', 1, 'Afua', 'Sarpong'), ('KG 2B', 'kg', 2, 'Mabel', 'Tetteh'),
                ('Basic 4A', 'primary', 4, 'Joseph', 'Quaye')], 4):
            u = self.make_user(f'teacher{k}', 'teacher', first, last)
            t = Teacher.objects.get_or_create(user=u, defaults={'employee_id': f'T{k:03}'})[0]
            self.verify(u, 10 + k)
            c, _ = Class.objects.get_or_create(name=name, defaults={'grade_level': year, 'level': level, 'class_teacher': t})
            lower.append(c)
            FeeStructure.objects.get_or_create(class_name=c, term='term1', defaults={'amount': 900 + k * 100,
                                                                                    'description': 'Tuition and feeding'})
            for n in range(6):
                pf, pl = random.choice(FIRST), random.choice(LAST)
                pu = self.make_user(f'pupil{k}{n + 1}', 'student', pf, pl)
                pupil, _ = Student.objects.get_or_create(user=pu, defaults={'admission_number': f'ADM{k}{n + 1:03}'})
                Enrollment.objects.get_or_create(student=pupil, class_name=c, session=session.name)

        # Morning register history for every class (last 9 days)
        for c in classes + lower:
            for e in Enrollment.objects.filter(class_name=c, session=session.name).select_related('student'):
                for back in range(1, 10):
                    day = today - datetime.timedelta(days=back)
                    if day.weekday() < 5:
                        taker = c.class_teacher.user if c.class_teacher else admin
                        taken_at = timezone.make_aware(datetime.datetime.combine(day, datetime.time(7, 45)))
                        DailyAttendance.objects.get_or_create(student=e.student, date=day, defaults={
                            'class_name': c, 'marked_by': taker, 'recorded_by': taker, 'recorded_at': taken_at,
                            'status': random.choices(['present', 'absent', 'late', 'excused'], [16, 1, 2, 1])[0]})

        # Two parent accounts: one verified, one not (Ghana Card is optional for parents)
        p1 = self.make_user('parent1', 'parent', 'Adjoa', students[0].user.last_name, phone_number='0244000001')
        parent1, _ = Parent.objects.get_or_create(user=p1, defaults={'relationship': 'Mother'})
        parent1.children.add(students[0], students[2])
        self.verify(p1, 51)
        p2 = self.make_user('parent2', 'parent', 'Kweku', students[1].user.last_name, phone_number='0244000002')
        parent2, _ = Parent.objects.get_or_create(user=p2, defaults={'relationship': 'Father'})
        parent2.children.add(students[1])

        if not Announcement.objects.exists():
            Announcement.objects.create(title='PTA meeting on Saturday', audience='parents', pinned=True, author=admin,
                                        body='Parents are invited to the PTA meeting this Saturday at 9:00 in the main hall.')
            Announcement.objects.create(title='Mid-term exams start next week', audience='all', author=admin,
                                        body='Exams run Monday to Thursday. Timetables are on the notice board.')
            Announcement.objects.create(title='Staff briefing', audience='staff', author=admin,
                                        body='Short staff briefing on Friday at 14:00 in the staff room.')

        if not Assignment.objects.exists():
            for s in subjects[:2] + subjects[3:5]:
                a = Assignment.objects.create(subject=s, title=f'{s.name}: practice set', created_by=s.teacher.user,
                                              instructions='Answer all questions in your exercise book. Show your working.',
                                              due_date=today + datetime.timedelta(days=3), max_score=20)
                for st in [st for st in students if st.current_class == s.class_name][:3]:
                    Submission.objects.create(assignment=a, student=st, text='My answers are attached in class.')

        if not Message.objects.exists():
            Message.objects.create(sender=p1, recipient=teachers[0].user, subject=f'About {students[0].user.first_name}',
                                   body='Good afternoon. How is my child doing in Mathematics this term?')
            Message.objects.create(sender=admin, recipient=teachers[0].user, subject='Report cards',
                                   body='Please finish entering term 1 grades by Friday.')

        self.stdout.write(self.style.SUCCESS(
            f'Demo data ready. Sign in as demo_admin, proprietor, headmistress, coordinator (JHS), bursar, teacher1, teacher5 (KG 2B), parent1 or student1 (password: {PASSWORD}).'))
