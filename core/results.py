"""Results: weighted calculation, the approval workflow and what families can see.

How a term result is worked out
    A school sets up assessment components (class exercises, homework, quizzes, tests, mid-term,
    exam, ...) with a weight and a "marked out of". A pupil's term result is
        sum over the counting components of (mark / out of) x weight
    The counting weights for a section must total exactly 100% before results are submitted,
    approved or published. Components that don't count (usually mock exams) are recorded and
    reported but left out of the term result. With no components, a teacher enters the term
    result as one percentage, as before.

Who does what
    draft      the subject teacher (or an administrator) enters and saves marks
    submitted  the teacher hands the sheet in; marks are locked
    approved   someone with results.approve (not the person who submitted it) checks it,
               or returns it to draft with a note
    published  someone with results.publish releases it; only now do students and parents see it
    A published or approved sheet can be reopened with a reason. Every move is a
    ResultSheetEvent and every changed mark a GradeChange.
"""
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from .models import AssessmentComponent, Grade, GradeChange, GradingScale, ResultSheet, ResultSheetEvent, Student
from .permissions import effective_permissions, sections_for

HUNDRED = Decimal('100')
TWO_DP = Decimal('0.01')


# ── What families see ─────────────────────────────────────
def published(qs):
    """Only marks on a published result sheet. Use for anything a student or parent sees."""
    sheets = ResultSheet.objects.filter(subject=OuterRef('subject'), session=OuterRef('session'),
                                        term=OuterRef('term'), status=ResultSheet.PUBLISHED)
    return qs.filter(Exists(sheets))


def family_view(user):
    return getattr(user, 'role', '') in ('student', 'parent')


# ── Components and weights ────────────────────────────────
def components_for(section, include_inactive=False):
    """The section's own components if it has any, otherwise the school-wide ones."""
    qs = AssessmentComponent.objects.all() if include_inactive else AssessmentComponent.objects.filter(is_active=True)
    own = qs.filter(section=section) if section else qs.none()
    return list(own if own.exists() else qs.filter(section=''))


def weight_total(components):
    return sum((c.weight for c in components if c.counts_to_term and c.is_active), Decimal('0'))


def weights_problem(components):
    """None when the weights are fine, else a sentence saying what's wrong."""
    counting = [c for c in components if c.counts_to_term and c.is_active]
    if not counting:
        return None                       # single-score entry: nothing to add up
    total = weight_total(counting)
    if total != HUNDRED:
        shown = f"{total.normalize():f}" if total == total.to_integral() else f"{total:f}"
        return f"The assessment weights add up to {shown.rstrip('0').rstrip('.') if '.' in shown else shown}%, not 100%. Fix them under Grading set-up."
    return None


def scheme_snapshot(section, school_id):
    comps = components_for(section)
    return {
        'components': [{'name': c.name, 'kind': c.kind, 'weight': str(c.weight), 'out_of': str(c.out_of),
                        'counts': c.counts_to_term} for c in comps],
        'bands': [[m, l, r] for m, l, r in GradingScale.bands_for(school_id, section)],
        'taken_at': timezone.now().isoformat(),
    }


def term_score(marks, components):
    """marks: {component_id: raw mark or None}. Returns the weighted percentage, or None while
    any counting component is still missing."""
    total = Decimal('0')
    for c in components:
        if not (c.counts_to_term and c.is_active):
            continue
        raw = marks.get(c.pk)
        if raw is None:
            return None
        total += (Decimal(raw) / c.out_of) * c.weight
    return total.quantize(TWO_DP, ROUND_HALF_UP)


# ── Saving marks with history ─────────────────────────────
def record_mark(*, student, subject, session, term, kind, score, user, reason='', component=None,
                raw=None, remarks=None):
    """Create or update one mark. A changed mark keeps who, when and why in GradeChange."""
    lookup = dict(student=student, subject=subject, session=session, term=term, assessment_type=kind,
                  component_key=str(component.pk) if component else '')
    grade = Grade.objects.filter(**lookup).first()
    score = Decimal(score).quantize(TWO_DP, ROUND_HALF_UP)
    if grade is None:
        grade = Grade(**{k: v for k, v in lookup.items() if k != 'component_key'}, component=component,
                      class_name=subject.class_name, score=score, raw_score=raw,
                      out_of=component.out_of if component else None, recorded_by=user,
                      remarks=remarks or '')
        grade.save()
        return grade, False
    changed = grade.score != score
    old_score, old_letter = grade.score, grade.grade_letter
    grade.score, grade.raw_score = score, raw
    grade.out_of = component.out_of if component else grade.out_of
    if remarks is not None:
        grade.remarks = remarks
    if changed:
        grade.recorded_by = user
    grade.save()
    if changed:
        GradeChange.objects.create(grade=grade, old_score=old_score, new_score=grade.score, old_letter=old_letter,
                                   new_letter=grade.grade_letter, reason=reason, changed_by=user)
    return grade, changed


# ── The sheet and its workflow ────────────────────────────
def sheet_for(subject, session, term, create=False):
    sheet = ResultSheet.objects.filter(subject=subject, session=session, term=term).first()
    if sheet is None:
        sheet = ResultSheet(subject=subject, session=session, term=term)
        if create:
            sheet.save()
    return sheet


def can_approve(user, sheet):
    perms = effective_permissions(user)
    if 'results.approve' not in perms:
        return False
    if user.role in ('admin', 'owner') or 'students.view_all' in perms:
        return True
    return sheet.subject.class_name.section in sections_for(user)   # coordinators: their sections


