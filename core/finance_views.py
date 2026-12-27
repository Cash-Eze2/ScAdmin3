"""
Pages for financial controls: the read-only audit trail, the proprietor's approvals inbox,
voiding and correcting receipts, fee waivers and scholarships, expenses, salary scales and
debtor aging. The rules live in core/approvals.py and core/finance.py.
"""
import csv
from datetime import datetime

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render

from . import approvals, finance, structure
from .forms import ExpenseForm, FeeWaiverForm, FinanceSettingsForm, PaymentVoidForm, SalaryScaleForm
from .models import (
    ApprovalRequest, AuditLog, Expense, FeePayment, FeeWaiver, SalaryScale, SchoolSettings, User,
)
from .permissions import has_any, has_perm, permission_required
from .security import audit


# ══════════════════════════════════════════════════════════
#   AUDIT TRAIL (read-only)
# ══════════════════════════════════════════════════════════
AUDIT_AREAS = {
    'finance': ('payment', 'receipt', 'fee', 'waiver', 'expense', 'salary', 'request'),
    'people': ('staff', 'student', 'teacher', 'parent', 'accountant', 'leader', 'admitted', 'archived',
               'responsibilit', 'permission'),
    'academic': ('grade', 'promotion', 'attendance', 'register', 'class', 'subject', 'comment', 'award'),
    'security': ('sign-in', 'sign in', 'locked', '2-step', 'password', 'security', 'identity', 'ghana card'),
}


def _audit_filtered(request):
    logs = AuditLog.objects.select_related('actor')
    f = {k: request.GET.get(k, '').strip() for k in ('q', 'level', 'actor', 'area', 'start', 'end')}
    if f['level']:
        logs = logs.filter(level=f['level'])
    if f['actor'].isdigit():
        logs = logs.filter(actor_id=int(f['actor']))
    if f['area'] in AUDIT_AREAS:
        cond = Q()
        for word in AUDIT_AREAS[f['area']]:
            cond |= Q(action__icontains=word)
        logs = logs.filter(cond)
    for key, lookup in (('start', 'created_at__date__gte'), ('end', 'created_at__date__lte')):
        if f[key]:
            try:
                logs = logs.filter(**{lookup: datetime.strptime(f[key], '%Y-%m-%d').date()})
            except ValueError:
                f[key] = ''
    if f['q']:
        logs = logs.filter(Q(action__icontains=f['q']) | Q(detail__icontains=f['q'])
                           | Q(actor__username__icontains=f['q']) | Q(actor__last_name__icontains=f['q']))
    return logs, f


def change_lines(changes):
    out = []
    for field, pair in (changes or {}).items():
        old, new = (list(pair) + [None, None])[:2]
        out.append(f"{field.replace('_', ' ')}: {old if old is not None else '—'} → {new if new is not None else '—'}")
    return out


@permission_required('audit.view')
def audit_trail(request):
    logs, f = _audit_filtered(request)
    if request.GET.get('export') == 'csv':
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="audit-trail.csv"'
        w = csv.writer(response)
        w.writerow(['When', 'Who', 'Role', 'Action', 'Detail', 'Before → after', 'Level', 'IP address'])
        for e in logs:
            w.writerow([e.created_at.strftime('%Y-%m-%d %H:%M'), e.actor.display_name if e.actor else '',
                        e.actor.get_role_display() if e.actor else '', e.action, e.detail,
                        '; '.join(change_lines(e.changes)), e.get_level_display(), e.ip_address or ''])
        audit(request, 'Exported audit trail', ', '.join(f"{k}={v}" for k, v in f.items() if v) or 'everything')
        return response
    page = Paginator(logs, 50).get_page(request.GET.get('page'))
    for e in page:
        e.change_lines = change_lines(e.changes)
    query = '&'.join(f"{k}={v}" for k, v in f.items() if v)
    return render(request, 'audit/trail.html', {
        'page': page, 'f': f, 'query': query, 'levels': AuditLog.LEVELS,
        'areas': [(k, k.title()) for k in AUDIT_AREAS],
        'staff': User.objects.filter(role__in=User.STAFF_ROLES).order_by('last_name', 'first_name'),
    })


