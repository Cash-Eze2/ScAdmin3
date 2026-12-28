import csv
from datetime import timedelta
from decimal import Decimal
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Avg, Count, Q, Sum
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import (
    User, Student, Teacher, Accountant, Parent, Class, Subject, Enrollment, Attendance, DailyAttendance, Grade,
    FeePayment, FeeStructure, Timetable, AcademicSession, SchoolSettings, AuditLog,
    IdentityVerification, Announcement, Assignment, Submission, Message, School,
    AttendanceChange, AttendanceCorrection, AcademicTerm, Leader, GradeChange,
)
from .forms import (
    StudentForm, AdmissionForm, TeacherForm, AccountantForm, ParentForm, ClassForm, SubjectForm, EnrollmentForm,
    FeeStructureForm, FeePaymentForm, TimetableForm, AcademicSessionForm, ProfileForm,
    SchoolSettingsForm, IdentityForm, RejectForm, AnnouncementForm, AssignmentForm,
    SubmissionForm, MessageForm, MessageEditForm, AcademicTermForm, LeaderForm,
)
from . import approvals, finance
from .identity import run_check
from .permissions import has_any, permission_required
from .security import audit, id_verification_required, two_factor_required
# Re-exported so existing imports (and urls.py) keep working
from .auth_views import redirect_by_role, user_login, user_logout  # noqa: F401


# ══════════════════════════════════════════════════════════
#   HELPERS
# ══════════════════════════════════════════════════════════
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


def feature_required(feature):
    """Only on plans that include this feature, e.g. @feature_required('homework')."""
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            school = getattr(request, 'school', None)
            if school is not None and not school.has_feature(feature):
                from .models import FEATURE_LABELS, Plan
                plans = [p for p in Plan.objects.filter(is_public=True) if p.has(feature)]
                return render(request, 'tenant/feature_locked.html', {
                    'feature': FEATURE_LABELS.get(feature, feature), 'plans': plans,
                }, status=403)
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


def current_session_name():
    session = AcademicSession.current()
    return session.name if session else None


def latest_enrollment(student):
    return student.current_enrollment if student else None


def class_students(class_obj):
    """Students in a class for the current session: not those who transferred out or were
    withdrawn during the year, and not leavers or archived pupils."""
    enrolled = Enrollment.objects.filter(class_name=class_obj).exclude(status__in=Enrollment.LEFT)
    session = current_session_name()
    if session:
        enrolled = enrolled.filter(session=session)
    return (Student.objects.filter(pk__in=enrolled.values('student_id'), status__in=Student.IN_CLASS)
            .select_related('user').order_by('user__last_name', 'user__first_name'))


def this_year_grades():
    """Term results for the current academic year (and results recorded before years were kept),
    so a term's average never mixes in last year's results."""
    qs = Grade.objects.filter(assessment_type='term')
    session = current_session_name()
    return qs.filter(session__in=(session, '')) if session else qs


def fee_summary(student):
    """(fees after approved waivers, paid, balance) for the student's current class and year.
    Voided receipts don't count. See core/finance.py."""
    if not student:
        return 0, 0, 0
    f = finance.student_fees(student)
    return f['net'], f['paid'], f['balance']


ATTENDED = ('present', 'late')


def rate(qs):
    """% of records where the student was in school (present or late). Excused days don't count against them."""
    counted = qs.exclude(status='excused')
    total = counted.count()
    return round(counted.filter(status__in=ATTENDED).count() / total * 100) if total else None


def attendance_pct(student, since=None):
    """Attendance % from the daily morning register."""
    records = DailyAttendance.objects.filter(student=student)
    if since:
        records = records.filter(date__gte=since)
    return rate(records)


def subject_attendance(student, since=None):
    """[(subject, %)] lesson attendance per subject, for JHS students."""
    records = Attendance.objects.filter(student=student)
    if since:
        records = records.filter(date__gte=since)
    rows = []
    for subject in Subject.objects.filter(pk__in=records.values('subject')).order_by('name'):
        rows.append((subject, rate(records.filter(subject=subject))))
    return rows


def sort_classes(classes):
    return sorted(classes, key=lambda c: c.sort_key)


def family_grades(qs):
    """Results a student or parent may see: only those on a published result sheet."""
    from .results import published
    return published(qs)


def average_score(student, term=None, published_only=False):
    qs = this_year_grades().filter(student=student)
    if published_only:
        qs = family_grades(qs)
    if term:
        qs = qs.filter(term=term)
    avg = qs.aggregate(a=Avg('score'))['a']
    return round(float(avg), 1) if avg is not None else None


def class_position(student, term, published_only=False):
    """1-based rank of the student's average within their class for a term, and the class size.
    published_only: rank on published results only, for anything a student or parent sees."""
    klass = student.current_class
    if not klass:
        return None, None
    qs = this_year_grades().filter(student__in=class_students(klass), term=term)
    if published_only:
        qs = family_grades(qs)
    averages = (qs
                .values('student').annotate(a=Avg('score')).order_by('-a'))
    ranked = [row['student'] for row in averages]
    if student.pk not in ranked:
        return None, len(ranked)
    return ranked.index(student.pk) + 1, len(ranked)


def current_term():
    session = AcademicSession.current()
    return session.current_term if session else 'term1'


def school_days(count, end=None):
    """The last `count` weekdays up to and including `end` (today)."""
    day, days = end or timezone.localdate(), []
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return list(reversed(days))


def children_of(user):
    parent = Parent.objects.filter(user=user).first()
    return parent.children.select_related('user').order_by('user__first_name') if parent else Student.objects.none()


def selected_child(request):
    """The child a parent is looking at. ?child=<id> switches and remembers it."""
    kids = children_of(request.user)
    wanted = request.GET.get('child') or request.session.get('child_id')
    child = kids.filter(pk=wanted).first() if wanted else None
    child = child or kids.first()
    if child:
        request.session['child_id'] = child.pk
    return child, kids


def student_for_request(request, pk=None):
    """The student whose records are being shown, checked against who's asking."""
    user = request.user
    if user.role == 'student':
        return get_object_or_404(Student, user=user)
    if user.role == 'parent':
        child, kids = selected_child(request)
        if pk:
            child = get_object_or_404(kids, pk=pk)
        if not child:
            raise Http404("No children are linked to your account yet.")
        return child
    if user.role in ('admin', 'accountant') and pk:
        return get_object_or_404(Student, pk=pk)
    raise PermissionDenied


def dashboard_announcements(user, n=3):
    return Announcement.for_user(user).select_related('author')[:n]


# ══════════════════════════════════════════════════════════
#   DASHBOARDS
# ══════════════════════════════════════════════════════════
def fee_totals():
    """This academic year's fees: expected (after waivers), collected, outstanding, by term.
    Only this year's valid payments count, so the percentage no longer drifts over the years."""
    return finance.year_totals()


def week_attendance(students=None):
    """Present % for each of the last 5 school days."""
    bars = []
    for day in school_days(5):
        qs = DailyAttendance.objects.filter(date=day)
        if students is not None:
            qs = qs.filter(student__in=students)
        pct = rate(qs)
        bars.append({'label': day.strftime('%a'), 'pct': pct, 'height': pct or 0})
    return bars


@role_required('admin')
def admin_dashboard(request):
    today = timezone.localdate()
    fees = fee_totals()
    present_pct = rate(DailyAttendance.objects.filter(date=today))
    registers_missing = [c for c in Class.objects.all()
                         if class_students(c).exists() and not DailyAttendance.objects.filter(class_name=c, date=today).exists()]

    two_weeks = today - timedelta(days=14)
    chronic = (DailyAttendance.objects.filter(date__gte=two_weeks, status='absent')
               .values('student').annotate(n=Count('date', distinct=True)).filter(n__gte=3).count())
    unverified_staff = User.objects.filter(role__in=User.STAFF_ROLES, is_superuser=False).exclude(
        identity__status=IdentityVerification.VERIFIED).count()
    locked = User.objects.filter(locked_until__gt=timezone.now()).count()
    reviews = IdentityVerification.objects.filter(status=IdentityVerification.REVIEW).count()

    attention = []
    if reviews:
        attention.append(('shield', f"{reviews} Ghana Card check(s) need your review", 'identity_queue', None))
    if registers_missing and today.weekday() < 5:
        attention.append(('check', f"{len(registers_missing)} class register(s) not taken yet today", 'attendance_home', None))
    corrections = AttendanceCorrection.objects.filter(state=AttendanceCorrection.PENDING).count()
    if corrections:
        attention.append(('alert', f"{corrections} attendance correction request{'s' if corrections != 1 else ''} to review",
                          'attendance_corrections', None))
    if chronic:
        attention.append(('alert', f"{chronic} student(s) absent 3+ days in the last 2 weeks", 'reports', None))
    if fees['owing_count']:
        attention.append(('wallet', f"{fees['owing_count']} student(s) with unpaid fee balances", 'reports', 'owing'))
    waiting = approvals.pending_for(request.user).count()
    if waiting:
        attention.append(('shield', f"{waiting} financial request{'s' if waiting != 1 else ''} to approve", 'approvals', None))
    if unverified_staff:
        attention.append(('user', f"{unverified_staff} staff member(s) not yet verified", 'identity_queue', None))
    if locked:
        attention.append(('lock', f"{locked} account(s) locked after failed sign-ins", 'security_settings', None))

    return render(request, 'admin_dashboard.html', {
        'fees': fees,
        'total_students': Student.objects.count(),
        'total_teachers': Teacher.objects.count(),
        'total_classes': Class.objects.count(),
        'new_this_term': Student.objects.filter(date_admitted__gte=today - timedelta(days=90)).count(),
        'present_pct': present_pct,
        'week': week_attendance(),
        'attention': attention,
        'recent_payments': FeePayment.objects.select_related('student__user', 'fee_structure__class_name').order_by('-date', '-id')[:5],
        'announcements': dashboard_announcements(request.user),
        'session': AcademicSession.current(),
    })


