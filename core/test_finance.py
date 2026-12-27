"""Tests for financial controls (package A) and the proprietor's approvals (package B)."""
import datetime
from decimal import Decimal

from django.test import RequestFactory

from . import approvals, finance
from .models import (
    AcademicSession, AcademicTerm, ApprovalRequest, AuditLog, Enrollment, Expense, FeePayment, FeeStructure,
    FeeWaiver, PermissionGrant, SalaryScale, SchoolSettings, User,
)
from .permissions import effective_permissions, forget, has_perm
from .test_academics import make_leader
from .tests import PW, SchoolTestCase


def pay(student, fee, amount, **kw):
    return FeePayment.objects.create(student=student, fee_structure=fee, amount_paid=amount, **kw)


class FinanceBase(SchoolTestCase):
    def setUp(self):
        super().setUp()
        self.owner = make_leader('proprietor', 'owner', n=40)
        self.bursar = User.objects.get(username='bursar')

    def req(self, user):
        r = RequestFactory().post('/')
        r.user = user
        return r


# ── A: totals only count this year and valid receipts ─────
class TotalsTests(FinanceBase):
    def test_collected_is_for_this_year_only(self):
        AcademicSession.objects.create(name='2024/2025')
        Enrollment.objects.create(student=self.student, class_name=self.klass, session='2024/2025')
        pay(self.student, self.fee, 1800, session='2024/2025')        # last year's fees
        pay(self.student, self.fee, 500)                               # this year
        t = finance.year_totals()
        self.assertEqual(t['session'], '2025/2026')
        self.assertEqual(t['expected'], Decimal('3600'))               # two pupils x 1800
        self.assertEqual(t['collected'], Decimal('500'))
        self.assertEqual(t['outstanding'], Decimal('3100'))
        self.assertEqual(t['terms'][0]['collected'], Decimal('500'))

    def test_new_payment_records_its_academic_year(self):
        p = pay(self.student, self.fee, 100)
        self.assertEqual(p.session, '2025/2026')

    def test_voided_receipt_is_left_out(self):
        p = pay(self.student, self.fee, 800)
        approvals._void(p, self.owner, 'Recorded twice')
        self.assertEqual(finance.year_totals()['collected'], 0)
        self.assertEqual(finance.student_fees(self.student)['balance'], Decimal('1800'))

    def test_approved_waiver_reduces_what_is_owed(self):
        FeeWaiver.objects.create(student=self.student, session='2025/2026', percent=50, reason='Staff child',
                                 status=FeeWaiver.APPROVED)
        FeeWaiver.objects.create(student=self.other, session='2025/2026', percent=100, reason='Not yet',
                                 status=FeeWaiver.PENDING)
        f = finance.student_fees(self.student)
        self.assertEqual((f['gross'], f['waived'], f['net']), (Decimal('1800'), Decimal('900.00'), Decimal('900.00')))
        self.assertEqual(finance.student_fees(self.other)['waived'], 0)
        self.assertEqual(finance.year_totals()['expected'], Decimal('2700.00'))

    def test_debtor_aging_buckets(self):
        y = AcademicSession.objects.get(name='2025/2026')
        AcademicTerm.objects.create(session=y, term='term1', start_date=datetime.date(2025, 9, 1),
                                    end_date=datetime.date(2025, 12, 15))
        pay(self.student, self.fee, 1800)
        rows, totals = finance.debtors(today=datetime.date(2025, 10, 15))
        self.assertEqual([r['student'] for r in rows], [self.other])
        self.assertEqual(rows[0]['d31_60'], Decimal('1800'))
        self.assertEqual(totals['total'], Decimal('1800'))


