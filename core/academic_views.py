"""
Pages for the academic structure, student lifecycle, promotion, longitudinal student
history and staff permissions. Logic lives in core/academics.py and core/permissions.py.
"""
import csv
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Avg, Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import academics, structure
from .academics import LifecycleError
from .forms import AwardForm, LifecycleForm, ResponsibilityForm, TermReportForm
from .models import (
    AcademicSession, Class, DailyAttendance, Enrollment, Grade, PermissionGrant, PromotionBatch,
    PromotionDecision, StaffResponsibility, Student, StudentStatusChange, StudentTermReport, User,
)
from .permissions import (
    LEADERSHIP_KINDS, LABELS, SENSITIVE, effective_permissions, is_owner, forget, grouped, has_perm, permission_required,
    sections_for,
)
from .security import audit
from .views import children_of, selected_child


# ══════════════════════════════════════════════════════════
#   LEADERSHIP DASHBOARD
# ══════════════════════════════════════════════════════════
@permission_required('dashboard.school')
def leadership_dashboard(request):
    user = request.user
    session = AcademicSession.current()
    perms = effective_permissions(user)
    limit = None if 'students.view_all' in perms else sections_for(user)
    enrolled = Enrollment.objects.exclude(status__in=Enrollment.LEFT).filter(student__status__in=Student.IN_CLASS)
    if session:
        enrolled = enrolled.filter(session=session.name)
    sections = []
    for code, label in structure.SECTIONS:
        if limit is not None and code not in limit:
            continue
        in_section = enrolled.filter(class_name__section=code)
        pupils = in_section.values('student').distinct().count()
        grades = Grade.objects.filter(assessment_type='term', class_name__section=code)
        if session:
            grades = grades.filter(session=session.name, term=session.current_term)
        avg = grades.aggregate(a=Avg('score'))['a']
        since = timezone.localdate() - timedelta(days=30)
        att = academics.attendance_rate(DailyAttendance.objects.filter(class_name__section=code, date__gte=since))
        classes = Class.objects.filter(section=code, is_active=True).filter(
            Q(academic_session=session) | Q(academic_session__isnull=True)).count() if session else \
            Class.objects.filter(section=code, is_active=True).count()
        if pupils or classes:
            sections.append({'code': code, 'label': label, 'pupils': pupils, 'classes': classes,
                             'average': round(avg, 1) if avg is not None else None, 'attendance': att})
    year_start = session.start_date if session and session.start_date else timezone.localdate() - timedelta(days=365)
    leavers = (StudentStatusChange.objects.filter(new_status__in=Student.LEFT, effective_date__gte=year_start)
               .values('new_status').annotate(n=Count('pk')))
    return render(request, 'leadership/dashboard.html', {
        'session': session, 'sections': sections,
        'leavers': {r['new_status']: r['n'] for r in leavers},
        'left_total': sum(r['n'] for r in leavers if r['new_status'] != Student.GRADUATED),
        'on_roll': Student.objects.filter(status__in=Student.ON_ROLL).count() if limit is None else None,
        'waiting': PromotionBatch.objects.filter(state=PromotionBatch.SUBMITTED).select_related('from_class', 'from_session', 'to_session')
                   if 'promotion.approve' in perms else [],
        'drafts': PromotionBatch.objects.filter(state__in=(PromotionBatch.DRAFT, PromotionBatch.RETURNED)).count()
                  if 'promotion.manage' in perms else None,
        'recent_changes': StudentStatusChange.objects.select_related('student__user', 'changed_by')[:8]
                          if perms & {'students.view_all', 'students.lifecycle'} else [],
        'money': _leader_money(request.user, perms),
    })


def _leader_money(user, perms):
    """Fee collection, debtors, expenses and requests waiting, for a proprietor's dashboard."""
    from . import approvals, finance
    if not perms & {'reports.financial', 'finance.approve'}:
        return None
    _rows, debt = finance.debtors() if 'reports.financial' in perms else ([], {})
    return {
        'fees': finance.year_totals() if 'reports.financial' in perms else None,
        'over_90': debt.get('d90'), 'expenses': finance.expense_summary(),
        'to_approve': approvals.pending_for(user).count() if 'finance.approve' in perms else None,
    }


