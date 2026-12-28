"""
Student lifecycle, promotion and longitudinal academic history.

Rules kept everywhere in this file:
  * Nothing here deletes a record. Leaving, graduating and archiving only change a status.
  * Promotion closes last year's enrolment and creates a new one; it never edits last year's class.
  * Results are only averaged within one kind of assessment (see Grade.ASSESSMENT_TYPES).
"""
from collections import OrderedDict
from decimal import Decimal

from django.db import transaction
from django.db.models import Avg, Q
from django.utils import timezone
from django.utils.html import escape
from django.utils.safestring import mark_safe

from . import structure
from .models import (
    AcademicSession, AcademicTerm, Attendance, Class, DailyAttendance, Enrollment, Grade, Parent,
    PromotionBatch, PromotionDecision, SchoolSettings, Student, StudentAward, StudentStatusChange,
    StudentTermReport, Subject,
)
from .permissions import effective_permissions, sections_for

TERM_LABELS = dict(Grade.TERMS)
TERM_ORDER = {key: i for i, (key, _) in enumerate(Grade.TERMS)}
ATTENDED = ('present', 'late')


class LifecycleError(Exception):
    """A status change or promotion that isn't allowed. The message is shown to the user."""


# ══════════════════════════════════════════════════════════
#   WHO MAY SEE A STUDENT'S RECORDS
# ══════════════════════════════════════════════════════════
def teacher_class_ids(user):
    """Classes a teacher teaches a subject in, or is class teacher of."""
    ids = set(Subject.objects.filter(teacher__user=user).values_list('class_name_id', flat=True))
    ids |= set(Class.objects.filter(class_teacher__user=user).values_list('pk', flat=True))
    return ids


def visible_students(user):
    """Students this user may open the academic profile of (a queryset)."""
    qs = Student.objects.all()
    if user.role == 'student':
        return qs.filter(user=user)
    if user.role == 'parent':
        parent = Parent.objects.filter(user=user).first()
        return parent.children.all() if parent else qs.none()
    perms = effective_permissions(user)
    if not perms & {'students.view_all', 'students.view_section', 'students.view_assigned'}:
        return qs.none()
    if 'records.view_archived' not in perms:
        qs = qs.exclude(status=Student.ARCHIVED)
    if 'students.view_all' in perms:
        return qs
    cond = Q(pk__in=[])
    if 'students.view_section' in perms:
        sections = sections_for(user)
        if sections:
            cond |= Q(pk__in=_current_enrolments().filter(class_name__section__in=sections).values('student_id'))
    if 'students.view_assigned' in perms:
        classes = teacher_class_ids(user)
        if classes:
            cond |= Q(pk__in=_current_enrolments().filter(class_name_id__in=classes).values('student_id'))
    return qs.filter(cond)


def _current_enrolments():
    session = AcademicSession.current()
    qs = Enrollment.objects.exclude(status__in=Enrollment.LEFT)
    return qs.filter(session=session.name) if session else qs


def can_view_student(user, student):
    if not user.is_authenticated or user.school_id is None or user.school_id != student.school_id:
        return False
    if user.role in ('student', 'parent') and student.status == Student.ARCHIVED:
        return False
    return visible_students(user).filter(pk=student.pk).exists()


# ══════════════════════════════════════════════════════════
#   LIFECYCLE
# ══════════════════════════════════════════════════════════
# action -> (new status, allowed from, enrolment status to close the current enrolment with)
ACTIONS = OrderedDict([
    ('admit',     (Student.ACTIVE,      (Student.APPLICANT,), None)),
    ('suspend',   (Student.SUSPENDED,   (Student.ACTIVE, Student.PROMOTED, Student.REPEATING), None)),
    ('reinstate', (Student.ACTIVE,      (Student.SUSPENDED, Student.WITHDRAWN, Student.TRANSFERRED), None)),
    ('transfer',  (Student.TRANSFERRED, Student.ON_ROLL, Enrollment.TRANSFERRED)),
    ('withdraw',  (Student.WITHDRAWN,   Student.ON_ROLL + (Student.APPLICANT,), Enrollment.WITHDRAWN)),
    ('graduate',  (Student.GRADUATED,   Student.ON_ROLL, Enrollment.COMPLETED)),
    ('archive',   (Student.ARCHIVED,    Student.LEFT + (Student.APPLICANT,), None)),
    ('restore',   (None,                (Student.ARCHIVED,), None)),
])
ACTION_LABELS = {
    'admit': 'Admit (applicant becomes active)', 'suspend': 'Suspend', 'reinstate': 'Reinstate',
    'transfer': 'Transfer to another school', 'withdraw': 'Withdraw', 'graduate': 'Graduate / complete school',
    'archive': 'Archive record', 'restore': 'Restore from archive',
}