# ── A: receipts are voided, never deleted or re-priced ────
class ReceiptTests(FinanceBase):
    def test_delete_link_goes_to_void_page_and_nothing_is_deleted(self):
        p = pay(self.student, self.fee, 500)
        self.login('admin')
        r = self.client.post(f'/manage/payments/{p.pk}/delete/')
        self.assertRedirects(r, f'/fees/payments/{p.pk}/void/', fetch_redirect_response=False)
        self.assertTrue(FeePayment.objects.filter(pk=p.pk).exists())

    def test_edit_cannot_change_the_amount_and_logs_before_after(self):
        p = pay(self.student, self.fee, 500)
        self.login('bursar')
        self.client.post(f'/manage/payments/{p.pk}/edit/', {'method': 'momo', 'reference': 'MM123',
                                                             'amount_paid': '50', 'student': self.other.pk})
        p.refresh_from_db()
        self.assertEqual((p.amount_paid, p.student, p.method), (Decimal('500'), self.student, 'momo'))
        log = AuditLog.objects.filter(action='Edited payment').latest('pk')
        self.assertEqual(log.changes['method'], ['cash', 'momo'])

    def test_bursar_void_waits_for_proprietor(self):
        p = pay(self.student, self.fee, 500)
        self.login('bursar')
        r = self.client.post(f'/fees/payments/{p.pk}/void/', {'action': 'void', 'reason': 'Bounced cheque'})
        req = ApprovalRequest.objects.get(kind=ApprovalRequest.VOID)
        self.assertRedirects(r, f'/approvals/{req.pk}/', fetch_redirect_response=False)
        p.refresh_from_db()
        self.assertFalse(p.is_void)
        # The bursar can't approve it
        self.client.post(f'/approvals/{req.pk}/', {'action': 'approve'})
        p.refresh_from_db()
        self.assertFalse(p.is_void)
        # The proprietor can
        self.client.logout()
        self.login('proprietor')
        self.client.post(f'/approvals/{req.pk}/', {'action': 'approve', 'note': 'OK'})
        p.refresh_from_db()
        self.assertTrue(p.is_void)
        self.assertEqual(p.voided_by, self.owner)
        self.assertTrue(AuditLog.objects.filter(action='Voided receipt').exists())

    def test_correction_issues_a_new_receipt_linked_to_the_old(self):
        p = pay(self.student, self.fee, 500)
        self.login('bursar')
        self.client.post(f'/fees/payments/{p.pk}/void/', {'action': 'correct', 'new_amount': '450', 'reason': 'Typo'})
        approvals.approve(self.req(self.owner), ApprovalRequest.objects.get(kind=ApprovalRequest.CORRECTION))
        p.refresh_from_db()
        self.assertTrue(p.is_void)
        new = p.corrections.get()
        self.assertEqual(new.amount_paid, Decimal('450'))
        self.assertNotEqual(new.receipt_number, p.receipt_number)
        log = AuditLog.objects.get(action='Corrected receipt')
        self.assertEqual(log.changes['amount_paid'], ['500.00', '450.00'])
        self.assertEqual(finance.student_fees(self.student)['paid'], Decimal('450'))

    def test_overpayment_still_blocked_with_waiver(self):
        FeeWaiver.objects.create(student=self.student, session='2025/2026', percent=50, reason='Scholarship',
                                 status=FeeWaiver.APPROVED)
        self.login('bursar')
        self.client.post('/manage/payments/new/', {'student': self.student.pk, 'fee_structure': self.fee.pk,
                                                  'amount_paid': '1000', 'method': 'cash'})
        self.assertFalse(FeePayment.objects.exists())

    def test_proprietor_cannot_record_or_void_receipts_directly(self):
        p = pay(self.student, self.fee, 500)
        self.login('proprietor')
        self.assertEqual(self.client.get(f'/fees/payments/{p.pk}/void/').status_code, 403)

    def test_audit_log_rows_cannot_be_changed(self):
        AuditLog.objects.create(action='x')
        log = AuditLog.objects.latest('pk')
        log.action = 'changed'
        with self.assertRaises(Exception):
            log.save()


# ── A: the audit trail and the proprietor's protection ────
class OversightTests(FinanceBase):
    def test_proprietor_reads_audit_trail_and_exports_csv(self):
        AuditLog.objects.create(action='Edited payment', detail='RCP-1', changes={'amount_paid': ['10', '20']})
        self.login('proprietor')
        r = self.client.get('/audit/?area=finance')
        self.assertContains(r, 'Edited payment')
        self.assertContains(r, 'amount paid: 10 → 20')
        r = self.client.get('/audit/?export=csv')
        self.assertEqual(r['Content-Type'], 'text/csv')
        self.assertIn('Before → after', r.content.decode())

    def test_teacher_and_bursar_cannot_read_audit_trail(self):
        for name in ('teach', 'bursar'):
            self.client.logout()
            self.login(name)
            self.assertEqual(self.client.get('/audit/').status_code, 403, name)

    def test_admin_cannot_change_proprietor_access(self):
        self.login('admin')
        r = self.client.post(f'/staff-permissions/{self.owner.pk}/', {'deny': ['finance.approve']})
        self.assertFalse(PermissionGrant.objects.filter(user=self.owner).exists())
        forget(self.owner)
        self.assertTrue(has_perm(self.owner, 'finance.approve'))

    def test_admin_loses_owner_powers_once_school_has_proprietor(self):
        admin = User.objects.get(username='admin')
        self.assertNotIn('finance.approve', effective_permissions(admin))
        self.assertNotIn('leadership.appoint', effective_permissions(admin))

    def test_admin_keeps_approval_rights_when_school_has_no_proprietor(self):
        self.owner.is_active = False
        self.owner.save()
        admin = User.objects.get(username='admin')
        forget(admin)
        self.assertIn('finance.approve', effective_permissions(admin))