# ══════════════════════════════════════════════════════════
#   STUDENT DIRECTORY AND PROFILE
# ══════════════════════════════════════════════════════════
@login_required
def student_directory(request):
    user = request.user
    if user.role in ('student', 'parent'):
        return redirect('my_history')
    qs = academics.visible_students(user).select_related('user')
    if not qs.exists() and not effective_permissions(user) & {'students.view_all', 'students.view_section', 'students.view_assigned'}:
        raise PermissionDenied
    q = request.GET.get('q', '').strip()
    if q:
        qs = qs.filter(Q(user__first_name__icontains=q) | Q(user__last_name__icontains=q) |
                       Q(admission_number__icontains=q) | Q(student_id__icontains=q))
    status = request.GET.get('status', '')
    if status == 'left':
        qs = qs.filter(status__in=Student.LEFT)
    elif status in dict(Student.STATUSES):
        qs = qs.filter(status=status)
    elif status != 'all':
        qs = qs.filter(status__in=Student.ON_ROLL)
    section = request.GET.get('section', '')
    if section in structure.SECTION_LABELS:
        qs = qs.filter(enrollment__class_name__section=section).distinct()
    page = Paginator(qs.order_by('user__last_name', 'user__first_name'), 30).get_page(request.GET.get('page'))
    return render(request, 'students/directory.html', {
        'page': page, 'q': q, 'status': status, 'section': section,
        'statuses': Student.STATUSES, 'sections': structure.SECTIONS,
    })


def _filters(request):
    f = {k: request.GET.get(k, '').strip() for k in ('session', 'term', 'class', 'subject', 'assessment')}
    f['exams'] = request.GET.get('exams') == '1'
    if f['term'] not in dict(Grade.TERMS):
        f['term'] = ''
    if f['assessment'] not in dict(Grade.ASSESSMENT_TYPES):
        f['assessment'] = ''
    if f['class'] and not f['class'].isdigit():
        f['class'] = ''
    return f


def _render_profile(request, student):
    user = request.user
    filters = _filters(request)
    family = user.role in ('student', 'parent')
    data = academics.history(student, filters, published_only=family)
    perms = effective_permissions(user)
    is_staff = user.role in User.STAFF_ROLES
    ctx = {
        'student': student, 'h': data, 'filters': filters, 'options': academics.filter_options(student, published_only=family),
        'is_staff': is_staff,
        'can_lifecycle': 'students.lifecycle' in perms and student.school_id == user.school_id,
        'actions': academics.available_actions(student) if 'students.lifecycle' in perms else [],
        'can_comment': 'students.comment' in perms,
        'can_award': 'students.awards' in perms,
        'can_export': 'records.export' in perms,
        'filtered': any(v for v in filters.values()),
    }
    if user.role == 'parent':
        ctx.update({'child': student, 'kids': children_of(user)})
    return render(request, 'students/profile.html', ctx)


@login_required
def student_profile(request, pk):
    student = get_object_or_404(Student.objects.select_related('user', 'final_class'), pk=pk)
    if not academics.can_view_student(request.user, student):
        raise Http404
    if request.user.role in User.STAFF_ROLES:
        audit(request, 'Opened student history', student.user.display_name)
    return _render_profile(request, student)


@login_required
def my_history(request):
    """A student's own history, or a parent's selected child (only their linked children)."""
    user = request.user
    if user.role == 'student':
        student = get_object_or_404(Student, user=user)
    elif user.role == 'parent':
        student, _ = selected_child(request)
        if not student:
            raise Http404("No children are linked to your account yet.")
    else:
        return redirect('student_directory')
    if student.status == Student.ARCHIVED:
        raise Http404
    return _render_profile(request, student)


