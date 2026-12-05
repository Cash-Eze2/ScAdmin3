import csv
from functools import wraps

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import authenticate, login, logout
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Avg, Q, Sum
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import (
    Student, Teacher, Class, Subject, Enrollment, Attendance, Grade,
    FeePayment, FeeStructure, Timetable, AcademicSession,
)
from .forms import (
    StudentForm, TeacherForm, ClassForm, SubjectForm, EnrollmentForm,
    FeeStructureForm, FeePaymentForm, TimetableForm, AcademicSessionForm, ProfileForm,
)


# ── Helpers ───────────────────────────────────────────────
def role_required(*roles):
    """Like @login_required, but also checks the user's role."""
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapper(request, *args, **kwargs):
            if request.user.role not in roles:
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


def current_session_name():
    session = AcademicSession.current()
    return session.name if session else None


def latest_enrollment(student):
    """The student's enrollment for the current session, else their most recent one."""
    qs = student.enrollment_set.select_related('class_name')
    session = current_session_name()
    return (qs.filter(session=session).first() if session else None) or qs.order_by('-session').first()


def class_students(class_obj):
    """Students enrolled in a class for the current session."""
    qs = Student.objects.filter(enrollment__class_name=class_obj).select_related('user')
    session = current_session_name()
    if session:
        qs = qs.filter(enrollment__session=session)
    return qs.distinct().order_by('user__last_name', 'user__first_name')


def fee_summary(student):
    """Returns (total owed, total paid, balance) for the student's current class."""
    enrollment = latest_enrollment(student)
    if not enrollment:
        return 0, 0, 0
    total = FeeStructure.objects.filter(class_name=enrollment.class_name).aggregate(t=Sum('amount'))['t'] or 0
    paid = FeePayment.objects.filter(
        student=student, fee_structure__class_name=enrollment.class_name
    ).aggregate(t=Sum('amount_paid'))['t'] or 0
    return total, paid, total - paid


def attendance_pct(student):
    records = Attendance.objects.filter(student=student)
    total = records.count()
    return round(records.filter(status='present').count() / total * 100) if total else None


# ── Login ─────────────────────────────────────────────────
def user_login(request):
    if request.user.is_authenticated:
        return redirect_by_role(request.user)

    if request.method == 'POST':
        username = request.POST.get('username')
        password = request.POST.get('password')
        user = authenticate(request, username=username, password=password)

        if user is not None:
            login(request, user)
            return redirect_by_role(user)
        else:
            messages.error(request, 'Invalid username or password.')

    return render(request, 'login.html')


# ── Logout ────────────────────────────────────────────────
@require_POST
def user_logout(request):
    logout(request)
    return redirect('login')


# ── Role redirect helper ──────────────────────────────────
def redirect_by_role(user):
    if user.role == 'admin':
        return redirect('admin_dashboard')
    elif user.role == 'teacher':
        return redirect('teacher_dashboard')
    elif user.role == 'student':
        return redirect('student_dashboard')
    else:
        return redirect('login')


# ── Admin Dashboard ───────────────────────────────────────
@login_required
def admin_dashboard(request):
    if request.user.role != 'admin':
        return redirect('login')

    today = timezone.now().date()

    # Count totals
    total_students = Student.objects.count()
    total_teachers = Teacher.objects.count()
    total_classes  = Class.objects.count()

    # Fee stats (each fee is owed once per student enrolled in that class)
    session  = current_session_name()
    enrolled = Enrollment.objects.filter(session=session) if session else Enrollment.objects.all()
    total_fees_expected = sum(
        fs.amount * enrolled.filter(class_name=fs.class_name).count()
        for fs in FeeStructure.objects.all()
    )
    total_fees_collected   = FeePayment.objects.aggregate(t=Sum('amount_paid'))['t'] or 0
    total_fees_outstanding = total_fees_expected - total_fees_collected
    pending_fees = sum(1 for s in Student.objects.all() if fee_summary(s)[2] > 0)

    # Attendance today
    today_attendance = Attendance.objects.filter(date=today)
    present_count = today_attendance.filter(status='present').count()
    absent_count  = today_attendance.filter(status='absent').count()
    late_count    = today_attendance.filter(status='late').count()
    total_today   = today_attendance.count()

    # Percentages (avoid dividing by zero)
    present_pct = round((present_count / total_today) * 100) if total_today else 0
    absent_pct  = round((absent_count  / total_today) * 100) if total_today else 0
    late_pct    = round((late_count    / total_today) * 100) if total_today else 0

    # Recent students (last 5 added)
    recent_students = Student.objects.select_related('user').order_by('-id')[:5]

    context = {
        'total_students':        total_students,
        'total_teachers':        total_teachers,
        'total_classes':         total_classes,
        'pending_fees':          pending_fees,
        'total_fees_expected':   total_fees_expected,
        'total_fees_collected':  total_fees_collected,
        'total_fees_outstanding': total_fees_outstanding,
        'present_pct':           present_pct,
        'absent_pct':            absent_pct,
        'late_pct':              late_pct,
        'recent_students':       recent_students,
    }
    return render(request, 'admin_dashboard.html', context)