# ══════════════════════════════════════════════════════════
#   APPROVALS INBOX
# ══════════════════════════════════════════════════════════
REQUESTERS = ('finance.approve', 'fees.manage', 'waivers.request', 'expenses.request', 'salary.manage')


@permission_required(*REQUESTERS)
def approvals_inbox(request):
    user = request.user
    can_approve = has_perm(user, 'finance.approve')
    tab = request.GET.get('tab') or ('waiting' if can_approve else 'mine')
    kind = request.GET.get('kind', '')
    qs = ApprovalRequest.objects.select_related('requested_by', 'decided_by', 'student__user', 'payment')
    if tab == 'waiting':
        qs = approvals.pending_for(user).select_related('requested_by', 'student__user')
    elif tab == 'decided' and can_approve:
        qs = qs.exclude(state=ApprovalRequest.PENDING)
    else:
        tab = 'mine'
        qs = qs.filter(requested_by=user)
    if kind in dict(ApprovalRequest.KINDS):
        qs = qs.filter(kind=kind)
    settings_form = None
    if can_approve:
        cfg = SchoolSettings.load()
        settings_form = FinanceSettingsForm(request.POST if request.POST.get('action') == 'settings' else None,
                                            instance=cfg, prefix='fin')
        if request.method == 'POST' and request.POST.get('action') == 'settings':
            before = {f: getattr(cfg, f) for f in settings_form.Meta.fields}
            if settings_form.is_valid():
                settings_form.save()
                audit(request, 'Changed approval settings', ', '.join(settings_form.changed_data) or 'no changes',
                      'warning', changes={f: (before[f], getattr(cfg, f)) for f in settings_form.changed_data})
                messages.success(request, 'Approval settings saved.')
                return redirect('approvals')
    page = Paginator(qs, 25).get_page(request.GET.get('page'))
    return render(request, 'approvals/inbox.html', {
        'page': page, 'tab': tab, 'kind': kind, 'kinds': ApprovalRequest.KINDS, 'can_approve': can_approve,
        'waiting_count': approvals.pending_for(user).count(), 'settings_form': settings_form,
        'can': {'waiver': has_perm(user, 'waivers.request'), 'expense': has_perm(user, 'expenses.request'),
                'salary': has_perm(user, 'salary.manage')},
    })


def _can_see_request(user, req):
    return has_perm(user, 'finance.approve') or req.requested_by_id == user.pk


@permission_required(*REQUESTERS)
def approval_detail(request, pk):
    req = get_object_or_404(ApprovalRequest.objects.select_related(
        'requested_by', 'decided_by', 'student__user', 'payment__fee_structure__class_name'), pk=pk)
    user = request.user
    if not _can_see_request(user, req):
        raise PermissionDenied
    if request.method == 'POST':
        action, note = request.POST.get('action'), request.POST.get('note', '').strip()
        try:
            if action == 'approve':
                approvals.approve(request, req, note)
                messages.success(request, 'Approved and applied.')
            elif action == 'reject':
                approvals.reject(request, req, note)
                messages.success(request, 'Rejected. The person who asked can see your reason.')
            elif action == 'cancel':
                approvals.cancel(request, req)
                messages.success(request, 'Request withdrawn.')
        except approvals.ApprovalError as e:
            messages.error(request, str(e))
        return redirect('approval_detail', pk=req.pk)
    details = _details(req)
    return render(request, 'approvals/detail.html', {
        'req': req, 'details': details,
        'can_decide': req.is_pending and has_perm(user, 'finance.approve') and req.requested_by_id != user.pk,
        'can_cancel': req.is_pending and req.requested_by_id == user.pk,
        'waiver': FeeWaiver.objects.filter(request=req).select_related('fee_structure__class_name').first(),
        'expense': Expense.objects.filter(request=req).first(),
    })