@permission_required('records.export')
def student_transcript(request, pk):
    student = get_object_or_404(Student, pk=pk)
    if not academics.can_view_student(request.user, student):
        raise Http404
    data = academics.history(student)
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="transcript-{student.admission_number or student.pk}.csv"'
    w = csv.writer(response)
    w.writerow(['Student', student.user.display_name, 'Admission No.', student.admission_number,
                'Status', student.get_status_display()])
    w.writerow([])
    w.writerow(['Academic year', 'Class', 'Enrolled', 'Outcome', 'Ended'])
    for e in data['enrolments']:
        w.writerow([e.session, e.class_name.name, e.date_enrolled, e.get_status_display(), e.ended_on or ''])
    w.writerow([])
    w.writerow(['Academic year', 'Class', 'Term', 'Assessment', 'Subject', 'Score', 'Grade', 'Remarks'])
    for row in data['term_rows']:
        for g in row['grades']:
            w.writerow([row['session'], row['class'].name, row['term_label'], row['assessment_label'],
                        g.subject.name, g.score, g.grade_letter, g.remarks])
    audit(request, 'Exported transcript', student.user.display_name)
    return response


# ══════════════════════════════════════════════════════════
#   LIFECYCLE, COMMENTS AND AWARDS
# ══════════════════════════════════════════════════════════
@permission_required('students.lifecycle')
def student_lifecycle(request, pk):
    student = get_object_or_404(Student.objects.select_related('user'), pk=pk)
    actions = academics.available_actions(student)
    form = LifecycleForm(request.POST or None, actions=actions, initial={'action': request.GET.get('action')})
    if request.method == 'POST' and form.is_valid():
        d = form.cleaned_data
        try:
            academics.change_status(student, d['action'], request.user, when=d['effective_date'],
                                    reason=d['reason'], destination=d['destination_school'])
        except LifecycleError as e:
            form.add_error(None, str(e))
        else:
            audit(request, 'Changed student status', f"{student.user.display_name} · {student.get_status_display()}",
                  'warning' if d['action'] in ('archive', 'withdraw', 'transfer') else 'info')
            messages.success(request, f"{student.user.display_name} is now {student.get_status_display().lower()}.")
            return redirect('student_profile', pk=student.pk)
    return render(request, 'record_form.html', {
        'form': form, 'title': f"Change status · {student.user.display_name}",
        'subtitle': f"Now {student.get_status_display()}",
        'intro': 'Nothing is deleted. The change is added to the pupil\'s history with your name and the date.',
        'cancel_url': f"/students/{student.pk}/", 'submit_label': 'Save change',
        'empty_note': None if actions else 'No changes are possible from this status.',
    })


@permission_required('students.comment')
def term_report_edit(request, pk):
    student = get_object_or_404(Student.objects.select_related('user'), pk=pk)
    if not academics.can_view_student(request.user, student):
        raise Http404
    session = request.GET.get('session') or request.POST.get('session') or (
        AcademicSession.current().name if AcademicSession.current() else '')
    term = request.GET.get('term') or request.POST.get('term') or (
        AcademicSession.current().current_term if AcademicSession.current() else 'term1')
    instance = StudentTermReport.objects.filter(student=student, session=session, term=term).first()
    can_head = has_perm(request.user, 'promotion.approve')
    form = TermReportForm(request.POST or None, instance=instance, can_head=can_head,
                          initial={'session': session, 'term': term})
    if request.method == 'POST' and form.is_valid():
        report = form.save(commit=False)
        report.student = student
        report.recorded_by = request.user
        enrolment = Enrollment.objects.filter(student=student, session=report.session).first()
        report.class_name = enrolment.class_name if enrolment else None
        existing = StudentTermReport.objects.filter(student=student, session=report.session, term=report.term).first()
        if existing and existing.pk != report.pk:
            report.pk = existing.pk
            if not can_head:
                report.head_comment = existing.head_comment
        report.save()
        audit(request, 'Saved term comments', f"{student.user.display_name} · {report.session} {report.get_term_display()}")
        messages.success(request, 'Comments saved.')
        return redirect('student_profile', pk=student.pk)
    return render(request, 'record_form.html', {
        'form': form, 'title': f"Term comments · {student.user.display_name}", 'subtitle': 'Student history',
        'cancel_url': f"/students/{student.pk}/",
    })