def available_actions(student):
    return [(a, ACTION_LABELS[a]) for a, (_, allowed, _) in ACTIONS.items() if student.status in allowed]


def _record_status(student, new_status, user, when, reason='', destination=''):
    old = student.status
    StudentStatusChange.objects.create(student=student, old_status=old, new_status=new_status,
                                       effective_date=when, reason=reason[:200],
                                       destination_school=destination[:120], changed_by=user)
    student.status = new_status
    student.status_changed_at = timezone.now()


@transaction.atomic
def change_status(student, action, user, when=None, reason='', destination=''):
    """Apply a lifecycle action (see ACTIONS). Returns the student. Never deletes anything."""
    if action not in ACTIONS:
        raise LifecycleError('Unknown action.')
    new_status, allowed, close_as = ACTIONS[action]
    if student.status not in allowed:
        raise LifecycleError(f"A {student.get_status_display().lower()} student can't be given this action.")
    when = when or timezone.localdate()
    if action in ('transfer', 'withdraw') and not reason.strip() and not destination.strip():
        raise LifecycleError('Give a reason or the destination school.')
    if action == 'graduate':
        e = student.current_enrollment
        if not e or not structure.is_final(e.class_name.level, e.class_name.grade_level):
            raise LifecycleError('Only pupils in JHS3 can complete school. Use promotion for other classes.')
    if action == 'restore':
        last = student.status_changes.filter(new_status=Student.ARCHIVED).first()
        new_status = last.old_status if last else Student.WITHDRAWN

    if close_as:
        current = student.current_enrollment
        if current and current.status == Enrollment.ACTIVE:
            current.status, current.ended_on, current.decided_by = close_as, when, user
            current.outcome_note = (reason or destination)[:200]
            current.save()
            student.final_class = current.class_name
        student.left_on = when
        student.leaving_reason = reason[:200]
        if action == 'transfer':
            student.destination_school = destination[:120]

    _record_status(student, new_status, user, when, reason, destination)
    user_fields = []
    if action == 'archive':
        student.archived_at, student.archived_by = timezone.now(), user
        student.user.is_active = False          # can't sign in; records stay
        user_fields = ['is_active']
    elif action == 'restore':
        student.archived_at, student.archived_by = None, None
    elif action in ('reinstate', 'admit'):
        student.left_on, student.leaving_reason, student.destination_school = None, '', ''
        if not student.user.is_active:
            student.user.is_active = True
            user_fields = ['is_active']
    student.save()
    if user_fields:
        student.user.save(update_fields=user_fields)
    return student


def archive_instead_of_delete(student, user):
    """What 'Delete' does for a student: the record is archived, never removed."""
    if student.status == Student.ARCHIVED:
        return student
    with transaction.atomic():
        if student.status in Student.ON_ROLL:
            change_status(student, 'withdraw', user, reason='Removed from the student list')
        return change_status(student, 'archive', user, reason='Removed from the student list')


# ══════════════════════════════════════════════════════════
#   PROMOTION
# ══════════════════════════════════════════════════════════
def find_class(level, grade, session, stream=''):
    """An active class for this level in the academic year, or a class used across years."""
    if level is None:
        return None
    qs = Class.objects.filter(level=level, grade_level=grade, is_active=True)
    for scope in (qs.filter(academic_session=session), qs.filter(academic_session__isnull=True)):
        match = scope.filter(stream__iexact=stream or '').first() if stream else None
        if match:
            return match
        if scope.count() == 1:
            return scope.first()
        if not stream:
            first = scope.filter(stream='').first()
            if first:
                return first
    return None


