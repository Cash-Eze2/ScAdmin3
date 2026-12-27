"""
Approvals for financial changes (fee waivers and scholarships, fee-structure changes, expenses,
salary scales, and voiding or correcting receipts).

    someone asks  ->  ApprovalRequest (pending)  ->  the proprietor approves or rejects

Rules
  * Whoever asks can never approve their own request.
  * Someone who holds 'finance.approve' (the proprietor) doesn't need to ask: their change is
    applied straight away and still recorded as a request and in the audit trail.
  * If nobody else in the school can approve, or the school turned approvals off, the change
    is applied straight away, recorded the same way.
  * Receipts are never deleted or re-priced. Voiding keeps the receipt, marked void, and takes it
    out of every total. A wrong amount is corrected by voiding the receipt and issuing a new one
    that points back to it, so the old and new figures both stay on record.
"""
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from .models import (
    ApprovalRequest, Expense, FeePayment, FeeStructure, FeeWaiver, SalaryScale, SchoolSettings, User,
)
from .permissions import effective_permissions, has_perm
from .security import audit


class ApprovalError(Exception):
    pass


def approvers(exclude=None):
    """Active staff who can approve, other than `exclude`."""
    out = []
    for u in User.objects.filter(is_active=True, role__in=User.STAFF_ROLES):
        if exclude is not None and u.pk == exclude.pk:
            continue
        if 'finance.approve' in effective_permissions(u):
            out.append(u)
    return out


def needs_approval(user):
    if not SchoolSettings.load().require_finance_approval:
        return False
    if has_perm(user, 'finance.approve'):
        return False
    return bool(approvers(exclude=user))


def pending_for(user):
    """Requests this user can decide."""
    if not has_perm(user, 'finance.approve'):
        return ApprovalRequest.objects.none()
    return ApprovalRequest.objects.filter(state=ApprovalRequest.PENDING).exclude(requested_by=user)


def _money(value):
    try:
        return Decimal(str(value)).quantize(Decimal('0.01'))
    except (InvalidOperation, TypeError):
        raise ApprovalError('That amount is not a number.')


# ── Asking ────────────────────────────────────────────────
def submit(request, kind, summary, *, payload=None, reason='', amount=None, student=None, payment=None,
           link=None, direct=None):
    """Record a request and apply it straight away when no approval is needed.
    link: a FeeWaiver or Expense the request is for. direct: force applying now (True) or not."""
    user = request.user
    with transaction.atomic():
        req = ApprovalRequest.objects.create(
            kind=kind, summary=summary[:200], reason=(reason or '')[:300], amount=amount, payload=payload or {},
            student=student, payment=payment, requested_by=user)
        if link is not None:
            link.request = req
            link.save(update_fields=['request'])
        apply_now = (not needs_approval(user)) if direct is None else direct
        if apply_now:
            _apply(request, req, user)
            req.state, req.decided_by, req.decided_at, req.auto_applied = (
                ApprovalRequest.APPROVED, user, timezone.now(), True)
            req.save(update_fields=['state', 'decided_by', 'decided_at', 'auto_applied'])
        else:
            audit(request, 'Asked for approval', str(req), 'warning',
                  changes={'amount': (None, amount)} if amount is not None else None)
    return req


def approve(request, req, note=''):
    user = request.user
    if not has_perm(user, 'finance.approve'):
        raise ApprovalError("You can't approve financial changes.")
    if req.requested_by_id == user.pk:
        raise ApprovalError("You can't approve your own request. Someone else with approval rights must.")
    if not req.is_pending:
        raise ApprovalError('This request has already been decided.')
    with transaction.atomic():
        _apply(request, req, user)
        req.state, req.decided_by, req.decided_at, req.decision_note = (
            ApprovalRequest.APPROVED, user, timezone.now(), (note or '')[:300])
        req.save(update_fields=['state', 'decided_by', 'decided_at', 'decision_note'])
        audit(request, 'Approved request', str(req), 'warning')