# ── B: approvals ──────────────────────────────────────────
class ApprovalTests(FinanceBase):
    def test_fee_change_by_admin_waits_then_applies(self):
        self.login('admin')
        self.client.post(f'/manage/fee-structures/{self.fee.pk}/edit/',
                         {'class_name': self.klass.pk, 'term': 'term1', 'amount': '2000', 'description': ''})
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.amount, Decimal('1800'))
        req = ApprovalRequest.objects.get(kind=ApprovalRequest.FEE_CHANGE)
        self.assertEqual(req.payload['old']['amount'], '1800.00')
        approvals.approve(self.req(self.owner), req)
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.amount, Decimal('2000'))
        log = AuditLog.objects.get(action='Changed fee')
        self.assertEqual(log.changes['amount'], ['1800.00', '2000'])

    def test_fee_change_rejected_if_fee_changed_meanwhile(self):
        req = approvals.submit(self.req(self.bursar), ApprovalRequest.FEE_CHANGE, 'x', payload={
            'action': 'update', 'fee_id': self.fee.pk, 'class_id': self.klass.pk, 'term': 'term1', 'amount': '2000',
            'old': {'class_id': self.klass.pk, 'term': 'term1', 'amount': '1800', 'description': ''}})
        FeeStructure.objects.filter(pk=self.fee.pk).update(amount=1900)
        with self.assertRaises(approvals.ApprovalError):
            approvals.approve(self.req(self.owner), req)

    def test_proprietor_change_applies_straight_away(self):
        self.login('proprietor')
        r = self.client.post('/fees/salary-scales/new/', {'name': 'Teacher grade 1', 'monthly_amount': '2400',
                                                         'is_active': 'on'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(SalaryScale.objects.get().monthly_amount, Decimal('2400'))
        self.assertTrue(ApprovalRequest.objects.get().auto_applied)

    def test_nobody_approves_their_own_request(self):
        req = approvals.submit(self.req(self.bursar), ApprovalRequest.SALARY, 'x',
                               payload={'name': 'A', 'monthly_amount': '100'})
        self.assertTrue(req.is_pending)
        with self.assertRaises(approvals.ApprovalError):
            approvals.approve(self.req(self.bursar), req)

    def test_reject_needs_a_reason_and_marks_waiver_rejected(self):
        self.login('bursar')
        self.client.post('/fees/waivers/new/', {'student': self.student.pk, 'session': '2025/2026',
                                                'kind': 'scholarship', 'percent': '100', 'reason': 'Top of class'})
        w = FeeWaiver.objects.get()
        self.assertEqual(w.status, FeeWaiver.PENDING)
        self.assertEqual(finance.student_fees(self.student)['waived'], 0)
        with self.assertRaises(approvals.ApprovalError):
            approvals.reject(self.req(self.owner), w.request, '')
        approvals.reject(self.req(self.owner), w.request, 'Needs exam results')
        w.refresh_from_db()
        self.assertEqual(w.status, FeeWaiver.REJECTED)

    def test_approved_waiver_counts(self):
        self.login('bursar')
        self.client.post('/fees/waivers/new/', {'student': self.student.pk, 'session': '2025/2026',
                                                'kind': 'waiver', 'percent': '25', 'reason': 'Hardship'})
        approvals.approve(self.req(self.owner), FeeWaiver.objects.get().request)
        self.assertEqual(finance.student_fees(self.student)['waived'], Decimal('450.00'))

    def test_small_expense_recorded_large_one_waits(self):
        self.login('bursar')
        self.client.post('/fees/expenses/new/', {'date': '2025-10-01', 'category': 'supplies', 'payee': 'Shop',
                                                 'amount': '200', 'description': 'Chalk'})
        self.client.post('/fees/expenses/new/', {'date': '2025-10-01', 'category': 'repairs', 'payee': 'Roofer',
                                                 'amount': '5000', 'description': 'Roof'})
        self.assertEqual(Expense.objects.get(payee='Shop').status, Expense.APPROVED)
        self.assertEqual(Expense.objects.get(payee='Roofer').status, Expense.PENDING)
        self.assertEqual(approvals.pending_for(self.owner).count(), 1)

    def test_approvals_off_applies_straight_away(self):
        cfg = SchoolSettings.load()
        cfg.require_finance_approval = False
        cfg.save()
        req = approvals.submit(self.req(self.bursar), ApprovalRequest.SALARY, 'x',
                               payload={'name': 'A', 'monthly_amount': '100'})
        self.assertTrue(req.auto_applied)

    def test_pages_open_for_the_right_people(self):
        pages = ['/approvals/', '/fees/waivers/', '/fees/expenses/', '/fees/salary-scales/', '/fees/debtors/', '/fees/']
        for name in ('proprietor', 'bursar', 'admin'):
            self.client.logout()
            self.login(name)
            for url in pages:
                self.assertEqual(self.client.get(url).status_code, 200, f'{name} {url}')
        self.client.logout()
        self.login('teach')
        for url in pages + ['/audit/']:
            self.assertEqual(self.client.get(url).status_code, 403, f'teacher {url}')

    def test_owner_sees_approvals_in_inbox(self):
        approvals.submit(self.req(self.bursar), ApprovalRequest.SALARY, 'Teacher grade 1',
                         payload={'name': 'Teacher grade 1', 'monthly_amount': '100'})
        self.login('proprietor')
        r = self.client.get('/approvals/')
        self.assertContains(r, 'Teacher grade 1')
        self.assertContains(r, 'Approval settings')