def year_average(student, session_name, klass=None):
    qs = Grade.objects.filter(student=student, session=session_name, assessment_type='term')
    if klass is not None:
        qs = qs.filter(Q(class_name=klass) | Q(class_name__isnull=True, subject__class_name=klass))
    avg = qs.aggregate(a=Avg('score'))['a']
    return round(Decimal(avg), 1) if avg is not None else None


def attendance_rate(qs):
    counted = qs.exclude(status='excused')
    total = counted.count()
    return round(counted.filter(status__in=ATTENDED).count() / total * 100) if total else None


def year_attendance(student, session, klass):
    qs = DailyAttendance.objects.filter(student=student, class_name=klass)
    if session.start_date and session.end_date:
        qs = qs.filter(date__range=(session.start_date, session.end_date))
    return attendance_rate(qs)


def recommend(student, enrollment, from_session, settings=None):
    """(decision, reason, average, attendance) suggested by the school's rules."""
    settings = settings or SchoolSettings.load()
    klass = enrollment.class_name
    avg = year_average(student, from_session.name, klass)
    att = year_attendance(student, from_session, klass)
    if structure.is_final(klass.level, klass.grade_level):
        if avg is None:
            return PromotionDecision.GRADUATE, 'Final class; no term results recorded, please check.', avg, att
        return PromotionDecision.GRADUATE, f'Completed JHS3 with a year average of {avg}%.', avg, att
    if avg is None:
        return '', 'No term results recorded for this year. Decide manually.', avg, att
    reasons = []
    if avg < settings.promotion_pass_mark:
        reasons.append(f'average {avg}% is below the pass mark of {settings.promotion_pass_mark}%')
    if settings.promotion_min_attendance and att is not None and att < settings.promotion_min_attendance:
        reasons.append(f'attendance {att}% is below {settings.promotion_min_attendance}%')
    if reasons:
        return PromotionDecision.REPEAT, 'Suggested to repeat: ' + '; '.join(reasons) + '.', avg, att
    return PromotionDecision.PROMOTE, f'Year average {avg}% meets the pass mark.', avg, att


def default_target(decision, klass, to_session):
    if decision == PromotionDecision.PROMOTE:
        nxt = structure.next_level(klass.level, klass.grade_level)
        return find_class(*nxt, to_session, klass.stream) if nxt else None
    if decision == PromotionDecision.REPEAT:
        return find_class(klass.level, klass.grade_level, to_session, klass.stream)
    return None


@transaction.atomic
def start_batch(from_session, to_session, klass, user):
    if from_session.pk == to_session.pk:
        raise LifecycleError('Choose a different academic year to promote into.')
    if to_session.name <= from_session.name:
        raise LifecycleError(f'Promote into a later academic year than {from_session.name}.')
    if klass.academic_session_id and klass.academic_session_id != from_session.pk:
        raise LifecycleError(f'{klass.name} is a class for {klass.academic_session.name}.')
    open_batch = PromotionBatch.objects.filter(from_class=klass, from_session=from_session).exclude(
        state=PromotionBatch.APPLIED).first()
    if open_batch:
        return open_batch
    enrolments = (Enrollment.objects.filter(class_name=klass, session=from_session.name, status=Enrollment.ACTIVE)
                  .select_related('student__user'))
    if not enrolments.exists():
        raise LifecycleError(f'Nobody is waiting for a decision in {klass.name} for {from_session.name}.')
    batch = PromotionBatch.objects.create(from_session=from_session, to_session=to_session, from_class=klass,
                                          created_by=user)
    settings = SchoolSettings.load()
    for e in enrolments:
        decision, reason, avg, att = recommend(e.student, e, from_session, settings)
        PromotionDecision.objects.create(
            batch=batch, student=e.student, enrollment=e, recommendation=decision,
            recommendation_reason=reason[:200], average=avg, attendance=att, decision=decision,
            target_class=default_target(decision, klass, to_session))
    return batch