# ── Teacher Dashboard ─────────────────────────────────────
@login_required
def teacher_dashboard(request):
    if request.user.role != 'teacher':
        return redirect('login')

    today = timezone.now().date()

    # Get this teacher's profile
    try:
        teacher = Teacher.objects.get(user=request.user)
    except Teacher.DoesNotExist:
        teacher = None

    my_class    = Class.objects.filter(class_teacher=teacher).first() if teacher else None
    my_subjects = Subject.objects.filter(teacher=teacher).count() if teacher else 0

    # Students in teacher's class
    my_students_list = []
    my_students_count = 0
    if my_class:
        my_students_list  = list(class_students(my_class))
        my_students_count = len(my_students_list)

    # Today's attendance count for teacher's class (each student counted once)
    today_attendance = 0
    if my_class:
        today_attendance = Attendance.objects.filter(
            student__in=my_students_list,
            date=today,
            status='present'
        ).values('student').distinct().count()

    # Today's status per student, shown in the "My Students" table
    today_status = dict(Attendance.objects.filter(
        student__in=my_students_list, date=today
    ).values_list('student_id', 'status'))
    for s in my_students_list:
        s.today_status = today_status.get(s.pk)

    # Today's timetable for teacher
    day_name = today.strftime('%A').lower()   # e.g. 'monday'
    todays_timetable = Timetable.objects.filter(
        subject__teacher=teacher,
        day=day_name
    ).select_related('subject', 'class_name').order_by('start_time') if teacher else []

    context = {
        'teacher':           teacher,
        'my_class':          my_class,
        'my_subjects':       my_subjects,
        'my_students':       my_students_count,
        'my_students_list':  my_students_list,
        'today_attendance':  today_attendance,
        'todays_timetable':  todays_timetable,
        'pending_grades':    0,   # you can expand this later
    }
    return render(request, 'teacher_dashboard.html', context)


# ── Student Dashboard ─────────────────────────────────────
@login_required
def student_dashboard(request):
    if request.user.role != 'student':
        return redirect('login')

    today = timezone.now().date()

    # Get this student's profile
    try:
        student = Student.objects.get(user=request.user)
    except Student.DoesNotExist:
        student = None

    # Timetable for today
    todays_timetable = []
    total_subjects   = 0
    if student:
        enrollment = latest_enrollment(student)
        if enrollment:
            day_name = today.strftime('%A').lower()
            todays_timetable = Timetable.objects.filter(
                class_name=enrollment.class_name,
                day=day_name
            ).select_related('subject__teacher__user').order_by('start_time')
            total_subjects = Subject.objects.filter(
                class_name=enrollment.class_name
            ).count()

    # Attendance stats
    present_count = 0
    absent_count  = 0
    late_count    = 0
    attendance_pct = 0
    if student:
        present_count = Attendance.objects.filter(student=student, status='present').count()
        absent_count  = Attendance.objects.filter(student=student, status='absent').count()
        late_count    = Attendance.objects.filter(student=student, status='late').count()
        total_att     = present_count + absent_count + late_count
        attendance_pct = round((present_count / total_att) * 100) if total_att else 0

    # Grades
    recent_grades = []
    avg_grade     = '—'
    if student:
        recent_grades = Grade.objects.filter(
            student=student
        ).select_related('subject').order_by('-id')[:5]

        all_grades = Grade.objects.filter(student=student)
        if all_grades.exists():
            avg = sum(g.score for g in all_grades) / all_grades.count()
            avg_grade = round(avg, 1)

    # Fee status
    total_fee    = 0
    amount_paid  = 0
    fee_balance  = 0
    if student:
        total_fee, amount_paid, fee_balance = fee_summary(student)

    context = {
        'student_profile':   student,
        'todays_timetable':  todays_timetable,
        'total_subjects':    total_subjects,
        'present_count':     present_count,
        'absent_count':      absent_count,
        'late_count':        late_count,
        'attendance_pct':    attendance_pct,
        'recent_grades':     recent_grades,
        'avg_grade':         avg_grade,
        'total_fee':         total_fee,
        'amount_paid':       amount_paid,
        'fee_balance':       fee_balance,
    }
    return render(request, 'student_dashboard.html', context)