@role_required('teacher')
def teacher_dashboard(request):
    today = timezone.localdate()
    teacher = Teacher.objects.filter(user=request.user).first()
    subjects = Subject.objects.filter(teacher=teacher).select_related('class_name') if teacher else Subject.objects.none()

    lessons = []
    if teacher:
        for lesson in Timetable.objects.filter(subject__teacher=teacher, day=today.strftime('%A').lower()) \
                .select_related('subject', 'class_name').order_by('start_time'):
            lesson.needs_register = lesson.class_name.is_jhs
            lesson.marked = Attendance.objects.filter(subject=lesson.subject, date=today).exists()
            lessons.append(lesson)

    my_class = Class.objects.filter(class_teacher=teacher).first() if teacher else None
    taught = [s.class_name for s in subjects] + ([my_class] if my_class else [])
    students = Student.objects.filter(enrollment__class_name__in=taught).distinct()
    if current_session_name():
        students = students.filter(enrollment__session=current_session_name())
    since = today - timedelta(days=30)
    at_risk = []
    for st in students.select_related('user'):
        att = attendance_pct(st, since)
        avg = Grade.objects.filter(student=st, subject__in=subjects).aggregate(a=Avg('score'))['a']
        reasons = []
        if att is not None and att < 80:
            reasons.append(f"attendance {att}%")
        if avg is not None and avg < 50:
            reasons.append(f"average {round(float(avg))}%")
        if reasons:
            at_risk.append((st, ', '.join(reasons)))

    performance = []
    for s in subjects:
        avg = this_year_grades().filter(subject=s, term=current_term()).aggregate(a=Avg('score'))['a']
        performance.append({'label': f"{s.name} · {s.class_name}", 'pct': round(float(avg)) if avg is not None else None})

    register_taken = bool(my_class) and DailyAttendance.objects.filter(class_name=my_class, date=today).exists()
    return render(request, 'teacher_dashboard.html', {
        'teacher': teacher, 'lessons': lessons, 'my_class': my_class, 'register_taken': register_taken,
        'subject_count': subjects.count(), 'student_count': students.count(),
        'to_mark': Submission.objects.filter(assignment__subject__in=subjects, score__isnull=True).count(),
        'at_risk': at_risk[:6], 'performance': performance,
        'announcements': dashboard_announcements(request.user),
    })


def upcoming_lesson(klass):
    """Today's next lesson, or the first lesson of the next school day."""
    now = timezone.localtime()
    day = now.date()
    for offset in range(0, 7):
        d = day + timedelta(days=offset)
        if d.weekday() > 4:
            continue
        qs = Timetable.objects.filter(class_name=klass, day=d.strftime('%A').lower()) \
            .select_related('subject__teacher__user').order_by('start_time')
        if offset == 0:
            qs = qs.filter(start_time__gte=now.time())
        lesson = qs.first()
        if lesson:
            return lesson, d
    return None, None


def student_snapshot(student):
    term = current_term()
    klass = student.current_class
    total, paid, balance = fee_summary(student)
    # Only published results: this is what the student and their parents see.
    position, class_size = class_position(student, term, published_only=True)
    grades = family_grades(this_year_grades().filter(student=student, term=term)).select_related('subject')
    best = max(grades, key=lambda g: g.score, default=None)
    homework = []
    if klass:
        submitted = set(Submission.objects.filter(student=student).values_list('assignment_id', flat=True))
        for a in Assignment.objects.filter(subject__class_name=klass, due_date__gte=timezone.localdate() - timedelta(days=7)) \
                .select_related('subject').order_by('due_date')[:5]:
            a.done = a.pk in submitted
            homework.append(a)
    return {
        'klass': klass, 'term_label': dict(Grade.TERMS)[term],
        'total_fee': total, 'amount_paid': paid, 'fee_balance': balance,
        'fee_pct': round(paid / total * 100) if total else 0,
        'attendance_pct': attendance_pct(student), 'average': average_score(student, term, published_only=True),
        'position': position, 'class_size': class_size, 'best': best,
        'recent_grades': family_grades(Grade.objects.filter(student=student, assessment_type='term'))
                         .select_related('subject').order_by('-id')[:4],
        'homework': homework,
        'today_status': DailyAttendance.objects.filter(student=student, date=timezone.localdate()).values_list('status', flat=True).first(),
    }


@role_required('student')
def student_dashboard(request):
    student = Student.objects.filter(user=request.user).first()
    ctx = {'student_profile': student, 'announcements': dashboard_announcements(request.user),
           'today': timezone.localdate()}
    if student:
        ctx.update(student_snapshot(student))
        if ctx['klass']:
            ctx['next_lesson'], ctx['next_day'] = upcoming_lesson(ctx['klass'])
    return render(request, 'student_dashboard.html', ctx)


@role_required('parent')
def parent_dashboard(request):
    child, kids = selected_child(request)
    ctx = {'child': child, 'kids': kids, 'announcements': dashboard_announcements(request.user)}
    if child:
        ctx.update(student_snapshot(child))
        klass = ctx['klass']
        ctx['class_teacher'] = klass.class_teacher if klass else None
    return render(request, 'parent_dashboard.html', ctx)


@permission_required('fees.manage', 'fees.view')
def fees_overview(request):
    fees = fee_totals()
    from .models import ApprovalRequest
    return render(request, 'fees_overview.html', {
        'fees': fees, 'by_class': fees['by_class'], 'expenses': finance.expense_summary(),
        'can_record': has_any(request.user, 'fees.manage'),
        'my_waiting': ApprovalRequest.objects.filter(state=ApprovalRequest.PENDING, requested_by=request.user).count(),
        'to_approve': approvals.pending_for(request.user).count(),
        'payments': FeePayment.objects.select_related('student__user', 'fee_structure__class_name', 'recorded_by')
                                      .order_by('-date', '-id')[:12],
        'announcements': dashboard_announcements(request.user, 2),
    })


# ══════════════════════════════════════════════════════════
#   MANAGEMENT PAGES: one set of views for every record type
# ══════════════════════════════════════════════════════════
def resolve(obj, path):
    """Follow 'user.get_full_name' style paths and return a display value."""
    for part in path.split('.'):
        if obj is None:
            return ''
        display = getattr(obj, f'get_{part}_display', None)
        obj = display() if display else getattr(obj, part, '')
        if callable(obj) and not hasattr(obj, 'all'):
            obj = obj()
    if hasattr(obj, 'all'):        # many-to-many
        return ', '.join(str(o.user.display_name if hasattr(o, 'user') else o) for o in obj.all())
    if isinstance(obj, bool):
        return 'Yes' if obj else 'No'
    return '' if obj is None else obj


PERSON = {'delete_user': True, 'person': True}
RECORDS = {
    'students': {
        **PERSON, 'model': Student, 'form': StudentForm, 'title': 'Students', 'singular': 'student',
        'columns': [('Name', 'user.display_name'), ('Admission No.', 'admission_number'), ('Student ID', 'student_id'),
                    ('Class', 'current_class'), ('Guardian', 'guardian_name'), ('Guardian phone', 'guardian_phone')],
        'search': ['user__first_name', 'user__last_name', 'user__username', 'admission_number', 'student_id',
                   'guardian_name', 'guardian_phone'],
        'order': ['user__last_name', 'user__first_name'], 'class_filter': 'enrollment__class_name',
        'perms': ('students.manage',), 'status_filter': True, 'archive_not_delete': True,
    },
    'teachers': {
        **PERSON, 'model': Teacher, 'form': TeacherForm, 'title': 'Teachers', 'singular': 'teacher',
        'columns': [('Name', 'user.display_name'), ('Staff ID', 'employee_id'),
                    ('Qualification', 'qualification'), ('Phone', 'user.phone_number')],
        'search': ['user__first_name', 'user__last_name', 'user__username', 'employee_id'],
        'order': ['user__last_name', 'user__first_name'], 'show_id': True, 'perms': ('staff.manage',),
    },
    'leaders': {
        **PERSON, 'model': Leader, 'form': LeaderForm, 'title': 'School leadership', 'singular': 'leader',
        'columns': [('Name', 'user.display_name'), ('Position', 'position'), ('Title', 'title'),
                    ('Staff ID', 'employee_id'), ('Phone', 'user.phone_number')],
        'search': ['user__first_name', 'user__last_name', 'employee_id', 'title'],
        'order': ['position', 'user__last_name'], 'show_id': True, 'perms': ('leadership.appoint',),
    },
    'accountants': {
        **PERSON, 'model': Accountant, 'form': AccountantForm, 'title': 'Accountants', 'singular': 'accountant',
        'columns': [('Name', 'user.display_name'), ('Staff ID', 'employee_id'), ('Phone', 'user.phone_number')],
        'search': ['user__first_name', 'user__last_name', 'employee_id'],
        'order': ['user__last_name'], 'show_id': True, 'perms': ('staff.manage',),
    },
    'parents': {
        **PERSON, 'model': Parent, 'form': ParentForm, 'title': 'Parents & guardians', 'singular': 'parent',
        'columns': [('Name', 'user.display_name'), ('Relationship', 'relationship'),
                    ('Children', 'children'), ('Phone', 'user.phone_number')],
        'search': ['user__first_name', 'user__last_name', 'user__phone_number'],
        'order': ['user__last_name'], 'show_id': True, 'perms': ('students.manage',),
    },
    'classes': {
        'model': Class, 'form': ClassForm, 'title': 'Classes', 'singular': 'class',
        'columns': [('Name', 'name'), ('Section', 'section'), ('Level', 'level'), ('Year', 'grade_level'),
                    ('Academic year', 'academic_session.name'), ('Class teacher', 'class_teacher'), ('Active', 'is_active')],
        'search': ['name', 'stream', 'room'], 'order': [], 'perms': ('academics.manage',),
    },
    'subjects': {
        'model': Subject, 'form': SubjectForm, 'title': 'Subjects', 'singular': 'subject',
        'columns': [('Name', 'name'), ('Code', 'code'), ('Class', 'class_name'), ('Teacher', 'teacher')],
        'search': ['name', 'code'], 'order': ['class_name__name', 'name'], 'class_filter': 'class_name',
        'perms': ('academics.manage',),
    },
    'enrollments': {
        'model': Enrollment, 'form': EnrollmentForm, 'title': 'Enrollments', 'singular': 'enrollment',
        'columns': [('Student', 'student.user.display_name'), ('Class', 'class_name'),
                    ('Session', 'session'), ('Date enrolled', 'date_enrolled'), ('Status', 'status')],
        'search': ['student__user__first_name', 'student__user__last_name', 'class_name__name', 'session'],
        'order': ['-session', 'class_name__name'], 'class_filter': 'class_name', 'perms': ('students.manage',),
    },
    'fee-structures': {
        'model': FeeStructure, 'form': FeeStructureForm, 'title': 'Fee structures', 'singular': 'fee',
        'columns': [('Class', 'class_name'), ('Term', 'term'), ('Amount', 'amount'), ('Description', 'description')],
        'search': ['class_name__name'], 'order': ['class_name__name', 'term'], 'money': ['Amount'],
        'perms': ('fees.manage',), 'class_filter': 'class_name',
    },
    'payments': {
        'model': FeePayment, 'form': FeePaymentForm, 'title': 'Fee payments', 'singular': 'payment',
        'columns': [('Receipt', 'receipt_number'), ('Student', 'student.user.display_name'),
                    ('Fee', 'fee_structure'), ('Amount paid', 'amount_paid'), ('Method', 'method'), ('Date', 'date'),
                    ('Status', 'status_label')],
        'search': ['receipt_number', 'reference', 'student__user__first_name', 'student__user__last_name'],
        'order': ['-date', '-id'], 'receipt': True, 'money': ['Amount paid'],
        'perms': ('fees.manage',), 'class_filter': 'fee_structure__class_name',
    },
    'timetable': {
        'model': Timetable, 'form': TimetableForm, 'title': 'Timetable', 'singular': 'lesson',
        'columns': [('Class', 'class_name'), ('Day', 'day'), ('Start', 'start_time'),
                    ('End', 'end_time'), ('Subject', 'subject.name')],
        'search': ['class_name__name', 'subject__name'], 'order': ['class_name__name', 'day', 'start_time'],
        'class_filter': 'class_name', 'perms': ('academics.manage',),
    },
    'sessions': {
        'model': AcademicSession, 'form': AcademicSessionForm, 'title': 'Academic years',
        'singular': 'academic year',
        'columns': [('Academic year', 'name'), ('Starts', 'start_date'), ('Ends', 'end_date'),
                    ('Current term', 'current_term'), ('Current?', 'is_current')],
        'search': ['name'], 'order': ['-name'], 'perms': ('academics.manage',), 'protected': True,
    },
    'terms': {
        'model': AcademicTerm, 'form': AcademicTermForm, 'title': 'Term dates', 'singular': 'term',
        'columns': [('Academic year', 'session.name'), ('Term', 'term'), ('Starts', 'start_date'), ('Ends', 'end_date')],
        'search': ['session__name'], 'order': ['-session__name', 'term'], 'perms': ('academics.manage',),
    },
}