def validate_decision(d, batch):
    klass = batch.from_class
    if not d.decision:
        return f'{d.student.user.display_name}: choose a decision.'
    if d.decision in (PromotionDecision.PROMOTE, PromotionDecision.REPEAT, PromotionDecision.MOVE):
        t = d.target_class
        if t is None:
            return f'{d.student.user.display_name}: choose the class for {batch.to_session.name}.'
        if t.academic_session_id and t.academic_session_id != batch.to_session_id:
            return f'{d.student.user.display_name}: {t.label} is not a {batch.to_session.name} class.'
        if d.decision == PromotionDecision.PROMOTE and t.journey_order <= klass.journey_order:
            return f'{d.student.user.display_name}: promotion must go to a higher class than {klass.name}.'
        if d.decision == PromotionDecision.REPEAT and (t.level, t.grade_level) != (klass.level, klass.grade_level):
            return f'{d.student.user.display_name}: a repeater stays at the {klass.level_code or klass.name} level.'
    if d.decision == PromotionDecision.GRADUATE and not structure.is_final(klass.level, klass.grade_level):
        return f'{d.student.user.display_name}: only JHS3 pupils can complete school.'
    return None


def batch_errors(batch):
    return [e for e in (validate_decision(d, batch) for d in batch.decisions.select_related(
        'student__user', 'target_class__academic_session')) if e]


@transaction.atomic
def submit_batch(batch, user):
    if not batch.editable:
        raise LifecycleError('This list has already been sent.')
    errors = batch_errors(batch)
    if errors:
        raise LifecycleError(' '.join(errors[:5]))
    batch.state, batch.submitted_by, batch.submitted_at = PromotionBatch.SUBMITTED, user, timezone.now()
    batch.save()
    settings = SchoolSettings.load()
    if not settings.require_promotion_approval and user.can('promotion.approve'):
        apply_batch(batch, user)
    return batch


@transaction.atomic
def return_batch(batch, user, note):
    if batch.state != PromotionBatch.SUBMITTED:
        raise LifecycleError('Only a list waiting for approval can be returned.')
    batch.state, batch.review_note = PromotionBatch.RETURNED, note[:200]
    batch.approved_by, batch.approved_at = user, timezone.now()
    batch.save()


@transaction.atomic
def apply_batch(batch, user):
    """Approve the list: close each pupil's enrolment for the old year and enrol them for the new one."""
    batch = PromotionBatch.objects.select_for_update().get(pk=batch.pk)
    if batch.state != PromotionBatch.SUBMITTED:
        raise LifecycleError('Only a list waiting for approval can be approved.')
    if not user.can('promotion.approve'):
        raise LifecycleError('You need the "Approve promotion lists" permission.')
    if SchoolSettings.load().require_promotion_approval and batch.submitted_by_id == user.pk:
        raise LifecycleError('Someone other than the person who sent this list must approve it.')
    errors = batch_errors(batch)
    if errors:
        raise LifecycleError(' '.join(errors[:5]))
    today = timezone.localdate()
    closing = {PromotionDecision.PROMOTE: Enrollment.PROMOTED, PromotionDecision.REPEAT: Enrollment.REPEATED,
               PromotionDecision.MOVE: Enrollment.MOVED, PromotionDecision.GRADUATE: Enrollment.COMPLETED,
               PromotionDecision.LEAVE: Enrollment.WITHDRAWN}
    new_status = {PromotionDecision.PROMOTE: Student.PROMOTED, PromotionDecision.REPEAT: Student.REPEATING,
                  PromotionDecision.MOVE: Student.PROMOTED}
    for d in batch.decisions.select_related('student__user', 'enrollment', 'target_class'):
        old = d.enrollment
        if old.status != Enrollment.ACTIVE:
            continue          # already decided elsewhere (e.g. the pupil transferred out)
        student = d.student
        if d.decision == PromotionDecision.GRADUATE:
            change_status(student, 'graduate', user, when=today, reason=f'Completed {old.class_name.name}')
            continue
        if d.decision == PromotionDecision.LEAVE:
            change_status(student, 'withdraw', user, when=today, reason=d.note or 'Not continuing after promotion')
            continue
        old.status, old.ended_on, old.decided_by, old.outcome_note = closing[d.decision], today, user, d.note[:200]
        old.save()
        new, _ = Enrollment.objects.get_or_create(
            student=student, class_name=d.target_class, session=batch.to_session.name,
            defaults={'promoted_from': old, 'decided_by': user})
        d.new_enrollment = new
        d.save(update_fields=['new_enrollment'])
        if student.status != new_status[d.decision]:
            _record_status(student, new_status[d.decision], user, today,
                           f'{d.get_decision_display()}: {old.class_name.name} → {d.target_class.name}')
            student.save()
    batch.state, batch.approved_by, batch.approved_at = PromotionBatch.APPLIED, user, timezone.now()
    batch.save()
    return batch