def reject(request, req, note):
    user = request.user
    if not has_perm(user, 'finance.approve'):
        raise ApprovalError("You can't decide financial changes.")
    if req.requested_by_id == user.pk:
        raise ApprovalError('Withdraw your own request instead.')
    if not req.is_pending:
        raise ApprovalError('This request has already been decided.')
    if not (note or '').strip():
        raise ApprovalError('Say why it is rejected, so the person who asked knows what to fix.')
    _close(req, ApprovalRequest.REJECTED, user, note)
    audit(request, 'Rejected request', f"{req} · {note}"[:255], 'warning')


def cancel(request, req):
    if req.requested_by_id != request.user.pk or not req.is_pending:
        raise ApprovalError('Only the person who asked can withdraw a request that is still waiting.')
    _close(req, ApprovalRequest.CANCELLED, request.user, 'Withdrawn')
    audit(request, 'Withdrew request', str(req))


def _close(req, state, user, note):
    with transaction.atomic():
        req.state, req.decided_by, req.decided_at, req.decision_note = state, user, timezone.now(), (note or '')[:300]
        req.save(update_fields=['state', 'decided_by', 'decided_at', 'decision_note'])
        waiver = FeeWaiver.objects.filter(request=req).first()
        if waiver and waiver.status == FeeWaiver.PENDING:
            waiver.status = FeeWaiver.REJECTED
            waiver.save(update_fields=['status'])
        expense = Expense.objects.filter(request=req).first()
        if expense and expense.status == Expense.PENDING:
            expense.status = Expense.REJECTED
            expense.save(update_fields=['status'])


# ── Applying ──────────────────────────────────────────────
def _apply(request, req, approver):
    {
        ApprovalRequest.WAIVER: _apply_waiver,
        ApprovalRequest.FEE_CHANGE: _apply_fee_change,
        ApprovalRequest.EXPENSE: _apply_expense,
        ApprovalRequest.SALARY: _apply_salary,
        ApprovalRequest.VOID: _apply_void,
        ApprovalRequest.CORRECTION: _apply_correction,
    }[req.kind](request, req, approver)


def _apply_waiver(request, req, approver):
    w = FeeWaiver.objects.filter(request=req).first()
    if w is None or w.status != FeeWaiver.PENDING:
        raise ApprovalError('This waiver is no longer waiting.')
    w.status, w.approved_by, w.approved_at = FeeWaiver.APPROVED, approver, timezone.now()
    w.save(update_fields=['status', 'approved_by', 'approved_at'])
    audit(request, 'Fee waiver applied', f"{w.student} · {w.describe}", 'warning', actor=approver)


def _apply_expense(request, req, approver):
    e = Expense.objects.filter(request=req).first()
    if e is None or e.status != Expense.PENDING:
        raise ApprovalError('This expense is no longer waiting.')
    e.status, e.approved_by, e.approved_at = Expense.APPROVED, approver, timezone.now()
    e.save(update_fields=['status', 'approved_by', 'approved_at'])
    audit(request, 'Expense recorded', str(e), 'info', actor=approver, changes={'amount': (None, e.amount)})


def _apply_fee_change(request, req, approver):
    p = req.payload
    action = p.get('action')
    if action == 'create':
        fs = FeeStructure.objects.create(class_name_id=p['class_id'], term=p['term'], amount=_money(p['amount']),
                                         description=p.get('description', ''))
        p['fee_id'] = fs.pk
        req.payload = p
        req.save(update_fields=['payload'])
        audit(request, 'Added fee', str(fs), 'warning', actor=approver, changes={'amount': (None, fs.amount)})
        return
    fs = FeeStructure.objects.filter(pk=p.get('fee_id')).first()
    if fs is None:
        raise ApprovalError('That fee no longer exists.')
    if str(_money(fs.amount)) != str(_money(p['old']['amount'])):
        raise ApprovalError('This fee was changed after the request was made. Reject it and ask again.')
    if action == 'delete':
        if fs.feepayment_set.exists():
            raise ApprovalError('Payments have been recorded against this fee, so it is kept.')
        label = str(fs)
        fs.delete()
        audit(request, 'Removed fee', label, 'danger', actor=approver, changes={'amount': (p['old']['amount'], None)})
        return
    changes = {}
    for field in ('class_id', 'term', 'amount', 'description'):
        old, new = p['old'].get(field), p.get(field)
        if str(old) != str(new):
            changes[field] = (old, new)
    fs.class_name_id, fs.term = p['class_id'], p['term']
    fs.amount, fs.description = _money(p['amount']), p.get('description', '')
    fs.save()
    audit(request, 'Changed fee', str(fs), 'warning', actor=approver, changes=changes)


