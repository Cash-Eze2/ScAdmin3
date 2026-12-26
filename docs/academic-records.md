# Academic structure, roles, lifecycle and student history (Parts 1–4)

## 1. Class structure
`core/structure.py` holds the standard structure in one place. Nothing else types class names.

| Section | Classes |
| --- | --- |
| Kindergarten | KG1, KG2 |
| Lower Primary | Basic 1–3 |
| Upper Primary | Basic 4–6 |
| Junior High School | JHS1–JHS3 |

Creche and Nursery still work, as before. A class now has a section (set from its level), a stream,
an optional academic year, a room, a capacity and an active flag. Class names are unique within an
academic year. Classes made before this change have no year and are used across years.
Term dates are optional (Settings → Term dates). When set, attendance in a student's history is shown term by term.

## 2. Roles and permissions
`core/permissions.py`. Access comes from permissions, not role names:

    role preset + responsibility presets + permissions granted − permissions withheld

- New roles: **School owner / Proprietor**, **Headteacher**, **Academic coordinator / Head of department**.
- Headmaster, Headmistress and Principal are *titles* on the same Headteacher role, with the same access.
- A headteacher sees school-wide academic records, reports and promotion. They can't change school
  settings, subscriptions, staff accounts or fees.
- A teacher can also hold a responsibility (e.g. Head of Lower Primary) without losing teacher access.
- Settings → Staff permissions: allow or withhold single permissions, add or end responsibilities.
  Nobody can change their own permissions. Only holders of `leadership.appoint` can appoint leaders.
- Leaders sign in under **School leadership** and land on a leadership dashboard.
- Platform owners hold no school permissions.

## 3. Student lifecycle and progression
- Student status: applicant, active, promoted, repeating, transferred, withdrawn, graduated, suspended, archived.
  Every change is saved in `StudentStatusChange` with who, when and why.
- **Deleting a student now archives them.** Grades, attendance, payments and class history are kept,
  and the record can be restored.
- Each academic year is its own `Enrollment`. Its outcome (promoted, repeated, moved, completed,
  transferred, withdrawn) is recorded. The class a pupil was in is never overwritten.
- Grades record their academic year, class and kind of assessment. The same subject and term in
  another year no longer overwrites the earlier result.
- **Promotion** (Academics → Promotion): pick a class and two academic years. ScAdmin suggests promote,
  repeat or graduate from the year's term average and the school's pass mark and minimum attendance
  (School & plan settings). Staff decide each pupil. Someone other than the preparer approves when
  "Promotion lists need approval" is on. Approval closes last year's enrolments and creates the new ones.

## 4. Student history
`/students/<id>/` (staff) and `/history/` (student, or a parent's linked child):
school journey, results by year, class and term, subject trends across classes, attendance by
term, comments, positions, awards, status history, and charts drawn as plain SVG.
Filter by academic year, term, class, subject, kind of assessment or exams only. Kinds of assessment are never averaged together.

Who can see it: admins and headteachers see everyone. Coordinators see their sections. Teachers see
pupils in classes they teach. Parents see their linked children. Students see themselves.
Archived records are for staff with `records.view_archived` only. Opening and exporting are audited.

## Setup guide

1. Apply the patch and update the database:

       git am scadmin-parts-1-4.patch
       python manage.py migrate

2. Load the demo data:

       python manage.py seed

   You can run it again at any time; it never creates the same account twice.

3. Open a demo school, choose **School leadership** on the sign-in page, and sign in with one of these
   accounts. They exist in both demo schools,
   Accra Hills Academy (`http://accrahills.localhost:8000`) and Kumasi Ridge School (`http://kumasiridge.localhost:8000`).

   | Username | Password | Role | What to try |
   | --- | --- | --- | --- |
   | `proprietor` | `demo12345` | School owner / Proprietor | Financial and academic reports, staff permissions |
   | `headmistress` | `demo12345` | Headteacher (titled Headmistress) | All students, promotion approval; no settings or fees |
   | `coordinator` | `demo12345` | Academic coordinator for JHS | Only JHS pupils and their results |

   Each one lands on the leadership dashboard at `/leadership/`. The admin account is `demo_admin` / `demo12345`.

These are demo passwords. Don't run `seed` on a live school's database.

## Upgrading
    python manage.py migrate          # 0012 schema, 0013 safe backfill
    python manage.py check_tenancy
    python manage.py history_gaps     # lists older results whose academic year isn't known

The backfill only fills values it can be sure of. A result's year is filled only when the pupil had exactly one
enrolment in that class. Everything else is left for the school to complete; nothing is invented.
