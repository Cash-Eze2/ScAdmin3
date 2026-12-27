"""
Fee calculations: what each pupil owes, the year's collected-vs-expected figures term by term,
and debtor aging.

Everything is worked out from one ledger: one line per pupil, per enrolment (class and academic
year), per term fee of that class:

    owed for the term = term fee - approved waivers - valid (not voided) payments

Payments are matched to the academic year they were for (FeePayment.session), so this year's
"collected" never adds up older years. A few old payments may have no year recorded (when it
couldn't be worked out during the upgrade); they count towards the pupil's latest enrolment in
that class.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

ZERO = Decimal('0')


@dataclass
class Line:
    student_id: int
    enrollment: object
    fee: object                 # FeeStructure
    gross: Decimal
    waived: Decimal
    paid: Decimal

    @property
    def session(self):
        return self.enrollment.session

    @property
    def net(self):
        return self.gross - self.waived

    @property
    def outstanding(self):
        return self.net - self.paid


def ledger(student_ids=None, session=None):
    """Ledger lines, optionally for some pupils and/or one academic year."""
    from .models import Enrollment, FeePayment, FeeStructure, FeeWaiver

    enrolments = Enrollment.objects.select_related('class_name')
    if student_ids is not None:
        enrolments = enrolments.filter(student_id__in=list(student_ids))
    enrolments = list(enrolments)
    if not enrolments:
        return []
    students = {e.student_id for e in enrolments}

    structures = defaultdict(list)
    for fs in FeeStructure.objects.filter(class_name_id__in={e.class_name_id for e in enrolments}).order_by('term'):
        structures[fs.class_name_id].append(fs)

    # Latest academic year each pupil was in each class, for payments with no year recorded
    latest = {}
    for e in enrolments:
        key = (e.student_id, e.class_name_id)
        if e.session > latest.get(key, ''):
            latest[key] = e.session

    paid = defaultdict(lambda: ZERO)
    rows = (FeePayment.objects.valid().filter(student_id__in=students)
            .values('student_id', 'fee_structure_id', 'fee_structure__class_name_id', 'session')
            .annotate(t=Sum('amount_paid')))
    for r in rows:
        year = r['session'] or latest.get((r['student_id'], r['fee_structure__class_name_id']), '')
        paid[(r['student_id'], r['fee_structure_id'], year)] += r['t'] or ZERO

    waivers = defaultdict(list)
    for w in FeeWaiver.objects.filter(student_id__in=students, status=FeeWaiver.APPROVED):
        waivers[(w.student_id, w.session)].append(w)

    lines = []
    for e in enrolments:
        if session is not None and e.session != session:
            continue
        for fs in structures.get(e.class_name_id, ()):
            off = sum((w.value_for(fs) for w in waivers.get((e.student_id, e.session), ())), ZERO)
            lines.append(Line(e.student_id, e, fs, fs.amount, min(off, fs.amount),
                              paid.get((e.student_id, fs.pk, e.session), ZERO)))
    return lines


def student_fees(student, enrollment=None):
    """This year's fees for one pupil: gross, waived, net, paid and balance."""
    enrollment = enrollment or student.current_enrollment
    out = {'gross': ZERO, 'waived': ZERO, 'net': ZERO, 'paid': ZERO, 'balance': ZERO, 'lines': []}
    if not enrollment:
        return out
    lines = [l for l in ledger([student.pk]) if l.enrollment.pk == enrollment.pk]
    out['lines'] = lines
    out['gross'] = sum((l.gross for l in lines), ZERO)
    out['waived'] = sum((l.waived for l in lines), ZERO)
    out['net'] = out['gross'] - out['waived']
    out['paid'] = sum((l.paid for l in lines), ZERO)
    out['balance'] = out['net'] - out['paid']
    return out


def _pct(part, whole):
    return round(part / whole * 100) if whole else 0