def _details(req):
    """What the approver needs to see, as (label, value) rows."""
    p = req.payload or {}
    rows = []
    if req.kind == ApprovalRequest.FEE_CHANGE:
        old = p.get('old') or {}
        rows.append(('Change', {'create': 'New fee', 'update': 'Change a fee', 'delete': 'Remove a fee'}.get(p.get('action'), '')))
        if p.get('class') or old:
            rows.append(('Class', p.get('class', '')))
        if old.get('amount') is not None:
            rows.append(('Amount now', old['amount']))
        if p.get('action') != 'delete':
            rows.append(('New amount', p.get('amount')))
    elif req.kind in (ApprovalRequest.VOID, ApprovalRequest.CORRECTION) and req.payment:
        pay = req.payment
        rows += [('Receipt', pay.receipt_number), ('Pupil', pay.student.user.display_name),
                 ('For', f"{pay.fee_structure.class_name} · {pay.fee_structure.get_term_display()}"),
                 ('Amount on receipt', pay.amount_paid), ('Recorded', f"{pay.date} by {pay.recorded_by.display_name if pay.recorded_by else '—'}")]
        if req.kind == ApprovalRequest.CORRECTION:
            rows.append(('Correct amount', p.get('new_amount')))
            if p.get('new_receipt'):
                rows.append(('Corrected receipt', p['new_receipt']))
    elif req.kind == ApprovalRequest.SALARY:
        old = p.get('old') or {}
        rows += [('Scale', p.get('name')), ('Monthly amount now', old.get('monthly_amount', 'New scale')),
                 ('New monthly amount', p.get('monthly_amount'))]
    return rows


# ══════════════════════════════════════════════════════════
#   RECEIPTS: VOID OR CORRECT
# ══════════════════════════════════════════════════════════
@permission_required('fees.manage')
def payment_void(request, pk):
    payment = get_object_or_404(FeePayment.objects.select_related('student__user', 'fee_structure__class_name'), pk=pk)
    if payment.is_void:
        messages.info(request, 'This receipt is already void.')
        return redirect('receipt', pk=payment.pk)
    waiting = payment.approval_requests.filter(state=ApprovalRequest.PENDING).first()
    if waiting:
        messages.info(request, 'A request for this receipt is already waiting for approval.')
        return redirect('approval_detail', pk=waiting.pk)
    form = PaymentVoidForm(request.POST or None, payment=payment)
    if request.method == 'POST' and form.is_valid():
        d = form.cleaned_data
        try:
            if d['action'] == 'correct':
                req = approvals.submit(
                    request, ApprovalRequest.CORRECTION,
                    f"{payment.receipt_number}: {payment.amount_paid:,.2f} → {d['new_amount']:,.2f}",
                    payload={'new_amount': str(d['new_amount']), 'old_amount': str(payment.amount_paid)},
                    reason=d['reason'], amount=d['new_amount'], student=payment.student, payment=payment)
            else:
                req = approvals.submit(
                    request, ApprovalRequest.VOID, f"Void {payment.receipt_number} ({payment.amount_paid:,.2f})",
                    payload={'old_amount': str(payment.amount_paid)}, reason=d['reason'],
                    amount=payment.amount_paid, student=payment.student, payment=payment)
        except approvals.ApprovalError as e:
            messages.error(request, str(e))
            return redirect('receipt', pk=payment.pk)
        if req.auto_applied:
            messages.success(request, 'Receipt voided.' if req.kind == ApprovalRequest.VOID
                             else f"Receipt corrected. New receipt {req.payload.get('new_receipt')}.")
            new_id = req.payload.get('new_payment_id')
            return redirect('receipt', pk=new_id or payment.pk)
        messages.success(request, 'Sent to the proprietor for approval. The receipt stays as it is until then.')
        return redirect('approval_detail', pk=req.pk)
    return render(request, 'finance/payment_void.html', {'form': form, 'payment': payment,
                                                         'needs_approval': approvals.needs_approval(request.user)})