@permission_required('students.awards')
def award_add(request, pk):
    student = get_object_or_404(Student.objects.select_related('user'), pk=pk)
    if not academics.can_view_student(request.user, student):
        raise Http404
    current = AcademicSession.current()
    form = AwardForm(request.POST or None, initial={'session': current.name if current else '',
                                                    'awarded_on': timezone.localdate()})
    if request.method == 'POST' and form.is_valid():
        award = form.save(commit=False)
        award.student, award.recorded_by = student, request.user
        award.save()
        audit(request, 'Recorded award', f"{student.user.display_name} · {award.title}")
        messages.success(request, 'Award recorded.')
        return redirect('student_profile', pk=student.pk)
    return render(request, 'record_form.html', {
        'form': form, 'title': f"Record an award · {student.user.display_name}", 'subtitle': 'Student history',
        'cancel_url': f"/students/{student.pk}/",
    })


# ══════════════════════════════════════════════════════════
#   PROMOTION
# ══════════════════════════════════════════════════════════
@permission_required('promotion.manage', 'promotion.approve')
def promotion_list(request):
    batches = PromotionBatch.objects.select_related('from_class', 'from_session', 'to_session', 'created_by',
                                                    'approved_by').annotate(n=Count('decisions'))
    sessions = list(AcademicSession.objects.order_by('-name'))
    return render(request, 'promotion/list.html', {
        'batches': batches, 'sessions': sessions,
        'classes': sorted(Class.objects.filter(is_active=True).select_related('academic_session'),
                          key=lambda c: (c.journey_order, c.name)),
        'current': AcademicSession.current(),
        'can_manage': has_perm(request.user, 'promotion.manage'),
    })


@require_POST
@permission_required('promotion.manage')
def promotion_new(request):
    from_s = get_object_or_404(AcademicSession, pk=request.POST.get('from_session'))
    to_s = get_object_or_404(AcademicSession, pk=request.POST.get('to_session'))
    klass = get_object_or_404(Class, pk=request.POST.get('class'))
    try:
        batch = academics.start_batch(from_s, to_s, klass, request.user)
    except LifecycleError as e:
        messages.error(request, str(e))
        return redirect('promotion_list')
    audit(request, 'Started promotion list', str(batch))
    return redirect('promotion_detail', pk=batch.pk)


@permission_required('promotion.manage', 'promotion.approve')
def promotion_detail(request, pk):
    batch = get_object_or_404(PromotionBatch.objects.select_related('from_class', 'from_session', 'to_session'), pk=pk)
    user = request.user
    decisions = list(batch.decisions.select_related('student__user', 'target_class__academic_session')
                     .order_by('student__user__last_name', 'student__user__first_name'))
    targets = sorted(Class.objects.filter(is_active=True).filter(
        Q(academic_session=batch.to_session) | Q(academic_session__isnull=True)).select_related('academic_session'),
        key=lambda c: (c.journey_order, c.name))
    action = request.POST.get('action')
    if request.method == 'POST':
        try:
            if action in ('save', 'submit'):
                if not (batch.editable and has_perm(user, 'promotion.manage')):
                    raise PermissionDenied
                valid_targets = {str(c.pk): c for c in targets}
                for d in decisions:
                    choice = request.POST.get(f'decision_{d.pk}', '')
                    d.decision = choice if choice in dict(PromotionDecision.DECISIONS) else ''
                    d.target_class = valid_targets.get(request.POST.get(f'target_{d.pk}', ''))
                    if d.decision in (PromotionDecision.GRADUATE, PromotionDecision.LEAVE):
                        d.target_class = None
                    d.note = request.POST.get(f'note_{d.pk}', '')[:200]
                    d.save()
                if action == 'submit':
                    academics.submit_batch(batch, user)
                    audit(request, 'Sent promotion list for approval', str(batch))
                    batch.refresh_from_db()
                    messages.success(request, 'Promotions applied.' if batch.state == PromotionBatch.APPLIED
                                     else 'Sent for approval.')
                else:
                    messages.success(request, 'Saved.')
            elif action == 'approve':
                academics.apply_batch(batch, user)
                audit(request, 'Approved promotion list', str(batch), 'warning')
                messages.success(request, 'Approved. Pupils are enrolled for ' + batch.to_session.name + '.')
            elif action == 'return':
                if not has_perm(user, 'promotion.approve'):
                    raise PermissionDenied
                academics.return_batch(batch, user, request.POST.get('review_note', ''))
                audit(request, 'Returned promotion list', str(batch))
                messages.success(request, 'Returned for changes.')
        except LifecycleError as e:
            messages.error(request, str(e))
        return redirect('promotion_detail', pk=batch.pk)
    return render(request, 'promotion/detail.html', {
        'batch': batch, 'decisions': decisions, 'targets': targets, 'choices': PromotionDecision.DECISIONS,
        'errors': academics.batch_errors(batch) if batch.editable else [],
        'can_edit': batch.editable and has_perm(user, 'promotion.manage'),
        'can_approve': batch.state == PromotionBatch.SUBMITTED and has_perm(user, 'promotion.approve'),
        'counts': {k: sum(1 for d in decisions if d.decision == k) for k, _ in PromotionDecision.DECISIONS},
    })