# ══════════════════════════════════════════════════════════
#   MANAGEMENT PAGES (admin): one set of views for every record type
# ══════════════════════════════════════════════════════════
def resolve(obj, path):
    """Follow 'user.get_full_name' style paths and return a display value."""
    for part in path.split('.'):
        if obj is None:
            return ''
        display = getattr(obj, f'get_{part}_display', None)
        obj = display() if display else getattr(obj, part, '')
        if callable(obj):
            obj = obj()
    return '' if obj is None else obj


RECORDS = {
    'students': {
        'model': Student, 'form': StudentForm, 'title': 'Students', 'singular': 'student',
        'columns': [('Name', 'user.get_full_name'), ('Username', 'user.username'),
                    ('Admission No.', 'admission_number'), ('Guardian', 'guardian_name'),
                    ('Guardian phone', 'guardian_phone')],
        'search': ['user__first_name', 'user__last_name', 'user__username', 'admission_number'],
        'order': ['user__last_name', 'user__first_name'], 'delete_user': True,
    },
    'teachers': {
        'model': Teacher, 'form': TeacherForm, 'title': 'Teachers', 'singular': 'teacher',
        'columns': [('Name', 'user.get_full_name'), ('Username', 'user.username'),
                    ('Employee ID', 'employee_id'), ('Qualification', 'qualification'),
                    ('Phone', 'user.phone_number')],
        'search': ['user__first_name', 'user__last_name', 'user__username', 'employee_id'],
        'order': ['user__last_name', 'user__first_name'], 'delete_user': True,
    },
    'classes': {
        'model': Class, 'form': ClassForm, 'title': 'Classes', 'singular': 'class',
        'columns': [('Name', 'name'), ('Grade level', 'grade_level'), ('Class teacher', 'class_teacher')],
        'search': ['name'], 'order': ['grade_level', 'name'],
    },
    'subjects': {
        'model': Subject, 'form': SubjectForm, 'title': 'Subjects', 'singular': 'subject',
        'columns': [('Name', 'name'), ('Code', 'code'), ('Class', 'class_name'), ('Teacher', 'teacher')],
        'search': ['name', 'code'], 'order': ['class_name__name', 'name'],
    },
    'enrollments': {
        'model': Enrollment, 'form': EnrollmentForm, 'title': 'Enrollments', 'singular': 'enrollment',
        'columns': [('Student', 'student.user.get_full_name'), ('Class', 'class_name'),
                    ('Session', 'session'), ('Date enrolled', 'date_enrolled')],
        'search': ['student__user__first_name', 'student__user__last_name', 'class_name__name', 'session'],
        'order': ['-session', 'class_name__name'],
    },
    'fee-structures': {
        'model': FeeStructure, 'form': FeeStructureForm, 'title': 'Fee Structures', 'singular': 'fee',
        'columns': [('Class', 'class_name'), ('Term', 'term'), ('Amount', 'amount'), ('Description', 'description')],
        'search': ['class_name__name'], 'order': ['class_name__name', 'term'],
    },
    'payments': {
        'model': FeePayment, 'form': FeePaymentForm, 'title': 'Fee Payments', 'singular': 'payment',
        'columns': [('Receipt', 'receipt_number'), ('Student', 'student.user.get_full_name'),
                    ('Fee', 'fee_structure'), ('Amount paid', 'amount_paid'), ('Date', 'date')],
        'search': ['receipt_number', 'student__user__first_name', 'student__user__last_name'],
        'order': ['-date', '-id'], 'receipt': True,
    },
    'timetable': {
        'model': Timetable, 'form': TimetableForm, 'title': 'Timetable', 'singular': 'lesson',
        'columns': [('Class', 'class_name'), ('Day', 'day'), ('Start', 'start_time'),
                    ('End', 'end_time'), ('Subject', 'subject')],
        'search': ['class_name__name', 'subject__name'], 'order': ['class_name__name', 'day', 'start_time'],
    },
    'sessions': {
        'model': AcademicSession, 'form': AcademicSessionForm, 'title': 'Academic Sessions',
        'singular': 'session',
        'columns': [('Session', 'name'), ('Current term', 'current_term'), ('Current?', 'is_current')],
        'search': ['name'], 'order': ['-name'],
    },
}