# ══════════════════════════════════════════════════════════
#   LONGITUDINAL HISTORY
# ══════════════════════════════════════════════════════════
def _session_sort(name):
    return name or ''


def _term_of_date(day, terms):
    for t in terms:
        if t.start_date <= day <= t.end_date:
            return t.session.name, t.term
    return None


def history(student, filters=None, published_only=False):
    """Everything the student profile shows, filtered by academic year, term, class, subject
    (by name, so Mathematics in Basic 2 and Basic 3 line up), assessment type or examinations only."""
    f = {k: v for k, v in (filters or {}).items() if v}
    enrolments = list(Enrollment.objects.filter(student=student)
                      .select_related('class_name__academic_session', 'promoted_from__class_name', 'decided_by')
                      .order_by('session', 'date_enrolled', 'pk'))
    enrolments.sort(key=lambda e: (_session_sort(e.session), e.class_name.journey_order))

    grades = Grade.objects.filter(student=student).select_related('subject', 'class_name', 'subject__class_name')
    if published_only:                     # students and parents: published results only
        from .results import published
        grades = published(grades)
    if f.get('session'):
        grades = grades.filter(session=f['session'])
    if f.get('term'):
        grades = grades.filter(term=f['term'])
    if f.get('class'):
        grades = grades.filter(Q(class_name_id=f['class']) | Q(class_name__isnull=True, subject__class_name_id=f['class']))
    if f.get('subject'):
        grades = grades.filter(subject__name__iexact=f['subject'])
    if f.get('assessment'):
        grades = grades.filter(assessment_type=f['assessment'])
    if f.get('exams'):
        grades = grades.filter(assessment_type__in=Grade.EXAM_TYPES)
    grades = list(grades)

    # One row per year · class · term · kind of assessment
    rows = OrderedDict()
    for g in grades:
        klass = g.class_name or g.subject.class_name
        key = (g.session, klass.pk, g.term, g.assessment_type)
        row = rows.setdefault(key, {
            'session': g.session or 'Year not recorded', 'session_key': g.session, 'class': klass,
            'term': g.term, 'term_label': TERM_LABELS.get(g.term, g.term),
            'assessment': g.assessment_type, 'assessment_label': g.get_assessment_type_display(),
            'grades': []})
        row['grades'].append(g)
    term_rows = sorted(rows.values(), key=lambda r: (_session_sort(r['session_key']), r['class'].journey_order,
                                                       TERM_ORDER.get(r['term'], 9), r['assessment']))
    reports = {(r.session, r.term): r for r in StudentTermReport.objects.filter(student=student)}
    prev = {}
    for r in term_rows:
        scores = [float(g.score) for g in r['grades']]
        r['average'] = round(sum(scores) / len(scores), 1)
        r['subjects'] = len(scores)
        r['grades'].sort(key=lambda g: g.subject.name)
        r['report'] = reports.get((r['session_key'], r['term']))
        last = prev.get(r['assessment'])          # only compare like with like
        r['change'] = round(r['average'] - last, 1) if last is not None else None
        prev[r['assessment']] = r['average']

    # Subject by subject, across classes and years
    subjects = OrderedDict()
    for g in sorted(grades, key=lambda g: (g.subject.name.lower(), _session_sort(g.session),
                                            TERM_ORDER.get(g.term, 9))):
        s = subjects.setdefault(g.subject.name.strip().title(), {'name': g.subject.name.strip().title(), 'points': {}})
        s['points'].setdefault(g.assessment_type, []).append(g)
    subject_rows = []
    for s in subjects.values():
        kind = 'term' if 'term' in s['points'] else next(iter(s['points']))
        pts = s['points'][kind]
        first, last = float(pts[0].score), float(pts[-1].score)
        trend = None
        if len(pts) >= 2:
            diff = last - float(pts[-2].score)
            trend = 'up' if diff >= 2 else 'down' if diff <= -2 else 'steady'
        subject_rows.append({
            'name': s['name'], 'assessment_label': dict(Grade.ASSESSMENT_TYPES)[kind], 'results': pts,
            'first': first, 'latest': last, 'count': len(pts), 'trend': trend,
            'best': max(float(p.score) for p in pts), 'chart': line_chart(
                [(f"{(p.session or '?')[-4:]} {TERM_LABELS.get(p.term, p.term)[-1]}", float(p.score)) for p in pts],
                height=60, width=220, compact=True),
        })

    # Attendance by term (when term dates are set) or by class
    terms = list(AcademicTerm.objects.select_related('session'))
    att_groups = OrderedDict()
    daily = DailyAttendance.objects.filter(student=student).select_related('class_name').order_by('date')
    if f.get('class'):
        daily = daily.filter(class_name_id=f['class'])
    by_class_session = {e.class_name_id: e.session for e in enrolments}
    for rec in daily:
        st = _term_of_date(rec.date, terms)
        if st:
            key = st
            label = f"{st[0]} · {TERM_LABELS.get(st[1], st[1])}"
        else:
            key = (by_class_session.get(rec.class_name_id, ''), rec.class_name.name)
            label = f"{key[0] or 'Year not recorded'} · {rec.class_name.name}"
        if f.get('session') and key[0] != f['session']:
            continue
        if f.get('term') and st and st[1] != f['term']:
            continue
        g = att_groups.setdefault(key, {'label': label, 'counts': {'present': 0, 'late': 0, 'absent': 0, 'excused': 0}})
        g['counts'][rec.status] = g['counts'].get(rec.status, 0) + 1
    attendance = []
    for g in att_groups.values():
        c = g['counts']
        counted = c['present'] + c['late'] + c['absent']
        g['pct'] = round((c['present'] + c['late']) / counted * 100) if counted else None
        g['days'] = sum(c.values())
        attendance.append(g)

    chart_kind = f.get('assessment') or ('term' if any(r['assessment'] == 'term' for r in term_rows) else
                                         (term_rows[0]['assessment'] if term_rows else 'term'))
    trend_rows = [r for r in term_rows if r['assessment'] == chart_kind]
    first_class = enrolments[0].class_name if enrolments else None

    return {
        'enrolments': enrolments,
        'first_class': first_class,
        'term_rows': term_rows,
        'subject_rows': subject_rows,
        'attendance': attendance,
        'trend_chart': line_chart([(f"{r['session'][-9:]} {r['term_label']}", r['average']) for r in trend_rows]),
        'trend_kind': dict(Grade.ASSESSMENT_TYPES).get(chart_kind, ''),
        'attendance_chart': bar_chart([(g['label'], g['pct']) for g in attendance]),
        'mixed_kinds': len({r['assessment'] for r in term_rows}) > 1,
        'undated_results': sum(1 for g in grades if not g.session),
        'status_changes': list(student.status_changes.select_related('changed_by')),
        'awards': list(StudentAward.objects.filter(student=student)),
        'comments': [r for r in StudentTermReport.objects.filter(student=student).select_related('class_name')
                     if r.teacher_comment or r.head_comment or r.conduct],
        'feedback': [g for g in grades if g.remarks],
        'lesson_attendance': attendance_rate(Attendance.objects.filter(student=student)),
    }


