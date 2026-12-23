"""Attendance oversight: one entry's history, correction requests, and attendance history/reports.

Who can do what (the rules live in views.can_mark_register / can_mark_lesson / attendance_editable):
  * School admin  – every class and lesson, any past day; corrects entries with a reason.
  * Teacher       – their own classes (morning register) and subjects (lessons); today's entries
                    only; asks the admin to correct earlier days.
  * Accountant    – no attendance pages.
  * Student/parent – their own / their linked children's records, on My attendance.
"""
import csv
from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .models import (ATTENDANCE_STATUS, Attendance, AttendanceChange, AttendanceCorrection, Class,
                     DailyAttendance, Subject, Teacher)
from .security import audit
from .views import (apply_attendance_change, attendance_editable, can_mark_lesson, can_mark_register,
                    parse_date, role_required, sort_classes)

KINDS = {'register': DailyAttendance, 'lesson': Attendance}
STATUS_LABELS = dict(ATTENDANCE_STATUS)


def _entry(kind, pk):
    if kind not in KINDS:
        raise Http404
    related = ('student__user', 'class_name', 'recorded_by', 'marked_by') if kind == 'register' else \
              ('student__user', 'subject__class_name', 'subject__teacher__user', 'recorded_by', 'marked_by')
    return get_object_or_404(KINDS[kind].objects.select_related(*related), pk=pk)


def can_view_entry(user, kind, rec):
    """Admins see every entry; teachers only their own class's registers and their own lessons."""
    if kind == 'register':
        return can_mark_register(user, rec.class_name)
    return can_mark_lesson(user, rec.subject)


def _entry_url(kind, rec):
    if kind == 'register':
        return f"/classes/{rec.class_name_id}/register/?date={rec.date}"
    return f"/subjects/{rec.subject_id}/attendance/?date={rec.date}"


@role_required('admin', 'teacher')
def attendance_entry(request, kind, pk):
    """One pupil's entry: who took it and when, every change since, and either a correction
    form (admin, or a teacher on the same day) or a correction request (teacher, earlier days)."""
    rec = _entry(kind, pk)
    user = request.user
    if not can_view_entry(user, kind, rec):
        raise PermissionDenied
    can_edit = attendance_editable(user, rec.date)
    pending = rec.corrections.filter(state=AttendanceCorrection.PENDING)

    if request.method == 'POST':
        status = request.POST.get('status', '')
        note = request.POST.get('note', rec.note).strip()[:120]
        reason = request.POST.get('reason', '').strip()[:200]
        action = request.POST.get('action')
        if status not in STATUS_LABELS:
            messages.error(request, 'Choose a status.')
        elif not reason:
            messages.error(request, 'Give a reason for the correction.')
        elif action == 'correct' and can_edit:
            with transaction.atomic():
                changed = apply_attendance_change(rec, kind, status, note, reason, user)
            if changed:
                audit(request, 'Corrected attendance', f"{rec.student} · {rec.date} · {reason}", 'warning')
                messages.success(request, 'Correction saved. The old entry is kept in the history below.')
            else:
                messages.info(request, 'That is already what the entry says, so nothing changed.')
            return redirect(request.path)
        elif action == 'request' and not can_edit:
            if status == rec.status:
                messages.error(request, 'Choose the status the entry should have instead.')
            elif pending.filter(requested_by=user).exists():
                messages.error(request, 'You already asked for a correction to this entry. The school admin will review it.')
            else:
                AttendanceCorrection.objects.create(
                    kind=kind, daily=rec if kind == 'register' else None, lesson=rec if kind == 'lesson' else None,
                    requested_status=status, reason=reason, requested_by=user)
                audit(request, 'Asked for an attendance correction', f"{rec.student} · {rec.date} · {reason}")
                messages.success(request, 'Correction request sent to the school admin.')
                return redirect(request.path)
        else:
            raise PermissionDenied

    return render(request, 'attendance_entry.html', {
        'rec': rec, 'kind': kind, 'can_edit': can_edit, 'statuses': ATTENDANCE_STATUS,
        'changes': rec.changes.select_related('changed_by'),
        'requests': rec.corrections.select_related('requested_by', 'reviewed_by'),
        'my_pending': pending.filter(requested_by=user).first(),
        'back_url': _entry_url(kind, rec),
    })


@role_required('admin', 'teacher')
def attendance_corrections(request):
    """Admins review teachers' correction requests; teachers see the ones they sent."""
    user = request.user
    qs = AttendanceCorrection.objects.select_related(
        'daily__student__user', 'daily__class_name', 'lesson__student__user', 'lesson__subject__class_name',
        'requested_by', 'reviewed_by')
    if user.role != 'admin':
        qs = qs.filter(requested_by=user)

    if request.method == 'POST':
        if user.role != 'admin':
            raise PermissionDenied
        pk = request.POST.get('pk', '')
        req = get_object_or_404(qs, pk=pk if pk.isdigit() else 0, state=AttendanceCorrection.PENDING)
        note = request.POST.get('review_note', '').strip()[:200]
        rec = req.record
        with transaction.atomic():
            if request.POST.get('action') == 'approve':
                reason = f"Request from {req.requested_by.display_name if req.requested_by else 'a teacher'}: {req.reason}"
                apply_attendance_change(rec, req.kind, req.requested_status, rec.note, reason[:200], user)
                req.state = AttendanceCorrection.APPROVED
                messages.success(request, f"Approved. {rec.student} is now {STATUS_LABELS[req.requested_status].lower()} "
                                          f"on {rec.date:%d %b}.")
            elif request.POST.get('action') == 'decline':
                if not note:
                    messages.error(request, 'Say why you are declining, so the teacher knows.')
                    return redirect(request.path)
                req.state = AttendanceCorrection.DECLINED
                messages.success(request, 'Request declined.')
            else:
                raise PermissionDenied
            req.reviewed_by, req.reviewed_at, req.review_note = user, timezone.now(), note
            req.save()
        audit(request, f"{req.get_state_display()} attendance correction", f"{rec.student} · {rec.date}")
        return redirect(request.path)

    pending = [r for r in qs.filter(state=AttendanceCorrection.PENDING)]
    done = qs.exclude(state=AttendanceCorrection.PENDING)[:30]
    return render(request, 'attendance_corrections.html', {'pending': pending, 'done': done})