def get_record_config(request, kind):
    if kind not in RECORDS:
        raise Http404("Unknown record type")
    cfg = RECORDS[kind]
    # Permissions decide access (see core/permissions.py); every school admin holds them all.
    if not has_any(request.user, *cfg.get('perms', ('school.settings',))):
        raise PermissionDenied
    return cfg


@login_required
def record_list(request, kind):
    cfg = get_record_config(request, kind)
    qs = cfg['model'].objects.all()
    if cfg['order']:
        qs = qs.order_by(*cfg['order'])
    if cfg.get('person'):
        qs = qs.select_related('user', 'user__identity')
    q = request.GET.get('q', '').strip()
    if q:
        condition = Q()
        for field in cfg['search']:
            condition |= Q(**{f'{field}__icontains': q})
        qs = qs.filter(condition)
    class_id = request.GET.get('class', '')
    if class_id and cfg.get('class_filter'):
        qs = qs.filter(**{cfg['class_filter']: class_id}).distinct()
    status = request.GET.get('status', '')
    if cfg.get('status_filter'):
        # Archived pupils are hidden unless asked for; their records are all kept.
        if status in dict(Student.STATUSES):
            qs = qs.filter(status=status)
        elif status == 'left':
            qs = qs.filter(status__in=Student.LEFT)
        elif status != 'all':
            qs = qs.exclude(status=Student.ARCHIVED)

    headers = [label for label, _ in cfg['columns']]
    if request.GET.get('export') == 'csv':
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="{kind}.csv"'
        writer = csv.writer(response)
        writer.writerow(headers)
        for obj in qs:
            writer.writerow([resolve(obj, path) for _, path in cfg['columns']])
        audit(request, 'Exported CSV', cfg['title'])
        return response

    page = Paginator(qs, 25).get_page(request.GET.get('page'))
    money = set(cfg.get('money', []))
    rows = [(obj, [(label, resolve(obj, path), label in money) for label, path in cfg['columns']]) for obj in page]
    return render(request, 'record_list.html', {
        'cfg': cfg, 'kind': kind, 'headers': headers, 'rows': rows, 'page': page, 'q': q,
        'classes': Class.objects.all() if cfg.get('class_filter') else None,
        'class_id': class_id, 'status': status,
        'statuses': Student.STATUSES if cfg.get('status_filter') else None,
    })


def saved_message(kind, obj, form, pk):
    """What to tell the admin after a save, including any numbers ScAdmin made."""
    if kind in ('students', 'enrollments') and isinstance(obj, Student):
        klass = form.cleaned_data.get('class_name')
        where = f" and enrolled in {klass}" if klass else ''
        return (f"{obj.user.display_name} {'saved' if pk else 'admitted'}{where}. "
                f"Admission No. {obj.admission_number} · Student ID {obj.student_id} · "
                f"Username {obj.user.username}")
    if kind in ('teachers', 'accountants', 'leaders'):
        return f"{obj.user.display_name} saved. Staff ID {obj.employee_id} · Username {obj.user.username}"
    if kind == 'subjects' and len(getattr(form, 'created', [])) > 1:
        return f"{len(form.created)} subjects added: " + ', '.join(f"{s.class_name} ({s.code})" for s in form.created)
    if kind == 'subjects':
        return f"Subject saved. Code {obj.code}."
    if kind == 'classes':
        return f"{obj.name} saved."
    return f"{RECORDS[kind]['singular'].capitalize()} saved."


@login_required
def record_form(request, kind, pk=None):
    cfg = get_record_config(request, kind)
    instance = get_object_or_404(cfg['model'], pk=pk) if pk else None
    form_cls, mode = cfg['form'], None
    if kind == 'enrollments' and not pk:
        # "Add enrollment" admits a new pupil by default; the other tab enrols one already in ScAdmin.
        mode = 'existing' if (request.POST.get('mode') or request.GET.get('mode')) == 'existing' else 'new'
        if mode == 'new':
            form_cls = AdmissionForm
    if kind == 'payments' and instance is not None:
        # A receipt's amount, pupil and fee never change; only how it was paid can be fixed.
        if instance.is_void:
            messages.error(request, 'This receipt is void, so it can\'t be changed.')
            return redirect('receipt', pk=instance.pk)
        from .forms import FeePaymentEditForm
        form_cls = FeePaymentEditForm
    before = ({f: getattr(instance, f) for f in form_cls._meta.fields}
              if instance is not None and kind in FINANCE_KINDS else {})
    form = form_cls(request.POST or None, request.FILES or None, instance=instance)
    if kind == 'payments' and not pk and request.GET.get('student'):
        form.initial['student'] = request.GET['student']
    if kind == 'enrollments' and mode == 'existing' and request.GET.get('student'):
        form.initial['student'] = request.GET['student']
    if request.method == 'POST' and form.is_valid():
        if kind == 'fee-structures':
            return save_fee_structure(request, form, instance)
        if kind == 'payments' and not pk:
            form.instance.recorded_by = request.user
        obj = form.save()
        label = 'Admitted student' if mode == 'new' else f"{'Edited' if pk else 'Added'} {cfg['singular']}"
        changes = {f: (old, getattr(obj, f)) for f, old in before.items()
                   if f not in ('password',) and str(old) != str(getattr(obj, f, old))}
        audit(request, label, str(obj), changes=changes if kind in FINANCE_KINDS else None)
        messages.success(request, saved_message(kind, obj, form, pk))
        if cfg.get('receipt') and not pk:
            return redirect('receipt', pk=obj.pk)
        if request.POST.get('another'):
            return redirect(request.get_full_path())
        return redirect('record_list', kind=kind)
    if request.method == 'POST':
        messages.error(request, 'Some details need fixing. Look for the messages in red below.')
    title = f"{'Edit' if pk else 'Add'} {cfg['singular']}"
    if mode:
        title = 'Admit a new pupil' if mode == 'new' else 'Enrol an existing pupil'
    ids = None
    if pk and kind == 'students':
        ids = [('Student ID', instance.student_id), ('Admission No.', instance.admission_number)]
    elif pk and kind in ('teachers', 'accountants', 'leaders'):
        ids = [('Staff ID', instance.employee_id)]
    intro = None
    if kind == 'fee-structures' and approvals.needs_approval(request.user):
        intro = "Fee amounts are approved by the proprietor. Saving sends this to them; the fee changes once they approve it."
    elif kind == 'payments' and pk:
        intro = ("Only how the money was paid can be changed here. If the amount, pupil or fee is wrong, "
                 "use Void or correct on the receipt, so the original stays on record.")
    return render(request, 'record_form.html', {
        'form': form, 'title': title, 'kind': kind, 'mode': mode, 'ids': ids, 'intro': intro,
        'subtitle': cfg['title'], 'cancel_url': f"/manage/{kind}/",
        'add_another': not pk and kind in ('students', 'enrollments', 'teachers', 'classes', 'subjects'),
    })


FINANCE_KINDS = ('payments', 'fee-structures')


def fee_payload(form, instance, action):
    d = form.cleaned_data if form is not None else {}
    old = ({'class_id': instance.class_name_id, 'term': instance.term, 'amount': str(instance.amount),
            'description': instance.description} if instance is not None else {})
    if action == 'delete':
        return {'action': 'delete', 'fee_id': instance.pk, 'old': old, **old}
    return {'action': action, 'fee_id': instance.pk if instance else None, 'old': old,
            'class_id': d['class_name'].pk, 'class': d['class_name'].name, 'term': d['term'],
            'amount': str(d['amount']), 'description': d.get('description', '')}


def save_fee_structure(request, form, instance):
    """Fee amounts are set by the proprietor: changes by others wait for approval."""
    action = 'update' if instance is not None else 'create'
    if instance is not None:
        instance = FeeStructure.objects.get(pk=instance.pk)     # as saved, not as the form changed it
    payload = fee_payload(form, instance, action)
    from .models import ApprovalRequest, Grade
    term = dict(Grade.TERMS).get(payload['term'], payload['term'])
    if action == 'create':
        summary = f"New fee: {payload['class']} · {term} · {Decimal(payload['amount']):,.2f}"
    else:
        summary = (f"{instance.class_name} · {instance.get_term_display()}: "
                   f"{instance.amount:,.2f} → {Decimal(payload['amount']):,.2f}")
    try:
        req = approvals.submit(request, ApprovalRequest.FEE_CHANGE, summary, payload=payload,
                               reason=request.POST.get('change_reason', ''), amount=Decimal(payload['amount']))
    except approvals.ApprovalError as e:
        messages.error(request, str(e))
        return redirect('record_list', kind='fee-structures')
    messages.success(request, 'Fee saved.' if req.auto_applied else 'Sent to the proprietor for approval. '
                     'The fee changes once it is approved.')
    return redirect('record_list', kind='fee-structures')


def enrollment_history(enrollment):
    """What a pupil did while in this class that year. An enrolment with any of this is kept."""
    student, klass, year = enrollment.student, enrollment.class_name, enrollment.session
    found = []
    grades = Grade.objects.filter(student=student).filter(Q(class_name=klass) | Q(class_name__isnull=True, subject__class_name=klass))
    if year:
        grades = grades.filter(session__in=(year, ''))
    if grades.exists():
        found.append('results')
    if DailyAttendance.objects.filter(student=student, class_name=klass).exists() or \
            Attendance.objects.filter(student=student, subject__class_name=klass).exists():
        found.append('attendance')
    if FeePayment.objects.filter(student=student, fee_structure__class_name=klass).exists():
        found.append('payments')
    return found


def protected_reason(error):
    """A plain list of what still points at a record Django refused to delete."""
    names = sorted({obj._meta.verbose_name_plural for obj in error.protected_objects})
    return ', '.join(names[:4]) or 'other records'