def can_publish(user, sheet=None):
    return 'results.publish' in effective_permissions(user)


def can_enter(user, subject):
    if user.role == 'admin':
        return True
    return user.role == 'teacher' and subject.teacher_id and subject.teacher.user_id == user.id


def _move(sheet, to_status, user, note=''):
    event = ResultSheetEvent.objects.create(sheet=sheet, from_status=sheet.status, to_status=to_status,
                                            note=note, by=user)
    sheet.status = to_status
    return event


def check_complete(sheet):
    """Every pupil with any mark must have every counting component, so nobody gets a term
    result calculated from half their marks."""
    from .views import class_students
    klass = sheet.subject.class_name
    comps = components_for(klass.section)
    counting = [c for c in comps if c.counts_to_term]
    if not counting:
        return []
    missing = []
    for student in class_students(klass).select_related('user'):
        marks = {g.component_id for g in Grade.objects.filter(student=student, subject=sheet.subject,
                                                               session=sheet.session, term=sheet.term,
                                                               component__isnull=False)}
        if marks and any(c.pk not in marks for c in counting):
            missing.append(student.user.display_name)
    return missing


def recalculate(sheet, user, reason='Recalculated with the current weights and grading scale'):
    """Work every pupil's term result out again from their component marks. Changed results
    are logged. Only for draft and submitted sheets."""
    klass = sheet.subject.class_name
    comps = components_for(klass.section)
    if not any(c.counts_to_term for c in comps):
        return 0
    changed = 0
    by_student = {}
    for g in Grade.objects.filter(subject=sheet.subject, session=sheet.session, term=sheet.term, component__isnull=False):
        by_student.setdefault(g.student_id, {})[g.component_id] = g.raw_score
    for student_id, marks in by_student.items():
        score = term_score(marks, comps)
        if score is None:
            continue
        current = Grade.objects.filter(student_id=student_id, subject=sheet.subject, session=sheet.session,
                                       term=sheet.term, assessment_type='term', component_key='').first()
        if current is not None and current.score == score:
            continue
        record_mark(student=Student.objects.get(pk=student_id), subject=sheet.subject, session=sheet.session,
                    term=sheet.term, kind='term', score=score, user=user, reason=reason)
        changed += 1
    return changed


@transaction.atomic
def submit(sheet, user, note=''):
    if not can_enter(user, sheet.subject):
        raise PermissionDenied
    if sheet.status != ResultSheet.DRAFT:
        raise ValidationError('Only a draft can be submitted.')
    problem = weights_problem(components_for(sheet.subject.class_name.section))
    if problem:
        raise ValidationError(problem)
    missing = check_complete(sheet)
    if missing:
        raise ValidationError(f"Some marks are missing for {', '.join(missing[:5])}"
                              f"{' and others' if len(missing) > 5 else ''}.")
    if not sheet.pk:
        sheet.save()
    recalculate(sheet, user)
    if not Grade.objects.filter(subject=sheet.subject, session=sheet.session, term=sheet.term,
                                assessment_type='term').exists():
        raise ValidationError('There are no term results to submit yet.')
    _move(sheet, ResultSheet.SUBMITTED, user, note)
    sheet.was_submitted, sheet.submitted_by, sheet.submitted_at = True, user, timezone.now()
    sheet.save()


@transaction.atomic
def approve(sheet, user, note=''):
    if not can_approve(user, sheet):
        raise PermissionDenied
    if sheet.status != ResultSheet.SUBMITTED:
        raise ValidationError('Only submitted results can be approved.')
    if sheet.submitted_by_id == user.pk:
        raise ValidationError('Someone other than the person who submitted these results has to approve them.')
    problem = weights_problem(components_for(sheet.subject.class_name.section))
    if problem:
        raise ValidationError(problem)
    _move(sheet, ResultSheet.APPROVED, user, note)
    sheet.approved_by, sheet.approved_at = user, timezone.now()
    sheet.scheme = scheme_snapshot(sheet.subject.class_name.section, sheet.school_id)
    sheet.save()


@transaction.atomic
def return_to_draft(sheet, user, note):
    """An approver sends submitted results back, or a sheet is reopened after approval or
    publication. Always needs a note; a reopened published sheet disappears from families'
    view until it's published again."""
    if not note.strip():
        raise ValidationError('Say why the results are going back to the teacher.')
    if sheet.status == ResultSheet.SUBMITTED:
        allowed = can_approve(user, sheet)
    elif sheet.status in (ResultSheet.APPROVED, ResultSheet.PUBLISHED):
        allowed = can_publish(user, sheet) or (sheet.status == ResultSheet.APPROVED and can_approve(user, sheet))
    else:
        raise ValidationError('These results are already a draft.')
    if not allowed:
        raise PermissionDenied
    _move(sheet, ResultSheet.DRAFT, user, note)
    sheet.save()


@transaction.atomic
def publish(sheet, user, note=''):
    if not can_publish(user, sheet):
        raise PermissionDenied
    if sheet.status != ResultSheet.APPROVED:
        raise ValidationError('Results have to be approved before they are published.')
    problem = weights_problem(components_for(sheet.subject.class_name.section))
    if problem:
        raise ValidationError(problem)
    _move(sheet, ResultSheet.PUBLISHED, user, note)
    sheet.published_by, sheet.published_at = user, timezone.now()
    sheet.save()