def filter_options(student, published_only=False):
    grades = Grade.objects.filter(student=student)
    if published_only:
        from .results import published
        grades = published(grades)
    sessions = sorted({s for s in grades.values_list('session', flat=True) if s} |
                      set(Enrollment.objects.filter(student=student).values_list('session', flat=True)), reverse=True)
    classes = sorted({e.class_name for e in Enrollment.objects.filter(student=student).select_related('class_name')},
                     key=lambda c: c.journey_order)
    subjects = sorted({n.strip().title() for n in grades.values_list('subject__name', flat=True)})
    return {'sessions': sessions, 'classes': classes, 'subjects': subjects,
            'terms': Grade.TERMS, 'assessments': Grade.ASSESSMENT_TYPES}


# ══════════════════════════════════════════════════════════
#   SIMPLE SVG CHARTS (no JavaScript or outside libraries)
# ══════════════════════════════════════════════════════════
def line_chart(points, width=640, height=180, compact=False):
    """points = [(label, value 0-100)]. Returns safe SVG, or '' with fewer than one point."""
    points = [(l, v) for l, v in points if v is not None]
    if not points:
        return ''
    pad_l, pad_r, pad_t, pad_b = (4, 4, 6, 6) if compact else (34, 12, 14, 34)
    w, h = width - pad_l - pad_r, height - pad_t - pad_b
    n = len(points)
    xs = [pad_l + (w * i / (n - 1) if n > 1 else w / 2) for i in range(n)]
    ys = [pad_t + h * (1 - max(0, min(100, v)) / 100) for _, v in points]
    path = ' '.join(f'{x:.1f},{y:.1f}' for x, y in zip(xs, ys))
    parts = [f'<svg class="chart line-chart" viewBox="0 0 {width} {height}" width="100%" role="img" '
             f'aria-label="Results over time" preserveAspectRatio="none">']
    if not compact:
        for g in (0, 50, 100):
            y = pad_t + h * (1 - g / 100)
            parts.append(f'<line x1="{pad_l}" x2="{width - pad_r}" y1="{y:.1f}" y2="{y:.1f}" class="grid"/>'
                         f'<text x="{pad_l - 6}" y="{y + 4:.1f}" text-anchor="end" class="axis">{g}</text>')
    parts.append(f'<polyline points="{path}" fill="none" stroke="currentColor" stroke-width="2"/>')
    for (label, v), x, y in zip(points, xs, ys):
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3"><title>{escape(label)}: {v}%</title></circle>')
        if not compact and n <= 12:
            parts.append(f'<text x="{x:.1f}" y="{height - 8}" text-anchor="middle" class="axis">{escape(label[-9:])}</text>')
    parts.append('</svg>')
    return mark_safe(''.join(parts))


def bar_chart(points, width=640, height=160):
    points = [(l, v) for l, v in points if v is not None]
    if not points:
        return ''
    pad_b, pad_t = 30, 12
    n = len(points)
    slot = width / n
    bw = min(48, slot * 0.6)
    parts = [f'<svg class="chart bar-chart" viewBox="0 0 {width} {height}" width="100%" role="img" '
             f'aria-label="Attendance by period">']
    for i, (label, v) in enumerate(points):
        bh = (height - pad_b - pad_t) * v / 100
        x = slot * i + (slot - bw) / 2
        y = height - pad_b - bh
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="3">'
                     f'<title>{escape(label)}: {v}%</title></rect>'
                     f'<text x="{x + bw / 2:.1f}" y="{y - 3:.1f}" text-anchor="middle" class="axis">{v}%</text>')
        if n <= 12:
            parts.append(f'<text x="{x + bw / 2:.1f}" y="{height - 10}" text-anchor="middle" class="axis">'
                         f'{escape(label[-12:])}</text>')
    parts.append('</svg>')
    return mark_safe(''.join(parts))