def _allowed_scope(user):
    """The classes (morning register) and JHS subjects (lessons) this person may look at."""
    classes = Class.objects.all()
    subjects = Subject.objects.filter(class_name__level='jhs').select_related('class_name')
    if user.role == 'teacher':
        teacher = Teacher.objects.filter(user=user).first()
        classes = classes.filter(class_teacher=teacher) if teacher else classes.none()
        subjects = subjects.filter(teacher=teacher) if teacher else subjects.none()
    return classes, subjects


@role_required('admin', 'teacher')
def attendance_history(request):
    """Attendance over a range of days, by class or by lesson, with a per-class summary for the
    whole school (admin) and a CSV download."""
    user = request.user
    classes, subjects = _allowed_scope(user)
    kind = 'lesson' if request.GET.get('kind') == 'lesson' else 'register'
    today = timezone.localdate()
    end = min(parse_date(request.GET.get('to')), today) if request.GET.get('to') else today
    start = parse_date(request.GET.get('from')) if request.GET.get('from') else end - timedelta(days=6)
    if start > end:
        start, end = end, start
    status = request.GET.get('status', '')
    status = status if status in STATUS_LABELS else ''

    if kind == 'register':
        qs = DailyAttendance.objects.filter(class_name__in=classes).select_related(
            'student__user', 'class_name', 'recorded_by', 'marked_by')
        picked = request.GET.get('class', '')
        if picked:
            if not classes.filter(pk=picked if picked.isdigit() else 0).exists():
                raise PermissionDenied
            qs = qs.filter(class_name_id=picked)
    else:
        qs = Attendance.objects.filter(subject__in=subjects).select_related(
            'student__user', 'subject__class_name', 'recorded_by', 'marked_by')
        picked = request.GET.get('subject', '')
        if picked:
            if not subjects.filter(pk=picked if picked.isdigit() else 0).exists():
                raise PermissionDenied
            qs = qs.filter(subject_id=picked)
    qs = qs.filter(date__range=(start, end))
    totals = {k: 0 for k in STATUS_LABELS}
    for row in qs.values('status').annotate(n=Count('pk')):
        totals[row['status']] = row['n']
    all_count = sum(totals.values())
    if status:
        qs = qs.filter(status=status)
    qs = qs.annotate(n_changes=Count('changes')).order_by('-date', 'student__user__last_name', 'student__user__first_name')

    if request.GET.get('export') == 'csv':
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="attendance-{kind}-{start}-to-{end}.csv"'
        w = csv.writer(response)
        w.writerow(['Date', 'Student', 'Admission No.', 'Class' if kind == 'register' else 'Subject', 'Status',
                    'Note', 'Recorded by', 'Recorded at', 'Last edited by', 'Last edited at', 'Correction reason'])
        for a in qs:
            w.writerow([a.date, a.student.user.display_name, a.student.admission_number,
                        a.class_name if kind == 'register' else f"{a.subject} ({a.subject.class_name})",
                        a.get_status_display(), a.note,
                        a.recorded_by.display_name if a.recorded_by else '',
                        timezone.localtime(a.recorded_at).strftime('%Y-%m-%d %H:%M') if a.recorded_at else '',
                        a.marked_by.display_name if a.marked_by else '',
                        timezone.localtime(a.marked_at).strftime('%Y-%m-%d %H:%M') if a.marked_at else '',
                        a.correction_reason])
        audit(request, 'Downloaded attendance', f"{kind} · {start} to {end}")
        return response

    # Per-class summary (morning register only): the class-level and whole-school report.
    summary = []
    if kind == 'register' and not request.GET.get('class'):
        stats = {r['class_name_id']: r for r in DailyAttendance.objects.filter(
            class_name__in=classes, date__range=(start, end)).values('class_name_id').annotate(
            n=Count('pk'), present=Count('pk', filter=Q(status='present')), late=Count('pk', filter=Q(status='late')),
            absent=Count('pk', filter=Q(status='absent')), excused=Count('pk', filter=Q(status='excused')),
            days=Count('date', distinct=True))}
        for c in sort_classes(classes):
            st = stats.get(c.pk)
            if st:
                st['pct'] = round((st['present'] + st['late']) * 100 / st['n']) if st['n'] else None
            summary.append({'klass': c, 'st': st})

    params = request.GET.copy()
    params.pop('page', None)
    params.pop('export', None)
    return render(request, 'attendance_history.html', {
        'kind': kind, 'page': Paginator(qs, 50).get_page(request.GET.get('page')),
        'classes': sort_classes(classes), 'subjects': sorted(subjects, key=lambda s: (s.class_name.sort_key, s.name)),
        'picked': picked, 'start': start, 'end': end, 'status': status, 'statuses': ATTENDANCE_STATUS,
        'totals': totals, 'all_count': all_count, 'summary': summary, 'query': params.urlencode(),
    })
