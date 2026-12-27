# Financial controls and proprietor approvals

This covers packages A (financial controls and audit) and B (proprietor approval workflows).

## Upgrading

```bash
git apply scadmin-financial-controls-approvals.patch
python manage.py migrate        # adds 0014 and 0015
python manage.py test core      # optional
```

Migration `0015` records the academic year on existing receipts when it can be told for certain
(the pupil has one enrolment in that class, or the payment date falls inside that year's dates).
Receipts it can't place keep an empty year and count towards the pupil's latest year in that class.

## Who can do what

| | Administrator | Proprietor | Bursar / accountant |
| --- | --- | --- | --- |
| Record payments, print receipts | Yes | No (view only) | Yes |
| Change a receipt's method or reference | Yes, logged | No | Yes, logged |
| Void or correct a receipt | Asks for approval | Approves | Asks for approval |
| Change fee amounts | Asks for approval | Approves | Asks for approval |
| Propose waivers and scholarships | Asks for approval | Approves | Asks for approval |
| Expenses above the threshold | Asks for approval | Approves | Asks for approval |
| Salary scales | Asks for approval | Approves / edits directly | Asks for approval |
| Read the audit trail, export CSV | Yes | Yes | No |
| Change the proprietor's access or 2-step sign-in | No | Yes | No |

* Nobody can approve their own request.
* A proprietor's own changes apply straight away; they are still recorded as a request and in the audit trail.
* Until the school has a proprietor, the administrator holds the approval rights, so nothing is stuck.
* The proprietor can turn approvals off, and set the expense threshold (default GH₵ 1,000), under **Approvals → Approval settings**.

## What changed

* **Receipts are never deleted.** "Delete" is replaced by **Void or correct**. Voiding keeps the receipt,
  marked void, and takes it out of every total. Correcting voids it and issues a new receipt for the right
  amount that points back to the old one. The amount, pupil and fee on a receipt can no longer be edited.
* **Before and after values** are kept in the audit trail for payment edits, fee changes, salary scales,
  voids, corrections and approval settings.
* **Fee totals are for this academic year only**, term by term, after approved waivers, and leave out
  voided receipts. Before, "collected" added every year's payments against this year's fees.
* **Debtor aging** (Fees → Debtor aging) shows what each pupil owes from any year, split into
  0–30, 31–60, 61–90 and over 90 days. A term's fees fall due on the term's first day, from **Term dates**.
* **Audit trail** (`/audit/`) is read-only, with search, filters by area, person, level and date, and CSV export.
* Receipts, fee payments and approval requests are read-only in the platform admin too.

## Pages

| Page | Address |
| --- | --- |
| Approvals inbox | `/approvals/` |
| Audit trail | `/audit/` |
| Waivers & scholarships | `/fees/waivers/` |
| Expenses | `/fees/expenses/` |
| Salary scales | `/fees/salary-scales/` |
| Debtor aging | `/fees/debtors/` |

Salary scales are records of approved amounts only; there is no payroll run or payslips yet.

## Try it with the demo data

After `python manage.py seed`, on `http://accrahills.localhost:8000` (password `demo12345`):

1. Sign in as `bursar`, open **Fee payments**, choose **Void or correct** on a receipt and send it.
2. Sign out, choose **School leadership**, sign in as `proprietor`, open **Approvals** and approve it.
3. Open the receipt again: it shows as void, with a link to the corrected receipt. **Audit trail** shows the old and new amounts.