@login_required
def record_delete(request, kind, pk):
    cfg = get_record_config(request, kind)
    obj = get_object_or_404(cfg['model'], pk=pk)
    if kind == 'payments':
        return redirect('payment_void', pk=obj.pk)          # receipts are voided, never deleted
    if kind == 'fee-structures' and request.method == 'POST':
        if obj.feepayment_set.exists():
            messages.error(request, 'Payments have been recorded against this fee, so it is kept.')
            return redirect('record_list', kind=kind)
        from .models import ApprovalRequest
        req = approvals.submit(request, ApprovalRequest.FEE_CHANGE, f"Remove fee: {obj}",
                               payload=fee_payload(None, obj, 'delete'), amount=obj.amount)
        messages.success(request, 'Fee removed.' if req.auto_applied else 'Sent to the proprietor for approval.')
        return redirect('record_list', kind=kind)
    if cfg.get('archive_not_delete'):
        # A pupil's academic history is never destroyed: "Delete" archives the record.
        if request.method == 'POST':
            from .academics import archive_instead_of_delete
            archive_instead_of_delete(obj, request.user)
            audit(request, 'Archived student', str(obj), 'warning')
            messages.success(request, f"{obj.user.display_name} archived. Their records are kept and can be restored.")
            return redirect('record_list', kind=kind)
        return render(request, 'record_confirm_delete.html', {'object': obj, 'cfg': cfg, 'kind': kind, 'archive': True})
    if cfg.get('delete_user'):
        # Staff and parents are never deleted: who marked a register, entered a result or recorded
        # a receipt stays on the record. "Delete" turns their sign-in off; it can be turned back on.
        person = obj.user
        if person.pk == request.user.pk:
            messages.error(request, "You can't turn off your own account.")
            return redirect('record_list', kind=kind)
        if request.method == 'POST':
            with transaction.atomic():
                person.is_active = not person.is_active
                person.save(update_fields=['is_active'])
                if not person.is_active:
                    person.responsibilities.filter(is_active=True).update(is_active=False, ended_at=timezone.now(),
                                                                         ended_by=request.user)
                audit(request, f"{'Reactivated' if person.is_active else 'Deactivated'} {cfg['singular']}",
                      str(obj), 'warning', changes={'active': (not person.is_active, person.is_active)})
            messages.success(request, f"{person.display_name} can sign in again." if person.is_active else
                             f"{person.display_name} can no longer sign in. Everything they recorded is kept.")
            return redirect('record_list', kind=kind)
        return render(request, 'record_confirm_delete.html', {'object': obj, 'cfg': cfg, 'kind': kind,
                                                              'deactivate': person.is_active,
                                                              'reactivate': not person.is_active})
    if kind == 'enrollments':
        history = enrollment_history(obj)
        if history:
            messages.error(request, f"This enrolment has {', '.join(history)} recorded, so it is kept. "
                           "To move the pupil, change their class or status instead.")
            return redirect('record_list', kind=kind)
    if request.method == 'POST':
        label = str(obj)
        from django.db.models import ProtectedError
        try:
            with transaction.atomic():
                obj.delete()
                audit(request, f"Deleted {cfg['singular']}", label, 'warning')
        except ProtectedError as e:
            messages.error(request, f"This {cfg['singular']} is kept because {protected_reason(e)} are linked to it. "
                           "Mark it inactive instead.")
            return redirect('record_list', kind=kind)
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
        klass = student.current_class if student else None
        return qs.filter(class_name=klass) if klass else qs.none()
    return qs


def check_subject_access(user, subject):
    if user.role == 'teacher' and (not subject.teacher or subject.teacher.user_id != user.id):
        raise PermissionDenied


@role_required('admin', 'teacher')
def subjects_overview(request):
    today = timezone.localdate()
    subjects = list(subjects_for(request.user))
    for s in subjects:
        s.student_count = class_students(s.class_name).count()
        s.takes_attendance = s.class_name.is_jhs
        s.marked_today = s.takes_attendance and Attendance.objects.filter(subject=s, date=today).exists()
    subjects.sort(key=lambda s: (s.class_name.sort_key, s.name))
    return render(request, 'subjects_overview.html', {'subjects': subjects})


# ── Attendance ────────────────────────────────────────────
def parse_date(value):
    from datetime import date as _date
    try:
        return _date.fromisoformat(value) if value else timezone.localdate()
    except ValueError:
        return timezone.localdate()


def can_mark_register(user, klass):
    """Admins, and the class teacher of that class, take the morning register."""
    return user.role == 'admin' or (klass.class_teacher_id and klass.class_teacher.user_id == user.id)


def can_mark_lesson(user, subject):
    """The subject's own teacher marks lesson attendance. Admins can too, for example when the
    teacher is away."""
    if user.role == 'admin':
        return True
    return user.role == 'teacher' and bool(subject.teacher_id) and subject.teacher.user_id == user.id


def attendance_editable(user, day):
    """Teachers keep today's attendance up to date. Earlier days are corrected by the school
    admin, or by the admin approving a teacher's correction request. Nobody saves the future."""
    today = timezone.localdate()
    if day > today:
        return False
    return user.role == 'admin' or day == today


def apply_attendance_change(record, kind, status, note, reason, user):
    """Change a saved entry and keep a copy of what it was. Returns True if anything changed."""
    if record.status == status and record.note == note:
        return False
    AttendanceChange.objects.create(
        kind=kind, daily=record if kind == 'register' else None, lesson=record if kind == 'lesson' else None,
        old_status=record.status, new_status=status, old_note=record.note, new_note=note,
        reason=reason, changed_by=user)
    if record.status != status:
        record.correction_reason = reason
    record.status, record.note, record.marked_by = status, note, user
    record.save()
    return True


def save_attendance(request, kind, students, posted, existing, new_fields, reason):
    """Save a whole register or lesson in one go. New entries record who took them; changed
    entries keep their history. A changed status on an entry that was already saved needs a
    reason, otherwise nothing is saved and None is returned."""
    model = DailyAttendance if kind == 'register' else Attendance
    if not reason and any(st.pk in existing and existing[st.pk].status != posted[st.pk][0] for st in students):
        return None
    created = changed = 0
    now = timezone.now()
    with transaction.atomic():
        for st in students:
            status, note = posted[st.pk]
            rec = existing.get(st.pk)
            if rec is None:
                model.objects.create(**new_fields(st), status=status, note=note,
                                     recorded_by=request.user, recorded_at=now, marked_by=request.user)
                created += 1
            elif kind == 'register' and rec.class_name_id != new_fields(st)['class_name'].pk:
                rec.class_name = new_fields(st)['class_name']
                apply_attendance_change(rec, kind, status, note, reason, request.user) or rec.save()
                changed += 1
            elif apply_attendance_change(rec, kind, status, note, reason, request.user):
                changed += 1
    return created, changed


def register_rows(students, existing, posted=None, extra=None):
    rows = []
    for st in students:
        rec = existing.get(st.pk)
        status, note = (posted[st.pk] if posted else
                        (rec.status, rec.note) if rec else ('present', ''))
        row = {'student': st, 'status': status, 'note': note, 'rec': rec}
        if extra:
            row.update(extra(st, rec))
        rows.append(row)
    return rows


def notify_parents_of_absence(request, student, klass, day, note=''):
    """In-app message to every parent linked to an absent child."""
    sent = 0
    for parent in student.parents.select_related('user'):
        body = (f"{student.user.display_name} was marked absent at the morning register for {klass} "
                f"on {day:%A %d %B %Y}.")
        if note:
            body += f"\n\nNote from school: {note}"
        body += "\n\nIf you know why, please reply to this message so the class teacher can update the register."
        Message.objects.create(sender=request.user, recipient=parent.user,
                               subject=f"Absence: {student.user.first_name} · {day:%d %b}", body=body)
        sent += 1
    return sent


def read_register(request, students, model):
    """Pull status + note for each student out of the posted form."""
    valid = dict(model.STATUS)
    rows = {}
    for st in students:
        status = request.POST.get(f'status_{st.pk}', 'present')
        rows[st.pk] = (status if status in valid else 'present',
                       request.POST.get(f'note_{st.pk}', '').strip()[:120])
    return rows


@role_required('admin', 'teacher')
def attendance_home(request):
    """Pick a class register (all levels) or, for JHS, a subject lesson."""
    user = request.user
    day = parse_date(request.GET.get('date'))
    mode = 'subject' if request.GET.get('mode') == 'subject' else 'class'
    teacher = Teacher.objects.filter(user=user).first()

    classes = Class.objects.select_related('class_teacher__user')
    if user.role == 'teacher':
        classes = classes.filter(class_teacher=teacher) if teacher else classes.none()
    taken = set(DailyAttendance.objects.filter(date=day).values_list('class_name_id', flat=True).distinct())
    registers = []
    for c in sort_classes(classes):
        c.pupils = class_students(c).count()
        c.taken = c.pk in taken
        if c.taken:
            qs = DailyAttendance.objects.filter(class_name=c, date=day)
            c.absent = qs.filter(status='absent').count()
            c.pct = rate(qs)
        registers.append(c)

    lessons = Subject.objects.filter(class_name__level='jhs').select_related('class_name', 'teacher__user')
    if user.role == 'teacher':
        lessons = lessons.filter(teacher=teacher) if teacher else lessons.none()
    marked = set(Attendance.objects.filter(date=day).values_list('subject_id', flat=True).distinct())
    lessons = sorted(lessons, key=lambda s: (s.class_name.sort_key, s.name))
    weekday = day.strftime('%A').lower()
    for s in lessons:
        s.taken = s.pk in marked
        s.period = Timetable.objects.filter(subject=s, day=weekday).order_by('start_time').first()

    # Admin's school-wide view: register completion per level
    levels = []
    if user.role == 'admin':
        for key, label in Class.LEVELS:
            group = [c for c in registers if c.level == key and c.pupils]
            if group:
                levels.append({'label': label, 'done': sum(1 for c in group if c.taken), 'total': len(group)})

    # Admin's monitoring: everyone marked across the school that day, and requests to review.
    totals = None
    if user.role == 'admin':
        totals = {k: 0 for k, _ in DailyAttendance.STATUS}
        for row in DailyAttendance.objects.filter(date=day).values('status').annotate(n=Count('pk')):
            totals[row['status']] = row['n']
    pending = AttendanceCorrection.objects.filter(state=AttendanceCorrection.PENDING)
    if user.role != 'admin':
        pending = pending.filter(requested_by=user)

    return render(request, 'attendance_home.html', {
        'mode': mode, 'day': day, 'registers': registers, 'lessons': lessons, 'levels': levels,
        'is_today': day == timezone.localdate(), 'totals': totals, 'pending_count': pending.count(),
    })