# ══════════════════════════════════════════════════════════
#   STAFF PERMISSIONS
# ══════════════════════════════════════════════════════════
@permission_required('users.permissions')
def staff_permissions(request):
    staff = (User.objects.filter(role__in=User.STAFF_ROLES).order_by('role', 'last_name', 'first_name')
             .prefetch_related('responsibilities'))
    rows = [{'user': u, 'perms': sorted(effective_permissions(u)),
             'extra': [r for r in u.responsibilities.all() if r.is_active]} for u in staff]
    return render(request, 'permissions/staff.html', {'rows': rows})


@permission_required('users.permissions')
def user_permissions(request, pk):
    me = request.user
    person = get_object_or_404(User, pk=pk, role__in=User.STAFF_ROLES)
    can_lead = has_perm(me, 'leadership.appoint')
    if person.pk == me.pk:
        messages.info(request, "You can't change your own permissions. Ask another administrator.")
        return redirect('staff_permissions')
    if person.role in ('admin', 'owner') and me.role not in ('admin', 'owner'):
        raise PermissionDenied
    # Only a proprietor can change a proprietor's access.
    if is_owner(person) and not is_owner(me):
        messages.error(request, "Only the proprietor can change a proprietor's access.")
        return redirect('staff_permissions')
    form = ResponsibilityForm(request.POST if request.POST.get('action') == 'add_resp' else None)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'save_grants':
            for code in LABELS:
                choice = request.POST.get(f'perm_{code}', 'default')
                if code in SENSITIVE and not can_lead:
                    continue
                if choice == 'default':
                    PermissionGrant.objects.filter(user=person, code=code).delete()
                elif choice in ('allow', 'deny'):
                    PermissionGrant.objects.update_or_create(user=person, code=code, defaults={
                        'allow': choice == 'allow', 'granted_by': me})
            forget(person)
            audit(request, 'Changed staff permissions', person.display_name, 'warning')
            messages.success(request, 'Permissions saved.')
            return redirect('user_permissions', pk=person.pk)
        if action == 'add_resp' and form.is_valid():
            if form.cleaned_data['kind'] in LEADERSHIP_KINDS and not can_lead:
                raise PermissionDenied
            resp = form.save(commit=False)
            resp.user, resp.granted_by = person, me
            resp.save()
            audit(request, 'Gave a responsibility', f"{person.display_name} · {resp}", 'warning')
            messages.success(request, 'Responsibility added.')
            return redirect('user_permissions', pk=person.pk)
        if action == 'end_resp':
            resp = get_object_or_404(StaffResponsibility, pk=request.POST.get('resp'), user=person, is_active=True)
            if resp.kind in LEADERSHIP_KINDS and not can_lead:
                raise PermissionDenied
            resp.is_active, resp.ended_at, resp.ended_by = False, timezone.now(), me
            resp.save()
            audit(request, 'Ended a responsibility', f"{person.display_name} · {resp}", 'warning')
            messages.success(request, 'Responsibility ended. Its history is kept.')
            return redirect('user_permissions', pk=person.pk)
    grants = {g.code: g for g in PermissionGrant.objects.filter(user=person)}
    effective = effective_permissions(person)
    groups = [(group, [{'code': c, 'label': l, 'grant': grants.get(c), 'on': c in effective,
                        'locked': c in SENSITIVE and not can_lead}
                       for c, l in items]) for group, items in grouped()]
    return render(request, 'permissions/user.html', {
        'person': person, 'groups': groups, 'form': form,
        'responsibilities': StaffResponsibility.objects.filter(user=person).select_related('granted_by', 'ended_by'),
    })