def year_totals(session_name=None):
    """Collected against expected for one academic year (the current one by default), in total
    and for each term. Expected is after approved waivers."""
    from .models import AcademicSession, Grade
    if session_name is None:
        current = AcademicSession.current()
        session_name = current.name if current else None
    lines = ledger(session=session_name) if session_name else ledger()
    terms = []
    for code, label in Grade.TERMS:
        ls = [l for l in lines if l.fee.term == code]
        gross = sum((l.gross for l in ls), ZERO)
        waived = sum((l.waived for l in ls), ZERO)
        collected = sum((l.paid for l in ls), ZERO)
        outstanding = sum((max(l.outstanding, ZERO) for l in ls), ZERO)
        terms.append({'term': code, 'label': label, 'gross': gross, 'waived': waived, 'expected': gross - waived,
                      'collected': collected, 'outstanding': outstanding, 'pct': _pct(collected, gross - waived)})
    gross = sum((t['gross'] for t in terms), ZERO)
    waived = sum((t['waived'] for t in terms), ZERO)
    collected = sum((t['collected'] for t in terms), ZERO)
    outstanding = sum((t['outstanding'] for t in terms), ZERO)
    owing = {l.student_id for l in lines if l.outstanding > 0}
    by_class = defaultdict(lambda: [ZERO, ZERO])
    for l in lines:
        by_class[l.fee.class_name][0] += l.net
        by_class[l.fee.class_name][1] += l.paid
    return {
        'session': session_name, 'gross': gross, 'waived': waived, 'expected': gross - waived,
        'collected': collected, 'outstanding': outstanding, 'pct': _pct(collected, gross - waived),
        'owing_count': len(owing), 'terms': terms,
        'by_class': sorted(({'label': k.name, 'class': k, 'pct': _pct(v[1], v[0])} for k, v in by_class.items() if v[0]),
                           key=lambda c: (c['class'].grade_level, c['label'])),
    }


# ── Debtor aging ──────────────────────────────────────────
BUCKETS = (
    ('not_due', 'Not due yet'),
    ('d0_30', '0–30 days'),
    ('d31_60', '31–60 days'),
    ('d61_90', '61–90 days'),
    ('d90', 'Over 90 days'),
    ('undated', 'No term dates'),
)


def due_dates():
    """{(academic year, term): the date the term's fees fell due (the term's first day)}."""
    from .models import AcademicSession, AcademicTerm
    dates = {(t.session.name, t.term): t.start_date for t in AcademicTerm.objects.select_related('session')}
    starts = {s.name: s.start_date for s in AcademicSession.objects.exclude(start_date=None)}
    return dates, starts


def bucket_for(due, today):
    if due is None:
        return 'undated'
    days = (today - due).days
    if days < 0:
        return 'not_due'
    if days <= 30:
        return 'd0_30'
    if days <= 60:
        return 'd31_60'
    if days <= 90:
        return 'd61_90'
    return 'd90'


def debtors(today=None, section=None):
    """Every pupil who owes anything, from any year, with what they owe by age.
    A term's fees are due on the term's first day (Term dates); Term 1 falls back to the
    academic year's start date."""
    from .models import Student
    today = today or timezone.localdate()
    dates, starts = due_dates()
    per_student = {}
    for l in ledger():
        if l.outstanding <= 0:
            continue
        if section and l.fee.class_name.section != section:
            continue
        due = dates.get((l.session, l.fee.term)) or (starts.get(l.session) if l.fee.term == 'term1' else None)
        b = bucket_for(due, today)
        row = per_student.setdefault(l.student_id, {k: ZERO for k, _ in BUCKETS} | {'total': ZERO, 'items': []})
        row[b] += l.outstanding
        row['total'] += l.outstanding
        row['items'].append({'session': l.session, 'class': l.fee.class_name, 'term': l.fee.get_term_display(),
                             'amount': l.outstanding, 'due': due, 'bucket': dict(BUCKETS)[b]})
    students = Student.objects.filter(pk__in=per_student).select_related('user')
    rows = []
    for s in students:
        row = per_student[s.pk]
        row['student'] = s
        rows.append(row)
    rows.sort(key=lambda r: (-r['d90'], -r['total'], r['student'].user.last_name))
    totals = {k: sum((r[k] for r in rows), ZERO) for k, _ in BUCKETS}
    totals['total'] = sum((r['total'] for r in rows), ZERO)
    return rows, totals


def remaining_for(student, fs, exclude_payment=None):
    """What is still to pay on one term fee for the year the payment would count towards."""
    from .models import FeePayment, FeeWaiver, payment_session
    session = payment_session(student.pk, fs.class_name_id)
    paid = (FeePayment.objects.valid().filter(student=student, fee_structure=fs, session__in=(session, ''))
            .exclude(pk=getattr(exclude_payment, 'pk', None)).aggregate(t=Sum('amount_paid'))['t'] or ZERO)
    off = sum((w.value_for(fs) for w in FeeWaiver.objects.filter(student=student, session=session,
                                                              status=FeeWaiver.APPROVED)), ZERO)
    return fs.amount - min(off, fs.amount) - paid


def expense_summary(day=None):
    from .models import Expense
    day = day or timezone.localdate()
    qs = Expense.objects.filter(status=Expense.APPROVED)
    month = qs.filter(date__year=day.year, date__month=day.month)
    return {
        'today': qs.filter(date=day).aggregate(t=Sum('amount'))['t'] or ZERO,
        'month': month.aggregate(t=Sum('amount'))['t'] or ZERO,
        'pending': Expense.objects.filter(status=Expense.PENDING).count(),
    }