@role_required('admin', 'teacher')
def class_register(request, class_id):
    """Daily morning register for one class, any level from Creche to JHS 3."""
    klass = get_object_or_404(Class.objects.select_related('class_teacher__user'), pk=class_id)
    if not can_mark_register(request.user, klass):
        raise PermissionDenied
    day = parse_date(request.POST.get('date') or request.GET.get('date'))
    students = list(class_students(klass))
    can_edit = attendance_editable(request.user, day)
    existing = {a.student_id: a for a in DailyAttendance.objects.filter(student__in=students, date=day)
                .select_related('recorded_by', 'marked_by').annotate(n_changes=Count('changes'))}
    posted = None

    if request.method == 'POST':
        if day > timezone.localdate():
            messages.error(request, "You can't take a register for a future date.")
            return redirect(f"{request.path}?date={day}")
        if not can_edit:
            messages.error(request, "Registers from earlier days can only be corrected by the school admin. "
                                    "Open a pupil's entry to request a correction.")
            return redirect(f"{request.path}?date={day}")
        posted = read_register(request, students, DailyAttendance)
        reason = request.POST.get('reason', '').strip()[:200]
        before = {pk: rec.status for pk, rec in existing.items()}
        result = save_attendance(request, 'register', students, posted, existing,
                                 lambda st: {'student': st, 'date': day, 'class_name': klass}, reason)
        if result is None:
            messages.error(request, "Nothing was saved yet. This register was already taken, so add a reason "
                                    "for the changes in the box at the bottom, then save again.")
        else:
            created, changed = result
            told = 0
            if request.POST.get('notify_parents') == 'on':
                for st in students:
                    status, note = posted[st.pk]
                    if status == 'absent' and before.get(st.pk) != 'absent':
                        told += notify_parents_of_absence(request, st, klass, day, note)
            absent = sum(1 for v in posted.values() if v[0] == 'absent')
            audit(request, 'Took class register' if not existing else 'Changed class register',
                  f"{klass} · {day} · {absent} absent · {changed} changed" + (f" · {reason}" if reason else ''))
            msg = (f"Register saved for {klass} on {day:%a %d %b}." if created or not changed
                   else f"{changed} change{'s' if changed != 1 else ''} saved for {klass} on {day:%a %d %b}.")
            if existing and not created and not changed:
                msg = "Nothing changed, so there was nothing to save."
            if told:
                msg += f" {told} parent{'s' if told != 1 else ''} told about absences."
            messages.success(request, msg)
            return redirect(f"{request.path}?date={day}")

    recent_days = school_days(5, day - timedelta(days=1))
    history = {}
    for a in DailyAttendance.objects.filter(student__in=students, date__in=recent_days):
        history.setdefault(a.student_id, {})[a.date] = a.status
    rows = register_rows(students, existing, posted,
                         lambda st, rec: {'recent': [history.get(st.pk, {}).get(d) for d in recent_days]})
    counts = {k: sum(1 for r in rows if r['status'] == k) for k, _ in DailyAttendance.STATUS}
    return render(request, 'attendance_register.html', {
        'klass': klass, 'rows': rows, 'date': day.isoformat(), 'day': day, 'already_marked': bool(existing),
        'statuses': DailyAttendance.STATUS, 'counts': counts, 'mode': 'class', 'kind': 'register',
        'future': day > timezone.localdate(), 'can_edit': can_edit,
        'locked': not can_edit and day <= timezone.localdate(),
        'reason': request.POST.get('reason', '') if posted else '',
        'reason_missing': bool(posted) and request.method == 'POST' and not request.POST.get('reason', '').strip(),
    })


@role_required('teacher', 'admin')
def mark_attendance(request, subject_id):
    """Lesson attendance for one JHS subject. Absent-at-register students start as absent."""
    subject = get_object_or_404(Subject.objects.select_related('class_name', 'teacher__user'), pk=subject_id)
    user = request.user
    if not can_mark_lesson(user, subject):
        raise PermissionDenied
    if not subject.class_name.is_jhs:
        messages.info(request, f"{subject.class_name} takes one daily register instead of lesson attendance.")
        if can_mark_register(user, subject.class_name):
            return redirect('class_register', subject.class_name_id)
        return redirect('attendance_home')
    day = parse_date(request.POST.get('date') or request.GET.get('date'))
    can_edit = attendance_editable(user, day)
    students = list(class_students(subject.class_name))
    existing = {a.student_id: a for a in Attendance.objects.filter(subject=subject, date=day)
                .select_related('recorded_by', 'marked_by').annotate(n_changes=Count('changes'))}
    posted = None

    if request.method == 'POST':
        if day > timezone.localdate():
            messages.error(request, "You can't take attendance for a future date.")
            return redirect(f"{request.path}?date={day}")
        if not can_edit:
            messages.error(request, "Lessons from earlier days can only be corrected by the school admin. "
                                    "Open a student's entry to request a correction.")
            return redirect(f"{request.path}?date={day}")
        posted = read_register(request, students, Attendance)
        reason = request.POST.get('reason', '').strip()[:200]
        result = save_attendance(request, 'lesson', students, posted, existing,
                                 lambda st: {'student': st, 'subject': subject, 'date': day}, reason)
        if result is None:
            messages.error(request, "Nothing was saved yet. This lesson was already marked, so add a reason "
                                    "for the changes in the box at the bottom, then save again.")
        else:
            created, changed = result
            audit(request, 'Saved lesson attendance' if not existing else 'Changed lesson attendance',
                  f"{subject} · {day} · {changed} changed" + (f" · {reason}" if reason else ''))
            if existing and not created and not changed:
                messages.success(request, "Nothing changed, so there was nothing to save.")
            else:
                messages.success(request, f"Lesson attendance saved for {day:%a %d %b}.")
            return redirect(f"{request.path}?date={day}")

    morning = dict(DailyAttendance.objects.filter(student__in=students, date=day).values_list('student_id', 'status'))
    premarked = 0
    if not existing and not posted:
        posted = {}
        for st in students:
            am = morning.get(st.pk)
            if am in ('absent', 'excused'):
                posted[st.pk], premarked = (am, ''), premarked + 1
            else:
                posted[st.pk] = ('present', '')
    rows = register_rows(students, existing, posted, lambda st, rec: {
        'morning': morning.get(st.pk),
        'skipped': morning.get(st.pk) in ATTENDED and bool(rec) and rec.status == 'absent'})
    counts = {k: sum(1 for r in rows if r['status'] == k) for k, _ in Attendance.STATUS}
    period = Timetable.objects.filter(subject=subject, day=day.strftime('%A').lower()).order_by('start_time').first()
    return render(request, 'attendance_register.html', {
        'subject': subject, 'klass': subject.class_name, 'rows': rows, 'date': day.isoformat(), 'day': day,
        'already_marked': bool(existing), 'statuses': Attendance.STATUS, 'counts': counts, 'mode': 'subject',
        'kind': 'lesson', 'morning_taken': bool(morning), 'premarked': premarked, 'period': period,
        'future': day > timezone.localdate(), 'can_edit': can_edit,
        'locked': not can_edit and day <= timezone.localdate(),
        'covering': user.role == 'admin' and not (subject.teacher_id and subject.teacher.user_id == user.id),
        'skipped': sum(1 for r in rows if r['skipped']),
        'reason': request.POST.get('reason', '') if request.method == 'POST' else '',
        'reason_missing': request.method == 'POST' and not request.POST.get('reason', '').strip(),
    })


def _parse_mark(raw, top):
    value = Decimal(raw)
    if not Decimal('0') <= value <= Decimal(top):
        raise ValueError
    return value


@role_required('teacher', 'admin')
def enter_grades(request, subject_id):
    """Mark entry for one subject and term. With assessment components set up, a column per
    component and the term result is worked out from the weights; otherwise one score out of
    100. Marks can only change while the result sheet is a draft; once it has been submitted
    once, every change needs a reason and is kept in the mark history."""
    from . import results
    from django.core.exceptions import ValidationError
    from decimal import InvalidOperation
    subject = get_object_or_404(Subject.objects.select_related('class_name'), pk=subject_id)
    check_subject_access(request.user, subject)
    term = request.POST.get('term') or request.GET.get('term') or current_term()
    if term not in dict(Grade.TERMS):
        term = current_term()
    students = list(class_students(subject.class_name).select_related('user'))
    errors = []
    # The academic year the results belong to: the class's own year, else the current one.
    klass = subject.class_name
    year = klass.academic_session.name if klass.academic_session_id else (current_session_name() or '')
    sheet = results.sheet_for(subject, year, term)
    comps = results.components_for(klass.section)
    weighted = any(c.counts_to_term for c in comps)
    reason = request.POST.get('reason', '').strip()

    if request.method == 'POST':
        action = request.POST.get('action', 'save')
        if sheet.is_locked:
            messages.error(request, f"These results are {sheet.get_status_display().lower()}, so marks can't change. "
                           "Ask whoever approves results to reopen them.")
            return redirect(f"{request.path}?term={term}")
        entries = []          # (student, component or None, value, remarks)
        for student in students:
            remarks = request.POST.get(f'remarks_{student.pk}', '').strip()
            if weighted:
                for c in comps:
                    raw = request.POST.get(f'mark_{student.pk}_{c.pk}', '').strip()
                    if raw == '':
                        continue
                    try:
                        entries.append((student, c, _parse_mark(raw, c.out_of), remarks))
                    except (ValueError, InvalidOperation):
                        errors.append(f"{student.user.display_name}: {c.name} must be 0–{c.out_of:g}.")
            else:
                raw = request.POST.get(f'score_{student.pk}', '').strip()
                if raw == '':
                    continue
                try:
                    entries.append((student, None, _parse_mark(raw, 100), remarks))
                except (ValueError, InvalidOperation):
                    errors.append(f"{student.user.display_name}: score must be 0–100.")
        if not errors and sheet.was_submitted and not reason:
            for student, c, value, _ in entries:
                old = Grade.objects.filter(student=student, subject=subject, term=term, session=year,
                                           assessment_type=c.kind if c else 'term',
                                           component_key=str(c.pk) if c else '').first()
                if old and old.score != (value / c.out_of * 100 if c else value).quantize(Decimal('0.01')):
                    errors.append('These results were submitted before. Say why you are changing marks.')
                    break
        if not errors:
            changed = 0
            with transaction.atomic():
                if not sheet.pk:
                    sheet.save()
                touched = {}
                for student, c, value, remarks in entries:
                    if c:
                        _, did = results.record_mark(student=student, subject=subject, session=year, term=term,
                                                     kind=c.kind, component=c, raw=value,
                                                     score=value / c.out_of * 100, user=request.user, reason=reason)
                        touched.setdefault(student.pk, (student, remarks))
                    else:
                        _, did = results.record_mark(student=student, subject=subject, session=year, term=term,
                                                     kind='term', score=value, user=request.user, reason=reason,
                                                     remarks=remarks)
                    changed += did
                for student, remarks in touched.values():
                    marks = {g.component_id: g.raw_score for g in Grade.objects.filter(
                        student=student, subject=subject, session=year, term=term, component__isnull=False)}
                    score = results.term_score(marks, comps)
                    if score is not None:
                        _, did = results.record_mark(student=student, subject=subject, session=year, term=term,
                                                     kind='term', score=score, user=request.user,
                                                     reason=reason or 'Worked out from component marks',
                                                     remarks=remarks)
                audit(request, 'Entered grades', f"{subject} · {dict(Grade.TERMS).get(term)} · {len(entries)} mark(s)",
                      'warning' if changed else 'info')
            if action == 'submit':
                try:
                    results.submit(sheet, request.user, request.POST.get('note', ''))
                    audit(request, 'Submitted results', str(sheet))
                    messages.success(request, 'Marks saved and sent for approval.')
                except ValidationError as e:
                    messages.error(request, f"Marks saved, but not submitted: {' '.join(e.messages)}")
            else:
                messages.success(request, f"{len(entries)} mark(s) saved as a draft.")
            return redirect(f"{request.path}?term={term}")

    marks = {}
    for g in Grade.objects.filter(subject=subject, term=term, session=year):
        marks[(g.student_id, g.component_id if g.component_id else 'term')] = g
    rows = []
    for st in students:
        cells = [(c, marks.get((st.pk, c.pk))) for c in comps] if weighted else []
        rows.append({'student': st, 'cells': cells, 'term': marks.get((st.pk, 'term'))})
    this_term = Grade.objects.filter(subject=subject, term=term, session=year, assessment_type='term')
    avg = this_term.aggregate(a=Avg('score'))['a']
    return render(request, 'grades_enter.html', {
        'subject': subject, 'rows': rows, 'term': term, 'terms': Grade.TERMS, 'errors': errors,
        'class_avg': round(float(avg), 1) if avg is not None else None,
        'sheet': sheet, 'comps': comps, 'weighted': weighted, 'reason': reason,
        'weights_problem': results.weights_problem(comps), 'weight_total': results.weight_total(comps),
        'changes': GradeChange.objects.filter(grade__subject=subject, grade__term=term, grade__session=year)
                   .select_related('grade__student__user', 'changed_by')[:15] if sheet.pk else [],
    })