def get_record_config(kind):
    if kind not in RECORDS:
        from django.http import Http404
        raise Http404("Unknown record type")
    return RECORDS[kind]


@role_required('admin')
def record_list(request, kind):
    cfg = get_record_config(kind)
    qs = cfg['model'].objects.all().order_by(*cfg['order'])
    q = request.GET.get('q', '').strip()
    if q:
        condition = Q()
        for field in cfg['search']:
            condition |= Q(**{f'{field}__icontains': q})
        qs = qs.filter(condition)

    headers = [label for label, _ in cfg['columns']]

    # ?export=csv downloads the (filtered) list as a spreadsheet
    if request.GET.get('export') == 'csv':
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="{kind}.csv"'
        writer = csv.writer(response)
        writer.writerow(headers)
        for obj in qs:
            writer.writerow([resolve(obj, path) for _, path in cfg['columns']])
        return response

    page = Paginator(qs, 20).get_page(request.GET.get('page'))
    rows = [(obj, [resolve(obj, path) for _, path in cfg['columns']]) for obj in page]
    return render(request, 'record_list.html', {
        'cfg': cfg, 'kind': kind, 'headers': headers, 'rows': rows, 'page': page, 'q': q,
    })


@role_required('admin')
def record_form(request, kind, pk=None):
    cfg = get_record_config(kind)
    instance = get_object_or_404(cfg['model'], pk=pk) if pk else None
    form = cfg['form'](request.POST or None, request.FILES or None, instance=instance)
    if request.method == 'POST' and form.is_valid():
        obj = form.save()
        messages.success(request, f"{cfg['singular'].capitalize()} saved.")
        if cfg.get('receipt') and not pk:
            return redirect('receipt', pk=obj.pk)
        return redirect('record_list', kind=kind)
    title = f"{'Edit' if pk else 'Add'} {cfg['singular']}"
    return render(request, 'record_form.html', {
        'form': form, 'title': title, 'cancel_url': f"/manage/{kind}/",
    })


@role_required('admin')
def record_delete(request, kind, pk):
    cfg = get_record_config(kind)
    obj = get_object_or_404(cfg['model'], pk=pk)
    if request.method == 'POST':
        if cfg.get('delete_user'):
            obj.user.delete()          # removes the login too (cascades to the profile)
        else:
            obj.delete()
        messages.success(request, f"{cfg['singular'].capitalize()} deleted.")
        return redirect('record_list', kind=kind)
    return render(request, 'record_confirm_delete.html', {'object': obj, 'cfg': cfg, 'kind': kind})


# ══════════════════════════════════════════════════════════
#   ATTENDANCE & GRADES (teacher, admin)
# ══════════════════════════════════════════════════════════
def subjects_for(user):
    qs = Subject.objects.select_related('class_name', 'teacher__user').order_by('class_name__name', 'name')
    if user.role == 'teacher':
        return qs.filter(teacher__user=user)
    if user.role == 'student':
        student = Student.objects.filter(user=user).first()
        enrollment = latest_enrollment(student) if student else None
        return qs.filter(class_name=enrollment.class_name) if enrollment else qs.none()
    return qs


def check_subject_access(user, subject):
    if user.role == 'teacher' and (not subject.teacher or subject.teacher.user_id != user.id):
        raise PermissionDenied