# ══════════════════════════════════════════════════════════
#   WAIVERS AND SCHOLARSHIPS
# ══════════════════════════════════════════════════════════
@permission_required('fees.view', 'waivers.request', 'finance.approve')
def waivers(request):
    qs = FeeWaiver.objects.select_related('student__user', 'fee_structure__class_name', 'created_by', 'approved_by')
    status = request.GET.get('status', '')
    if status in dict(FeeWaiver.STATES):
        qs = qs.filter(status=status)
    if request.method == 'POST' and request.POST.get('action') == 'end':
        if not has_perm(request.user, 'finance.approve'):
            raise PermissionDenied
        from django.utils import timezone
        w = get_object_or_404(FeeWaiver, pk=request.POST.get('waiver'), status=FeeWaiver.APPROVED)
        w.status, w.ended_by, w.ended_at = FeeWaiver.REVOKED, request.user, timezone.now()
        w.save(update_fields=['status', 'ended_by', 'ended_at'])
        audit(request, 'Ended fee waiver', f"{w.student} · {w.describe}", 'warning')
        messages.success(request, 'Waiver ended. It no longer reduces the fees; its history is kept.')
        return redirect('waivers')
    return render(request, 'finance/waivers.html', {
        'waivers': Paginator(qs, 25).get_page(request.GET.get('page')), 'status': status, 'states': FeeWaiver.STATES,
        'can_request': has_perm(request.user, 'waivers.request'), 'can_end': has_perm(request.user, 'finance.approve'),
    })


@permission_required('waivers.request')
def waiver_new(request):
    form = FeeWaiverForm(request.POST or None, initial={'student': request.GET.get('student')} if request.GET.get('student') else None)
    if request.method == 'POST' and form.is_valid():
        w = form.save(commit=False)
        w.created_by, w.status = request.user, FeeWaiver.PENDING
        w.save()
        req = approvals.submit(request, ApprovalRequest.WAIVER, f"{w.student.user.display_name}: {w.describe}",
                               reason=w.reason, amount=w.amount, student=w.student, link=w)
        messages.success(request, 'Waiver applied.' if req.auto_applied else 'Sent to the proprietor for approval.')
        return redirect('waivers')
    return render(request, 'record_form.html', {
        'form': form, 'title': 'Propose a fee waiver or scholarship', 'subtitle': 'Fees',
        'cancel_url': '/fees/waivers/', 'submit_label': 'Send for approval' if approvals.needs_approval(request.user) else 'Apply',
        'intro': 'A percentage applies to every term fee you choose (or all terms this year). '
                 'A fixed amount must be for one term fee. The waiver counts only once the proprietor approves it.',
    })


# ══════════════════════════════════════════════════════════
#   EXPENSES
# ══════════════════════════════════════════════════════════
@permission_required('expenses.request', 'reports.financial', 'finance.approve')
def expenses(request):
    qs = Expense.objects.select_related('requested_by', 'approved_by')
    status = request.GET.get('status', '')
    if status in dict(Expense.STATES):
        qs = qs.filter(status=status)
    if request.GET.get('export') == 'csv':
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="expenses.csv"'
        w = csv.writer(response)
        w.writerow(['Date', 'Category', 'Payee', 'Amount', 'Description', 'Status', 'Requested by', 'Approved by'])
        for e in qs:
            w.writerow([e.date, e.get_category_display(), e.payee, e.amount, e.description, e.get_status_display(),
                        e.requested_by.display_name if e.requested_by else '', e.approved_by.display_name if e.approved_by else ''])
        return response
    return render(request, 'finance/expenses.html', {
        'expenses': Paginator(qs, 25).get_page(request.GET.get('page')), 'status': status, 'states': Expense.STATES,
        'summary': finance.expense_summary(), 'threshold': SchoolSettings.load().expense_approval_threshold,
        'can_request': has_perm(request.user, 'expenses.request'),
    })