@role_required('teacher')
def my_students(request):
    teacher = Teacher.objects.filter(user=request.user).first()
    my_class = Class.objects.filter(class_teacher=teacher).first() if teacher else None
    students = class_students(my_class) if my_class else []
    rows = [(s, attendance_pct(s), average_score(s, current_term())) for s in students]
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
        heading = 'My timetable'
    elif user.role in ('student', 'parent'):
        student = student_for_request(request)
        klass = student.current_class
        lessons = lessons.filter(class_name=klass) if klass else lessons.none()
        heading = f"Timetable · {klass}" if klass else 'Timetable'
    else:
        class_id = request.GET.get('class')
        if class_id:
            lessons = lessons.filter(class_name_id=class_id)

    lessons = list(lessons.order_by('start_time'))
    today = timezone.localdate().strftime('%A').lower()
    days = [(key, label, [l for l in lessons if l.day == key], key == today) for key, label in Timetable.DAYS]
    return render(request, 'timetable_week.html', {
        'days': days, 'heading': heading,
        'classes': Class.objects.all() if user.role == 'admin' else None,
        'selected_class': request.GET.get('class', ''),
    })


# ══════════════════════════════════════════════════════════
#   STUDENT RECORDS (student: their own · parent: their child · admin: anyone)
# ══════════════════════════════════════════════════════════
def child_context(request, student):
    if request.user.role == 'parent':
        return {'child': student, 'kids': children_of(request.user)}
    return {}


@role_required('student', 'parent')
def my_grades(request):
    student = student_for_request(request)
    grades = family_grades(Grade.objects.filter(student=student, session__in=(current_session_name() or '', ''))
                           .filter(assessment_type='term')).select_related('subject').order_by('term', 'subject__name')
    by_term = []
    for key, label in Grade.TERMS:
        term_grades = [g for g in grades if g.term == key]
        if term_grades:
            avg = round(sum(float(g.score) for g in term_grades) / len(term_grades), 1)
            by_term.append((key, label, term_grades, avg))
    return render(request, 'my_grades.html', {'by_term': by_term, 'student': student, **child_context(request, student)})


@role_required('student', 'parent')
def my_attendance(request):
    student = student_for_request(request)
    records = DailyAttendance.objects.filter(student=student).select_related('class_name').order_by('-date')
    counts = {key: records.filter(status=key).count() for key, _ in DailyAttendance.STATUS}
    page = Paginator(records, 30).get_page(request.GET.get('page'))
    klass = student.current_class
    by_subject = subject_attendance(student) if klass and klass.is_jhs else []
    missed_lessons = (Attendance.objects.filter(student=student, status='absent').select_related('subject')
                      .order_by('-date')[:10] if by_subject else [])
    return render(request, 'my_attendance.html', {
        'page': page, 'counts': counts, 'pct': attendance_pct(student), 'student': student,
        'by_subject': by_subject, 'missed_lessons': missed_lessons,
        **child_context(request, student),
    })


@role_required('student', 'parent')
def my_fees(request):
    student = student_for_request(request)
    fees = finance.student_fees(student)
    total, paid, balance = fees['net'], fees['paid'], fees['balance']
    klass = student.current_class
    structures = FeeStructure.objects.filter(class_name=klass) if klass else []
    payments = FeePayment.objects.filter(student=student).select_related('fee_structure').order_by('-date')
    return render(request, 'my_fees.html', {
        'total': total, 'paid': paid, 'balance': balance, 'student': student,
        'gross': fees['gross'], 'waived': fees['waived'],
        'waivers': student.fee_waivers.filter(status='approved').select_related('fee_structure__class_name'),
        'pct': round(paid / total * 100) if total else 0,
        'structures': structures, 'payments': payments, **child_context(request, student),
    })


@login_required
def receipt(request, pk):
    payment = get_object_or_404(FeePayment.objects.select_related(
        'student__user', 'fee_structure__class_name', 'recorded_by'), pk=pk)
    user = request.user
    if user.role == 'student' and payment.student.user_id != user.id:
        raise PermissionDenied
    if user.role == 'parent' and not children_of(user).filter(pk=payment.student_id).exists():
        raise PermissionDenied
    if user.role == 'teacher':
        raise PermissionDenied
    total, paid, balance = fee_summary(payment.student)
    return render(request, 'receipt.html', {
        'payment': payment, 'balance': balance,
        'correction': payment.corrections.first(),
        'can_void': not payment.is_void and has_any(user, 'fees.manage'),
        'void_waiting': payment.approval_requests.filter(state='pending').first(),
    })


@role_required('student', 'parent', 'admin')
@feature_required('report_cards')
def report_card(request, pk=None):
    student = student_for_request(request, pk)
    session = AcademicSession.current()
    term = request.GET.get('term') or current_term()
    # A report card is an official document: only published results, whoever opens it.
    grades = family_grades(this_year_grades().filter(student=student, term=term)).select_related('subject').order_by('subject__name')
    from .models import Grade as G
    rows = []
    for g in grades:
        class_avg = this_year_grades().filter(subject=g.subject, term=term).aggregate(a=Avg('score'))['a']
        parts = list(G.objects.filter(student=student, subject=g.subject, term=term, session=g.session,
                                      component__isnull=False).select_related('component'))
        g.parts = [(p.component.name, p.raw_score, p.out_of) for p in parts]
        rows.append((g, round(float(class_avg), 1)))
    average = round(sum(float(g.score) for g in grades) / len(grades), 1) if grades else None
    position, class_size = class_position(student, term, published_only=True)
    return render(request, 'report_card.html', {
        'student': student, 'rows': rows, 'average': average, 'term': term,
        'term_label': dict(Grade.TERMS).get(term, term), 'terms': Grade.TERMS,
        'enrollment': latest_enrollment(student), 'attendance': attendance_pct(student),
        'session': session, 'position': position, 'class_size': class_size,
    })


# ══════════════════════════════════════════════════════════
#   ASSIGNMENTS & HOMEWORK
# ══════════════════════════════════════════════════════════
@role_required('teacher', 'admin')
@feature_required('homework')
def assignments(request):
    subjects = subjects_for(request.user)
    items = Assignment.objects.filter(subject__in=subjects).select_related('subject__class_name') \
        .annotate(n_sub=Count('submissions'), n_marked=Count('submissions', filter=Q(submissions__score__isnull=False)))
    return render(request, 'assignments.html', {'assignments': items})


@role_required('teacher', 'admin')
@feature_required('homework')
def assignment_new(request):
    subjects = subjects_for(request.user)
    form = AssignmentForm(request.POST or None, request.FILES or None, subjects=subjects)
    if request.method == 'POST' and form.is_valid():
        a = form.save(commit=False)
        a.created_by = request.user
        a.save()
        audit(request, 'Set assignment', str(a))
        messages.success(request, 'Assignment posted to the class.')
        return redirect('assignment_detail', pk=a.pk)
    return render(request, 'record_form.html', {'form': form, 'title': 'New assignment',
                                                'subtitle': 'Assignments', 'cancel_url': '/assignments/'})


@role_required('teacher', 'admin')
@feature_required('homework')
def assignment_detail(request, pk):
    assignment = get_object_or_404(Assignment.objects.select_related('subject__class_name'), pk=pk)
    check_subject_access(request.user, assignment.subject)
    students = class_students(assignment.subject.class_name)
    subs = {s.student_id: s for s in assignment.submissions.all()}
    if request.method == 'POST':
        marked = 0
        for sub in subs.values():
            raw = request.POST.get(f'score_{sub.pk}', '').strip()
            if raw:
                try:
                    score = float(raw)
                except ValueError:
                    continue
                sub.score = max(0, min(score, assignment.max_score))
                sub.feedback = request.POST.get(f'feedback_{sub.pk}', '').strip()
                sub.save(update_fields=['score', 'feedback'])
                marked += 1
        messages.success(request, f"{marked} submission(s) marked.")
        return redirect('assignment_detail', pk=pk)
    rows = [(st, subs.get(st.pk)) for st in students]
    return render(request, 'assignment_detail.html', {
        'assignment': assignment, 'rows': rows, 'submitted': len(subs), 'total': len(rows)})


@role_required('student', 'parent')
@feature_required('homework')
def homework(request):
    student = student_for_request(request)
    klass = student.current_class
    items = Assignment.objects.filter(subject__class_name=klass).select_related('subject__teacher__user') if klass else []
    subs = {s.assignment_id: s for s in Submission.objects.filter(student=student)}
    rows = [(a, subs.get(a.pk)) for a in items]
    return render(request, 'homework.html', {'rows': rows, 'student': student, **child_context(request, student)})