@login_required
def subjects_overview(request):
    return render(request, 'subjects_overview.html', {'subjects': subjects_for(request.user)})


@role_required('teacher', 'admin')
def mark_attendance(request, subject_id):
    subject = get_object_or_404(Subject, pk=subject_id)
    check_subject_access(request.user, subject)
    date = request.POST.get('date') or request.GET.get('date') or timezone.localdate().isoformat()
    students = class_students(subject.class_name)

    if request.method == 'POST':
        for student in students:
            status = request.POST.get(f'status_{student.pk}', 'present')
            Attendance.objects.update_or_create(
                student=student, subject=subject, date=date, defaults={'status': status}
            )
        messages.success(request, f"Attendance saved for {date}.")
        return redirect(f"{request.path}?date={date}")

    existing = dict(Attendance.objects.filter(subject=subject, date=date).values_list('student_id', 'status'))
    rows = [(s, existing.get(s.pk, 'present')) for s in students]
    return render(request, 'attendance_mark.html', {
        'subject': subject, 'rows': rows, 'date': date, 'already_marked': bool(existing),
        'statuses': Attendance.STATUS,
    })


@role_required('teacher', 'admin')
def enter_grades(request, subject_id):
    subject = get_object_or_404(Subject, pk=subject_id)
    check_subject_access(request.user, subject)
    session = AcademicSession.current()
    default_term = session.current_term if session else 'term1'
    term = request.POST.get('term') or request.GET.get('term') or default_term
    students = class_students(subject.class_name)
    errors = []

    if request.method == 'POST':
        saved = 0
        for student in students:
            raw = request.POST.get(f'score_{student.pk}', '').strip()
            remarks = request.POST.get(f'remarks_{student.pk}', '').strip()
            if raw == '':
                continue
            try:
                score = float(raw)
                if not 0 <= score <= 100:
                    raise ValueError
            except ValueError:
                errors.append(f"{student.user.get_full_name() or student.user.username}: score must be 0–100.")
                continue
            Grade.objects.update_or_create(
                student=student, subject=subject, term=term,
                defaults={'score': score, 'remarks': remarks},
            )
            saved += 1
        if not errors:
            messages.success(request, f"{saved} grade(s) saved.")
            return redirect(f"{request.path}?term={term}")

    existing = {g.student_id: g for g in Grade.objects.filter(subject=subject, term=term)}
    rows = [(s, existing.get(s.pk)) for s in students]
    return render(request, 'grades_enter.html', {
        'subject': subject, 'rows': rows, 'term': term, 'terms': Grade.TERMS, 'errors': errors,
    })


@role_required('teacher')
def my_students(request):
    teacher = Teacher.objects.filter(user=request.user).first()
    my_class = Class.objects.filter(class_teacher=teacher).first() if teacher else None
    students = class_students(my_class) if my_class else []
    rows = [(s, attendance_pct(s)) for s in students]
    return render(request, 'my_students.html', {'my_class': my_class, 'rows': rows})


# ══════════════════════════════════════════════════════════
#   TIMETABLE (everyone)
# ══════════════════════════════════════════════════════════
@login_required
def timetable_week(request):
    user = request.user
    lessons = Timetable.objects.select_related('subject__teacher__user', 'class_name')
    heading = 'Timetable'
    if user.role == 'teacher':
        lessons = lessons.filter(subject__teacher__user=user)
        heading = 'My Timetable'
    elif user.role == 'student':
        student = Student.objects.filter(user=user).first()
        enrollment = latest_enrollment(student) if student else None
        lessons = lessons.filter(class_name=enrollment.class_name) if enrollment else lessons.none()
        heading = f"Timetable — {enrollment.class_name}" if enrollment else 'My Timetable'
    else:
        class_id = request.GET.get('class')
        if class_id:
            lessons = lessons.filter(class_name_id=class_id)

    days = [(key, label, [l for l in lessons.order_by('start_time') if l.day == key])
            for key, label in Timetable.DAYS]
    return render(request, 'timetable_week.html', {
        'days': days, 'heading': heading,
        'classes': Class.objects.order_by('name') if user.role == 'admin' else None,
        'selected_class': request.GET.get('class', ''),
    })