def _apply_salary(request, req, approver):
    p = req.payload
    amount = _money(p['monthly_amount'])
    if p.get('scale_id'):
        scale = SalaryScale.objects.filter(pk=p['scale_id']).first()
        if scale is None:
            raise ApprovalError('That salary scale no longer exists.')
        if str(_money(scale.monthly_amount)) != str(_money(p['old']['monthly_amount'])):
            raise ApprovalError('This scale was changed after the request was made. Reject it and ask again.')
        changes = {k: (p['old'].get(k), p.get(k)) for k in ('name', 'monthly_amount', 'description', 'is_active')
                   if str(p['old'].get(k)) != str(p.get(k))}
        scale.name, scale.monthly_amount = p['name'], amount
        scale.description, scale.is_active, scale.approved_by = p.get('description', ''), p.get('is_active', True), approver
        scale.save()
        audit(request, 'Changed salary scale', str(scale), 'warning', actor=approver, changes=changes)
    else:
        if SalaryScale.objects.filter(name=p['name']).exists():
            raise ApprovalError('A scale with this name already exists.')
        scale = SalaryScale.objects.create(name=p['name'], monthly_amount=amount, description=p.get('description', ''),
                                           is_active=p.get('is_active', True), approved_by=approver)
        audit(request, 'Added salary scale', str(scale), 'warning', actor=approver,
              changes={'monthly_amount': (None, amount)})


def _void(payment, approver, reason):
    if payment.is_void:
        raise ApprovalError('This receipt is already void.')
    payment.voided_at, payment.voided_by, payment.void_reason = timezone.now(), approver, reason[:200]
    payment.save(update_fields=['voided_at', 'voided_by', 'void_reason'])


def _apply_void(request, req, approver):
    payment = req.payment
    if payment is None:
        raise ApprovalError('That receipt no longer exists.')
    _void(payment, approver, req.reason)
    audit(request, 'Voided receipt', f"{payment.receipt_number} · {req.reason}"[:255], 'danger', actor=approver,
          changes={'amount_paid': (payment.amount_paid, None)})


def _apply_correction(request, req, approver):
    from .finance import remaining_for
    payment = req.payment
    if payment is None:
        raise ApprovalError('That receipt no longer exists.')
    new_amount = _money(req.payload.get('new_amount'))
    if new_amount <= 0:
        raise ApprovalError('The corrected amount must be more than zero.')
    remaining = remaining_for(payment.student, payment.fee_structure, exclude_payment=payment)
    if new_amount > remaining:
        raise ApprovalError(f'The corrected amount is more than the remaining balance ({remaining:,.2f}).')
    old = payment.amount_paid
    _void(payment, approver, f"Corrected to {new_amount:,.2f}: {req.reason}")
    new = FeePayment.objects.create(
        student=payment.student, fee_structure=payment.fee_structure, amount_paid=new_amount,
        method=payment.method, reference=payment.reference, recorded_by=req.requested_by or approver,
        session=payment.session, corrects=payment)
    req.payload = {**req.payload, 'new_payment_id': new.pk, 'new_receipt': new.receipt_number}
    req.save(update_fields=['payload'])
    audit(request, 'Corrected receipt', f"{payment.receipt_number} → {new.receipt_number} · {req.reason}"[:255],
          'danger', actor=approver, changes={'amount_paid': (old, new_amount)})