@role_required('student')
@feature_required('homework')
def submit_assignment(request, pk):
    student = get_object_or_404(Student, user=request.user)
    assignment = get_object_or_404(Assignment, pk=pk, subject__class_name=student.current_class)
    sub = Submission.objects.filter(assignment=assignment, student=student).first()
    if sub and sub.score is not None:
        messages.info(request, 'This work has already been marked.')
        return redirect('homework')
    form = SubmissionForm(request.POST or None, request.FILES or None,
                          instance=sub or Submission(assignment=assignment, student=student))
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Your work was handed in.')
        return redirect('homework')
    return render(request, 'record_form.html', {
        'form': form, 'title': assignment.title, 'subtitle': f"{assignment.subject} · due {assignment.due_date:%a %d %b}",
        'intro': assignment.instructions, 'cancel_url': '/homework/', 'submit_label': 'Hand in'})


# ══════════════════════════════════════════════════════════
#   ANNOUNCEMENTS & MESSAGES
# ══════════════════════════════════════════════════════════
@login_required
def announcements(request):
    items = Announcement.for_user(request.user).select_related('author')
    page = Paginator(items, 15).get_page(request.GET.get('page'))
    return render(request, 'announcements.html', {
        'page': page, 'can_post': request.user.role in ('admin', 'teacher')})


def can_manage_announcement(user, a):
    """Admins manage every announcement; teachers manage their own."""
    return user.role == 'admin' or (user.role == 'teacher' and a.author_id == user.pk)


@role_required('admin', 'teacher')
def announcement_edit(request, pk):
    a = get_object_or_404(Announcement, pk=pk)
    if not can_manage_announcement(request.user, a):
        raise PermissionDenied
    form = AnnouncementForm(request.POST or None, instance=a, user=request.user)
    if request.method == 'POST' and form.is_valid():
        form.save()
        audit(request, 'Edited announcement', a.title)
        messages.success(request, 'Announcement updated.')
        return redirect('announcements')
    return render(request, 'record_form.html', {'form': form, 'title': 'Edit announcement',
                                                'subtitle': 'Announcements', 'cancel_url': '/announcements/',
                                                'submit_label': 'Save changes',
                                                'delete_url': f'/announcements/{a.pk}/delete/'})


@role_required('admin', 'teacher')
def announcement_delete(request, pk):
    a = get_object_or_404(Announcement, pk=pk)
    if not can_manage_announcement(request.user, a):
        raise PermissionDenied
    if request.method == 'POST':
        title = a.title
        a.delete()
        audit(request, 'Deleted announcement', title, 'warning')
        messages.success(request, 'Announcement deleted.')
        return redirect('announcements')
    return render(request, 'confirm_delete.html', {
        'thing': 'announcement', 'object': a.title, 'cancel_url': '/announcements/'})


@role_required('admin', 'teacher')
def announcement_new(request):
    form = AnnouncementForm(request.POST or None, user=request.user)
    if request.method == 'POST' and form.is_valid():
        a = form.save(commit=False)
        a.author = request.user
        a.save()
        audit(request, 'Posted announcement', a.title)
        messages.success(request, 'Announcement posted.')
        return redirect('announcements')
    return render(request, 'record_form.html', {'form': form, 'title': 'New announcement',
                                                'subtitle': 'Announcements', 'cancel_url': '/announcements/',
                                                'submit_label': 'Post'})


def allowed_recipients(user):
    """Who each role may write to."""
    users = User.objects.filter(is_active=True).exclude(pk=user.pk)
    if user.role in ('admin', 'owner', 'head', 'coordinator'):
        return users.order_by('role', 'first_name')
    admins = Q(role__in=('admin', 'owner', 'head', 'coordinator'))
    if user.role == 'accountant':
        return users.filter(admins | Q(role__in=('accountant', 'parent'))).order_by('role', 'first_name')
    if user.role == 'teacher':
        subjects = Subject.objects.filter(teacher__user=user)
        classes = Class.objects.filter(Q(subjects__in=subjects) | Q(class_teacher__user=user)).distinct()
        students = Student.objects.filter(enrollment__class_name__in=classes)
        return users.filter(admins | Q(role__in=('teacher', 'accountant')) |
                            Q(parent__children__in=students) | Q(student__in=students)).distinct().order_by('role', 'first_name')
    if user.role == 'parent':
        kids = children_of(user)
        classes = Class.objects.filter(enrollment__student__in=kids)
        return users.filter(admins | Q(role='accountant') | Q(teacher__subject__class_name__in=classes) |
                            Q(teacher__class__in=classes)).distinct().order_by('role', 'first_name')
    student = Student.objects.filter(user=user).first()
    klass = student.current_class if student else None
    return users.filter(Q(teacher__subject__class_name=klass) | Q(teacher__class=klass)).distinct() if klass else users.none()


@login_required
def inbox(request):
    box = request.GET.get('box', 'inbox')
    q = request.GET.get('q', '').strip()
    is_admin = request.user.role == 'admin'
    if box == 'all' and is_admin:
        qs = Message.objects.select_related('sender', 'recipient')
    elif box == 'sent':
        qs = Message.objects.filter(sender=request.user).select_related('recipient')
    else:
        box = 'inbox'
        qs = Message.objects.filter(recipient=request.user).select_related('sender')
    if q:
        qs = qs.filter(Q(subject__icontains=q) | Q(body__icontains=q) |
                       Q(sender__first_name__icontains=q) | Q(sender__last_name__icontains=q) |
                       Q(recipient__first_name__icontains=q) | Q(recipient__last_name__icontains=q))
    page = Paginator(qs, 20).get_page(request.GET.get('page'))
    return render(request, 'inbox.html', {'page': page, 'box': box, 'q': q, 'is_admin': is_admin})


def can_manage_message(user, msg):
    """Admins can edit or delete any message; everyone else only what they sent."""
    return user.role == 'admin' or msg.sender_id == user.pk


@login_required
def message_edit(request, pk):
    msg = get_object_or_404(Message.objects.select_related('sender', 'recipient'), pk=pk)
    if not can_manage_message(request.user, msg):
        raise PermissionDenied
    form = MessageEditForm(request.POST or None, instance=msg)
    if request.method == 'POST' and form.is_valid():
        form.save()
        audit(request, 'Edited message', f"{msg.subject} ({msg.sender.display_name} → {msg.recipient.display_name})")
        messages.success(request, 'Message updated.')
        return redirect('message_detail', pk=msg.pk)
    return render(request, 'record_form.html', {
        'form': form, 'title': 'Edit message',
        'subtitle': f"{msg.sender.display_name} → {msg.recipient.display_name}",
        'cancel_url': f'/messages/{msg.pk}/', 'submit_label': 'Save changes',
        'delete_url': f'/messages/{msg.pk}/delete/'})


@login_required
def message_delete(request, pk):
    msg = get_object_or_404(Message.objects.select_related('sender', 'recipient'), pk=pk)
    if not can_manage_message(request.user, msg):
        raise PermissionDenied
    if request.method == 'POST':
        label = f"{msg.subject} ({msg.sender.display_name} → {msg.recipient.display_name})"
        msg.delete()
        audit(request, 'Deleted message', label, 'warning')
        messages.success(request, 'Message deleted.')
        return redirect(f"/messages/?box={'all' if request.user.role == 'admin' else 'sent'}")
    return render(request, 'confirm_delete.html', {
        'thing': 'message', 'object': msg.subject, 'cancel_url': f'/messages/{msg.pk}/',
        'note': 'It disappears for both the sender and the recipient.'})


@login_required
def message_new(request):
    recipients = allowed_recipients(request.user)
    initial = {}
    reply_to = None
    if request.GET.get('reply'):
        reply_to = get_object_or_404(Message, pk=request.GET['reply'], recipient=request.user)
        initial = {'recipient': reply_to.sender_id,
                   'subject': reply_to.subject if reply_to.subject.startswith('Re:') else f"Re: {reply_to.subject}"}
    elif request.GET.get('to'):
        initial = {'recipient': request.GET['to']}
    form = MessageForm(request.POST or None, initial=initial, recipients=recipients)
    if request.method == 'POST' and form.is_valid():
        msg = form.save(commit=False)
        msg.sender = request.user
        msg.reply_to = reply_to
        msg.save()
        messages.success(request, f"Message sent to {msg.recipient.display_name}.")
        return redirect('inbox')
    return render(request, 'record_form.html', {
        'form': form, 'title': 'New message', 'subtitle': 'Messages', 'cancel_url': '/messages/',
        'submit_label': 'Send', 'empty_note': None if recipients.exists() else
        "There's no one you can message yet. Ask the school office to link you to a class."})


@login_required
def message_detail(request, pk):
    msg = get_object_or_404(Message.objects.select_related('sender', 'recipient'), pk=pk)
    if request.user not in (msg.sender, msg.recipient) and request.user.role != 'admin':
        raise PermissionDenied
    if msg.recipient == request.user and not msg.read_at:
        msg.read_at = timezone.now()
        msg.save(update_fields=['read_at'])
    thread = []
    root = msg
    while root.reply_to_id and len(thread) < 20:
        root = root.reply_to
        thread.append(root)
    return render(request, 'message_detail.html', {'msg': msg, 'thread': list(reversed(thread)),
                                                   'can_manage': can_manage_message(request.user, msg)})


# ══════════════════════════════════════════════════════════
#   GHANA CARD VERIFICATION
# ══════════════════════════════════════════════════════════
@login_required
def verify_identity(request):
    user = request.user
    existing = IdentityVerification.objects.filter(user=user).first()
    required = id_verification_required(user)
    can_submit = not existing or existing.status in (IdentityVerification.REJECTED, IdentityVerification.PENDING)

    if request.method == 'POST' and request.POST.get('action') == 'recheck' and existing \
            and existing.status == IdentityVerification.PENDING:
        run_check(existing)
        audit(request, 'Re-ran Ghana Card check', existing.get_status_display())
        return redirect('verify_identity')

    form = None
    if can_submit:
        form = IdentityForm(request.POST or None, request.FILES or None,
                            instance=existing or IdentityVerification(user=user))
        if request.method == 'POST' and form.is_valid():
            v = form.save(commit=False)
            v.user = user
            v.consent_at = timezone.now()
            v.reason, v.reviewed_by, v.reviewed_at = '', None, None
            v.save()
            result = run_check(v)
            audit(request, 'Submitted Ghana Card', f"{v.masked_number} · {v.get_status_display()}")
            if v.status == IdentityVerification.VERIFIED:
                messages.success(request, 'Your Ghana Card is verified. Welcome aboard.')
                return redirect_by_role(user)
            messages.info(request, result.note or 'Submitted.')
            return redirect('verify_identity')

    return render(request, 'identity/verify.html', {
        'verification': existing, 'form': form, 'required': required,
        'step': 3 if existing and existing.status == IdentityVerification.VERIFIED else 2,
    })


