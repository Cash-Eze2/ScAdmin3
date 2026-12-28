# Record protection, grading and result approval

## Protecting pupil records

**Nothing that holds academic history can be destroyed by deleting something else.**
Links from grades, attendance, enrolments, assignments, submissions, report data and payments
to pupils, classes and subjects are now `PROTECT` instead of `CASCADE` (migration
`0016_record_protection`). Deleting a pupil, class or subject that has history is refused, with a
message listing what is linked.

| What you do | What happens |
| --- | --- |
| Graduate, transfer, withdraw or archive a pupil | Status changes and is logged; all marks, attendance, enrolments and fees stay |
| "Delete" a pupil | Archives them (as before) |
| Remove a teacher, bursar, parent or leader | Their account is **deactivated** (can't sign in) and responsibilities end; their name stays on everything they recorded. Reactivate any time |
| Delete an enrolment | Allowed only if it has no grades, attendance or payments |
| Delete a receipt | Not possible: void or correct it (financial controls) |
| Django admin | Bulk delete is off; pupils, staff, grades, fees and other records can't be deleted there; grades and fee structures are read-only |
| Delete a school | Still blocked, as before |

Sensitive changes run in database transactions and are written to the audit trail: status
changes, deactivations, mark changes, result approvals and publication, finance changes,
restores.

New database constraints: marks 0–100, no negative fees or receipts, terms end after they
start, assessment weights 0–100. The migration checks existing rows **first** and stops,
changing nothing, if any break a rule. Then run:

```bash
python manage.py integrity_report                 # every school
python manage.py integrity_report --school accrahills
```

It changes nothing and lists problems (and warnings such as active pupils with no enrolment).
Run it before and after upgrading, and after any restore.

## Grading set-up (per school)

**Settings → Grading** (`/settings/grading/`), for administrators and anyone with
`grading.manage` (the headteacher preset has it).

**Assessment components.** Each has a kind (class exercise, continuous assessment, homework /
assignment, quiz, class test, project, mid-term, end-of-term exam, mock exam), a weight, a
"marked out of", whether it counts towards the term result, and optionally a section (so JHS
can differ from Primary).

    term result = sum over counting components of (mark / out of) × weight

Counting weights for a section **must total 100%**. Until they do, results can't be submitted,
approved or published, and the page says what the total is. Mock exams are usually set to not
count: they're recorded and reported but left out of the term result.

A school with no components keeps working as before: teachers enter one term percentage.

**Grading scales.** One scale for the school, and optionally one per section (e.g. JHS 1–9).
Each band is a minimum percentage, a letter and a remark. With no scale, the built-in A+ to F
scale is used. A grade's letter is stored with it, so changing a scale later doesn't rewrite
history; a result sheet can be recalculated deliberately, which logs every changed mark.

## Results workflow

| Status | Who | What it means |
| --- | --- | --- |
| Draft | Subject teacher, admin | Marks being entered |
| Submitted | Same | Handed in; marks locked |
| Approved | `results.approve`, **not** the person who submitted | Checked. Coordinators can approve only their sections |
| Published | `results.publish` | Released: now students and parents see it |

Approvers can return a sheet to draft with a note; an approved or published sheet can be
reopened with a reason. Every step is kept (ResultSheetEvent). Every changed mark records
who, when, old and new mark and letter, and why (GradeChange), shown on the sheet.

**Students and parents only see published results**: dashboards, grades page, report card and
academic history. Results that families could see **before** this upgrade were marked
published (`legacy`) by migration `0017`, so nothing disappears for them.

Pages: **Results** (`/results/`) lists sheets by status; **Term report** (`/results/term-report/`)
shows subject and term summaries with CSV export.

Permissions added: `grading.manage`, `results.approve`, `results.publish`. The headteacher preset
gets all three, the coordinator preset gets `results.approve` (own sections), administrators
have them already. The proprietor gets none by default; grant them in Staff permissions if
your proprietor signs off results.

## Upgrading

```bash
python manage.py backup create --tier pre-migrate --by "Your name"   # see backup-and-recovery.md
python manage.py integrity_report
python manage.py safe_migrate --by "Your name"                       # 0016, 0017, 0018
python manage.py integrity_report
python manage.py check_tenancy
```

If `0016` stops with "Fix these records first", nothing was changed: fix the listed records
and run it again.