@permission_required('expenses.request')
def expense_new(request):
    form = ExpenseForm(request.POST or None)
    threshold = SchoolSettings.load().expense_approval_threshold
    if request.method == 'POST' and form.is_valid():
        e = form.save(commit=False)
        e.requested_by, e.status = request.user, Expense.PENDING
        e.save()
        small = threshold > 0 and e.amount <= threshold
        req = approvals.submit(request, ApprovalRequest.EXPENSE, f"{e.payee} · {e.amount:,.2f} · {e.get_category_display()}",
                               reason=e.description, amount=e.amount, link=e, direct=True if small else None)
        messages.success(request, 'Expense recorded.' if req.auto_applied else 'Sent to the proprietor for approval.')
        return redirect('expenses')
    return render(request, 'record_form.html', {
        'form': form, 'title': 'Request an expense', 'subtitle': 'Expenses', 'cancel_url': '/fees/expenses/',
        'intro': f"Expenses above {threshold:,.2f} wait for the proprietor's approval. Smaller ones are recorded "
                 "straight away and still appear in the audit trail." if threshold else
                 "Every expense waits for the proprietor's approval.",
    })


# ══════════════════════════════════════════════════════════
#   SALARY SCALES
# ══════════════════════════════════════════════════════════
@permission_required('salary.manage', 'finance.approve')
def salary_scales(request):
    waiting = ApprovalRequest.objects.filter(kind=ApprovalRequest.SALARY, state=ApprovalRequest.PENDING)
    return render(request, 'finance/salary_scales.html', {
        'scales': SalaryScale.objects.select_related('approved_by'), 'waiting': waiting,
        'can_edit': has_any(request.user, 'salary.manage', 'finance.approve'),
    })


@permission_required('salary.manage', 'finance.approve')
def salary_scale_edit(request, pk=None):
    scale = get_object_or_404(SalaryScale, pk=pk) if pk else None
    old = ({'name': scale.name, 'monthly_amount': str(scale.monthly_amount), 'description': scale.description,
            'is_active': scale.is_active} if scale else {})
    form = SalaryScaleForm(request.POST or None, instance=scale)
    if request.method == 'POST' and form.is_valid():
        d = form.cleaned_data
        payload = {'scale_id': scale.pk if scale else None, 'old': old, 'name': d['name'],
                   'monthly_amount': str(d['monthly_amount']), 'description': d.get('description', ''),
                   'is_active': d.get('is_active', True)}
        summary = (f"{d['name']}: {old['monthly_amount']} → {d['monthly_amount']:,.2f} a month" if scale
                   else f"New scale {d['name']}: {d['monthly_amount']:,.2f} a month")
        try:
            req = approvals.submit(request, ApprovalRequest.SALARY, summary, payload=payload, reason=d.get('reason', ''),
                                   amount=d['monthly_amount'])
        except approvals.ApprovalError as e:
            messages.error(request, str(e))
            return redirect('salary_scales')
        messages.success(request, 'Salary scale saved.' if req.auto_applied else 'Sent to the proprietor for approval.')
        return redirect('salary_scales')
    return render(request, 'record_form.html', {
        'form': form, 'title': 'Edit salary scale' if scale else 'Add a salary scale', 'subtitle': 'Salary scales',
        'cancel_url': '/fees/salary-scales/',
        'intro': "New scales and changes wait for the proprietor's approval." if approvals.needs_approval(request.user) else None,
    })


# ══════════════════════════════════════════════════════════
#   DEBTOR AGING
# ══════════════════════════════════════════════════════════
@permission_required('reports.financial')
def debtors(request):
    section = request.GET.get('section', '')
    if section not in dict(structure.SECTIONS):
        section = ''
    rows, totals = finance.debtors(section=section or None)
    if request.GET.get('export') == 'csv':
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="debtor-aging.csv"'
        w = csv.writer(response)
        w.writerow(['Pupil', 'Admission No.', 'Status', 'Class now'] + [l for _, l in finance.BUCKETS] + ['Total owed'])
        for r in rows:
            s = r['student']
            w.writerow([s.user.display_name, s.admission_number, s.get_status_display(), s.current_class or '']
                       + [r[k] for k, _ in finance.BUCKETS] + [r['total']])
        audit(request, 'Exported debtor aging', section or 'all sections')
        return response
    return render(request, 'finance/debtors.html', {
        'rows': rows, 'totals': totals, 'buckets': finance.BUCKETS, 'section': section,
        'sections': structure.SECTIONS,
    })