# ══════════════════════════════════════════════════════════
#   STUDENT RECORDS (student sees their own; admin can open anyone's)
# ══════════════════════════════════════════════════════════
def student_for_request(request, pk=None):
    if request.user.role == 'student':
        return get_object_or_404(Student, user=request.user)
    if request.user.role == 'admin' and pk:
        return get_object_or_404(Student, pk=pk)
    raise PermissionDenied


@role_required('student')
def my_grades(request):
    student = student_for_request(request)
    grades = Grade.objects.filter(student=student).select_related('subject').order_by('term', 'subject__name')
    by_term = []
    for key, label in Grade.TERMS:
        term_grades = [g for g in grades if g.term == key]
        if term_grades:
            avg = round(sum(g.score for g in term_grades) / len(term_grades), 1)
            by_term.append((label, term_grades, avg))
    return render(request, 'my_grades.html', {'by_term': by_term})


@role_required('student')
def my_attendance(request):
    student = student_for_request(request)
    records = Attendance.objects.filter(student=student).select_related('subject').order_by('-date')
    counts = {key: records.filter(status=key).count() for key, _ in Attendance.STATUS}
    page = Paginator(records, 30).get_page(request.GET.get('page'))
    return render(request, 'my_attendance.html', {
        'page': page, 'counts': counts, 'pct': attendance_pct(student),
    })


@role_required('student')
def my_fees(request):
    student = student_for_request(request)
    total, paid, balance = fee_summary(student)
    enrollment = latest_enrollment(student)
    structures = FeeStructure.objects.filter(class_name=enrollment.class_name) if enrollment else []
    payments = FeePayment.objects.filter(student=student).select_related('fee_structure').order_by('-date')
    return render(request, 'my_fees.html', {
        'total': total, 'paid': paid, 'balance': balance,
        'structures': structures, 'payments': payments,
    })


@login_required
def receipt(request, pk):
    payment = get_object_or_404(FeePayment.objects.select_related('student__user', 'fee_structure__class_name'), pk=pk)
    if request.user.role == 'student' and payment.student.user_id != request.user.id:
        raise PermissionDenied
    if request.user.role == 'teacher':
        raise PermissionDenied
    return render(request, 'receipt.html', {'payment': payment, 'school_name': 'ScAdmin School'})


@role_required('student', 'admin')
def report_card(request, pk=None):
    student = student_for_request(request, pk)
    session = AcademicSession.current()
    term = request.GET.get('term') or (session.current_term if session else 'term1')
    grades = Grade.objects.filter(student=student, term=term).select_related('subject').order_by('subject__name')
    rows = []
    for g in grades:
        class_avg = Grade.objects.filter(subject=g.subject, term=term).aggregate(a=Avg('score'))['a']
        rows.append((g, round(class_avg, 1)))
    average = round(sum(g.score for g in grades) / len(grades), 1) if grades else None
    return render(request, 'report_card.html', {
        'student': student, 'rows': rows, 'average': average, 'term': term,
        'term_label': dict(Grade.TERMS).get(term, term), 'terms': Grade.TERMS,
        'enrollment': latest_enrollment(student), 'attendance': attendance_pct(student),
        'session': session,
    })


# ══════════════════════════════════════════════════════════
#   REPORTS (admin) & PROFILE (everyone)
# ══════════════════════════════════════════════════════════
@role_required('admin')
def reports(request):
    rows = []
    for student in Student.objects.select_related('user').order_by('user__last_name'):
        total, paid, balance = fee_summary(student)
        enrollment = latest_enrollment(student)
        rows.append({
            'student': student, 'class': enrollment.class_name if enrollment else '—',
            'attendance': attendance_pct(student), 'total': total, 'paid': paid, 'balance': balance,
        })
    if request.GET.get('filter') == 'owing':
        rows = [r for r in rows if r['balance'] > 0]
    return render(request, 'reports.html', {'rows': rows, 'filter': request.GET.get('filter', '')})


@login_required
def profile(request):
    form = ProfileForm(request.POST or None, request.FILES or None, instance=request.user)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Profile updated.')
        return redirect('profile')
    return render(request, 'record_form.html', {
        'form': form, 'title': 'My profile', 'cancel_url': '/',
        'extra_link': ('Change password', '/password/'),
    })