@role_required('admin')
def identity_queue(request):
    status = request.GET.get('status', IdentityVerification.REVIEW)
    qs = IdentityVerification.objects.select_related('user', 'reviewed_by')
    counts = dict(qs.values('status').annotate(n=Count('id')).values_list('status', 'n'))
    unverified = User.objects.filter(role__in=User.STAFF_ROLES, is_superuser=False, identity__isnull=True) \
        .order_by('role', 'first_name')
    q = request.GET.get('q', '').strip()
    items = qs.filter(status=status) if status != 'missing' else qs.none()
    if q:
        items = items.filter(Q(user__first_name__icontains=q) | Q(user__last_name__icontains=q) | Q(card_number__icontains=q))
    return render(request, 'identity/queue.html', {
        'items': items, 'status': status, 'counts': counts, 'statuses': IdentityVerification.STATUS,
        'unverified': unverified, 'q': q,
    })


@role_required('admin')
def identity_review(request, pk):
    v = get_object_or_404(IdentityVerification.objects.select_related('user'), pk=pk)
    reject_form = RejectForm(request.POST or None)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action in ('approve', 'reject') and v.user_id == request.user.id:
            audit(request, 'Blocked self-approval of Ghana Card', v.user.display_name, 'warning')
            messages.error(request, "You can't approve or reject your own Ghana Card. Another admin must do it.")
            return redirect('identity_review', pk=pk)
        if action == 'approve':
            v.status, v.reason = IdentityVerification.VERIFIED, ''
            v.reviewed_by, v.reviewed_at = request.user, timezone.now()
            v.save()
            audit(request, 'Approved Ghana Card', f"{v.user.display_name} · {v.masked_number}")
            messages.success(request, f"{v.user.display_name} is verified.")
            return redirect('identity_queue')
        if action == 'reject' and reject_form.is_valid():
            v.status, v.reason = IdentityVerification.REJECTED, reject_form.cleaned_data['reason']
            v.reviewed_by, v.reviewed_at = request.user, timezone.now()
            v.save()
            audit(request, 'Rejected Ghana Card', f"{v.user.display_name} · {v.reason}", 'warning')
            messages.success(request, f"{v.user.display_name} was asked to resubmit.")
            return redirect('identity_queue')
        if action == 'recheck':
            run_check(v)
            audit(request, 'Re-ran Ghana Card check', f"{v.user.display_name} · {v.get_status_display()}")
            return redirect('identity_review', pk=pk)
    return render(request, 'identity/review.html', {'v': v, 'reject_form': reject_form})


def _send_file(f, download=True):
    if not f:
        raise Http404
    try:
        handle = f.open('rb')
    except (FileNotFoundError, OSError):
        raise Http404
    response = FileResponse(handle, as_attachment=download, filename=f.name.rsplit('/', 1)[-1].split('-', 1)[-1])
    response['Cache-Control'] = 'private, no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


def _can_see_class_work(user, klass, subject):
    """Admins, the subject's teacher, pupils in the class and their parents."""
    if user.role == 'admin':
        return True
    if user.role == 'teacher':
        return bool(subject.teacher and subject.teacher.user_id == user.id) or \
            bool(klass and klass.class_teacher and klass.class_teacher.user_id == user.id)
    in_class = class_students(klass) if klass else Student.objects.none()
    if user.role == 'student':
        return in_class.filter(user=user).exists()
    if user.role == 'parent':
        return in_class.filter(pk__in=children_of(user).values('pk')).exists()
    return False


@login_required
def assignment_file(request, pk):
    """Homework attachment: only people who can see that homework, in that school."""
    a = get_object_or_404(Assignment.objects.select_related('subject__class_name', 'subject__teacher'), pk=pk)
    if not _can_see_class_work(request.user, a.subject.class_name, a.subject):
        raise PermissionDenied
    return _send_file(a.attachment)


@login_required
def submission_file(request, pk):
    """A pupil's handed-in work: the pupil, their parents, the subject teacher and admins."""
    s = get_object_or_404(Submission.objects.select_related('assignment__subject__teacher', 'student'), pk=pk)
    user = request.user
    subject = s.assignment.subject
    allowed = (user.role == 'admin'
               or (user.role == 'teacher' and subject.teacher and subject.teacher.user_id == user.id)
               or (user.role == 'student' and s.student.user_id == user.id)
               or (user.role == 'parent' and children_of(user).filter(pk=s.student_id).exists()))
    if not allowed:
        raise PermissionDenied
    return _send_file(s.file)


def _can_see_photo(user, owner):
    """Profile photos (including pupils' photos): the person themselves, school staff, and a
    pupil's own parents. Other pupils and parents can't open them."""
    if owner == user:
        return True
    if user.role in ('admin', 'teacher', 'accountant'):
        return True
    if user.role == 'parent' and owner.role == 'student':
        return children_of(user).filter(user=owner).exists()
    return False


def media_file(request, path):
    """Everything under /media/. School logos are public (the sign-in page shows them).
    Profile photos are looked up by their owner in the current school, then checked with
    _can_see_photo. Homework files go through assignment_file / submission_file instead,
    and Ghana Card photos are never in /media/."""
    from django.core.files.storage import default_storage
    parts = path.split('/')
    if '..' in parts or '' in parts or '\\' in path:
        raise Http404
    is_logo = len(parts) == 4 and parts[0] == 'schools' and parts[2] == 'logo'
    is_photo = (len(parts) == 4 and parts[0] == 'schools' and parts[2] == 'profile_pics') or \
               (len(parts) == 2 and parts[0] == 'profile_pics')          # photos uploaded before multi-school
    if is_logo:
        if not School.objects.filter(slug=parts[1], logo=path).exists():
            raise Http404
    elif is_photo:
        if not request.user.is_authenticated:
            raise Http404
        owner = User.objects.filter(profile_pic=path).first()           # only this school's users
        if owner is None or not _can_see_photo(request.user, owner):
            raise Http404
    else:
        raise Http404
    if not default_storage.exists(path):
        raise Http404
    response = FileResponse(default_storage.open(path, 'rb'))
    response['Cache-Control'] = 'private, max-age=3600'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@login_required
def identity_image(request, pk, which):
    """Serves an ID photo only to admins and to its owner. Never cached."""
    v = get_object_or_404(IdentityVerification, pk=pk)
    if request.user.role != 'admin' and request.user != v.user:
        raise PermissionDenied
    if which not in ('card_front', 'card_back', 'selfie'):
        raise Http404
    f = getattr(v, which)
    if not f:
        raise Http404
    response = FileResponse(f.open('rb'))
    response['Cache-Control'] = 'private, no-store'
    return response


# ══════════════════════════════════════════════════════════
#   SECURITY & AUDIT (admin)
# ══════════════════════════════════════════════════════════
@role_required('admin')
def security_settings(request):
    settings_obj = SchoolSettings.load()
    form = SchoolSettingsForm(request.POST or None, instance=settings_obj)
    if request.method == 'POST' and form.is_valid():
        form.save()
        audit(request, 'Changed security settings', ', '.join(form.changed_data) or 'no changes', 'warning')
        messages.success(request, 'Settings saved.')
        return redirect('security_settings')
    level = request.GET.get('level', '')
    logs = AuditLog.objects.select_related('actor')
    if level:
        logs = logs.filter(level=level)
    q = request.GET.get('q', '').strip()
    if q:
        logs = logs.filter(Q(action__icontains=q) | Q(detail__icontains=q) | Q(actor__username__icontains=q))
    page = Paginator(logs, 25).get_page(request.GET.get('page'))
    staff = User.objects.filter(role__in=User.STAFF_ROLES)
    return render(request, 'security.html', {
        'form': form, 'page': page, 'level': level, 'q': q,
        'locked': User.objects.filter(locked_until__gt=timezone.now()),
        'staff_total': staff.count(),
        'staff_2fa': staff.filter(two_factor_enabled=True).count(),
        'staff_verified': staff.filter(identity__status=IdentityVerification.VERIFIED).count(),
    })


@role_required('admin')
@require_POST
def unlock_user(request, pk):
    user = get_object_or_404(User, pk=pk)
    user.locked_until, user.failed_login_count = None, 0
    user.save(update_fields=['locked_until', 'failed_login_count'])
    audit(request, 'Unlocked account', user.username, 'warning')
    messages.success(request, f"{user.display_name} can sign in again.")
    return redirect('security_settings')


@role_required('admin')
@require_POST
def reset_two_factor(request, pk):
    user = get_object_or_404(User, pk=pk)
    from .permissions import is_owner
    if is_owner(user) and not is_owner(request.user):
        messages.error(request, "Only the proprietor can reset a proprietor's 2-step sign-in.")
        return redirect(request.POST.get('next') or 'security_settings')
    user.two_factor_enabled, user.totp_secret = False, ''
    user.save(update_fields=['two_factor_enabled', 'totp_secret'])
    user.backup_codes.all().delete()
    audit(request, 'Reset 2-step sign-in', user.username, 'warning')
    messages.success(request, f"2-step sign-in reset for {user.display_name}. They'll set it up again at next sign-in if required.")
    return redirect(request.POST.get('next') or 'security_settings')


# ══════════════════════════════════════════════════════════
#   REPORTS & PROFILE
# ══════════════════════════════════════════════════════════
@login_required
def reports(request):
    # Fee balances need the financial-reports permission; attendance needs academic reports.
    if not request.user.can('reports.financial'):
        raise PermissionDenied
    show_attendance = request.user.can('reports.academic')      # accountants work with fees only
    rows = []
    for student in Student.objects.select_related('user').order_by('user__last_name'):
        f = finance.student_fees(student)
        rows.append({
            'student': student, 'class': student.current_class or '—',
            'attendance': attendance_pct(student) if show_attendance else None,
            'total': f['net'], 'waived': f['waived'], 'paid': f['paid'], 'balance': f['balance'],
        })
    flt = request.GET.get('filter', '')
    if flt == 'owing':
        rows = [r for r in rows if r['balance'] > 0]
    if request.GET.get('export') == 'csv':
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="balances.csv"'
        w = csv.writer(response)
        w.writerow(['Student', 'Admission No.', 'Class'] + (['Attendance %'] if show_attendance else [])
                   + ['Fees', 'Waived', 'Paid', 'Balance'])
        for r in rows:
            att = [r['attendance'] if r['attendance'] is not None else ''] if show_attendance else []
            w.writerow([r['student'].user.display_name, r['student'].admission_number, r['class']] + att
                       + [r['total'], r['waived'], r['paid'], r['balance']])
        return response
    return render(request, 'reports.html', {'rows': rows, 'filter': flt, 'show_attendance': show_attendance})


@login_required
def profile(request):
    form = ProfileForm(request.POST or None, request.FILES or None, instance=request.user)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Profile updated.')
        return redirect('profile')
    return render(request, 'profile.html', {
        'form': form,
        'verification': IdentityVerification.objects.filter(user=request.user).first(),
        'two_factor_required': two_factor_required(request.user),
        'backup_left': request.user.backup_codes.filter(used_at__isnull=True).count(),
    })


# ── Friendly error pages ──────────────────────────────────
def permission_denied(request, exception=None):
    return render(request, '403.html', status=403)


def page_not_found(request, exception=None):
    return render(request, '404.html', status=404)
